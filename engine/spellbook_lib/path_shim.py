"""PATH entry points and recursion-free tool lookup."""
from __future__ import annotations

import os
import pwd
from pathlib import Path
import re
import sys
import subprocess


PYTHON_FALLBACKS = ('/opt/homebrew/bin/python3', '/usr/local/bin/python3')


def path_candidates(tool: str, engine: Path):
    shim_dir = (engine / 'bin').resolve()
    for entry in os.get_exec_path():
        directory = Path(entry)
        if not directory.is_absolute() or directory.resolve() == shim_dir:
            continue
        candidate = directory / tool
        if (candidate.resolve().parent != shim_dir and candidate.is_file()
                and os.access(candidate, os.X_OK)):
            yield str(candidate)


def real_binary(tool: str, engine: Path) -> str | None:
    return next(path_candidates(tool, engine), None)


def python_binary(engine: Path) -> str | None:
    """Find the renderer's interpreter without relying on env's first python3."""
    for candidate in (*path_candidates('python3', engine), *PYTHON_FALLBACKS):
        try:
            result = subprocess.run(
                [candidate, '-c', 'import sys; sys.exit(sys.version_info < (3, 11))'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            continue
        if result.returncode == 0:
            return candidate
    return None


def link_projects(runtime: Path) -> None:
    encoded = re.sub(r'[^A-Za-z0-9]', '-', str(Path.cwd().resolve()))
    destination = Path.home() / '.claude/projects' / encoded
    if destination.exists() or destination.is_symlink():
        return
    target = runtime / 'projects' / encoded
    target.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.symlink_to(target)
    except FileExistsError:
        pass  # Another IDE launch won the race; never replace its entry.


def selected_home(tool: str, engine: Path) -> bool:
    """Keep only a rendered, trusted runtime or an Orca-managed agent home."""
    from .trust import read_trusted

    variable = 'CLAUDE_CONFIG_DIR' if tool == 'claude' else 'CODEX_HOME'
    value = os.environ.get(variable)
    if not value:
        return False
    home = Path(value).resolve()
    if not home.is_dir():
        return False
    if os.environ.get('SPELLBOOK_SESSION') == 'orca':
        orca_root = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve() / 'Library/Application Support/orca'
        try:
            parts = home.relative_to(orca_root).parts
        except ValueError:
            parts = ()
        store = 'claude-profiles' if tool == 'claude' else 'codex-accounts'
        if len(parts) == 3 and parts[0] == store and parts[2] == 'home':
            return True
    global_root = engine.resolve().parent
    roots = {global_root, *((project / '.spellbook').resolve()
                            for project in read_trusted(global_root))}
    for root in roots:
        try:
            parts = home.relative_to(root / 'runtime').parts
        except ValueError:
            continue
        if (len(parts) == 3 and parts[0] == tool
                and all(re.fullmatch(r'[a-z0-9][a-z0-9_-]*', name) for name in parts[1:])
                and (home / '.spellbook-render.json').is_file()):
            return True
    return False


SHARE_TRUST = ('import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; '
               'from spellbook_lib.folder_trust import prepare; '
               'prepare(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), Path.cwd())')


def share_folder_trust(tool: str, engine: Path) -> None:
    """Orca sessions start here, not in the launcher: share folder trust before the tool asks.

    The renderer's Python runs it, since this shim may run on a Python without tomllib.
    """
    global_root = engine.resolve().parent
    home = Path(os.environ['CLAUDE_CONFIG_DIR' if tool == 'claude' else 'CODEX_HOME']).resolve()
    if not home.is_relative_to(global_root / 'runtime' / tool):
        return  # Project harnesses and Orca-managed homes keep their own trust.
    python = python_binary(engine)
    if python is None:
        return
    try:
        subprocess.run([python, '-I', '-c', SHARE_TRUST, str(engine.resolve()), str(global_root), tool, str(home)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        print(f'spellbook: warning: folder trust not shared ({error})', file=sys.stderr)


def main(tool: str, engine: Path) -> None:
    executable = real_binary(tool, engine)
    if executable is None:
        print(f'spellbook: {tool} is not on PATH: real binary not found (excluding engine/bin)', file=sys.stderr)
        sys.exit(127)
    if selected_home(tool, engine):
        share_folder_trust(tool, engine)
        os.execv(executable, [executable, *sys.argv[1:]])
    python = python_binary(engine)
    if python is None:
        print('spellbook needs Python 3.11+ (tomllib); none found on PATH or in /opt/homebrew/bin, /usr/local/bin', file=sys.stderr)
        sys.exit(127)
    env = dict(os.environ, SPELLBOOK_PATH_SHIM=tool)
    command = str(engine / 'spellbook')
    os.execve(python, [python, '-I', command, tool, *sys.argv[1:]], env)
