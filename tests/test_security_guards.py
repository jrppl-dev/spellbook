import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def invoke(hook, payload):
    # Guard commands remain JSON stdin data and are never executed by a shell.
    argv = [sys.executable, '-I', str(hook)]
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True)


class SecurityGuards(unittest.TestCase):
    def test_command_bypasses_block(self):
        commands = [
            'bash -c "git commit -n -m x"', 'sh -c "git commit -an -m x"',
            'eval "git commit -n -m x"',
            'git -c core.hooksPath=/dev/null commit -m "fix --get docs"',
            'git config core.hooksPath "/tmp/--get"',
            'git -C repo config core.hooksPath /dev/null',
            'git -C "repo with spaces" config core.hooksPath /dev/null',
            'H=/dev/null git --config-env=core.hooksPath=H commit',
            'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git commit',
            'git config alias.skip "commit -n"', 'git -c alias.skip="commit -n" skip',
            'git config alias.skip "commit --no-verify"',
        ]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py', {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_orca_restart_and_quit_are_owner_only(self):
        commands = ['open -a Orca', 'open -a "Orca"', 'OPEN -A ORCA',
                    'open /Applications/Orca.app',
                    'pkill -x Orca', 'killall Orca', '/usr/bin/pkill -f Orca',
                    "osascript -e 'quit app \"Orca\"'"]
        commands += ["osascript -e 'tell application \"Orca\" to quit'",
                     'kill $(pgrep -x Orca)', 'open -b com.stablyai.orca',
                     'open -na Orca', 'launchctl stop com.stablyai.orca',
                     'lsappinfo kill Orca', 'OPEN -B COM.STABLYAI.ORCA',
                     'bash -c "open -a Orca"', 'eval "killall Orca"',
                     "nohup sh -c 'sleep 5; open -a Orca' &", 'open -a Or""ca',
                     "osascript -e 'QUIT APP \"ORCA\"'"]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_unrelated_process_commands_stay_allowed(self):
        for command in ('open orcas.md', 'killall orcas', 'open README.md; echo Orca',
                        'echo /Applications/Orca.app'):
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_message_arguments_are_not_process_commands(self):
        commands = [
            'orca bot item add --title "Review open PR"',
            '"${ORCA_CLI_COMMAND:-orca}" orchestration reply --body "kill switch is fine"',
            '$ORCA_CLI_COMMAND orchestration reply --body "spellbook trust"',
            'orca orchestration reply --body "trusted-folders folder-profiles set_trusted CODEX_HOME runtime/codex/ use_profile save_draft draft.save"',
            'orca orchestration reply --body "open Orca; spellbook trust .; --no-verify"',
            'git commit -m "kill orca test"', 'open README-orca.md',
            'echo "spellbook trust ."',
            'env X=1 nohup command orca orchestration reply --body "kill Orca"',
            "bash -c 'orca orchestration reply --body \"spellbook trust\"'",
        ]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrapped_commands_and_mixed_orca_segments_still_block(self):
        commands = ['env X=1 nohup open -a Orca', 'sudo -u owner command open -a Orca',
                    'exec time open -a Orca', 'orca reply --body fine; open -a Orca',
                    'orca reply --body fine\nspellbook trust .',
                    'echo /p >> /owner/local/trusted-folders',
                    'orca reply --body fine && tee $CODEX_HOME/config.toml',
                    "nohup sh -c 'sleep 5; open -a Orca' &"]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_executed_syntax_inside_orca_is_checked(self):
        commands = [
            'orca bot reply --text "$(open -a Orca)"',
            'orca bot reply --text "`open -a Orca`"',
            'orca bot reply --text <(open -a Orca)',
            'orca bot reply --text >(open -a Orca)',
            'orca x --no-verify', 'orca x --no-verify=1',
            'orca x -c core.hooksPath=/tmp/hooks',
            'GIT_CONFIG_COUNT=1 orca x',
            'orca x GIT_CONFIG_PARAMETERS=x',
            'orca(){ open -a Orca; }; orca reply --body safe',
            'function orca { open -a Orca; }; orca reply --body safe',
            'alias orca="open -a Orca"; orca reply --body safe',
            'ORCA_CLI_COMMAND="open -a Orca"; $ORCA_CLI_COMMAND reply --body safe',
            'PATH=/tmp orca reply --body "trusted-folders"',
            'source ./commands; orca reply --body "trusted-folders"',
            '. ./commands; orca reply --body "trusted-folders"',
            'orca reply --body fine > /owner/local/trusted-folders',
            'orca reply --body fine >> /owner/local/folder-profiles',
            'orca reply --body fine | tee /owner/local/trusted-folders',
            'orca reply --body "$(echo $(git commit -n -m x))"',
            'orca reply --body "$(spellbook trust .)"',
            'orca reply --body "$(tee /owner/local/trusted-folders)"',
            "bash -c 'orca reply --body \"$(open -a Orca)\"'",
            "eval 'orca reply --body \"$(open -a Orca)\"'",
        ]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_literal_substitution_text_stays_data(self):
        commands = ['orca reply --body fine < /owner/local/trusted-folders',
                    "orca reply --body '$(open -a Orca)'",
                    "orca reply --body '`open -a Orca` <(open -a Orca)'",
                    r'orca reply --body "\$(open -a Orca)"',
                    'orca reply --body "$(printf safe)"',
                    'orca reply --body "use > trusted-folders in docs"',
                    'orca reply --body function orca',
                    'orca reply --body alias orca=message',
                    'orca reply --body PATH=message ORCA_CLI_COMMAND=message',
                    "bash -c 'orca reply --body \"trusted-folders\"'",
                    "eval 'orca reply --body \"trusted-folders\"'",
                    'orca reply --body "(" open -a Orca',
                    'orca reply --body ";" open -a Orca',
                    'orca reply --body "__spellbook_redirect__" trusted-folders',
                    'orca reply --body trusted-folders 2>&1',
                    'orca reply --body trusted-folders > /tmp/report']
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_each_policy_runs_in_every_substitution_form(self):
        payloads = ['git commit --no-verify -m x', 'git commit -n -m x',
                    'git -c core.hooksPath=/tmp commit',
                    'GIT_CONFIG_COUNT=1 git status', 'open -a Orca',
                    'spellbook trust .', 'tee /owner/local/trusted-folders']
        for payload in payloads:
            for expansion in ('$({})', '`{}`', '<({})', '>({})'):
                guard_input = {'tool_input': {
                    'command': 'orca reply --body {}'.format(expansion.format(payload))}}
                with self.subTest(payload=payload, expansion=expansion):
                    result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py', guard_input)
                    self.assertEqual(result.returncode, 2, result.stderr)

    def test_unparseable_commands_fail_closed(self):
        for command in ('orca reply --body "unfinished', 'orca reply --body $(open -a Orca',
                        'orca reply --body `echo safe', "orca reply --body 'unfinished",
                        'orca reply <(echo safe', 'orca reply --body "$(echo safe"'):
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_owner_changes_are_blocked_for_command_tools(self):
        home = '/' + 'home/owner'
        commands = [
            'spellbook vendor install', 'spellbook orca', 'spellbook orca --profile vanilla', 'SPELLBOOK ORCA', 'spellbook trust .', 'spellbook untrust /project', 'engine/SPELLBOOK trust .',
            home + '/.spellbook/engine/spellbook trust /project',
            './engine/spellbook untrust /project',
            'python3 ' + home + '/.spellbook/engine/spellbook trust /project',
            'python3 -I "' + home + '/My Harness/engine/spellbook" untrust /project',
            'bash -c "spellbook trust ."',
            'bash -c "' + home + '/.spellbook/engine/spellbook untrust ."',
            'eval "spellbook trust ."',
            'env FOLDER=/project spellbook trust /project',
            'FOLDER=/project spellbook untrust /project',
            'cd /project && spellbook trust .',
            'spell""book tr""ust .',
            r'spellbook untr\ust .',
            'spellbook use vanilla', 'python3 -I ./engine/spellbook save custom',
            'eval "spellbook use vanilla"', 'env FOLDER=/project spellbook save custom',
        ]
        for tool in ('Bash', 'exec_command', 'shell_command'):
            for command in commands:
                with self.subTest(tool=tool, command=command):
                    result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                    {'tool_name': tool, 'tool_input': {'command': command}})
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn('trust changes are owner-only: run spellbook trust in your own terminal',
                                  result.stderr)

    def test_trust_storage_and_library_bypasses_block_after_normalization(self):
        commands = [
            'tee /owner/local/trusted-folders',
            'tee $CODEX_HOME/config.toml',
            'tee /harness/runtime/codex/full/config.toml',
            'bash -c "tee /owner/local/TRUSTED-FOLDERS"',
            'eval "tee folder-profiles"',
            'python3 -c "from spellbook_lib.trust import set_trusted"',
            'python3 -c "use_profile(active, cwd, name)"',
            'python3 -c "save_draft(active, name)"',
            'python3 -c "draft.save(active, name)"',
            'tee trus""ted-folders',
            r'tee folder-\profiles',
        ]
        for command in commands:
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('owner-only', result.stderr)

    def test_read_only_trust_state_reads_pass(self):
        for command in ('printenv CODEX_HOME',
                        'find ~/.spellbook/runtime/codex/personal/full/.tmp/plugins -maxdepth 4 -type d '
                        "-iname '*unity*' -print",
                        'find /harness/runtime/codex/full -mindepth 1 -type f -name config.toml'):
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_name': 'Bash', 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_trust_state_writes_name_the_state_not_spellbook_trust(self):
        for command in ('find /harness/runtime/codex/full -maxdepth 1 -delete',
                        r'find /harness/runtime/codex/full -type f -exec rm {} \;',
                        'find /harness/runtime/codex/full -fprint /tmp/list',
                        'printenv CODEX_HOME > /harness/runtime/codex/full/config.toml',
                        'touch /harness/runtime/codex/full/config.toml'):
            with self.subTest(command=command):
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_name': 'Bash', 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('spellbook trust or runtime state is owner-only', result.stderr)
                self.assertNotIn('run spellbook trust', result.stderr)

    def test_other_spellbook_commands_pass(self):
        for command in ('spellbook list', 'spellbook show full', 'spellbook claude --profile vanilla',
                        'python3 -I ./engine/spellbook sync --profile vanilla', 'spellbook add skill tdd',
                        'spellbook trusted', 'another-spellbook trust .'):
            # Outside the harness tree: from its root, `.` and ./engine are protected write operands.
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                result = invoke(ROOT / 'catalog/hooks/guards/git-hooks-guard.py',
                                {'tool_name': 'Bash', 'cwd': directory, 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_startup_fault_blocks_both_python_guards(self):
        for piece, name in [('guards', 'git-hooks-guard.py'), ('pr-comment-guard', 'pr-write-guard.py')]:
            with self.subTest(piece=piece), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                target = root / 'catalog/hooks' / piece
                target.mkdir(parents=True)
                shutil.copy(ROOT / 'catalog/hooks' / piece / name, target / name)
                result = invoke(target / name, {'tool_input': {'command': 'git status'}})
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('blocked', result.stderr)

    def test_notes_lookup_failure_or_empty_blocks(self):
        for body in ('exit 1', 'exit 0'):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                hook = root / 'catalog/hooks/self-review/self-review-guard.sh'
                hook.parent.mkdir(parents=True)
                shutil.copy(ROOT / 'catalog/hooks/self-review/self-review-guard.sh', hook)
                helper = root / 'engine/git-hooks/agent-notes-dir.sh'
                helper.parent.mkdir(parents=True)
                helper.write_text('#!/bin/sh\n' + body + '\n')
                helper.chmod(0o755)
                result = subprocess.run(['sh', str(hook)], input=json.dumps({'cwd': directory, 'tool_input': {'command': 'git commit -m x'}}), capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_write_guard_is_mandatory_for_editing_tools(self):
        fragment = json.loads((ROOT / 'catalog/hooks/guards/claude.json').read_text())
        entry = next(item for item in fragment['PreToolUse'] if item['matcher'] == 'Edit|Write|MultiEdit|NotebookEdit')
        self.assertEqual(entry['hooks'][0]['command'], 'python3 -I {piece}/write-guard.py')

    def test_direct_write_protection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            harness = root / '.spellbook'
            (harness / 'catalog/hooks').mkdir(parents=True)
            (harness / 'profiles').mkdir()
            alias = root / 'alias'
            alias.symlink_to(harness, target_is_directory=True)
            protected = [root / '.git/config', root / '.git/hooks/pre-commit',
                         harness / 'engine/git-hooks/pre-push', harness / 'catalog/hooks/guards/x.py',
                         harness / 'local/trusted-folders', harness / 'runtime/claude/full/settings.json',
                         alias / 'local/trusted-folders', Path('alias/local/trusted-folders')]
            hook = harness / 'catalog/hooks/guards/write-guard.py'
            hook.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / 'catalog/hooks/guards/write-guard.py', hook)
            shutil.copytree(ROOT / 'engine/spellbook_lib', harness / 'engine/spellbook_lib', ignore=shutil.ignore_patterns('__pycache__'))
            for tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
                for path in protected:
                    with self.subTest(tool=tool, path=path):
                        key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
                        result = invoke(hook, {'tool_name': tool, 'cwd': directory, 'tool_input': {key: str(path)}})
                        self.assertEqual(result.returncode, 2, result.stderr)
            for path in (harness / 'runtime/claude/full/auth.json', root / 'src/engine/git-hooks/x', root / 'code.py'):
                result = invoke(hook, {'tool_name': 'Write', 'cwd': directory, 'tool_input': {'file_path': str(path)}})
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(invoke(hook, {'tool_input': {}}).returncode, 2)
