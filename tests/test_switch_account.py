import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ROOT / 'catalog/plugins/spells/plugins/spell/skills/switch-account/scripts/accounts.py'


class SwitchAccount(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT, prefix='.t9-')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / 'spellbook'
        self.home.mkdir()
        (self.home / 'engine').symlink_to(ROOT / 'engine')

    def create_runtime(self, tool, account, harness, launched=False, marked=True):
        runtime = self.home / 'runtime' / tool / account / harness
        runtime.mkdir(parents=True, exist_ok=True)
        if marked:
            (runtime.parent / '.spellbook-account').touch()
        if launched:
            (runtime / '.spellbook-launched').touch()
        return str(runtime)

    def run_accounts(self, *args, **env):
        environment = {key: value for key, value in os.environ.items() if key not in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
        environment.update(AI_HOME=str(self.home), **env)
        return subprocess.run([sys.executable, '-I', str(ACCOUNTS), *args], env=environment, text=True, capture_output=True)

    def listing(self, **env):
        result = self.run_accounts('list', **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def status(self, tool, account, harness):
        result = self.run_accounts('status', tool, account, harness)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_missing_runtime_lists_no_accounts(self):
        self.assertEqual(self.listing(), {'claude': {'current': None, 'accounts': {}},
                                          'codex': {'current': None, 'accounts': {}}})

    def test_only_marked_accounts_are_listed_with_launched_harnesses(self):
        self.create_runtime('claude', 'personal', 'full', launched=True)
        self.create_runtime('claude', 'personal', 'partial')
        self.create_runtime('claude', 'stray', 'full', marked=False)
        accounts = self.listing()['claude']['accounts']
        self.assertEqual(accounts, {'personal': {'harnesses': ['full', 'partial'], 'launched': ['full']}})

    def test_current_selection_comes_from_spellbook_runtime_only(self):
        claude = self.create_runtime('claude', 'work', 'vanilla')
        listing = self.listing(CLAUDE_CONFIG_DIR=claude, CODEX_HOME='/elsewhere/orca/codex-accounts/abc/home')
        self.assertEqual(listing['claude']['current'], {'account': 'work', 'harness': 'vanilla'})
        self.assertIsNone(listing['codex']['current'])

    def test_unmarked_config_dir_is_not_current(self):
        runtime = self.create_runtime('claude', 'stray', 'full', marked=False)
        self.assertIsNone(self.listing(CLAUDE_CONFIG_DIR=runtime)['claude']['current'])

    def test_unknown_account_is_new(self):
        self.assertEqual(self.status('claude', 'personl', 'full'), 'new')

    def test_claude_logs_in_per_harness(self):
        self.create_runtime('claude', 'personal', 'full', launched=True)
        self.assertEqual(self.status('claude', 'personal', 'full'), 'ready')
        self.assertEqual(self.status('claude', 'personal', 'partial'), 'login')

    def test_codex_logs_in_once_per_account(self):
        self.create_runtime('codex', 'personal', 'full')
        (self.home / 'runtime/codex/personal/auth.json').write_text('{}')
        self.assertEqual(self.status('codex', 'personal', 'vanilla'), 'ready')
        self.create_runtime('codex', 'work', 'vanilla', launched=True)
        self.assertEqual(self.status('codex', 'work', 'vanilla'), 'login')

    def test_invalid_arguments_are_refused(self):
        self.assertNotEqual(self.run_accounts('status', 'cursor', 'personal', 'full').returncode, 0)
        self.assertNotEqual(self.run_accounts('status', 'claude', '../x', 'full').returncode, 0)
        self.assertNotEqual(self.run_accounts('register', 'claude', 'x').returncode, 0)


if __name__ == '__main__':
    unittest.main()
