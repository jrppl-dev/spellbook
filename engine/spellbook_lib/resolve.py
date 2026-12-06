"""Locate the trusted harness and resolve its profile's catalog references."""
from __future__ import annotations

import sys

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

from .trust import read_trusted
from .profile import KINDS, NAME, TOOLS, Profile, ProfileError, load_profile

GUARD_HOOKS = frozenset({'guards', 'pr-comment-guard', 'self-review'})
GLOBAL_ONLY_HOOKS = GUARD_HOOKS | {'boot', 'handoff-resume'}
GLOBAL_ONLY_RULES = frozenset({'core'})
MANDATORY_SETTINGS = frozenset({'permissions'})


class ResolveError(ValueError):
    """An install or catalog reference cannot be resolved safely."""


@dataclass(frozen=True)
class Active:
    root: Path
    scope: str
    ignored: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Resolved:
    profile: Profile
    active: Active
    global_root: Path
    pieces: Mapping[str, Mapping[str, Path]]
    project_settings: frozenset[str] = frozenset()
    global_settings: Mapping[str, Path] = field(default_factory=dict)
    project_plugins: frozenset[str] = frozenset()
    plugin_origins: Mapping[str, tuple[Path, str]] = field(default_factory=dict)


def resolve(cwd: Path, global_root: Path, home: Path) -> Active:
    global_root, home, cwd = global_root.resolve(), home.resolve(), cwd.resolve()
    try:
        trusted = read_trusted(global_root)
    except OSError as error:
        raise ResolveError(f"{global_root / 'local/trusted-folders'}: cannot read trust list ({error})") from error
    ignored = []
    for folder in (cwd, *cwd.parents):
        if folder == home:
            break
        candidate = folder / '.spellbook'
        if candidate.is_symlink():
            ignored.append(candidate)
            continue
        if not candidate.is_dir():
            continue
        canonical = candidate.resolve()
        if canonical in (global_root, home / '.spellbook'):
            continue
        if any(canonical == (trusted_folder / '.spellbook').resolve() for trusted_folder in trusted):
            return Active(canonical, 'project', tuple(ignored))
        ignored.append(candidate)
    return Active(global_root, 'global', tuple(ignored))


def _lookup(roots: tuple[Path, ...], relative: Path, kind: str, name: str) -> Path:
    for root in roots:
        path = root / relative
        if path.exists() or path.is_symlink():
            if not path.exists():
                raise ResolveError(f"{path}: {kind} {name!r} is a broken symlink")
            return path
    searched = ', '.join(str(root / relative) for root in roots)
    missing = 'no such profile' if kind == 'profile' else f'missing {kind}'
    raise ResolveError(f"{missing} {name!r}; searched: {searched}")


def _piece_lookup(roots: tuple[Path, ...], kind: str, name: str, suffix: str = '',
                  catalog_only: bool = False) -> Path:
    stores = ('catalog',) if catalog_only else ('local', 'catalog')
    return _lookup(tuple(root / store for root in roots for store in stores),
                   Path(kind) / f'{name}{suffix}', kind, name)


def _setting_paths(roots: tuple[Path, ...], name: str, global_root: Path) -> tuple[Path | None, Path | None]:
    mandatory = name in MANDATORY_SETTINGS
    owner = None
    try:
        owner = _piece_lookup((global_root,), 'settings', name, '.json', mandatory).resolve()
    except ResolveError:
        candidates = [global_root / store / 'settings' / f'{name}.json'
                      for store in (('catalog',) if mandatory else ('local', 'catalog'))]
        if mandatory or any(path.exists() or path.is_symlink() for path in candidates):
            raise
    project = None
    if roots[0] != global_root:
        stores = ('catalog',) if mandatory else ('local', 'catalog')
        if any((roots[0] / store / 'settings' / f'{name}.json').exists()
               or (roots[0] / store / 'settings' / f'{name}.json').is_symlink() for store in stores):
            project = _piece_lookup((roots[0],), 'settings', name, '.json', mandatory).resolve()
    if owner is None and project is None:
        _piece_lookup(roots, 'settings', name, '.json', mandatory)
    return owner, project


def _reject_global_plugin_conflict(located: Path, piece: str, global_root: Path) -> None:
    for store in ('local', 'catalog'):
        owner_plugin = global_root / store / 'plugins' / f'{piece}.toml'
        if owner_plugin.exists() or owner_plugin.is_symlink():
            raise ResolveError(f'{located}: project plugin conflicts with global plugin {owner_plugin}')


def profile_path(active: Active, name: str, global_root: Path) -> Path:
    """Project recipes precede global recipes; private recipes win within each root."""
    if not NAME.fullmatch(name):
        raise ResolveError(f'invalid profile name {name!r}')
    roots = tuple(dict.fromkeys((active.root.resolve(), global_root.resolve())))
    return _lookup(tuple(base / store for base in roots for store in ('local', '.')),
                   Path('profiles') / f'{name}.toml', 'profile', name)


def _notice_core_overrides(roots: tuple[Path, ...], global_root: Path) -> None:
    for root in roots:
        for store in ('local', 'catalog'):
            candidate = root / store / 'rules/core'
            if root == global_root and store == 'catalog':
                continue
            if candidate.exists() or candidate.is_symlink():
                print(f'core rule set {candidate} ignored: core is global-only', file=sys.stderr)


def resolve_profile(active: Active, name: str, global_root: Path) -> Resolved:
    if not NAME.fullmatch(name):
        raise ResolveError(f"{active.root}/profiles: profile name {name!r} must be lowercase letters, digits, - or _")
    global_root = global_root.resolve()
    roots = tuple(dict.fromkeys((active.root.resolve(), global_root)))
    path = profile_path(active, name, global_root)
    try:
        profile = load_profile(path)
    except (ProfileError, OSError) as error:
        raise ResolveError(str(error)) from error
    # Keep the lexical lookup origin: a project profile symlink is still project supplied.
    project_profile = (active.scope == 'project' and path.parent in (
        active.root.resolve() / 'profiles', active.root.resolve() / 'local/profiles'))
    if project_profile and profile.links is not None:
        raise ResolveError(f'{path}: links are global-only; project profiles may not declare them')
    if project_profile and profile.statusline is not None:
        raise ResolveError(f'{path}: statusline is global-only; project profiles may not select it')
    if 'guards' not in profile.hooks:
        profile = replace(profile, hooks=(*profile.hooks, 'guards'))
    profile = replace(profile, settings=(*profile.settings, *(name for name in sorted(MANDATORY_SETTINGS)
                                                            if name not in profile.settings)))
    pieces = {}
    project_settings = set()
    global_settings = {}
    project_plugins = set()
    plugin_origins = {}
    for kind in KINDS:
        pieces[kind] = {}
        for piece in profile.pieces(kind):
            suffix = '.json' if kind == 'settings' else '.toml' if kind == 'plugins' else ''
            global_rule = kind == 'rules' and piece in GLOBAL_ONLY_RULES
            if global_rule:
                _notice_core_overrides(roots, global_root)
            search = (global_root,) if kind == 'statusline' or global_rule or (kind == 'hooks' and piece in GLOBAL_ONLY_HOOKS) else roots
            if kind == 'settings':
                owner, project = _setting_paths(roots, piece, global_root)
                if owner is not None:
                    global_settings[piece] = owner
                if project is not None:
                    project_settings.add(piece)
                target = project if project is not None else owner
                if target is None:
                    continue
            else:
                located = _piece_lookup(search, kind, piece, suffix, global_rule or (kind == 'hooks' and piece in GUARD_HOOKS))
                if kind == 'plugins':
                    plugin_origins[piece] = (located.parents[2], located.parents[1].name)
                target = located.resolve()
                if kind == 'plugins' and located.parents[2] != global_root:
                    _reject_global_plugin_conflict(located, piece, global_root)
                    project_plugins.add(piece)
            if kind in ('hooks', 'rules', 'skills', 'statusline'):
                origin = located.parents[2]
                boundaries = (origin / 'catalog' / kind,)
                if kind in ('rules', 'skills', 'statusline') and not global_rule:
                    boundaries += (origin / 'local' / kind,)
                if not any(target.is_relative_to(boundary) for boundary in boundaries):
                    raise ResolveError(f"{located}: {kind} {piece!r} resolves outside {boundaries}: {target}")
            valid = target.is_file() if suffix else target.is_dir()
            if kind == 'skills':
                valid = valid and ((target / 'SKILL.md').is_file() or any(
                    (target / tool / 'SKILL.md').is_file() for tool in TOOLS))
            if not valid:
                raise ResolveError(f"{target}: {kind} {piece!r} has an invalid catalog layout")
            pieces[kind][piece] = target
    return Resolved(profile, active, global_root, pieces, frozenset(project_settings),
                    global_settings, frozenset(project_plugins), plugin_origins)
