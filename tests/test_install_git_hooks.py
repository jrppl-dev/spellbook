import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class InstallGitHooks(unittest.TestCase):
    def test_installs_both_hooks_idempotently_in_this_repository_only(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            shutil.copytree(ROOT / 'engine' / 'git-hooks', repo / 'engine' / 'git-hooks')
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            installer = repo / 'engine' / 'git-hooks' / 'install'
            for _ in range(2):
                result = subprocess.run(['sh', str(installer)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            path = subprocess.check_output(['git', '-C', str(repo), 'config', '--local', 'core.hooksPath'], text=True).strip()
            self.assertEqual(path, 'engine/git-hooks')
            for name in ('pre-commit', 'pre-push'):
                self.assertTrue((repo / path / name).is_file())
