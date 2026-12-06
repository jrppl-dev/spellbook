"""Read the global trust list as canonical project-folder paths."""
from __future__ import annotations

import json
from pathlib import Path

from .owner import confirm_owner_change


def _trusted_project(line: str) -> Path | None:
    name = line.strip()
    if not name or name.startswith('#'):
        return None
    project = Path(name)
    return project.resolve() if project.is_absolute() else None


def _trust_lines(global_root: Path) -> list[str]:
    try:
        return (global_root / 'local/trusted-folders').read_text().splitlines(keepends=True)
    except FileNotFoundError:
        return []


def read_trusted(global_root: Path) -> frozenset[Path]:
    return frozenset(project for line in _trust_lines(global_root)
                     if (project := _trusted_project(line)) is not None)


def set_trusted(global_root: Path, project: Path, trusted: bool) -> None:
    confirm_owner_change(project)

    from .storage import write_text

    lines = _trust_lines(global_root)
    project = project.resolve()
    if trusted:
        if not project.is_dir():
            raise ValueError(f'{project}: trusted folder must be a directory')
        if any(_trusted_project(line) == project for line in lines):
            return
        if lines and not lines[-1].endswith(('\n', '\r')):
            lines[-1] += '\n'
        lines.append(f'{project}\n')
    else:
        lines = [line for line in lines if _trusted_project(line) != project]
    write_text(global_root / 'local/trusted-folders', ''.join(lines))


def untrusted_notice(path: Path) -> str:
    return (f'Untrusted project harness at {json.dumps(str(path))} ignored. '
            'The user can trust it by running spellbook trust in their own terminal.')
