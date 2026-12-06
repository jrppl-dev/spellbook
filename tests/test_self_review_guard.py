import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "catalog" / "hooks" / "self-review" / "self-review-guard.sh"


class SelfReviewGuardTest(unittest.TestCase):
    """The guard checks the notes of the repository being committed, not the session's cwd."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.home = Path(self.directory.name)
        self.guarded = self.repo("guarded")
        self.other = self.repo("other")
        notes = self.home / ".spellbook" / "state" / "notes" / "guarded" / "main"
        notes.mkdir(parents=True)
        (notes / "DESIGN.md").write_text("# design\n", encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def repo(self, name):
        path = self.home / name
        path.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        return path

    def run_hook(self, command, cwd):
        env = {k: v for k, v in os.environ.items() if k not in ("AGENT_NOTES_DIR", "SELF_REVIEW_GUARD")}
        env["HOME"] = str(self.home)
        env["SPELLBOOK_ROOT"] = str(self.home / ".spellbook")
        payload = json.dumps({"cwd": str(cwd), "tool_input": {"command": command}})
        return subprocess.run(["sh", str(HOOK)], input=payload, capture_output=True, text=True, env=env).returncode

    def test_commit_in_the_session_repository_is_blocked(self):
        self.assertEqual(self.run_hook("git commit -m x", self.guarded), 2)

    def test_cd_into_another_repository_uses_that_repository(self):
        self.assertEqual(self.run_hook(f"cd {self.other} && git commit -m x", self.guarded), 0)
        self.assertEqual(self.run_hook(f'cd "{self.other}"; git commit -m x', self.guarded), 0)

    def test_git_dash_c_uses_that_repository(self):
        self.assertEqual(self.run_hook(f"git -C {self.other} commit -m x", self.guarded), 0)
        self.assertEqual(self.run_hook(f"git -C '{self.guarded}' commit -m x", self.other), 2)

    def test_commit_message_text_is_not_taken_as_the_target(self):
        message = f"cd {self.other} && git commit -F - <<'EOF'\nfixes git -C <dir> commit\nEOF"
        self.assertEqual(self.run_hook(message, self.guarded), 0)
        self.assertEqual(self.run_hook(f"git commit -m 'see git -C {self.other} commit'", self.guarded), 2)

    def test_tilde_and_relative_targets_resolve(self):
        self.assertEqual(self.run_hook("cd ~/other && git commit -m x", self.guarded), 0)
        self.assertEqual(self.run_hook("cd ../guarded && git commit -m x", self.other), 2)

    def test_missing_target_falls_back_to_the_session_cwd(self):
        self.assertEqual(self.run_hook("cd /nonexistent && git commit -m x", self.guarded), 2)

    def test_non_commit_commands_pass(self):
        self.assertEqual(self.run_hook("git status", self.guarded), 0)
        for command in ("git commit-tree HEAD^{tree}", "git log --grep commit", "git help commit", "git add commit.txt", "git config alias.commit x"):
            with self.subTest(command=command):
                self.assertEqual(self.run_hook(command, self.guarded), 0)

    def test_commit_is_blocked_whatever_the_option_spelling(self):
        for command in ("git --no-pager commit -m x", "git -P commit -m x", "git --work-tree=/tmp commit -m x", "git --literal-pathspecs commit -m x",
                        "git -c user.name=a commit -m x", "git --git-dir /tmp/x/.git commit -m x", "git\tcommit -m x", "env A=b git commit -m x",
                        'sh -c "git --no-pager commit -m x"', "(git commit -m x)", "echo ok;git  commit -m x", "/usr/bin/git commit -m x",
                        "git add -A && git --no-pager commit --amend"):
            with self.subTest(command=command):
                self.assertEqual(self.run_hook(command, self.guarded), 2)

    def test_malformed_input_blocks(self):
        for payload in ("not json", "[]", "null"):
            result = subprocess.run(["sh", str(HOOK)], input=payload, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)

    def test_complete_review_allows_commit(self):
        notes = self.home / ".spellbook" / "state" / "notes" / "guarded" / "main"
        (notes / "DESIGN.md").write_text("Plan review: passed: checked plan\n")
        (notes / "REVIEW.md").write_text("Must-fix: 0\n")
        labels = ("Duplicated Code", "Primitive Obsession", "Mysterious Name", "Feature Envy",
                  "Repeated Switches", "Speculative Generality", "Comments", "Mutable Data",
                  "Mock-heavy tests", "Layer leak", "Regression")
        (notes / "SELF_REVIEW.md").write_text("".join(f"{label}: clean: checked diff\n" for label in labels))
        self.assertEqual(self.run_hook("git commit -m x", self.guarded), 0)

    def test_missing_jq_blocks_instead_of_passing(self):
        bin_dir = self.home / "bin-without-jq"
        bin_dir.mkdir()
        for tool in ("cat", "dirname", "sh"):
            os.symlink(subprocess.run(["which", tool], capture_output=True, text=True, check=True).stdout.strip(), bin_dir / tool)
        payload = json.dumps({"cwd": str(self.other), "tool_input": {"command": "ls"}})
        result = subprocess.run(["/bin/sh", str(HOOK)], input=payload, capture_output=True, text=True,
                                env={"PATH": str(bin_dir), "HOME": str(self.home)})
        self.assertEqual(result.returncode, 2)
        self.assertIn("jq is missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
