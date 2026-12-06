#!/usr/bin/env python3
"""PreToolUse (Bash) guard: block commands that write PR, merge request or issue comments or reviews on GitHub, GitLab or Bitbucket.

policy-guards.md forbids posting review findings. The deny rules in settings.base.json match command prefixes only, so this
hook also reads the whole command text and catches the common ways around them: `gh api` / `glab api` writes to comment, note
and review endpoints, GraphQL comment or review mutations, `gh alias set`, other HTTP clients posting to those endpoints, and
the gh or glab subcommands behind a wrapper (`sh -c`, `env`, `xargs`, `command`, a variable or command substitution). Each
check also runs on the command with quotes and backslashes removed, so `co""mment` reads as `comment`.

It reads text, it does not run a shell: indirection it cannot see (a script file, base64, words built from variables, other
tools) still gets through. Connector (MCP) write tools are gated by permissions.ask in settings.base.json, not here. Exit 2
blocks the call; unreadable input or a fault in this hook blocks too (guard_common.run_guard).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "guards"))   # guard_common sits beside this hook
try:
    from guard_common import normalized, run_guard
except Exception:
    print("guard startup failed; command blocked", file=sys.stderr)
    sys.exit(2)

SEGMENT = re.compile(r"(?:;|&&|\|\||\||\n)")   # a lone & stays inside the segment: it is also how URL query strings continue
GH = re.compile(r"(?<![\w-])(?:gh|glab)(?![\w-])")
SUBCOMMAND = re.compile(r"(?<![\w-])(?:pr|issue|mr)\s+(?:comment|review|note|approve|unapprove|revoke)(?![\w-])")
EXPANSION = re.compile(r"\$\{?[A-Za-z_(]|`")
ALIAS = re.compile(r"(?<![\w-])alias\s+(?:set|import)(?![\w-])")
GH_API = re.compile(r"(?<![\w-])api(?![\w-])")
# REST paths that create or change comments and reviews (GitHub, GitHub Enterprise, Bitbucket Cloud and Server)
ENDPOINT = re.compile(
    r"(?:issues|pulls)/(?:comments|[^\s/'\"]+/(?:comments|reviews))"
    r"|pulls/[^\s/'\"]+/(?:comments|reviews|requested_reviewers)"
    r"|reviews/[^\s/'\"]+/(?:events|comments|dismissals)"
    r"|/commits/[^\s/'\"]+/comments"
    r"|pullrequests/[^\s/'\"]+/(?:comments|approve|request-changes|decline)"
    r"|pull-requests/[^\s/'\"]+/(?:comments|approve|participants)"
    r"|merge_requests/[^\s/'\"]+/(?:notes|discussions|draft_notes|approve|unapprove)"
    r"|issues/[^\s/'\"]+/(?:notes|discussions)"
)
GRAPHQL_MUTATION = re.compile(
    r"\b(?:addComment|addPullRequestReview\w*|submitPullRequestReview|updatePullRequestReview\w*|deletePullRequestReview\w*|"
    r"updateIssueComment|deleteIssueComment|addDiscussionComment|resolveReviewThread|minimizeComment|markPullRequestReadyForReview)\b"
)
GH_BODY_FLAG = re.compile(r"(?<![\w-])(?:-f|-F|--field|--raw-field|--input)(?![\w])")
METHOD = re.compile(r"(?:^|\s)(?:-X|--method)(?:\s+|=)?([A-Za-z]+)")
HTTP_WRITE = re.compile(
    r"(?i)(?:-X|--request|--method)(?:\s+|=)?(?:POST|PUT|PATCH|DELETE)\b|(?<![\w-])-d(?![\w-])|--data|--json|--form|(?<![\w-])-F(?![\w-])"
    r"|--upload-file|(?<![\w-])-T(?![\w-])|--post-(?:data|file)|\bPOST\b|\bPUT\b|\bPATCH\b|requests\.(?:post|put|patch)|\.post\("
)

MESSAGE = (
    "Blocked by pr-write-guard: PR and issue comments or reviews are never posted by an agent "
    "(optional pr-comment-guard profile piece). Keep findings in the chat or in a draft file and let the user post them."
)


def writes_with_gh_api(segment: str) -> bool:
    explicit = METHOD.search(segment)
    if explicit:
        return explicit.group(1).upper() != "GET"
    return bool(GH_BODY_FLAG.search(segment))   # gh api switches to POST as soon as it has a body


def blocked(command: str) -> bool:
    return blocked_text(command) or blocked_text(normalized(command))


def blocked_text(command: str) -> bool:
    command = command.replace("\\\n", " ")
    has_gh = bool(GH.search(command))
    for segment in SEGMENT.split(command):
        if SUBCOMMAND.search(segment) and (GH.search(segment) or has_gh or EXPANSION.search(segment)):
            return True
        if GH.search(segment) and ALIAS.search(segment):
            return True   # an alias is a way to hide the verbs above from every pattern
        if GH.search(segment) and GH_API.search(segment):
            if GRAPHQL_MUTATION.search(segment):
                return True
            if ENDPOINT.search(segment) and writes_with_gh_api(segment):
                return True
        elif ENDPOINT.search(segment) and HTTP_WRITE.search(segment):
            return True
    # The segment split ignores quotes, so a `;`, `|` or newline inside a quoted body can put the endpoint and the write
    # flag in different pieces; the same goes for one quoted `sh -c` or `python -c` string. Check the whole command too.
    if has_gh and GH_API.search(command):
        return bool(GRAPHQL_MUTATION.search(command) or (ENDPOINT.search(command) and writes_with_gh_api(command)))
    return not has_gh and bool(ENDPOINT.search(command) and HTTP_WRITE.search(command))


def main() -> int:
    return run_guard(lambda command: MESSAGE if blocked(command) else None)

if __name__ == "__main__":
    sys.exit(main())
