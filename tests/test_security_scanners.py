import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / 'engine/git-hooks'


class SecurityScanners(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tools = Path(self.temp.name) / 'tools'
        self.tools.mkdir()
        for tool, body in [('gitleaks', 'exit 0'), ('semgrep', "echo '{\"results\":[],\"errors\":[]}'")]:
            path = self.tools / tool
            path.write_text('#!/bin/sh\n' + body + '\n')
            path.chmod(0o755)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        self.hooks = Path(self.temp.name) / 'harness/engine/git-hooks'
        shutil.copytree(HOOKS, self.hooks)
        scanner = self.hooks.parents[1] / 'local/scripts/git-hooks/pre-push-scan'
        scanner.parent.mkdir(parents=True)
        scanner.write_text('#!/bin/sh\ncat >/dev/null\nexit 0\n')
        scanner.chmod(0o755)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', '1+test@users.noreply.github.com')
        self.git('commit', '--allow-empty', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True, stderr=subprocess.DEVNULL)

    def scan(self, hook, env=None):
        # The fake harness supplies a scanner; owner scanner policy stays in force.
        env = dict(os.environ if env is None else env)
        env.update(PATH=str(self.tools) + os.pathsep + env['PATH'], GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
        stdin = ''
        if hook == 'pre-push':
            tip = self.git('rev-parse', 'HEAD').strip()
            stdin = f'refs/heads/main {tip} refs/heads/main {self.base}\n'
        return subprocess.run(['sh', str(self.hooks / hook), 'origin'], cwd=self.repo,
                              input=stdin, capture_output=True, text=True, env=env)

    def assert_blocked_both(self, filename, content):
        self.git('reset', '--hard', self.base)
        path = self.repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.git('add', '-f', filename)
        self.assertNotEqual(self.scan('pre-commit').returncode, 0, filename)
        self.git('commit', '-qm', 'fixture')
        self.assertNotEqual(self.scan('pre-push').returncode, 0, filename)

    def test_new_secret_formats(self):
        samples = ['ASIA' + 'A'*16, 'AWS_SECRET_KEY=' + 'a'*40,
                   'xapp-' + 'a'*30, 'xoxe-' + 'a'*30, 'GOCSPX-' + 'a'*30,
                   'SG.' + 'a'*22 + '.' + 'b'*43, 'pypi-AgE' + 'a'*30,
                   'hf_' + 'a'*30, 'dckr_pat_' + 'a'*30, 'SK' + 'a'*32,
                   'whsec_' + 'a'*30, 'sk_test_' + 'a'*30,
                   'https://' + 'user:user@example.com/path', 'PuTTY-' + 'User-Key-File-3: ssh-rsa']
        for sample in samples:
            with self.subTest(format=sample[:12]):
                self.assert_blocked_both('data.txt', sample)

    def test_credential_file_names_even_when_empty(self):
        for filename in ('.env', 'nested/.env', 'id_rsa', 'id_rsa.pub', 'key.pem', 'key.p12', 'key.pfx', 'key.keystore'):
            with self.subTest(filename=filename):
                self.assert_blocked_both(filename, '')
        self.git('reset', '--hard', self.base)
        (self.repo / '.env.example').write_text('PLACEHOLDER=example')
        self.git('add', '.env.example')
        self.assertEqual(self.scan('pre-commit').returncode, 0)
        self.git('commit', '-qm', 'example')
        self.assertEqual(self.scan('pre-push').returncode, 0)

    def test_textconv_cannot_hide_secret(self):
        filter_script = self.repo / 'clean-filter'
        filter_script.write_text('#!/bin/sh\nprintf clean\\n\n')
        filter_script.chmod(0o755)
        self.git('config', 'diff.clean.textconv', str(filter_script))
        (self.repo / '.gitattributes').write_text('*.txt diff=clean\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-qm', 'attributes')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.assert_blocked_both('secret.txt', 'ghp_' + 'a'*35)

    def test_binary_attributes_cannot_hide_secret(self):
        (self.repo / '.gitattributes').write_text('* -diff\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-qm', 'attributes')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.assert_blocked_both('secret.txt', 'AKIA' + 'A'*16)

    def test_nul_cannot_hide_secret(self):
        self.assert_blocked_both('secret.txt', '\0ghp_' + 'a'*35)

    def test_attributes_cannot_hide_fuzzy_text_checks(self):
        (self.repo / '.gitattributes').write_text('* -diff\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-qm', 'attributes')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.assert_blocked_both('private.txt', '/Us' + 'ers/someone/private')

    def test_binary_classification_reads_staged_blob(self):
        for name in ('sp ace.bin', 'sp ace-é.bin', 'tab\tname.bin'):
            with self.subTest(name=name):
                self.git('reset', '--hard', self.base)
                path = self.repo / name
                path.write_bytes(b'\0/Us' + b'ers/someone/private\ncontact@private' + b'.dev\n')
                self.git('add', path.name)
                path.write_text('/Us' + 'ers/someone/private')
                self.assertEqual(self.scan('pre-commit').returncode, 0)
                self.git('commit', '-qm', 'binary')
                self.assertEqual(self.scan('pre-push').returncode, 0)

    def test_pythonpath_cannot_inject_scanner_module(self):
        with tempfile.TemporaryDirectory() as poison:
            marker = Path(poison) / 'imported'
            (Path(poison) / 'ast.py').write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
                "raise RuntimeError('injected ast module')\n")
            env = dict(os.environ, PYTHONPATH=poison)
            (self.repo / 'clean.txt').write_text('clean text\n')
            self.git('add', 'clean.txt')
            with self.subTest(hook='pre-commit'):
                result = self.scan('pre-commit', env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(marker.exists())
            self.git('commit', '-qm', 'fixture')
            with self.subTest(hook='pre-push'):
                result = self.scan('pre-push', env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(marker.exists())

    def test_merge_introduced_secret_blocks(self):
        self.git('checkout', '-qb', 'side')
        (self.repo / 'side.txt').write_text('ghp_' + 'a'*35)
        self.git('add', 'side.txt'); self.git('commit', '-qm', 'side')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-q', 'main')
        (self.repo / 'main.txt').write_text('clean main')
        self.git('add', 'main.txt'); self.git('commit', '-qm', 'main')
        self.git('merge', '--no-ff', '--no-commit', 'side')
        (self.repo / 'merge.txt').write_text('clean merge')
        self.git('add', 'merge.txt'); self.git('commit', '-qm', 'merge')
        self.assertNotEqual(self.scan('pre-push').returncode, 0)
