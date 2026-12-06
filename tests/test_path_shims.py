"""Direct program callers preserve selection, guards and process identity."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_launcher

sys.path.insert(0, str(test_launcher.ROOT / 'engine'))
from spellbook_lib import path_shim


class PathShims(unittest.TestCase):
    cli = test_launcher.Launcher.cli
    ok = test_launcher.Launcher.ok

    def setUp(self):
        test_launcher.Launcher.setUp(self)
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'SPELLBOOK_PATH_SHIM'):
            self.env.pop(key, None)
        self.shims = self.global_root / 'engine/bin'
        alias = self.home / 'shim-alias'
        alias.symlink_to(self.shims, target_is_directory=True)
        self.env['PATH'] = os.pathsep.join((str(self.shims), str(alias), str(self.shims), self.env['PATH']))
        (self.global_root / 'local/folder-profiles').write_text(f'{self.cwd} work vanilla\n')
        for tool in ('claude', 'codex'):
            exe = self.bin / tool
            exe.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                           'print(json.dumps({"args":sys.argv[1:],"pid":os.getpid(),'
                           '"runtime":os.getenv("CLAUDE_CONFIG_DIR" if sys.argv[0].endswith("claude") else "CODEX_HOME"),'
                           '"session":os.getenv("SPELLBOOK_SESSION")}))\n')

    def shim(self, tool, *args, env=None, cwd=None, python=None, account_home=None):
        command = ([str(python)] if python else []) + [str(self.shims / tool), *args]
        if account_home is not None:
            # Patch account lookup, never redirect production validation through HOME.
            wrapper = ('import pwd, types, sys, runpy; '
                       'pwd.getpwuid=lambda uid, home=sys.argv[1]: types.SimpleNamespace(pw_dir=home); '
                       'sys.argv=sys.argv[2:]; runpy.run_path(sys.argv[0], run_name="__main__")')
            command = [str(python or sys.executable), '-I', '-c', wrapper,
                       str(account_home), str(self.shims / tool), *args]
        process = subprocess.Popen(command, cwd=cwd or self.cwd,
                                   env=env or self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(timeout=15)
        result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
        if result.returncode == 0:
            self.assertEqual(json.loads(stdout)['pid'], process.pid)
        return result

    @unittest.skipUnless(Path('/usr/bin/python3').exists(), 'macOS system Python is absent')
    def test_system_python_can_validate_homes_and_delegate_fresh_launches(self):
        self.ok(self.cli('sync', '--tool', 'claude'))
        runtime = self.global_root / 'runtime/claude/work/vanilla'
        orca_home = self.home / 'Library/Application Support/orca/claude-profiles/id/home'
        orca_home.mkdir(parents=True)
        env = {**self.env, 'PATH': os.pathsep.join((str(self.shims), str(self.bin), '/usr/bin', '/bin', str(Path(sys.executable).parent)))}
        for home, marker in ((runtime, '1'), (orca_home, 'orca')):
            with self.subTest(home=home):
                payload = json.loads(self.ok(self.shim('claude', '--harness', 'untouched',
                    python='/usr/bin/python3', account_home=self.home, env={**env, 'CLAUDE_CONFIG_DIR': str(home), 'SPELLBOOK_SESSION': marker})).stdout)
                self.assertEqual(payload['runtime'], str(home))
                self.assertEqual(payload['args'], ['--harness', 'untouched'])
        payload = json.loads(self.ok(self.shim('claude', '--version', python='/usr/bin/python3', env=env)).stdout)
        self.assertEqual(payload['runtime'], str(runtime))
        self.assertEqual(payload['args'], ['--version'])

    def test_relative_and_empty_path_entries_cannot_select_repository_programs(self):
        relative = self.cwd / 'relative-bin'
        relative.mkdir()
        for directory in (self.cwd, relative):
            for tool in ('claude', 'codex', 'python3'):
                executable = directory / tool
                executable.write_text('#!/bin/sh\nexit 99\n')
                executable.chmod(0o755)
        env = {**self.env, 'PATH': ':.:relative-bin:' + self.env['PATH']}
        for tool in ('claude', 'codex'):
            result = self.ok(self.shim(tool, '--version', env=env, python=sys.executable))
            self.assertEqual(json.loads(result.stdout)['args'], ['--version'])

    def test_python_selection_uses_version_probes_in_path_then_fallback_order(self):
        directories = [self.home / name for name in ('old-python', 'new-python', 'fallback-python')]
        log = self.home / 'python-probes'
        for directory, status in zip(directories, (1, 0, 0)):
            directory.mkdir()
            candidate = directory / 'python3'
            candidate.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >> "$TEST_PYTHON_PROBES"\n'
                                 f'exit {status}\n')
            candidate.chmod(0o755)
        old, new, fallback = (str(directory / 'python3') for directory in directories)
        env = {'PATH': os.pathsep.join((str(self.shims), '.', str(directories[0]), str(directories[1]), str(self.bin))),
               'TEST_PYTHON_PROBES': str(log)}
        engine = self.global_root / 'engine'
        with patch.dict(os.environ, env, clear=True), patch.object(path_shim, 'PYTHON_FALLBACKS', (fallback,)):
            with patch.object(path_shim.os, 'execve') as execute, patch.object(sys, 'argv', ['claude', 'a b']):
                path_shim.main('claude', engine)
            self.assertEqual(execute.call_args.args[0], new)
            self.assertEqual(execute.call_args.args[1], [new, '-I', str(engine / 'spellbook'), 'claude', 'a b'])
            self.assertEqual(execute.call_args.args[2]['SPELLBOOK_PATH_SHIM'], 'claude')
            self.assertEqual(log.read_text().splitlines(), [old, new])
            log.unlink()
            os.environ['PATH'] = str(directories[0])
            self.assertEqual(path_shim.python_binary(engine), fallback)
            self.assertEqual(log.read_text().splitlines(), [old, fallback])

    def test_renderer_ignores_planted_module_on_pythonpath(self):
        poison = self.home / 'pythonpath'
        poison.mkdir()
        marker = poison / 'imported'
        (poison / 'tomllib.py').write_text(
            'from pathlib import Path\n'
            f'Path({str(marker)!r}).touch()\n'
            "raise RuntimeError('injected tomllib module')\n")
        env = {**self.env, 'PYTHONPATH': str(poison), 'PYTHONSTARTUP': str(poison / 'tomllib.py')}
        for tool in ('claude', 'codex'):
            with self.subTest(tool=tool):
                result = self.ok(self.shim(tool, '--version', env=env))
                self.assertEqual(json.loads(result.stdout)['runtime'],
                                 str(self.global_root / f'runtime/{tool}/work/vanilla'))
                self.assertFalse(marker.exists())

    def test_missing_supported_python_returns_127_without_launching(self):
        old = self.bin / 'python3'
        old.write_text('#!/bin/sh\nexit 1\n')
        old.chmod(0o755)
        fallback = self.home / 'missing-python'
        env = {'PATH': str(self.bin)}
        with patch.dict(os.environ, env, clear=True), patch.object(path_shim, 'PYTHON_FALLBACKS', (str(fallback),)):
            with patch.object(path_shim.os, 'execve') as execute, patch('sys.stderr') as stderr:
                with self.assertRaises(SystemExit) as error:
                    path_shim.main('claude', self.global_root / 'engine')
            self.assertEqual(error.exception.code, 127)
            execute.assert_not_called()
            self.assertIn('spellbook needs Python 3.11+ (tomllib); none found on PATH or in /opt/homebrew/bin, /usr/local/bin',
                          ''.join(call.args[0] for call in stderr.write.call_args_list))

    def test_rendered_runtime_passes_args_unchanged(self):
        for tool, variable in (('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')):
            self.ok(self.cli('sync', '--tool', tool))
            runtime = self.global_root / f'runtime/{tool}/work/vanilla'
            alias = self.home / f'{tool}-runtime-alias'
            alias.symlink_to(runtime, target_is_directory=True)
            for home in (runtime, alias):
                with self.subTest(tool=tool, home=home):
                    payload = json.loads(self.ok(self.shim(tool, '--harness', 'untouched', 'a b',
                                                         env={**self.env, variable: str(home)})).stdout)
                    self.assertEqual(payload['args'], ['--harness', 'untouched', 'a b'])
                    self.assertEqual(payload['runtime'], str(home))
        self.assertFalse((self.home / '.claude/projects').exists())

    def test_only_trusted_project_rendered_runtimes_pass_through(self):
        project = self.home / 'other-project'
        harness = project / '.spellbook'
        for tool, variable in (('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')):
            runtime = harness / f'runtime/{tool}/work/vanilla'
            runtime.mkdir(parents=True)
            (runtime / '.spellbook-render.json').write_text('{}')
            env = {**self.env, variable: str(runtime)}
            payload = json.loads(self.ok(self.shim(tool, env=env)).stdout)
            self.assertNotEqual(payload['runtime'], str(runtime))
            (self.global_root / 'local/trusted-folders').write_text(str(project) + '\n')
            payload = json.loads(self.ok(self.shim(tool, '--harness', 'untouched', env=env)).stdout)
            self.assertEqual(payload['runtime'], str(runtime))
            self.assertEqual(payload['args'], ['--harness', 'untouched'])
            (self.global_root / 'local/trusted-folders').unlink()

    def test_invalid_homes_render_guards_instead_of_passing_through(self):
        arbitrary = self.home / 'arbitrary'
        arbitrary.mkdir()
        (arbitrary / '.spellbook-render.json').write_text('{}')
        for tool, variable in (('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')):
            self.ok(self.cli('sync', '--tool', tool))
            unmarked = self.global_root / f'runtime/{tool}/work/unmarked'
            unmarked.mkdir(parents=True)
            wrong_tool = self.global_root / f'runtime/other/work/{tool}'
            wrong_tool.mkdir(parents=True)
            (wrong_tool / '.spellbook-render.json').write_text('{}')
            for home in ('', str(arbitrary), str(self.home / 'missing'), str(unmarked), str(wrong_tool)):
                with self.subTest(tool=tool, home=home):
                    payload = json.loads(self.ok(self.shim(tool, '--version',
                                                         env={**self.env, variable: home, 'SPELLBOOK_SESSION': '1'})).stdout)
                    runtime = self.global_root / f'runtime/{tool}/work/vanilla'
                    self.assertEqual(payload['runtime'], str(runtime))
                    settings = runtime / ('settings.json' if tool == 'claude' else 'hooks.json')
                    self.assertIn('PreToolUse', json.loads(settings.read_text())['hooks'])

    def test_session_markers_without_valid_home_render(self):
        for tool, variable in (('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')):
            for marker in ('', '1', 'orca'):
                for home in (None, '', str(self.home / 'missing')):
                    env = {**self.env, 'SPELLBOOK_SESSION': marker}
                    if home is not None:
                        env[variable] = home
                    with self.subTest(tool=tool, marker=marker, home=home):
                        payload = json.loads(self.ok(self.shim(tool, env=env)).stdout)
                        self.assertEqual(payload['runtime'], str(self.global_root / f'runtime/{tool}/work/vanilla'))
                        self.assertEqual(payload['session'], '1')

    def test_orca_agent_home_passes_through_using_account_home(self):
        fake_home = self.home / 'redirected-home'
        fake_home.mkdir()
        for tool, variable, store in (('claude', 'CLAUDE_CONFIG_DIR', 'claude-profiles'),
                                      ('codex', 'CODEX_HOME', 'codex-accounts')):
            home = self.home / f'Library/Application Support/orca/{store}/agent-id/home'
            home.mkdir(parents=True)
            payload = json.loads(self.ok(self.shim(tool, '--harness', 'untouched', account_home=self.home,
                env={**self.env, 'HOME': str(fake_home), variable: str(home), 'SPELLBOOK_SESSION': 'orca'})).stdout)
            self.assertEqual(payload['runtime'], str(home))
            self.assertEqual(payload['args'], ['--harness', 'untouched'])
            self.assertEqual(payload['session'], 'orca')
        self.assertFalse((self.global_root / 'runtime').exists())
        self.assertFalse((self.home / '.claude/projects').exists())

    def test_orca_marker_rejects_arbitrary_home_wrong_layout_and_redirected_home(self):
        arbitrary = self.home / 'arbitrary'
        arbitrary.mkdir()
        redirected = self.home / 'fake-account'
        for tool, variable, store in (('claude', 'CLAUDE_CONFIG_DIR', 'claude-profiles'),
                                      ('codex', 'CODEX_HOME', 'codex-accounts')):
            wrong_store = 'codex-accounts' if tool == 'claude' else 'claude-profiles'
            for home in (arbitrary,
                         self.home / f'Library/Application Support/orca/{wrong_store}/id/home',
                         self.home / f'Library/Application Support/orca/{store}/id/other',
                         redirected / f'Library/Application Support/orca/{store}/id/home'):
                home.mkdir(parents=True, exist_ok=True)
                with self.subTest(tool=tool, home=home):
                    payload = json.loads(self.ok(self.shim(tool, account_home=self.home,
                        env={**self.env, variable: str(home), 'SPELLBOOK_SESSION': 'orca'})).stdout)
                    self.assertEqual(payload['runtime'], str(self.global_root / f'runtime/{tool}/work/vanilla'))
                    self.assertEqual(payload['session'], '1')

    def test_orca_home_symlink_to_outside_account_root_is_rejected(self):
        for tool, variable, store in (('claude', 'CLAUDE_CONFIG_DIR', 'claude-profiles'),
                                      ('codex', 'CODEX_HOME', 'codex-accounts')):
            with tempfile.TemporaryDirectory() as outside:
                home = self.home / f'Library/Application Support/orca/{store}/id/home'
                home.parent.mkdir(parents=True)
                home.symlink_to(outside, target_is_directory=True)
                payload = json.loads(self.ok(self.shim(tool, account_home=self.home,
                    env={**self.env, variable: str(home), 'SPELLBOOK_SESSION': 'orca'})).stdout)
                self.assertEqual(payload['runtime'], str(self.global_root / f'runtime/{tool}/work/vanilla'))
                self.assertEqual(payload['session'], '1')

    def test_unset_runtime_uses_mapping_renders_guards_and_execs(self):
        for tool in ('claude', 'codex'):
            payload = json.loads(self.ok(self.shim(tool, '--version')).stdout)
            runtime = self.global_root / f'runtime/{tool}/work/vanilla'
            self.assertEqual(payload['runtime'], str(runtime))
            self.assertEqual(payload['session'], '1')
            self.assertEqual(payload['args'], ['--version'])
            if tool == 'claude':
                self.assertIn('PreToolUse', json.loads((runtime / 'settings.json').read_text())['hooks'])
            else:
                self.assertTrue((runtime / 'config.toml').is_file())
                self.assertIn('PreToolUse', json.loads((runtime / 'hooks.json').read_text())['hooks'])

    def test_spellbook_direct_launch_skips_shims(self):
        payload = json.loads(self.ok(self.cli('claude', '--version')).stdout)
        self.assertEqual(payload['runtime'], str(self.global_root / 'runtime/claude/work/vanilla'))
        self.assertFalse((self.home / '.claude/projects').exists())

    def test_missing_binary_returns_127(self):
        for tool in ('claude', 'codex'):
            (self.bin / tool).unlink()
            env = {**self.env, 'PATH': str(self.shims) + os.pathsep + str(self.bin)}
            if not (self.bin / 'python3').exists():
                (self.bin / 'python3').symlink_to(sys.executable)
            result = self.shim(tool, env=env)
            self.assertEqual(result.returncode, 127, result.stderr)
            self.assertIn('real binary not found', result.stderr)
            direct = self.cli(tool, env=env)
            self.assertEqual(direct.returncode, 127, direct.stderr)

    def test_projects_link_created_once_and_existing_entries_preserved(self):
        import re
        encoded = re.sub('[^A-Za-z0-9]', '-', str(self.cwd.resolve()))
        link = self.home / '.claude/projects' / encoded
        runtime = self.global_root / 'runtime/claude/work/vanilla'
        alias = self.home / 'cwd-alias'
        alias.symlink_to(self.cwd, target_is_directory=True)
        self.ok(self.shim('claude', cwd=alias))
        self.assertEqual(link.readlink(), runtime / 'projects' / encoded)
        self.assertTrue(link.is_dir())
        stamp = link.lstat().st_mtime_ns
        self.ok(self.shim('claude'))
        self.assertEqual(link.lstat().st_mtime_ns, stamp)
        link.unlink()
        link.symlink_to(self.home / 'missing')
        self.ok(self.shim('claude'))
        self.assertEqual(link.readlink(), self.home / 'missing')
        link.unlink()
        link.mkdir()
        self.ok(self.shim('claude'))
        self.assertFalse(link.is_symlink())

    def test_runtime_dir_resolves_without_rendering(self):
        result = self.ok(self.cli('runtime-dir', 'claude'))
        self.assertEqual(result.stdout.strip(), str(self.global_root / 'runtime/claude/work/vanilla'))
        self.assertFalse((self.global_root / 'runtime').exists())
