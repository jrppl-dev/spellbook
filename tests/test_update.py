import contextlib
import io
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib import boot, resolver_adapter, update

SPELLS = 'catalog/plugins/spells'


def git(directory, *arguments):
    return subprocess.run(['git', '-C', str(directory), '-c', 'user.name=Test', '-c', 'user.email=test@example.test',
                           *arguments], check=True, capture_output=True, text=True).stdout.strip()


def commit(repository, name, text, subject):
    path = repository / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repository, 'add', name)
    git(repository, 'commit', '-qm', subject)
    return git(repository, 'rev-parse', 'HEAD')


class Updates(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        environment = patch.dict(os.environ, {'GIT_ALLOW_PROTOCOL': 'file', 'GIT_CONFIG_GLOBAL': os.devnull})
        environment.start()
        self.addCleanup(environment.stop)
        self.spells = self.base / 'spells'
        self.upstream = self.base / 'spellbook'
        for repository in (self.spells, self.upstream):
            repository.mkdir()
            git(repository, 'init', '-q', '-b', 'main')
        commit(self.spells, 'skill.md', 'one', 'first spell')
        commit(self.upstream, 'profiles/full.toml', 'one', 'first')
        git(self.upstream, 'submodule', '--quiet', 'add', str(self.spells), SPELLS)
        git(self.upstream, 'commit', '-qm', 'add spells')
        self.install = self.base / 'install'
        git(self.base, 'clone', '-q', '--recurse-submodules', str(self.upstream), str(self.install))

    def release(self, subject='second'):
        return commit(self.upstream, 'engine.txt', subject, subject)

    def release_spells(self):
        pin = commit(self.spells, 'skill.md', 'two', 'second spell')
        git(self.upstream / SPELLS, 'fetch', '-q', 'origin')
        git(self.upstream / SPELLS, 'checkout', '-q', pin)
        git(self.upstream, 'commit', '-qam', 'bump spells')
        return pin

    def head(self, directory=None):
        return git(directory or self.install, 'rev-parse', 'HEAD')

    def update_answering(self, reply):
        shown = io.StringIO()
        with patch('spellbook_lib.owner.owner_terminal', return_value=True), \
             patch('builtins.input', side_effect=[reply]), contextlib.redirect_stderr(shown):
            try:
                update.update_now(self.install)
            except ValueError as error:
                shown.write(str(error))
        return shown.getvalue()

    def launch_answering(self, answer):
        shown = []
        terminal = SimpleNamespace(isatty=lambda: True, write=shown.append, flush=lambda: None)
        with patch('spellbook_lib.owner.owner_terminal', return_value=True), \
             patch.object(update, 'owner_terminal', return_value=True), \
             patch('builtins.input', side_effect=answer), \
             contextlib.redirect_stdout(terminal), contextlib.redirect_stderr(terminal):
            changed = update.offer_update(self.install)
        return changed, ''.join(shown)

    def test_current_install_has_no_update(self):
        self.assertIsNone(update.find_update(self.install))
        self.assertIn('already up to date', self.update_answering('y'))

    def test_yes_installs_the_release_and_its_spells(self):
        pin = self.release_spells()
        released = self.release('new guard')
        shown = self.update_answering('y')
        self.assertIn('new guard', shown)
        self.assertIn('bump spells', shown)
        self.assertEqual(self.head(), released)
        self.assertEqual(self.head(self.install / SPELLS), pin)

    def test_anything_but_yes_installs_nothing(self):
        before = self.head()
        self.release()
        for reply in ('', 'n', EOFError()):
            with self.subTest(reply=reply):
                self.assertIn('not confirmed', self.update_answering(reply))
                self.assertEqual(self.head(), before)

    def test_unrelated_local_edits_survive_an_update(self):
        profile = self.install / 'profiles/full.toml'
        profile.write_text('mine')
        released = self.release()
        self.update_answering('y')
        self.assertEqual(self.head(), released)
        self.assertEqual(profile.read_text(), 'mine')

    def test_conflicting_local_edits_block_the_update(self):
        profile = self.install / 'profiles/full.toml'
        profile.write_text('mine')
        before = self.head()
        commit(self.upstream, 'profiles/full.toml', 'theirs', 'profile change')
        self.assertIn('profiles/full.toml', self.update_answering('y'))
        self.assertEqual(self.head(), before)
        self.assertEqual(profile.read_text(), 'mine')

    def test_autostash_setting_cannot_leave_conflict_markers(self):
        git(self.install, 'config', 'merge.autoStash', 'true')
        self.test_conflicting_local_edits_block_the_update()

    def test_local_commits_block_the_update_without_asking(self):
        local = commit(self.install, 'local.txt', 'mine', 'local work')
        self.release()
        shown = self.update_answering('y')
        self.assertIn('not on origin/main', shown)
        self.assertNotIn('Install it now?', shown)
        self.assertEqual(self.head(), local)

    def test_unavailable_spells_keep_the_current_version(self):
        before = self.head()
        self.release_spells()
        shutil.move(self.spells, self.base / 'gone')
        self.assertNotIn('Install it now?', self.update_answering('y'))
        self.assertEqual(self.head(), before)

    def test_spells_left_behind_their_pin_are_moved_forward(self):
        self.release_spells()
        git(self.install, 'pull', '-q', '--ff-only', '--no-recurse-submodules')
        released = self.release()
        self.update_answering('y')
        self.assertEqual(self.head(), released)
        self.assertEqual(self.head(self.install / SPELLS), self.head(self.spells))

    def test_local_spells_commits_block_the_update(self):
        before = self.head()
        local = commit(self.install / SPELLS, 'mine.md', 'mine', 'my spell')
        self.release_spells()
        self.assertIn('has local work', self.update_answering('y'))
        self.assertEqual(self.head(), before)
        self.assertEqual(self.head(self.install / SPELLS), local)

    def test_untracked_file_in_the_way_of_new_spells_blocks_the_update(self):
        before = self.head()
        mine = self.install / SPELLS / 'new.md'
        mine.write_text('mine')
        commit(self.spells, 'new.md', 'theirs', 'add new.md')
        self.release_spells()
        shown = self.update_answering('y')
        self.assertIn('new.md', shown)
        self.assertNotIn('Install it now?', shown)
        self.assertEqual(self.head(), before)
        self.assertEqual(mine.read_text(), 'mine')

    def test_ignored_build_output_does_not_block_new_spells(self):
        commit(self.spells, '.gitignore', 'build/\n', 'ignore build')
        self.release_spells()
        self.update_answering('y')
        built = self.install / SPELLS / 'build/out.md'
        built.parent.mkdir()
        built.write_text('built')
        pin = commit(self.spells, 'skill.md', 'three', 'third spell')
        git(self.upstream / SPELLS, 'fetch', '-q', 'origin')
        git(self.upstream / SPELLS, 'checkout', '-q', pin)
        git(self.upstream, 'commit', '-qam', 'bump spells again')
        self.update_answering('y')
        self.assertEqual(self.head(self.install / SPELLS), pin)
        self.assertEqual(built.read_text(), 'built')

    def test_only_fetches_are_cut_off_from_the_terminal(self):
        self.release_spells()
        with patch.object(update.subprocess, 'run', wraps=subprocess.run) as run:
            self.update_answering('y')
        detached = {call.args[0][3] for call in run.call_args_list if call.kwargs.get('start_new_session')}
        attached = {call.args[0][3] for call in run.call_args_list if call.kwargs.get('start_new_session') is False}
        self.assertEqual(detached, {'fetch'})
        self.assertLessEqual({'merge', 'submodule'}, attached)

    def test_install_without_spells_updates_and_stays_without_them(self):
        bare = self.base / 'bare'
        git(self.base, 'clone', '-q', str(self.upstream), str(bare))
        self.install = bare
        released = self.release()
        self.update_answering('y')
        self.assertEqual(self.head(), released)
        self.assertFalse((bare / SPELLS / '.git').exists())

    def test_declining_launch_restarts_when_another_one_updated(self):
        released = self.release()
        def other_launch_installs():
            git(self.install, 'merge', '-q', '--ff-only', released)
            return 'n'
        changed, _ = self.launch_answering(other_launch_installs)
        self.assertTrue(changed)

    def test_declined_release_is_not_offered_again_at_launch(self):
        before = self.head()
        self.release()
        self.assertIn('Install it now?', self.launch_answering(lambda: 'n')[1])
        self.assertEqual(self.launch_answering(lambda: 'y'), (False, ''))
        self.assertEqual(self.head(), before)

    def test_newer_release_is_offered_after_a_declined_one(self):
        self.release()
        self.launch_answering(lambda: 'n')
        newer = self.release('third')
        update.find_update(self.install, fetch_now=True)
        changed, shown = self.launch_answering(lambda: 'y')
        self.assertTrue(changed)
        self.assertIn('Install it now?', shown)
        self.assertEqual(self.head(), newer)

    def test_update_command_offers_a_declined_release(self):
        released = self.release()
        self.launch_answering(lambda: 'n')
        self.update_answering('y')
        self.assertEqual(self.head(), released)

    def test_blocked_update_is_not_remembered_as_declined(self):
        self.release_spells()
        edited = self.install / SPELLS / 'skill.md'
        edited.write_text('mine')
        self.assertIn('has local work', self.launch_answering(lambda: 'y')[1])
        edited.write_text('one')
        self.assertTrue(self.launch_answering(lambda: 'y')[0])

    def leave_spells_behind(self):
        pin = self.release_spells()
        git(self.install, 'pull', '-q', '--ff-only', '--no-recurse-submodules')
        return pin

    def test_update_command_finishes_spells_left_behind(self):
        pin = self.leave_spells_behind()
        released = self.head()
        self.assertNotIn('already up to date', self.update_answering('y'))
        self.assertEqual(self.head(self.install / SPELLS), pin)
        self.assertEqual(self.head(), released)
        self.assertIn('already up to date', self.update_answering('y'))

    def test_spells_left_behind_stay_without_a_yes(self):
        self.leave_spells_behind()
        before = self.head(self.install / SPELLS)
        self.assertIn('not confirmed', self.update_answering('n'))
        self.assertEqual(self.head(self.install / SPELLS), before)

    def test_local_work_in_spells_left_behind_is_kept(self):
        self.leave_spells_behind()
        (self.install / SPELLS / 'skill.md').write_text('mine')
        self.assertIn('has local work', self.update_answering('y'))
        self.assertEqual((self.install / SPELLS / 'skill.md').read_text(), 'mine')

    def test_local_spells_work_blocks_the_update(self):
        before = self.head()
        (self.install / SPELLS / 'skill.md').write_text('mine')
        self.release_spells()
        self.assertIn('has local work', self.update_answering('y'))
        self.assertEqual(self.head(), before)
        self.assertEqual((self.install / SPELLS / 'skill.md').read_text(), 'mine')

    def test_only_a_clone_on_main_is_checked(self):
        self.release()
        git(self.install, 'checkout', '-q', '-b', 'feature')
        self.assertIsNone(update.find_update(self.install))
        git(self.install, 'checkout', '-q', '--detach')
        self.assertIsNone(update.find_update(self.install))
        self.assertIsNone(update.find_update(self.base))

    def test_automatic_checks_fetch_at_most_once_an_hour(self):
        self.assertIsNone(update.find_update(self.install))
        self.release()
        self.assertIsNone(update.find_update(self.install))
        stamp = self.install / 'state/update-check'
        hour_ago = stamp.stat().st_mtime - update.FETCH_INTERVAL_SECONDS - 1
        os.utime(stamp, (hour_ago, hour_ago))
        self.assertEqual(update.find_update(self.install).commits_behind, 1)

    def test_unreachable_remote_is_silent_for_sessions_and_waits_an_hour(self):
        shutil.move(self.upstream, self.base / 'gone')
        self.assertIsNone(update.session_notice(self.install))
        self.assertIsNone(update.find_update(self.install))
        with self.assertRaises(ValueError):
            update.find_update(self.install, fetch_now=True)

    def test_release_text_cannot_send_terminal_escapes(self):
        self.release('evil \x1b[2J subject')
        shown = self.update_answering('n')
        self.assertIn('evil', shown)
        self.assertNotIn('\x1b', shown)

    def test_agents_cannot_update(self):
        before = self.head()
        self.release()
        with patch('spellbook_lib.owner.owner_terminal', return_value=False), \
             self.assertRaisesRegex(ValueError, 'owner-only'):
            update.update_now(self.install)
        self.assertEqual(self.head(), before)

    def test_piped_launch_is_never_asked(self):
        self.release()
        with patch('builtins.input', side_effect=AssertionError('asked')), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(update.offer_update(self.install))
        self.assertFalse((self.install / 'state/update-check').exists())

    def test_session_start_shows_the_notice_outside_the_model_context(self):
        self.release()
        output = io.StringIO()
        event = io.StringIO(json.dumps({'cwd': str(self.base)}))
        boot.main(['--harness', str(ROOT), '--profile', 'vanilla'], event, output, resolver_adapter,
                  lambda root: update.session_notice(self.install))
        result = json.loads(output.getvalue())
        self.assertIn('spellbook update', result['systemMessage'])
        self.assertNotIn('update available', result['hookSpecificOutput']['additionalContext'])

    def launch_in_terminal(self, reply):
        """Launch a fake claude from a real engine clone, on a terminal, with a release waiting."""
        shutil.copytree(ROOT / 'engine', self.upstream / 'engine', ignore=shutil.ignore_patterns('__pycache__'))
        for kind in ('hooks', 'settings'):
            shutil.copytree(ROOT / 'catalog' / kind, self.upstream / 'catalog' / kind)
        shutil.copy(ROOT / 'profiles/vanilla.toml', self.upstream / 'profiles/vanilla.toml')
        (self.upstream / '.gitignore').write_text('/state/\n/runtime/\n__pycache__/\n')
        git(self.upstream, 'add', '.')
        git(self.upstream, 'commit', '-qm', 'engine')
        git(self.install, 'pull', '-q', '--ff-only')
        cli = self.upstream / 'engine/spellbook'
        cli.write_text(cli.read_text().replace('\nROOT = ', '\nprint("NEW ENGINE")\nROOT = ', 1))
        git(self.upstream, 'commit', '-qam', 'new engine')
        tools = self.base / 'bin'
        tools.mkdir()
        claude = tools / 'claude'
        claude.write_text('#!/bin/sh\necho "LAUNCHED $*"\n')
        claude.chmod(0o755)
        wrapper = ('import sys,runpy; from pathlib import Path; sys.path.insert(0,str(Path(sys.argv[1]).parent)); '
                   'import spellbook_lib.owner as owner; owner.agent_ancestor=lambda:False; '
                   'sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")')
        env = {**os.environ, 'HOME': str(self.base), 'PATH': f'{tools}{os.pathsep}{os.environ["PATH"]}'}
        env.pop('SPELLBOOK_SESSION', None)
        master, slave = pty.openpty()
        process = subprocess.Popen([sys.executable, '-I', '-c', wrapper, str(self.install / 'engine/spellbook'),
                                    'claude', '--harness', 'vanilla', '--', 'hello'],
                                   stdin=slave, stdout=slave, stderr=slave, cwd=self.base, env=env)
        os.close(slave)
        os.write(master, f'{reply}\n'.encode())
        shown = b''
        with contextlib.suppress(OSError):  # Linux reports a closed terminal as an error, macOS as end of file.
            while chunk := os.read(master, 4096):
                shown += chunk
        os.close(master)
        self.assertEqual(process.wait(timeout=30), 0, shown)
        return shown.decode()

    def test_accepted_launch_restarts_on_the_new_engine(self):
        shown = self.launch_in_terminal('y')
        self.assertIn('Install it now? [y/N]', shown)
        self.assertIn('NEW ENGINE', shown)
        self.assertLess(shown.index('NEW ENGINE'), shown.index('LAUNCHED hello'))
        self.assertEqual(self.head(), self.head(self.upstream))

    def test_declined_launch_continues_on_the_current_engine(self):
        shown = self.launch_in_terminal('n')
        self.assertIn('LAUNCHED hello', shown)
        self.assertNotIn('NEW ENGINE', shown)


if __name__ == '__main__':
    unittest.main()
