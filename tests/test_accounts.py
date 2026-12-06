"""Account and harness contracts at the CLI and filesystem boundaries."""
import json
from itertools import product
from unittest.mock import patch
import test_launcher
import unittest
import sys
sys.path.insert(0, str(test_launcher.ROOT / 'engine'))


class Accounts(unittest.TestCase):
    setUp = test_launcher.Launcher.setUp
    cli = test_launcher.Launcher.cli
    ok = test_launcher.Launcher.ok
    def test_account_harness_resolution_and_legacy_alias(self):
        mapping = self.global_root / 'local/folder-profiles'
        mapping.write_text(f'{self.home} work partial\n{self.cwd} personal vanilla\n')
        def launched(*args):
            return json.loads(self.ok(self.cli('claude', *args)).stdout)['claude']
        self.assertEqual(launched(), str(self.global_root / 'runtime/claude/personal/vanilla'))
        self.assertEqual(launched('--account', 'work'), str(self.global_root / 'runtime/claude/work/vanilla'))
        self.assertEqual(launched('--harness', 'partial'), str(self.global_root / 'runtime/claude/personal/partial'))
        mapping.write_text(f'{self.cwd} vanilla\n')
        self.assertEqual(launched(), str(self.global_root / 'runtime/claude/personal/vanilla'))
        result = self.ok(self.cli('claude', '--profile', 'vanilla'))
        self.assertIn('deprecated', result.stderr)
        self.assertNotEqual(self.cli('claude', '--account', '../escape', '--harness', 'vanilla').returncode, 0)

    def test_use_writes_account_and_harness(self):
        self.ok(self.cli('use', '--account', 'work', 'vanilla'))
        self.assertEqual((self.global_root / 'local/folder-profiles').read_text(), f'{self.cwd} work vanilla\n')

    def test_old_layout_refuses_without_moving_login(self):
        for tool in ('claude', 'codex'):
            old = self.global_root / 'runtime' / tool / 'vanilla'
            old.mkdir(parents=True)
            (old / 'auth.json').write_text('synthetic login')
            result = self.cli(tool, '--harness', 'vanilla')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('remove or move', result.stderr)
            self.assertEqual((old / 'auth.json').read_text(), 'synthetic login')
            self.assertFalse((old.parent / 'personal').exists())

    def test_login_only_account_never_moves_into_personal(self):
        account = self.global_root / 'runtime/codex/work'
        account.mkdir(parents=True)
        (account / 'auth.json').write_text('work login')
        (self.global_root / 'profiles/work.toml').write_text('tools=["codex"]')
        other = account.parent / 'personal/work'
        other.parent.mkdir(parents=True)
        (other.parent / '.spellbook-account').touch()
        result = self.cli('codex', '--harness', 'work')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((account / 'auth.json').read_text(), 'work login')
        self.assertFalse((other / 'auth.json').exists())
        self.assertFalse((other.parent / 'auth.json').exists())

    def test_account_markers_and_separate_shared_logins(self):
        for account in ('personal', 'work'):
            self.ok(self.cli('codex', '--account', account, '--harness', 'vanilla'))
            directory = self.global_root / 'runtime/codex' / account
            self.assertTrue((directory / '.spellbook-account').is_file())
            (directory / 'auth.json').write_text(account)
            self.ok(self.cli('codex', '--account', account, '--harness', 'full'))
            self.assertEqual((directory / 'full/auth.json').read_text(), account)
            self.assertTrue((directory / 'full/auth.json').is_symlink())

    def test_account_harness_name_collisions_refused_for_launch_and_use(self):
        for args in [('claude', '--account', 'vanilla', '--harness', 'full'),
                     ('use', '--account', 'vanilla', 'full')]:
            result = self.cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('harness', result.stderr)
        self.ok(self.cli('claude', '--account', 'work', '--harness', 'vanilla'))
        (self.global_root / 'profiles/work.toml').write_text('tools=["claude"]')
        for args in [('claude', '--harness', 'work'), ('use', 'work')]:
            result = self.cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('account', result.stderr)

    def test_refresh_reconciles_newer_and_older_tokens_at_launch_and_exit(self):
        import os
        for newer, when in product((True, False), ('launch', 'exit')):
            with self.subTest(newer=newer, when=when):
                self.ok(self.cli('codex', '--account', 'work', '--harness', 'vanilla'))
                directory = self.global_root / 'runtime/codex/work'
                shared, login = directory / 'auth.json', directory / 'vanilla/auth.json'
                shared.write_text('shared')
                os.utime(shared, ns=(2000000000, 2000000000))
                script = ("import os\nfrom pathlib import Path\n"
                          f"login=Path({str(login)!r})\nlogin.unlink()\n"
                          "login.write_text('refreshed')\n"
                          f"os.utime(login, ns=({3000000000 if newer else 1000000000},)*2)\n")
                if when == 'launch':
                    login.unlink()
                    login.write_text('refreshed')
                    os.utime(login, ns=(3000000000 if newer else 1000000000,)*2)
                else:
                    (self.bin / 'codex').write_text(f'#!{sys.executable}\n' + script)
                self.ok(self.cli('codex', '--account', 'work', '--harness', 'vanilla'))
                self.assertTrue(login.is_symlink())
                self.assertEqual(shared.read_text(), 'refreshed' if newer else 'shared')
                # Restore a harmless fake child before the next case.
                (self.bin / 'codex').write_text(f'#!{sys.executable}\n')

    def test_orca_account_environment(self):
        (self.global_root / 'local/folder-profiles').write_text('invalid ignored mapping\n')
        from spellbook_lib.orca import launch_orca
        import subprocess
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1 if command[0] == 'pgrep' else 0)
        with patch('spellbook_lib.owner.confirm_owner_change'):
            launch_orca(self.global_root, 'vanilla', account='work', runner=runner)
        for tool, variable in [('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')]:
            self.assertIn(f'{variable}={self.global_root}/runtime/{tool}/work/vanilla', calls[-1])

    def test_project_mapping_resolves_account_and_cli_independently(self):
        project = self.home / 'project'
        self.ok(self.cli('init', str(project)))
        self.ok(self.cli('trust', str(project)))
        mapping = project / '.spellbook/local/folder-profiles'
        mapping.write_text('. work vanilla\nsrc personal partial\n')
        result = self.ok(self.cli('claude', '--account', 'work'))
        self.assertEqual(json.loads(result.stdout)['claude'], str(project / '.spellbook/runtime/claude/work/partial'))

    def test_project_without_mapping_inherits_global_work_selection(self):
        project = self.home / 'project'
        self.ok(self.cli('use', '--account', 'work', 'vanilla'))
        self.ok(self.cli('init', str(project)))
        self.ok(self.cli('trust', str(project)))
        result = self.ok(self.cli('claude'))
        payload = json.loads(result.stdout)
        self.assertEqual(payload['claude'], str(project / '.spellbook/runtime/claude/work/vanilla'))
        self.assertIn('account=work (global mapping)', result.stderr)
        self.assertIn('scope=project', result.stderr)

    def test_conflicting_account_mappings_require_explicit_selection(self):
        project = self.home / 'project'
        self.ok(self.cli('use', '--account', 'work', 'vanilla'))
        self.ok(self.cli('init', str(project)))
        self.ok(self.cli('trust', str(project)))
        self.ok(self.cli('use', '--account', 'personal', 'vanilla'))
        result = self.cli('claude')
        self.assertEqual(result.returncode, 1)
        self.assertIn('pass --account explicitly', result.stderr)
        self.assertFalse((project / '.spellbook/runtime/claude').exists())
        result = self.ok(self.cli('claude', '--account', 'work'))
        self.assertIn('account=work (--account)', result.stderr)
        self.assertEqual(json.loads(result.stdout)['claude'],
                         str(project / '.spellbook/runtime/claude/work/vanilla'))

    def test_defaults_are_personal_full(self):
        payload = json.loads(self.ok(self.cli('claude')).stdout)
        self.assertEqual(payload['claude'], str(self.global_root / 'runtime/claude/personal/full'))

    def test_old_layout_refusal_preserves_both_homes(self):
        old = self.global_root / 'runtime/claude/vanilla'
        new = self.global_root / 'runtime/claude/personal/vanilla'
        for path, login in [(old, 'old'), (new, 'new')]:
            path.mkdir(parents=True)
            (path / 'auth.json').write_text(login)
        result = self.cli('claude', '--harness', 'vanilla')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('remove or move', result.stderr)
        self.assertEqual((old / 'auth.json').read_text(), 'old')
        self.assertEqual((new / 'auth.json').read_text(), 'new')

    def test_shared_login_symlink_escape_refused(self):
        shared = self.global_root / 'runtime/codex/work/auth.json'
        shared.parent.mkdir(parents=True)
        outside = self.home / 'outside-login'
        outside.write_text('untouched')
        (shared.parent / '.spellbook-account').touch()
        shared.symlink_to(outside)
        result = self.cli('codex', '--account', 'work', '--harness', 'vanilla')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('regular file', result.stderr)
        self.assertEqual(outside.read_text(), 'untouched')

    def test_sync_uses_mapping_account_and_explicit_harness(self):
        (self.global_root / 'local/folder-profiles').write_text(f'{self.cwd} work full\n')
        result = self.ok(self.cli('sync', '--harness', 'vanilla', '--tool', 'codex'))
        self.assertEqual(result.stdout.strip(), str(self.global_root / 'runtime/codex/work/vanilla'))
        self.assertTrue((self.global_root / 'runtime/codex/work/vanilla/auth.json').is_symlink())

    def test_local_and_project_harness_names_cannot_be_accounts(self):
        local = self.global_root / 'local/profiles'
        local.mkdir()
        (local / 'corp.toml').write_text('tools=["claude"]')
        project = self.home / 'project'
        self.ok(self.cli('init', str(project)))
        self.ok(self.cli('trust', str(project)))
        (project / '.spellbook/profiles/team.toml').write_text('tools=["claude"]')
        for account in ('corp', 'team', 'vanilla'):
            for args in [('claude', '--account', account, '--harness', 'vanilla'),
                         ('use', '--account', account, 'vanilla')]:
                result = self.cli(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('conflicts with a harness', result.stderr)

    def test_refresh_creates_missing_shared_login_without_crossing_accounts(self):
        for account in ('personal', 'work'):
            self.ok(self.cli('codex', '--account', account, '--harness', 'vanilla'))
        personal = self.global_root / 'runtime/codex/personal/auth.json'
        personal.write_text('personal login')
        directory = self.global_root / 'runtime/codex/work'
        login = directory / 'vanilla/auth.json'
        for when in ('launch', 'exit'):
            shared = directory / 'auth.json'
            shared.unlink(missing_ok=True)
            script = ("from pathlib import Path\n"
                      f"login=Path({str(login)!r})\nlogin.unlink()\n"
                      "login.write_text('work login')\n")
            if when == 'launch':
                login.unlink()
                login.write_text('work login')
            else:
                (self.bin / 'codex').write_text(f'#!{sys.executable}\n' + script)
            self.ok(self.cli('codex', '--account', 'work', '--harness', 'vanilla'))
            self.assertTrue(login.is_symlink())
            self.assertEqual(shared.read_text(), 'work login')
            self.assertEqual(personal.read_text(), 'personal login')
            (self.bin / 'codex').write_text(f'#!{sys.executable}\n')

    def test_unmarked_account_refuses_to_adopt_credentials(self):
        account = self.global_root / 'runtime/codex/work'
        account.mkdir(parents=True)
        (account / 'auth.json').write_text('untouched')
        result = self.cli('codex', '--account', 'work', '--harness', 'vanilla')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('remove or move', result.stderr)
        self.assertFalse((account / '.spellbook-account').exists())
        self.assertFalse((account / 'vanilla').exists())
        self.assertEqual((account / 'auth.json').read_text(), 'untouched')
