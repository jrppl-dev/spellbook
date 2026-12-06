import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_launcher
ROOT = test_launcher.ROOT
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.orca import launch_orca


class Orca(unittest.TestCase):
    setUp = test_launcher.Launcher.setUp

    def launch(self, profile=None, running=1, opened=0):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, running if command[0] == 'pgrep' else opened)
        with patch('spellbook_lib.owner.confirm_owner_change'), \
             patch('shutil.which', return_value=str(self.bin / 'claude')):
            result = launch_orca(self.global_root, profile, runner=runner)
        return result, calls

    def test_default_builds_both_global_runtimes_and_command(self):
        result, calls = self.launch()
        self.assertEqual(result, 0)
        self.assertEqual([call for call in calls if len(call) < 2 or call[1] != 'plugin'], [['pgrep', '-x', 'Orca'], [
            'open', '-a', 'Orca', '--env', f'CLAUDE_CONFIG_DIR={self.global_root}/runtime/claude/personal/full',
            '--env', f'CODEX_HOME={self.global_root}/runtime/codex/personal/full',
            '--env', 'SPELLBOOK_SESSION=orca']])
        self.assertEqual([call[2] for call in calls if len(call) > 2 and call[1] == 'plugin'], ['marketplace', 'install'])
        self.assertTrue((self.global_root / 'runtime/claude/personal/full/settings.json').is_file())
        self.assertTrue((self.global_root / 'runtime/codex/personal/full/config.toml').is_file())

    def test_rerender_records_orca_approvals(self):
        import json
        import tomllib
        from spellbook_lib.launcher import sync
        import shutil
        for operation in ('orca', 'sync'):
            for change in ('cwd', 'home', 'git-root', 'managed-hook', 'unrelated-project', 'unmanaged-hook', 'model', 'session'):
                with self.subTest(operation=operation, change=change):
                    if (self.global_root / 'runtime').exists():
                        shutil.rmtree(self.global_root / 'runtime')
                    self.launch()
                    runtime = self.global_root / 'runtime/codex/personal/full'
                    path = runtime / 'config.toml'
                    if change == 'git-root':
                        subprocess.run(['git', 'init', '-q', str(self.cwd.parent)], check=True)
                    project = self.cwd.parent if change == 'git-root' else self.cwd
                    if change == 'home':
                        project = self.home
                    if change == 'unrelated-project':
                        project = self.home / 'elsewhere'
                    if change in ('managed-hook', 'unmanaged-hook'):
                        manifest = json.loads((runtime / '.spellbook-render.json').read_text())
                        key = manifest['managed_hook_keys'][0] if change == 'managed-hook' else 'unmanaged'
                        addition = f'\n[hooks.state]\n{json.dumps(key)}="trusted"\n'
                    elif change == 'model':
                        addition = '\nmodel="unexpected"\n'
                    else:
                        addition = f'\n[projects.{json.dumps(str(project))}]\ntrust_level="trusted"\n'
                    path.write_text(path.read_text() + addition)
                    env = {'SPELLBOOK_SESSION': 'orca'} if change == 'session' else {}
                    with patch('pathlib.Path.cwd', return_value=self.home if change == 'home' else self.cwd), \
                         patch('spellbook_lib.owner.confirm_owner_change'), \
                         patch('spellbook_lib.owner.agent_ancestor', return_value=False), \
                         patch('sys.stdin.isatty', return_value=True), \
                         patch.dict(os.environ, env, clear=True):
                        if operation == 'orca':
                            self.launch()
                        else:
                            sync(self.global_root, 'full', 'codex', True)
                    config = tomllib.loads(path.read_text())
                    if operation == 'sync' and change in ('cwd', 'home', 'git-root'):
                        self.assertEqual(config['projects'][str(project)]['trust_level'], 'trusted')
                    elif change == 'managed-hook':
                        self.assertEqual(config['hooks']['state'][key], 'trusted')
                    else:
                        self.assertNotIn('projects', config)
                        self.assertNotIn('hooks', config)
                        self.assertNotEqual(config.get('model'), 'unexpected')
                    shutil.rmtree(self.global_root / 'runtime')

    def test_prepare_precedes_plugin_install_and_failure_prevents_open(self):
        from test_render_plugins import marketplace
        source = self.global_root / 'local/plugins/spells'
        marketplace(source, 'spell', ('spell',))
        script = source / 'build'
        script.touch()
        (source.parent / 'spells.toml').write_text(
            'name="spells"\nsource={path="spells"}\nmarketplace="spell"\nplugins=["spell"]\nprepare=["build"]')
        _, calls = self.launch()
        self.assertEqual(calls[1], [str(script)])
        self.assertEqual(calls[2][1:4], ['plugin', 'marketplace', 'add'])
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1, '', 'preparation-failed')
        with patch('spellbook_lib.owner.confirm_owner_change'):
            with self.assertRaisesRegex(ValueError, 'preparation-failed'):
                launch_orca(self.global_root, runner=runner)
        self.assertEqual(calls, [['pgrep', '-x', 'Orca'], [str(script)]])

    def test_plugin_failure_prevents_open(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            code = 1 if command[0] == 'pgrep' or 'plugin' in command else 0
            return subprocess.CompletedProcess(command, code, '', 'fixture install failed')
        with patch('spellbook_lib.owner.confirm_owner_change'), \
             patch('shutil.which', return_value=str(self.bin / 'claude')):
            with self.assertRaisesRegex(ValueError, 'fixture install failed'):
                launch_orca(self.global_root, runner=runner)
        self.assertFalse(any(call[0] == 'open' for call in calls))

    def test_claude_only_profile(self):
        (self.global_root / 'profiles/solo.toml').write_text('tools = ["claude"]\n')
        _, calls = self.launch('solo')
        self.assertNotIn('CODEX_HOME=', ' '.join(calls[-1]))
        self.assertIn(f'CLAUDE_CONFIG_DIR={self.global_root}/runtime/claude/personal/solo', calls[-1])

    def test_profile_without_claude_refused(self):
        (self.global_root / 'profiles/solo.toml').write_text('tools = ["codex"]\n')
        with self.assertRaisesRegex(ValueError, 'claude'):
            self.launch('solo')
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_running_orca_refused(self):
        with self.assertRaisesRegex(ValueError, r'quit Orca \(Cmd\+Q\) first; spellbook orca must start it so it gets the profile'):
            self.launch(running=0)
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_process_check_errors_fail_closed(self):
        with self.assertRaisesRegex(ValueError, 'pgrep'):
            self.launch(running=2)

    def test_owner_gate_before_process_or_render(self):
        for session, tty, ancestor in [(False, False, False), (True, True, False), (False, True, True)]:
            with self.subTest(session=session, tty=tty, ancestor=ancestor):
                env = dict(os.environ)
                env.pop('SPELLBOOK_SESSION', None)
                if session:
                    env['SPELLBOOK_SESSION'] = ''
                with patch.dict(os.environ, env, clear=True), patch('sys.stdin.isatty', return_value=tty), patch('spellbook_lib.owner.agent_ancestor', return_value=ancestor):
                    with self.assertRaisesRegex(ValueError, 'owner-only'):
                        launch_orca(self.global_root, runner=lambda *a, **k: self.fail('process ran'))
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_open_failure_is_returned(self):
        result, calls = self.launch('vanilla', opened=7)
        self.assertEqual(result, 7)
        self.assertEqual(calls[-1][0], 'open')

    def test_global_recipe_ignores_folder_mapping_and_project_recipe(self):
        harness = self.home / 'project/.spellbook'
        (harness / 'profiles').mkdir(parents=True)
        (harness / 'profiles/full.toml').write_text('tools = ["codex"]\n')
        (self.global_root / 'local/trusted-folders').write_text(str(self.home / 'project') + '\n')
        (self.global_root / 'local/folder-profiles').write_text(str(self.cwd) + ' vanilla\n')
        with patch('pathlib.Path.cwd', return_value=self.cwd):
            _, calls = self.launch()
        self.assertIn(f'CODEX_HOME={self.global_root}/runtime/codex/personal/full', calls[-1])

    def test_explicit_flags_ignore_even_malformed_cwd_mapping(self):
        (self.global_root / 'local/folder-profiles').write_text('invalid mapping content ignored\n')
        with patch('pathlib.Path.cwd', return_value=self.cwd):
            _, calls = self.launch('vanilla')
        self.assertIn(f'CODEX_HOME={self.global_root}/runtime/codex/personal/vanilla', calls[-1])
