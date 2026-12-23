"""Persist a profile draft without changing the selected session profile."""
from dataclasses import replace
import json
from pathlib import Path

from .owner import confirm_owner_yes, require_owner_terminal

from .folder_profiles import selected_profile
from .profile import KINDS, NAME, load_profile
from .resolve import resolve_profile
from .storage import write_text


def profile_text(profile) -> str:
    text = ''.join(f'{kind} = {json.dumps(list(getattr(profile, kind)))}\n'
                   for kind in ('tools', *KINDS) if kind != 'statusline')
    if profile.statusline:
        text += f'statusline = {json.dumps(profile.statusline)}\n'
    if profile.links is not None:
        text += '\n[links]\n'
        text += ''.join(f'{json.dumps(name)} = {json.dumps(target)}\n'
                        for name, target in profile.links)
    return text



def add(active, root: Path, cwd: Path, kind: str, name: str) -> None:
    if not NAME.fullmatch(name):
        raise ValueError(f'invalid piece name {name!r}')
    kind = {'rule': 'rules', 'skill': 'skills', 'hook': 'hooks', 'plugin': 'plugins', 'setting': 'settings'}.get(kind, kind)
    if kind not in KINDS:
        raise ValueError(f'unknown piece kind {kind!r}; expected {", ".join(KINDS)}')
    path = active.root / 'state/draft.toml'
    profile = (load_profile(path) if path.exists() else
               resolve_profile(active, selected_profile(active, cwd, global_root=root), root).profile)
    pieces = profile.pieces(kind)
    if name not in pieces:
        profile = replace(profile, **{kind: name if kind == 'statusline' else (*pieces, name)})
    if profile.rules and 'boot' not in profile.hooks:
        profile = replace(profile, hooks=(*profile.hooks, 'boot'))
    write_text(path, profile_text(profile))


def _require_unused(target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise ValueError(f'{target}: profile already exists')


def save(active, name: str) -> None:
    require_owner_terminal()

    if not NAME.fullmatch(name):
        raise ValueError(f'invalid profile name {name!r}')
    draft = active.root / 'state/draft.toml'
    profile = load_profile(draft)
    target = active.root / 'profiles' / f'{name}.toml'
    _require_unused(target)
    text = profile_text(profile)
    confirm_owner_yes(f'{text}\nSave this draft as {target}?')
    _require_unused(target)  # Another terminal may have created it while the question waited.
    write_text(target, text)
    draft.unlink()
