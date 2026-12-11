#!/usr/bin/env python3
"""SessionStart hook: tell the user which spellbook account, harness and login a Codex session runs under.

Codex clears the screen when it starts and its footer has no account item, so a systemMessage is the one place
the user sees it. Reads only the email claim of the id_token in $CODEX_HOME/auth.json; never prints a token.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import sys

NAME = re.compile(r'[a-z0-9][a-z0-9_-]*')
EMAIL = re.compile(r'[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}')


def runtime_label(home: Path) -> str | None:
    """Return '<account>/<harness>' for a <root>/runtime/codex/<account>/<harness> home, else None."""
    account, tool_dir = home.parent, home.parent.parent
    if (tool_dir.name == 'codex' and tool_dir.parent.name == 'runtime'
            and NAME.fullmatch(account.name) and NAME.fullmatch(home.name)):
        return f'{account.name}/{home.name}'
    return None


def login_email(home: Path) -> str | None:
    try:
        token = json.loads((home / 'auth.json').read_text())['tokens']['id_token']
        payload = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        email = claims['email']
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None
    return email if isinstance(email, str) and EMAIL.fullmatch(email) else None


def welcome(home: Path) -> str | None:
    parts = [part for part in (runtime_label(home), login_email(home)) if part]
    return 'spellbook: codex · ' + ' · '.join(parts) if parts else None


def main() -> int:
    sys.stdin.read()
    home = os.environ.get('CODEX_HOME')
    message = welcome(Path(home)) if home else None
    if message:
        print(json.dumps({'systemMessage': message}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
