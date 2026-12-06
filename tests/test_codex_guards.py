import json
import os
import tempfile
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CodexGuards(unittest.TestCase):
    def invoke(self, tool, data, guard='git-hooks-guard.py'):
        return subprocess.run([sys.executable, '-I', str(ROOT / 'catalog/hooks/guards/codex-hook.py'),
                               str(ROOT / 'catalog/hooks/guards' / guard)],
                              input=json.dumps({'tool_name': tool, 'tool_input': data, 'cwd': str(ROOT)}),
                              text=True, capture_output=True)

    def test_exec_command_cmd_is_checked(self):
        self.assertEqual(self.invoke('exec_command', {'cmd': 'git commit -n -m bypass'}).returncode, 2)
        self.assertEqual(self.invoke('exec_command', {'cmd': 'git status'}).returncode, 0)

    def test_apply_patch_protected_path_and_move_destination(self):
        for patch in ('*** Begin Patch\n*** Update File: .git/config\n@@\n-a\n+b\n*** End Patch',
                      '*** Begin Patch\n*** Update File: safe.txt\n*** Move to: .git/config\n@@\n-a\n+b\n*** End Patch'):
            self.assertEqual(self.invoke('apply_patch', {'input': patch}, 'write-guard.py').returncode, 2)
        self.assertEqual(self.invoke('apply_patch', {'input': '*** Begin Patch\n*** Add File: safe.txt\n+hi\n*** End Patch'}, 'write-guard.py').returncode, 0)

    def test_current_codex_payload_shapes(self):
        self.assertEqual(self.invoke('Bash', {'command': 'git status'}).returncode, 0)
        patch = '*** Begin Patch\n*** Add File: notes.txt\n+hello\n*** End Patch'
        self.assertEqual(self.invoke('apply_patch', {'command': patch}, 'write-guard.py').returncode, 0)

    def test_malformed_command_fails_closed(self):
        self.assertEqual(self.invoke('exec_command', {'cmd': ['git', 'status']}).returncode, 2)

    def test_codex_runtime_controls_are_protected(self):
        for name in ('config.toml', 'hooks.json', 'auth.json'):
            patch = f'*** Begin Patch\n*** Add File: .spellbook/runtime/codex/full/{name}\n+bad\n*** End Patch'
            self.assertEqual(self.invoke('apply_patch', {'input': patch}, 'write-guard.py').returncode, 2)

    def test_commit_is_judged_in_effective_tool_workdir(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix='.t9-workdir-') as temporary:
            root = Path(temporary)
            for name in ('session', 'other'):
                subprocess.run(['git', 'init', '-q', '-b', 'main', str(root / name)], check=True)
            notes = root / 'harness/state/notes/other/main'
            notes.mkdir(parents=True)
            (notes / 'DESIGN.md').write_text('incomplete review')
            env = {key: value for key, value in os.environ.items() if key not in ('AGENT_NOTES_DIR', 'SELF_REVIEW_GUARD')}
            env['SPELLBOOK_ROOT'] = str(root / 'harness')
            for workdir, expected in ((str(root / 'other'), 2), ('../other', 2), (None, 0)):
                payload = {'cwd': str(root / 'session'), 'tool_name': 'exec_command',
                           'tool_input': {'cmd': 'git commit -m test', 'workdir': workdir}}
                result = subprocess.run([sys.executable, '-I', str(ROOT / 'catalog/hooks/guards/codex-hook.py'),
                                         str(ROOT / 'catalog/hooks/self-review/self-review-guard.sh')],
                                        input=json.dumps(payload), env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_patch_headers_trim_paths_and_reject_unknown_markers(self):
        for header in ('*** Update File: .git/config ', ' *** Update File: .git/config ',
                       '*** Surprise: .git/config', '*** Update File: safe.txt\n*** Surprise: .git/config'):
            result = self.invoke('apply_patch', {'input': f'*** Begin Patch\n{header}\n@@\n-a\n+b\n*** End Patch'}, 'write-guard.py')
            self.assertEqual(result.returncode, 2, result.stderr)

    def test_all_malformed_tool_inputs_fail_closed(self):
        for data in ('text', [], None):
            result = self.invoke('exec_command', data)
            self.assertEqual(result.returncode, 2)
            self.assertIn('tool blocked', result.stderr)

    def test_additional_shell_tools_reach_command_guards(self):
        self.assertEqual(self.invoke('write_stdin', {'chars': 'git commit -n -m bypass\n'}).returncode, 2)
        self.assertEqual(self.invoke('write_stdin', {'chars': 'git status\n'}).returncode, 0)
        self.assertEqual(self.invoke('local_shell', {'command': ['git', 'commit', '-n', '-m', 'bypass']}).returncode, 2)
        self.assertEqual(self.invoke('local_shell', {'command': ['git', 'status']}).returncode, 0)
        for name in ('guards', 'pr-comment-guard', 'self-review'):
            fragment = json.loads((ROOT / 'catalog/hooks' / name / 'codex.json').read_text())
            matchers = fragment['PreToolUse'][0]['matcher'].split('|')
            self.assertIn('Bash', matchers)
            self.assertIn('write_stdin', matchers)
            self.assertIn('local_shell', matchers)
