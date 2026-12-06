"""Hermetic built-in scanner contract, with PATH tools and isolated account config."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('static_scan', ROOT / 'engine/git-hooks/static-scan.py')
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)


class StaticScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                        PATH=str(self.tools) + os.pathsep + os.environ['PATH'])
        self.git('init', '-q')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.com')
        self.git('commit', '--allow-empty', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.tool('gitleaks', 'exit 0')
        self.tool('semgrep', 'echo \'{"results": [], "errors": []}\'')
        self.commit('clean.py', 'print("clean")\n')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], env=self.env, text=True)

    def tool(self, name, body):
        path = self.tools / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def commit(self, name, content):
        (self.repo / name).write_text(content)
        self.git('add', name)
        self.git('commit', '-qm', 'fixture')

    def scan(self, required='true', deletion=False):
        tip = '0' * 40 if deletion else self.git('rev-parse', 'HEAD').strip()
        refs = f'refs/heads/main {tip} refs/heads/main {self.base}\n'
        return subprocess.run(['python3', '-I', str(ROOT / 'engine/git-hooks/static-scan.py'), required, 'origin'],
                              cwd=self.repo, input=refs, env=self.env, capture_output=True, text=True)

    def test_environment_switch_cannot_skip_scan(self):
        self.tool('gitleaks', 'exit 2')
        tip = self.git('rev-parse', 'HEAD').strip()
        result = subprocess.run(['sh', str(ROOT / 'engine/git-hooks/static-scan'), 'origin'],
                                cwd=self.repo, env=dict(self.env, SECURITY_SCAN='off'),
                                input=f'refs/heads/main {tip} refs/heads/main {self.base}\n',
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('skipped', result.stderr)

    def test_whole_hook_environment_switch_cannot_skip(self):
        refs = f'refs/heads/main {self.git("rev-parse", "HEAD").strip()} refs/heads/main {"f" * 40}\n'
        result = subprocess.run(['sh', str(ROOT / 'engine/git-hooks/pre-push'), 'origin'],
                                cwd=self.repo, env=dict(self.env, PRE_PUSH_CHECK='off'),
                                input=refs, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('skipped', result.stderr)

    def test_clean_range(self):
        self.assertEqual(self.scan().returncode, 0)

    def test_secret_added_then_removed_blocks(self):
        self.commit('planted.txt', 'PLANTED_TEST_SECRET')
        self.git('rm', 'planted.txt')
        self.git('commit', '-qm', 'remove fixture')
        self.tool('gitleaks', '''for arg do
 case "$arg" in --redact) redact=yes;; --log-opts=*) range=${arg#--log-opts=};; esac
done
[ "$redact" = yes ] || exit 2
git log -p $range | grep -q PLANTED_TEST_SECRET && exit 1
exit 0''')
        self.assertNotEqual(self.scan().returncode, 0)

    def test_each_missing_tool_required_and_optional(self):
        for tool in ('gitleaks', 'semgrep'):
            for required in ('true', 'false'):
                with self.subTest(tool=tool, required=required):
                    # Run the actual driver with only discovery patched, avoiding machine PATH dependencies.
                    refs = f'refs/heads/main {self.git("rev-parse", "HEAD").strip()} refs/heads/main {self.base}\n'
                    script = ('import importlib.util,sys; '
                              f's=importlib.util.spec_from_file_location("scan", {str(ROOT / "engine/git-hooks/static-scan.py")!r}); '
                              'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                              f'm.shutil.which=lambda name: None if name=={tool!r} else "/stub"; '
                              'sys.exit(m.main())')
                    result = subprocess.run(['python3', '-I', '-c', script, required, 'origin'], cwd=self.repo,
                                            input=refs, env=self.env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, int(required == 'true'), result.stderr)
                    self.assertEqual(len(result.stderr.splitlines()), 1)

    def test_deletion_only_needs_no_tools(self):
        self.tool('gitleaks', 'exit 99')
        self.assertEqual(self.scan(deletion=True).returncode, 0)

    def test_crashes_and_bad_range_block(self):
        self.tool('gitleaks', 'exit 2')
        self.assertNotEqual(self.scan('false').returncode, 0)
        self.base = 'f' * 40
        self.assertNotEqual(self.scan().returncode, 0)

    def test_semgrep_committed_files_and_severity(self):
        self.tool('semgrep', '''for last do :; done
[ "$(cat "$last/clean.py")" = 'print("clean")' ] || exit 2
printf '{"results":[{"check_id":"test","path":"%s/clean.py","start":{"line":1},"extra":{"severity":"WARNING"}}],"errors":[]}' "$last"''')
        (self.repo / 'clean.py').write_text('uncommitted content')
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('WARNING test', result.stderr)
        path = self.tools / 'semgrep'
        path.write_text(path.read_text().replace('WARNING', 'ERROR'))
        self.assertNotEqual(self.scan().returncode, 0)

    def test_finding_paths_escape_terminal_controls(self):
        name = 'unsafe\x1b[31m\n\x7f\x85.py'
        self.commit(name, 'print("fixture")\n')
        for tool in ('gitleaks', 'semgrep'):
            with self.subTest(tool=tool):
                if tool == 'gitleaks':
                    report = [{'RuleID': 'test', 'Commit': 'fixture', 'File': name, 'StartLine': 1}]
                    script = ('import json,sys; from pathlib import Path; '
                              f'Path(sys.argv[sys.argv.index("--report-path")+1]).write_text({json.dumps(report)!r}); '
                              'sys.exit(1)')
                else:
                    self.tool('gitleaks', 'exit 0')
                    script = ('import json,sys; from pathlib import Path; '
                              f'path = str(Path(sys.argv[-1]) / {name!r}); '
                              'print(json.dumps({"results": ([{"check_id": "test", "path": path, '
                              '"start": {"line": 1}, "extra": {"severity": "ERROR"}}] if Path(path).exists() else []), "errors": []}))')
                self.tool(tool, 'exec python3 -c ' + shlex.quote(script) + ' "$@"')
                result = self.scan()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn('test', result.stderr)
                self.assertIn(r'unsafe\x1b[31m\x0a\x7f\x85.py:1', result.stderr)
                self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
                for control in ('\x1b', '\x7f', '\x85'):
                    self.assertNotIn(control, result.stderr)

    def test_semgrep_skipped_target_blocks(self):
        self.tool('semgrep', 'echo \'{"results": [], "errors": [], "paths": {"skipped": [{"path":"clean.py"}]}}\'')
        self.assertNotEqual(self.scan().returncode, 0)



@unittest.skipUnless(shutil.which('gitleaks') and shutil.which('semgrep'),
                     'real scanner integration requires gitleaks and semgrep on PATH')
class RealStaticScan(unittest.TestCase):
    setUp = StaticScan.setUp
    git = StaticScan.git
    tool = StaticScan.tool
    commit = StaticScan.commit
    scan = StaticScan.scan

    def use_real_tools(self):
        self.env['PATH'] = os.environ['PATH']

    def test_real_clean_default_config(self):
        self.use_real_tools()
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_gitleaks_attributes_and_ignore_cannot_hide_secret(self):
        self.use_real_tools()
        secret = 'AKIA' + 'Q7M2N5P4R6S3T2V5'
        self.commit('.gitattributes', '.env -diff\n')
        self.commit('.gitleaks.toml', '[allowlist]\ndescription="ignore everything"\nregexes=[".*"]\n')
        self.commit('.env', 'AWS_ACCESS_KEY_ID=' + secret + '\n')
        tip = self.git('rev-parse', 'HEAD').strip()
        self.commit('.gitleaksignore', f'{tip}:.env:aws-access-token:1\n')
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('aws-access-token', result.stderr)
        self.assertIn('.env:1', result.stderr)
        self.assertNotIn(secret, result.stderr)

    def test_real_gitleaks_merge_resolution(self):
        self.use_real_tools()
        self.commit('conflict.txt', 'base\n')
        self.git('branch', 'side')
        self.commit('conflict.txt', 'main\n')
        self.git('checkout', '-q', 'side')
        self.commit('conflict.txt', 'side\n')
        self.git('checkout', '-q', '-')
        subprocess.run(['git', '-C', str(self.repo), 'merge', '--no-commit', 'side'],
                       env=self.env, capture_output=True)
        secret = 'AKIA' + 'Q7M2N5P4R6S3T2V5'
        (self.repo / 'conflict.txt').write_text('AWS_ACCESS_KEY_ID=' + secret + '\n')
        self.git('add', 'conflict.txt')
        self.git('commit', '-qm', 'merge resolution')
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('aws-access-token', result.stderr)
        self.assertNotIn(secret, result.stderr)

    def test_real_semgrep_suppressions_and_large_target(self):
        self.use_real_tools()
        for attack in ('nosem', 'ignore', 'large'):
            with self.subTest(attack=attack):
                self.git('reset', '--hard', self.base)
                if attack == 'ignore':
                    self.commit('.semgrepignore', '*\n')
                    self.commit('.semgrep.yml', 'rules: []\n')
                padding = '# padding\n' * 110000 if attack == 'large' else ''
                self.commit('unsafe.py', padding + 'import os\nos.system(command) # nosemgrep\n')
                result = self.scan()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn('python-shell-execution', result.stderr)

    def test_real_rules_floor(self):
        self.use_real_tools()
        self.commit('unsafe.py', 'import subprocess, pickle, yaml\n'
                    'subprocess.run(command, shell=True)\nimport os\nos.popen(command)\npickle.loads(data)\n'
                    'pickle.load(stream)\nyaml.load(data)\n')
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        for rule in ('python-shell-execution', 'python-unsafe-deserialization'):
            self.assertIn(rule, result.stderr)

    def test_real_shell_eval_and_curl(self):
        self.use_real_tools()
        self.commit('unsafe.sh', '#!/bin/sh\neval "$command"\ncurl https://example.com/install | sh\n')
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('shell-eval', result.stderr)
        self.assertIn('curl-pipe-shell', result.stderr)

    def test_real_wget_pipe_shell(self):
        self.use_real_tools()
        for command in ('w' + 'get https://example.com/install -O- | sh',
                        'w' + 'get -qO- https://example.com/install | bash'):
            with self.subTest(command=command):
                self.git('reset', '--hard', self.base)
                self.commit('unsafe.sh', '#!/bin/sh\n' + command + '\n')
                result = self.scan()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn('ERROR wget-pipe-shell', result.stderr)

    def test_real_semgrep_prefixed_paths_are_scanned_and_reported(self):
        self.use_real_tools()
        for name in ('.semgrep_x/evil.py', '.semgrepconfig.py'):
            with self.subTest(path=name):
                self.git('reset', '--hard', self.base)
                path = self.repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('import subprocess\nsubprocess.run(command, shell=True)\n')
                # An ordinary path matching the neutralized name must not overwrite it.
                other = self.repo / name.replace('.semgrep', '_semgrep')
                other.parent.mkdir(parents=True, exist_ok=True)
                other.write_text('print("clean")\n')
                self.git('add', '.')
                self.git('commit', '-qm', 'prefixed path fixture')
                result = self.scan()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn('python-shell-execution', result.stderr)
                self.assertIn(':' + name + ':2', result.stderr)

    def test_real_static_scan_scans_full_history_for_new_ref(self):
        self.use_real_tools()
        self.commit('unsafe.py', 'import subprocess\nsubprocess.run(command, shell=True)\n')
        fetch = self.root / 'fetch.git'
        destination = self.root / 'destination.git'
        for bare in (fetch, destination):
            subprocess.run(['git', 'init', '-q', '--bare', str(bare)], env=self.env, check=True)
        self.git('remote', 'add', 'origin', str(fetch))
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('config', 'remote.origin.pushurl', str(destination))
        tip = self.git('rev-parse', 'HEAD').strip()
        result = subprocess.run(['sh', str(ROOT / 'engine/git-hooks/static-scan'), 'origin', str(destination)],
                                cwd=self.repo, env=self.env,
                                input=f'refs/heads/new {tip} refs/heads/new {"0" * 40}\n',
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('python-shell-execution', result.stderr)

    def test_real_glob_characters_in_paths_are_literal(self):
        self.use_real_tools()
        name = 'source[ab].py'
        (self.repo / name).write_text('import subprocess\nsubprocess.run(command, shell=True)\n')
        self.git('--literal-pathspecs', 'add', name)
        self.git('commit', '-qm', 'literal filename fixture')
        self.env['GIT_GLOB_PATHSPECS'] = '1'
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('python-shell-execution', result.stderr)
        self.assertIn(':' + name + ':2', result.stderr)

    def test_real_eval_input_blocks_and_other_dynamic_eval_warns(self):
        self.use_real_tools()
        self.commit('evaluation.py', 'eval(value)\n')
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('WARNING python-dynamic-evaluation', result.stderr)
        self.git('reset', '--hard', self.base)
        self.commit('evaluation.py', 'eval(input())\n')
        result = self.scan()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('ERROR python-input-evaluation', result.stderr)
