"""Shared plumbing for the PreToolUse (Bash) guards: read the hook payload, normalize the command text, turn a verdict into the exit code.

The guards match text; they do not run a shell. Commands assembled at run time (variables, scripts, encoded payloads) still get
through, so they catch mistakes and plain attempts, they are not a security boundary.

See the [guards threat model](../../../docs/guards-threat-model.md) for accepted residual classes and the review rule.
"""
import json
import re
import sys
from pathlib import Path
from typing import Callable, Optional

QUOTING = re.compile(r"""["'\\]""")


# Hook payload cwd can differ from the hook process working directory.
command_cwd = None


class UnreadablePayload(Exception):
    pass


def read_command(stream=None) -> Optional[str]:
    """The Bash command of the hook payload; None when the payload holds none. Input that is not a JSON object fails closed."""
    try:
        payload = json.load(stream or sys.stdin)
    except ValueError as error:
        raise UnreadablePayload(f"hook input is not JSON ({error})") from error
    if not isinstance(payload, dict):
        raise UnreadablePayload("hook input is not a JSON object")
    global command_cwd
    command_cwd = payload.get("cwd")
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return command if isinstance(command, str) else None


def normalized(command: str) -> str:
    """Quotes and backslashes removed: `co""mment`, `c\\omment` and `'pr' comment` read as the shell would run them."""
    return QUOTING.sub("", command.replace("\\\n", " "))


def run_guard(check: Callable[[str], Optional[str]]) -> int:
    """`check` returns the message that blocks the command, or None. Exit 2 blocks the call; a guard fault blocks too."""
    name = Path(sys.argv[0]).name
    try:
        command = read_command()
        message = check(command) if command is not None else None
    except Exception as error:   # a broken guard must not wave commands through
        print(f"{name} failed ({type(error).__name__}: {error}); the command was blocked. Fix the hook, then retry.", file=sys.stderr)
        return 2
    if message:
        print(message, file=sys.stderr)
        return 2
    return 0
