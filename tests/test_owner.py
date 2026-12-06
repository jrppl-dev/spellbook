import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from spellbook_lib.launcher import confirm_owner_change
from spellbook_lib.trust import set_trusted
from spellbook_lib.folder_profiles import use_profile
from spellbook_lib import draft

class OwnerGate(unittest.TestCase):
    def test_library_mutations_refuse_agent_session(self):
        with patch.dict(os.environ, {'SPELLBOOK_SESSION': '1'}):
            for call in (lambda: set_trusted(Path('/missing'), Path.cwd(), True),
                         lambda: use_profile(SimpleNamespace(root=Path('/missing')), Path.cwd(), 'x'),
                         lambda: draft.save(SimpleNamespace(root=Path('/missing')), 'x')):
                with self.assertRaisesRegex(ValueError, 'owner-only'):
                    call()

    def test_codex_ancestor_refused_with_tty_without_marker(self):
        with patch.dict(os.environ, {}, clear=True), patch('sys.stdin.isatty', return_value=True), \
             patch('subprocess.check_output', return_value='1 /usr/local/bin/codex\n'):
            with self.assertRaisesRegex(ValueError, 'owner-only'):
                confirm_owner_change(Path.cwd())

    def test_owner_ancestry_walk_and_query_failure(self):
        from spellbook_lib.owner import agent_ancestor
        with patch('os.getppid', return_value=123), patch('subprocess.check_output', side_effect=['50 /bin/zsh\n', '1 /opt/bin/claude\n']):
            self.assertTrue(agent_ancestor())
        with patch('os.getppid', return_value=123), patch('subprocess.check_output', return_value='0 /sbin/launchd\n'):
            self.assertFalse(agent_ancestor())
        with patch('subprocess.check_output', side_effect=OSError('unavailable')):
            self.assertTrue(agent_ancestor())
