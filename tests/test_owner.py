import contextlib
import io
import os
from pathlib import Path
import tempfile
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


class SaveConfirmation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'state').mkdir()
        (self.root / 'profiles').mkdir()
        self.draft = self.root / 'state/draft.toml'
        self.target = self.root / 'profiles/sample.toml'
        self.write_draft()

    def write_draft(self):
        self.draft.write_text('tools = ["claude"]\nplugins = ["sample-plugin"]\n')

    def save_answering(self, answer):
        shown = io.StringIO()
        with patch('spellbook_lib.owner.owner_terminal', return_value=True), \
             patch('builtins.input', side_effect=[answer]), contextlib.redirect_stderr(shown):
            draft.save(SimpleNamespace(root=self.root), 'sample')
        return shown.getvalue()

    def test_yes_saves_the_draft_it_showed(self):
        for answer in ('y', 'YES', ' y '):
            with self.subTest(answer=answer):
                self.write_draft()
                shown = self.save_answering(answer)
                self.assertIn('sample-plugin', shown)
                self.assertIn(self.target.read_text(), shown)
                self.assertFalse(self.draft.exists())
                self.target.unlink()

    def test_anything_else_keeps_the_draft_and_saves_nothing(self):
        for answer in ('', 'n', 'yep', EOFError()):
            with self.subTest(answer=answer):
                with self.assertRaisesRegex(ValueError, 'not confirmed'):
                    self.save_answering(answer)
                self.assertTrue(self.draft.exists())
                self.assertFalse(self.target.exists())

    def test_existing_profile_is_never_overwritten(self):
        self.target.write_text('tools = ["codex"]\n')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.save_answering('y')
        self.assertEqual(self.target.read_text(), 'tools = ["codex"]\n')

    def test_profile_created_during_the_question_is_kept(self):
        def another_terminal_saves(*_):
            self.target.write_text('tools = ["codex"]\n')
            return 'y'
        with patch('spellbook_lib.owner.owner_terminal', return_value=True), \
             patch('builtins.input', side_effect=another_terminal_saves), \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'already exists'):
            draft.save(SimpleNamespace(root=self.root), 'sample')
        self.assertEqual(self.target.read_text(), 'tools = ["codex"]\n')
        self.assertTrue(self.draft.exists())
