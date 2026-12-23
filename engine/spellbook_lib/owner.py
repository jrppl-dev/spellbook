"""Owner authorization shared by every persistent mutation."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def agent_ancestor() -> bool:
    pid = os.getppid()
    seen = set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        try:
            output = subprocess.check_output(
                ['/bin/ps', '-o', 'ppid=,comm=', '-p', str(pid)], text=True)
            parent, command = output.strip().split(None, 1)
            if Path(command).name.casefold() in ('claude', 'codex'):
                return True
            pid = int(parent)
        except (OSError, ValueError, subprocess.SubprocessError):
            return True
    return pid != 0


def owner_terminal() -> bool:
    return 'SPELLBOOK_SESSION' not in os.environ and sys.stdin.isatty() and not agent_ancestor()


def require_owner_terminal() -> None:
    if not owner_terminal():
        raise ValueError('trust changes are owner-only: run this in your own terminal')


class Declined(ValueError):
    """The owner was asked and did not answer yes."""


def confirm_owner_yes(question: str) -> None:
    require_owner_terminal()
    print(f'{question} [y/N]', file=sys.stderr, flush=True)
    try:
        answer = input()
    except EOFError:
        answer = ''
    if answer.strip().casefold() not in ('y', 'yes'):
        raise Declined('not confirmed; no changes made')


def confirm_owner_change(folder: Path, *, question: str | None = None) -> None:
    require_owner_terminal()
    folder = folder.resolve()
    if question is not None:
        print(question, file=sys.stderr, flush=True)
    print(f'Type the folder name {folder.name!r} to confirm changes in {folder}:', file=sys.stderr, flush=True)
    try:
        confirmed = input()
    except EOFError:
        confirmed = None
    if confirmed != folder.name:
        raise ValueError('folder name did not match; no changes made')
