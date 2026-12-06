import json
import shlex
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class GuardFragments(unittest.TestCase):
    def test_each_piece_runs_its_guard(self):
        for name, command in (("guards", "git commit --no-verify"),
                              ("pr-comment-guard", "gh pr comment 1 -b x"),
                              ("self-review", "git status")):
            with self.subTest(piece=name):
                piece = ROOT / "catalog" / "hooks" / name
                fragment = json.loads((piece / "claude.json").read_text())
                entry = fragment["PreToolUse"][0]
                self.assertEqual(entry["matcher"], "Bash")
                template = entry["hooks"][0]["command"]
                self.assertNotRegex(template, r"[\"'][^\"']*\{(?:piece|global|harness|profile)\}")
                script = template.replace("{piece}", shlex.quote(str(piece)))
                # Split as the shell would: the quoted piece path must come back as one argument.
                result = subprocess.run(shlex.split(script), input=json.dumps({"tool_input": {"command": command}}),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0 if name == "self-review" else 2, result.stderr)
