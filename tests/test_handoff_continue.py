import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTINUE = ROOT / 'catalog/plugins/spells/plugins/spell/skills/handoff/scripts/continue.sh'
SPELLBOOK_STUB = '''#!/bin/sh
echo "$@" >> "$STUB_LOG"
if [ "$1" = runtime-dir ] && [ -n "${STUB_REJECT:-}" ]; then
  echo "spellbook: $STUB_REJECT" >&2; exit 1
fi
'''


class HandoffContinue(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT, prefix='.t9-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        self.ai_home = self.home / '.spellbook'
        self.project = self.root / 'project'
        self.project.mkdir()
        self.stubs = self.root / 'bin'
        self.stubs.mkdir()
        self.log = self.root / 'spellbook.log'
        self.log.touch()
        self.add_stub('spellbook', SPELLBOOK_STUB)

    def add_stub(self, name, body='#!/bin/sh\n'):
        stub = self.stubs / name
        stub.write_text(body)
        stub.chmod(0o755)

    def runtime(self, tool, account, harness):
        path = self.ai_home / 'runtime' / tool / account / harness
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def run_continue(self, *args, **env):
        environment = {'HOME': str(self.home), 'AI_HOME': str(self.ai_home), 'STUB_LOG': str(self.log),
                       'PATH': f'{self.stubs}:/usr/bin:/bin'}
        environment.update({key: value for key, value in env.items() if value is not None})
        return subprocess.run(['bash', str(CONTINUE), '--dry-run', '--no-close', *args],
                              env=environment, text=True, capture_output=True)

    def spellbook_calls(self):
        return self.log.read_text().splitlines()

    def test_invalid_slug_is_refused(self):
        result = self.run_continue('claude', 'Bad_Slug', str(self.project))
        self.assertEqual(result.returncode, 2)
        self.assertIn('slug must be', result.stderr)

    def test_session_without_config_dir_launches_plain_tool(self):
        result = self.run_continue('claude', 'saved', str(self.project))
        self.assertIn('&& claude resume\\ saved', result.stdout)
        self.assertEqual(self.spellbook_calls(), [])

    def test_fresh_start_has_no_prompt(self):
        result = self.run_continue('--fresh', 'claude', str(self.project))
        self.assertIn('&& claude\n', result.stdout + '\n')
        self.assertNotIn('resume', result.stdout)

    def test_cursor_launches_plain_cursor_agent(self):
        result = self.run_continue('cursor', 'saved', str(self.project))
        self.assertIn('&& cursor-agent resume\\ saved', result.stdout)

    def test_caller_runtime_is_passed_to_spellbook(self):
        orca_home = str(self.root / 'orca/codex-accounts/abc/home')
        result = self.run_continue('claude', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'full'), CODEX_HOME=orca_home)
        self.assertIn('spellbook claude --account personal --harness full resume\\ saved', result.stdout, result.stderr)
        self.assertIn('runtime-dir claude --account personal --harness full', self.spellbook_calls())

    def test_explicit_harness_overrides_caller_runtime(self):
        result = self.run_continue('--harness', 'vanilla', 'claude', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'work', 'work-dev'))
        self.assertIn('spellbook claude --account work --harness vanilla', result.stdout, result.stderr)

    def test_harness_without_target_tool_is_refused_before_launch(self):
        result = self.run_continue('codex', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'partial'),
                                   STUB_REJECT="partial: tool 'codex' is not listed in tools")
        self.assertEqual(result.returncode, 2)
        self.assertIn('not listed in tools', result.stderr)
        self.assertIn('--harness', result.stderr)
        self.assertNotIn('[dry-run]', result.stdout)

    def test_disagreeing_runtimes_are_refused(self):
        result = self.run_continue('claude', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'full'),
                                   CODEX_HOME=self.runtime('codex', 'work', 'vanilla'))
        self.assertEqual(result.returncode, 2)
        self.assertIn('pass --account', result.stderr)

    def test_unknown_config_dir_without_flags_is_refused(self):
        result = self.run_continue('codex', 'saved', str(self.project),
                                   CODEX_HOME=str(self.root / 'orca/codex-accounts/abc/home'))
        self.assertEqual(result.returncode, 2)
        self.assertIn('--account', result.stderr)
        self.assertIn('--harness', result.stderr)

    def test_unknown_config_dir_with_flags_launches_selection(self):
        result = self.run_continue('--account', 'personal', '--harness', 'full', 'codex', 'saved', str(self.project),
                                   CODEX_HOME=str(self.root / 'orca/codex-accounts/abc/home'))
        self.assertIn('spellbook codex --account personal --harness full resume\\ saved', result.stdout, result.stderr)

    def test_cursor_refuses_spellbook_selection(self):
        result = self.run_continue('--harness', 'full', 'cursor', 'saved', str(self.project))
        self.assertEqual(result.returncode, 2)

    def test_selection_value_must_be_a_slug(self):
        result = self.run_continue('--harness', 'Full;rm', 'claude', 'saved', str(self.project))
        self.assertEqual(result.returncode, 2)

    def test_missing_spellbook_prints_manual_command(self):
        (self.stubs / 'spellbook').unlink()
        result = self.run_continue('claude', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'full'))
        self.assertEqual(result.returncode, 3)
        self.assertIn('spellbook claude --account personal --harness full', result.stderr)

    def test_spellbook_engine_is_used_when_not_on_path(self):
        (self.stubs / 'spellbook').unlink()
        engine = self.ai_home / 'engine'
        engine.mkdir(parents=True)
        (engine / 'spellbook').write_text(SPELLBOOK_STUB)
        (engine / 'spellbook').chmod(0o755)
        result = self.run_continue('claude', 'saved', str(self.project),
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'full'))
        self.assertIn(f'{engine}/spellbook claude --account personal --harness full', result.stdout, result.stderr)
        self.assertIn('runtime-dir claude --account personal --harness full', self.spellbook_calls())

    def test_orca_opens_terminal_running_spellbook(self):
        self.add_stub('orca')
        result = self.run_continue('claude', 'saved', str(self.project), ORCA_PANE_KEY='pane',
                                   CLAUDE_CONFIG_DIR=self.runtime('claude', 'personal', 'full'))
        self.assertIn('orca terminal create', result.stdout, result.stderr)
        self.assertIn('spellbook claude --account personal --harness full', result.stdout)


if __name__ == '__main__':
    unittest.main()
