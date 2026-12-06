"""Enable a second client without changing an existing harness's other pieces."""
from pathlib import Path
import re
import sys
import tomllib

from .owner import confirm_owner_change
from .profile import TOOLS
from .render import _plugins, _settings
from .resolve import profile_path, resolve, resolve_profile
from .storage import write_text


# A valid recipe that needs another tool has exactly one existing tool.
# Insert after its TOML string, leaving comments and all other bytes intact.
_TOOL_ITEM = re.compile(
    r'''(?m)^[ \t]*(?:tools|"tools"|'tools')[ \t]*=[ \t]*\['''
    r'''(?:\s|#[^\r\n]*(?:\r?\n|$))*'''
    r'''(?:"(?:[^"\\\r\n]|\\.)*"|'[^'\r\n]*')'''
)


def _with_tool(text: str, tool: str) -> str:
    before = tomllib.loads(text)
    expected = {**before, 'tools': [*before['tools'], tool]}
    for item in _TOOL_ITEM.finditer(text):
        end = item.end()
        result = f'{text[:end]}, "{tool}"{text[end:]}'
        try:
            if tomllib.loads(result) == expected:
                return result
        except tomllib.TOMLDecodeError:
            continue
    raise ValueError('could not safely edit the tools list; use a standard TOML array')


def add_tool(root: Path, tool: str, harness: str) -> None:
    if tool not in TOOLS:
        raise ValueError(f'unknown tool {tool!r}')
    cwd = Path.cwd()
    active = resolve(cwd, root, Path.home())
    resolved = resolve_profile(active, harness, root)
    if tool in resolved.profile.tools:
        print(f'spellbook: {harness} already supports {tool}', file=sys.stderr)
        return
    path = profile_path(active, harness, root)
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'{path}: cannot edit a symlink or non-regular profile')
    original = path.read_bytes()
    updated = _with_tool(original.decode('utf-8'), tool)
    # Validate selected settings and plugin metadata before persisting a change.
    _settings(resolved, tool)
    _plugins(resolved)
    confirm_owner_change(cwd, question=f'Add {tool!r} to harness {harness!r}? '
                         f'This updates {path} for every folder that uses this recipe. '
                         'Tool-specific plugins and settings are not converted.')
    current = resolve(cwd, root, Path.home())
    if (profile_path(current, harness, root) != path or path.resolve() != path
            or path.read_bytes() != original):
        raise ValueError(f'{path}: profile changed while awaiting confirmation; no changes made')
    write_text(path, updated)
    print(f'spellbook: added {tool} to {harness}', file=sys.stderr)
