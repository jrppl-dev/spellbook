import json
import subprocess
import sys
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "catalog" / "hooks" / "pr-comment-guard" / "pr-write-guard.py"

BLOCKED = [
    "gh pr comment 1 -b x",
    "gh issue comment 3 --body x",
    "gh pr review 1 --approve",
    "gh -R owner/repo pr comment 1 -b x",
    "env GH_TOKEN=fake-fixture gh pr comment 1 -b x",
    "sh -c 'gh pr comment 1 -b x'",
    'bash -lc "gh pr review 1 --comment"',
    "command gh pr comment 1 -b x",
    "echo 1 | xargs -I{} gh pr comment {} -b x",
    "/opt/homebrew/bin/gh pr comment 1 -b x",
    '$(which gh) pr comment 1 -b x',
    'GH=gh; "$GH" pr comment 1 -b x',
    "gh alias set pc 'pr comment'",
    "gh alias import aliases.yml",
    "gh api repos/o/r/issues/1/comments -f body=hi",
    "gh api repos/o/r/pulls/1/reviews -X POST",
    "gh api -X POST repos/o/r/pulls/1/comments --input f.json",
    "gh api repos/{owner}/{repo}/pulls/9/comments -F body=@x",
    "gh api --method PATCH repos/o/r/issues/comments/5 -f body=x",
    "gh api -X DELETE repos/o/r/pulls/comments/5",
    "gh api graphql -f query='mutation { addComment(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { addPullRequestReview(input: {}) { clientMutationId } }'",
    "curl -X POST -d '{}' https://api.github.com/repos/o/r/issues/1/comments",
    'curl -s "https://api.github.com/repos/o/r/issues/1/comments?x=1&y=2" -d @f',
    "curl --request POST https://api.bitbucket.org/2.0/repositories/w/r/pullrequests/4/comments --json x",
    "python3 -c \"import requests; requests.post('https://api.github.com/repos/o/r/pulls/1/comments', json={})\"",
    "echo x | curl -d @- https://api.github.com/repos/o/r/issues/1/comments",
    "wget --post-data=x https://api.github.com/repos/o/r/issues/1/comments",
    "http POST api.github.com/repos/o/r/issues/1/comments body=x",
    "gh api -f body='finding A; finding B' repos/o/r/issues/1/comments",
    "gh api -X POST -f body='a | b' repos/o/r/pulls/1/reviews",
    'gh pr co""mment 1 -b x',
    "gh pr c\\omment 1 -b x",
    "gh 'pr' 'comment' 1 -b x",
    "glab mr note 4 -m x",
    "glab mr approve 4",
    "glab issue note 9 -m x",
    "glab api -X POST projects/1/merge_requests/4/notes -f body=x",
    "glab api projects/1/merge_requests/4/discussions -f body=x",
    "curl -X POST https://gitlab.example.com/api/v4/projects/1/merge_requests/4/notes -d body=x",
]

ALLOWED = [
    "gh pr view 1",
    "gh pr view 1 --comments",
    "gh pr list",
    "gh issue view 2",
    "gh pr create --title x --body y",
    "gh pr merge 1",
    "gh api repos/o/r/pulls/1/comments",
    "gh api repos/o/r/pulls/1/comments --jq '.[].body'",
    "gh api repos/o/r/issues/1/comments --method GET -f per_page=100",
    "gh api repos/o/r/pulls/1/reviews",
    "gh api user",
    "gh api graphql -f query='query { viewer { login } }'",
    "curl -s https://api.github.com/repos/o/r/issues/1/comments",
    'git commit -m "fix comments in the parser"',
    "ls -la",
    'echo "pull requests need a review"',
    "glab mr view 4",
    "glab mr list",
    "glab api projects/1/merge_requests/4/notes",
]


def run(command):
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=payload, capture_output=True, text=True)


class PrWriteGuard(unittest.TestCase):
    def test_comment_and_review_writes_are_blocked(self):
        for command in BLOCKED:
            with self.subTest(command=command):
                result = run(command)
                self.assertEqual(result.returncode, 2, command)
                self.assertIn("pr-write-guard", result.stderr)

    def test_reads_and_unrelated_commands_pass(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(run(command).returncode, 0, command)

    def test_unreadable_input_blocks(self):
        for raw in ("", "not json", "[]"):
            with self.subTest(raw=raw):
                result = subprocess.run([sys.executable, "-I", str(HOOK)], input=raw, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("pr-write-guard.py failed", result.stderr)

    def test_payload_without_a_command_passes(self):
        for raw in ('{"tool_input": {}}', '{"tool_input": {"command": 5}}', "{}"):
            with self.subTest(raw=raw):
                self.assertEqual(subprocess.run([sys.executable, "-I", str(HOOK)], input=raw, capture_output=True, text=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
