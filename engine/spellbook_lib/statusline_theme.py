"""Status line theme: one global choice that every Claude status line piece reads on each refresh.

The status line script applies the same name rule and falls back to the default theme on its own, so a bad
or stale state file never breaks the status line.
"""
from pathlib import Path

from .profile import NAME
from .storage import write_text

DEFAULT_THEME = 'matrix'


def _state_file(root: Path) -> Path:
    return root / 'state/statusline-theme'


def available_themes(root: Path) -> list[str]:
    """Theme names under every global status line piece, local/ and catalog/ alike."""
    return sorted({theme.stem for scope in ('local', 'catalog')
                   for theme in (root / scope / 'statusline').glob('*/themes/*.sh')
                   if NAME.fullmatch(theme.stem)})


def active_theme(root: Path) -> str:
    try:
        lines = _state_file(root).read_text().splitlines()
    except FileNotFoundError:
        return DEFAULT_THEME
    name = lines[0] if lines else ''
    return name if NAME.fullmatch(name) and name in available_themes(root) else DEFAULT_THEME


def set_theme(root: Path, name: str) -> None:
    themes = available_themes(root)
    if not NAME.fullmatch(name) or name not in themes:
        raise ValueError(f'unknown status line theme {name!r}; available: {", ".join(themes) or "none"}')
    write_text(_state_file(root), name + '\n')
