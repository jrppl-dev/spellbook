import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from spellbook_lib import render_plugins


class PluginInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name)
        (self.runtime / 'plugins').mkdir()
        (self.runtime / 'settings.json').write_text(json.dumps({
            'enabledPlugins': {'spell@spell': True, 'off@spell': False},
            'extraKnownMarketplaces': {'spell': {'source': {'source': 'git', 'url': 'https://example.test/spell.git'}}}}))
        self.runner = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))

    def ensure(self):
        with patch('shutil.which', return_value='/bin/claude'):
            render_plugins.ensure_plugins_installed(self.runtime, runner=self.runner)

    def test_missing_installs_once_and_registered_marketplace_is_reused(self):
        (self.runtime / 'plugins/known_marketplaces.json').write_text(json.dumps({'spell': {
            'source': {'source': 'git', 'url': 'https://example.test/spell.git'}}}))
        self.ensure()
        self.runner.assert_called_once()
        args, kwargs = self.runner.call_args
        self.assertEqual(args[0], ['/bin/claude', 'plugin', 'install', 'spell@spell', '--scope', 'user'])
        self.assertEqual(kwargs['env']['CLAUDE_CONFIG_DIR'], str(self.runtime))

    def test_installed_is_noop(self):
        (self.runtime / 'plugins/installed_plugins.json').write_text('{"version":2,"plugins":{"spell@spell":[{"scope":"user","installPath":"cache"}]}}')
        self.ensure()
        self.runner.assert_not_called()

    def test_registers_marketplace_before_install(self):
        self.ensure()
        self.assertEqual(self.runner.call_args_list[0].args[0],
                         ['/bin/claude', 'plugin', 'marketplace', 'add', 'https://example.test/spell.git', '--scope', 'user'])
        self.assertEqual(self.runner.call_count, 2)

    def test_failure_is_visible_and_stops(self):
        self.runner.return_value = subprocess.CompletedProcess([], 1, '', 'network unavailable')
        with self.assertRaisesRegex(ValueError, 'plugin.*network unavailable'):
            self.ensure()
        self.assertEqual(self.runner.call_count, 1)

    def test_source_mismatch_refuses_even_when_installed(self):
        (self.runtime / 'plugins/known_marketplaces.json').write_text(json.dumps({
            'spell': {'source': {'source': 'git', 'url': 'https://example.test/other.git'}}}))
        for installed in [{}, {'spell@spell': [{'installPath': 'cache'}]}]:
            (self.runtime / 'plugins/installed_plugins.json').write_text(json.dumps({'plugins': installed}))
            with self.assertRaisesRegex(ValueError, 'marketplace.*spell.*source.*mismatch'):
                self.ensure()
            self.runner.assert_not_called()

    def test_malformed_install_entries_do_not_skip_install(self):
        for entry in [True, {}, 'cache', [], [{}], [{'installPath': ''}], [{'installPath': 3}],
                      [{'installPath': 'cache'}, True]]:
            with self.subTest(entry=entry):
                self.runner.reset_mock()
                (self.runtime / 'plugins/installed_plugins.json').write_text(json.dumps({'plugins': {'spell@spell': entry}}))
                self.ensure()
                self.assertEqual(sum(call.args[0][2] == 'install' for call in self.runner.call_args_list), 1)
