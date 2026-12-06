import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class RepoGitHooks(unittest.TestCase):
    def test_pre_commit(self):
        self.run_suite("pre-commit.test.sh")

    def test_pre_push(self):
        self.run_suite("pre-push.test.sh")

    def run_suite(self, name):
        result = subprocess.run(["sh", str(ROOT / "tests" / name)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok   ", result.stdout)
