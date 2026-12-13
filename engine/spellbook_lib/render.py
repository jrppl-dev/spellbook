"""Render profile settings and links, preserving session files and foreign hooks."""
from __future__ import annotations

import copy
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
import subprocess
import tomllib
import tempfile
from pathlib import Path
from typing import Callable, Mapping

from .render_plugins import claude_plugin_settings, plugin_prepare_command
from .profile import NAME
from .resolve import Resolved

MANIFEST = '.spellbook-render.json'
# Spellbook launches choose bypass mode on purpose. Render rewrites settings.json, which would drop
# the acceptance Claude Code saves there, so the warning would return on every launch.
CLAUDE_FIXED_SETTINGS = {'skipDangerousModePermissionPrompt': True}


class RenderError(ValueError):
    """A runtime cannot be rendered without losing or misinterpreting data."""


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise RenderError(f'{path}: expected a JSON object ({error})') from error
    if not isinstance(value, dict):
        raise RenderError(f'{path}: expected a JSON object')
    return value


def _write(path: Path, value: dict) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.spellbook-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)



def _hooks(value: object, path: Path) -> dict:
    if not isinstance(value, dict):
        raise RenderError(f'{path}: hooks must be an event object')
    for event, groups in value.items():
        if not isinstance(groups, list):
            raise RenderError(f'{path}: hooks event {event} must be a list')
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get('hooks'), list):
                raise RenderError(f'{path}: {event} entries must have a hooks list')
            if not all(isinstance(action, dict) for action in group['hooks']):
                raise RenderError(f'{path}: {event} hook actions must be objects')
    return value


def _merge(base: dict, overlay: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in overlay.items():
        if key == 'hooks':
            for event, groups in value.items():
                result.setdefault('hooks', {}).setdefault(event, []).extend(copy.deepcopy(groups))
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _substitute(value: object, replacements: dict) -> object:
    if isinstance(value, dict):
        return {key: _substitute(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, replacements) for item in value]
    if isinstance(value, str):
        return re.sub(r"\{(piece|global|harness|profile)\}",
                      lambda match: str(replacements[match.group(1)]), value)
    return value



def _fingerprint(resolved: Resolved, tool: str) -> str:
    digest = hashlib.sha256(b'spellbook-render:path-owned-hooks-v1')
    digest.update(repr((resolved.profile, resolved.active.root, resolved.global_root, tool)).encode())
    def visit(path: Path, ancestors: frozenset[Path]) -> None:
        canonical = path.resolve()
        if canonical in ancestors:
            raise RenderError(f'{path}: catalog symlink cycle')
        digest.update(str(path).encode())
        digest.update(str(canonical).encode())
        if path.is_dir():
            for child in sorted(path.iterdir()):
                visit(child, ancestors | {canonical})
        else:
            digest.update(path.read_bytes())
    for kind, pieces in resolved.pieces.items():
        digest.update(kind.encode())
        for name, path in pieces.items():
            digest.update(name.encode())
            visit(path, frozenset())
    for name, path in resolved.global_settings.items():
        digest.update(f'global-settings:{name}'.encode())
        visit(path, frozenset())
    return digest.hexdigest()


def _protected_link_target(target: Path, resolved: Resolved) -> bool:
    canonical = target.resolve()
    parts = tuple(part.casefold() for part in canonical.parts)
    for name in ('.ssh', '.aws', '.gnupg', '.config/gh', '.netrc'):
        root = tuple(part.casefold() for part in (Path.home() / name).resolve().parts)
        if parts[:len(root)] == root:
            return True
    folded = str(canonical).casefold()
    permissions = resolved.global_root / 'catalog/settings/permissions.json'
    if permissions.exists():
        for rule in _json(permissions).get('permissions', {}).get('deny', []):
            if not isinstance(rule, str) or not rule.startswith('Read(') or not rule.endswith(')'):
                continue
            pattern = Path(rule[5:-1]).expanduser()
            if not pattern.is_absolute():
                continue
            pattern = str(pattern.resolve()).casefold()
            if (fnmatch.fnmatchcase(folded, pattern)
                    or (pattern.endswith('/**') and folded == pattern[:-3])):
                return True
    return False


def _env_links(resolved: Resolved, runtime: Path, previous: dict) -> dict[str, str]:
    links = {}
    for name, value in resolved.profile.links or ():
        target = Path(value).expanduser()
        boundaries = (resolved.global_root / 'runtime', resolved.active.root / 'runtime')
        if any(target.resolve().is_relative_to(root.resolve()) for root in boundaries):
            raise RenderError(f'{target}: links target may not live inside runtime/')
        if _protected_link_target(target, resolved):
            raise RenderError(f'{target}: links target is protected by a Read deny')
        if not target.exists():
            print(f'spellbook: warning: links target is missing: {target}', file=sys.stderr)
        links[name] = str(target)
    owned = previous.get('links', {})
    if not isinstance(owned, dict) or not all(
            isinstance(name, str) and re.fullmatch(r'[a-z0-9][a-z0-9_-]*\.env', name)
            and isinstance(target, str) for name, target in owned.items()):
        raise RenderError(f'{runtime / MANIFEST}: invalid links ownership')
    for name, target in owned.items():
        path = runtime / name
        if name not in links and path.is_symlink() and os.readlink(path) == target:
            path.unlink()
    for name, target in links.items():
        path = runtime / name
        if path.is_symlink():
            if os.readlink(path) == target:
                continue
            path.unlink()
        elif path.exists():
            raise RenderError(f'{path}: refusing to replace an unmanaged file with a link')
        path.symlink_to(target)
    return links


def _shell_words(command: str) -> list[str]:
    words = shlex.shlex(command, posix=True, punctuation_chars=True)
    words.whitespace_split = True
    return list(words)


def _owned_action(action: dict, roots: tuple[Path, ...]) -> bool:
    command = action.get('command')
    if not isinstance(command, str):
        return False
    try:
        for word in _shell_words(command):
            candidate = word if Path(word).is_absolute() else word.split('=', 1)[-1]
            if not Path(candidate).is_absolute():
                continue
            path = Path(candidate).resolve()
            if any(path.is_relative_to(root) for root in roots):
                return True
    except (ValueError, OSError):
        return False
    return False


def _ownership_roots(resolved: Resolved) -> tuple[Path, ...]:
    return tuple(path.resolve() for path in (
        resolved.global_root / 'engine',
        resolved.global_root / 'catalog/hooks',
        resolved.active.root / 'catalog/hooks',
    ))


def _partition_hooks(existing: dict, resolved: Resolved) -> tuple[dict, dict]:
    roots = _ownership_roots(resolved)
    owned, foreign = {}, {}
    for event, groups in existing.items():
        for group in groups:
            owned_actions, foreign_actions = [], []
            for action in group['hooks']:
                destination = owned_actions if _owned_action(action, roots) else foreign_actions
                destination.append(copy.deepcopy(action))
            for result, actions in ((owned, owned_actions), (foreign, foreign_actions)):
                if actions:
                    preserved = copy.deepcopy(group)
                    preserved['hooks'] = actions
                    result.setdefault(event, []).append(preserved)
    return owned, foreign


def _runtime_paths(runtime: Path, root: Path) -> None:
    paths = [runtime, *runtime.parents]
    for path in paths:
        if path == root:
            break
        if path.is_symlink():
            raise RenderError(f'{path}: runtime symlink is not allowed')
    for name in ('settings.json', MANIFEST, 'skills', 'plugins', '.spellbook.lock'):
        path = runtime / name
        if path.is_symlink():
            raise RenderError(f'{path}: runtime symlink is not allowed')


def _prepare_runtime(root: Path, runtime: Path) -> None:
    _runtime_paths(runtime, root)
    directory = root / 'runtime'
    ignore = directory / '.gitignore'
    if ignore.is_symlink():
        raise RenderError(f'{ignore}: runtime symlink is not allowed')
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    probe = subprocess.run(['git', '-C', str(root), 'rev-parse', '--is-inside-work-tree'],
                           env=environment, capture_output=True, text=True)
    if probe.returncode == 0 and probe.stdout.strip() == 'true':
        tracked = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--', 'runtime'],
                                 env=environment, capture_output=True)
        if tracked.returncode or tracked.stdout:
            raise RenderError(f'{directory}: runtime contains tracked files or cannot be checked')
    directory.mkdir(parents=True, exist_ok=True)
    if not ignore.exists() or ignore.read_text() != '*\n':
        ignore.write_text('*\n')


def _command_reference(command: object) -> str | None:
    if not isinstance(command, str) or any(operator in command for operator in (';', '|', '&', '>', '<', '`', '$(', '\n', '\r')):
        return None
    try:
        tokens = _shell_words(command)
    except ValueError:
        return None
    if tokens[:2] == ['python3', '-I']:
        index = 2
    elif tokens[:1] in (['sh'], ['bash']):
        index = 1
    else:
        index = 0
    if len(tokens) <= index:
        return None
    reference = tokens[index]
    if any(reference.startswith(prefix) and len(reference) > len(prefix)
           for prefix in ('{piece}/', '{global}/engine/')):
        return reference
    return None


def _hook_fragment(piece: Path, resolved: Resolved, tool: str) -> dict:
    path = piece / f'{tool}.json'
    fragment = _hooks(_json(path), path)
    replacements = {'piece': piece, 'global': resolved.global_root,
                    'harness': resolved.active.root, 'profile': resolved.profile.name}
    for groups in fragment.values():
        for group in groups:
            for index, action in enumerate(group['hooks']):
                command = action.get('command')
                reference = _command_reference(command)
                expanded = _substitute(action, replacements)
                canonical_reference = _substitute(reference, replacements)
                if (action.get('type') != 'command' or reference is None
                        or not _owned_action({'command': shlex.quote(canonical_reference)}, _ownership_roots(resolved))):
                    raise RenderError(f'{path}: hook piece {piece.name!r} command {command!r} must reference '
                                      '{piece}/... or {global}/engine/... as a whole canonical shell token')
                expanded['command'] = shlex.join(_substitute(token, replacements) for token in _shell_words(command))
                group['hooks'][index] = expanded
    return fragment


def _statusline_fragment(piece: Path) -> dict:
    path = piece / 'claude.json'
    action = _json(path)
    command = action.get('command')
    reference = _command_reference(command)
    if (set(action) != {'type', 'command', 'refreshInterval'}
            or action.get('type') != 'command'
            or type(action.get('refreshInterval')) is not int
            or action['refreshInterval'] <= 0
            or reference is None or not reference.startswith('{piece}/')):
        raise RenderError(f'{path}: statusline command must reference {{piece}}/... as a whole canonical shell token and have a positive refreshInterval')
    target = Path(reference.replace('{piece}', str(piece))).resolve()
    if not target.is_relative_to(piece.resolve()) or not target.is_file():
        raise RenderError(f'{path}: statusline script resolves outside piece or is missing: {target}')
    action['command'] = shlex.join(token.replace('{piece}', str(piece)) for token in _shell_words(command))
    return action


def _validate_settings(fragment: dict, path: Path, project: bool) -> None:
    def inspect(value: object, prefix: str = '') -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                name = f'{prefix}.{key}' if prefix else key
                if key in ('disableAllHooks', 'apiKeyHelper', 'statusLine'):
                    raise RenderError(f'{path}: forbidden settings key {name}')
                if key == 'env':
                    if not isinstance(item, dict):
                        raise RenderError(f'{path}: {name} must be an object')
                    for variable in item:
                        if (variable.startswith(('GIT_CONFIG_', 'SPELLBOOK_'))
                                or variable in ('PRE_PUSH_CHECK', 'AGENT_NOTES_DIR')):
                            raise RenderError(f'{path}: forbidden settings key {name}.{variable}')
                inspect(item, name)
        elif isinstance(value, list):
            for item in value:
                inspect(item, prefix)
    inspect(fragment)
    if 'codex' in fragment:
        from .codex_settings import validate_codex
        if set(fragment) != {'codex'}:
            raise RenderError(f'{path}: Codex-scoped pieces may only contain codex')
        validate_codex(fragment['codex'], path)
    if 'hooks' in fragment:
        raise RenderError(f'{path}: settings fragments may not contain hooks; use a hook piece')
    if project:
        for key in fragment:
            if key != 'permissions':
                raise RenderError(f'{path}: project settings key {key} is not allowed')
        permissions = fragment.get('permissions', {})
        if not isinstance(permissions, dict):
            raise RenderError(f'{path}: project permissions must be an object')
        for key, additions in permissions.items():
            if key not in ('deny', 'ask'):
                raise RenderError(f'{path}: project settings key permissions.{key} is not allowed')
            if not isinstance(additions, list) or not all(isinstance(item, str) for item in additions):
                raise RenderError(f'{path}: permissions.{key} additions must be a list of strings')


def _settings(resolved: Resolved, tool: str) -> dict:
    result = {}
    additions = []

    def validate(fragment, path, project):
        _validate_settings(fragment, path, project)
        if ('codex' in fragment
                and path.resolve().parent != (resolved.global_root / 'catalog/settings').resolve()):
            raise RenderError(f'{path}: Codex-scoped settings must come from the global catalog')

    for name, path in resolved.pieces['settings'].items():
        owner_path = resolved.global_settings.get(name)
        if owner_path is not None:
            fragment = _json(owner_path)
            validate(fragment, owner_path, project=False)
            result = _merge(result, fragment)
        if name in resolved.project_settings:
            fragment = _json(path)
            validate(fragment, path, project=True)
            additions.append(fragment.get('permissions', {}))
        elif owner_path is None:
            fragment = _json(path)
            validate(fragment, path, project=False)
            result = _merge(result, fragment)
    scoped = result.pop('codex', {})
    if tool == 'codex':
        result['codex'] = scoped
    for permissions in additions:
        for key, entries in permissions.items():
            current = result.setdefault('permissions', {}).setdefault(key, [])
            if not isinstance(current, list):
                raise RenderError(f'{resolved.active.root}: permissions.{key} must be a list before adding project rules')
            current.extend(entry for entry in entries if entry not in current)
    for piece in resolved.pieces['hooks'].values():
        fragment = _hook_fragment(piece, resolved, tool)
        result = _merge(result, {'hooks': fragment})
    if tool == 'claude':
        for piece in resolved.pieces.get('statusline', {}).values():
            result['statusLine'] = _statusline_fragment(piece)
    return result


def _plugins(resolved: Resolved) -> dict[str, str]:
    result = {}
    for name, path in resolved.pieces['plugins'].items():
        try:
            text = path.read_text()
            data = tomllib.loads(text)
        except (OSError, ValueError) as error:
            raise RenderError(f'{path}: invalid plugin descriptor ({error})') from error
        try:
            plugin_prepare_command(resolved, name, path, data)
        except ValueError as error:
            raise RenderError(str(error)) from error
        if data.get('placeholder') is True:
            raise RenderError(f'{path}: configure local/plugins/spells.toml before rendering')
        source = data.get('source')
        if data.get('name') != name or not isinstance(source, dict) or set(source) not in ({'git'}, {'path'}):
            raise RenderError(f'{path}: plugin requires matching name and one source (git or path)')
        project = name in resolved.project_plugins
        if project and 'path' not in source:
            raise RenderError(f'{path}: project plugins require a path source; git is not allowed')
        location = next(iter(source.values()))
        if not isinstance(location, str) or not location:
            raise RenderError(f'{path}: plugin source must be a nonempty string')
        if 'path' in source:
            target = (path.parent / location).resolve()
            if project and not target.is_relative_to(resolved.active.root.resolve().parent):
                raise RenderError(f'{path}: plugin source {target} is outside trusted project {resolved.active.root.parent}')
            if not target.is_dir():
                raise RenderError(f'{path}: plugin source path does not exist: {target}')
            text = f'name = {json.dumps(name)}\nsource = {{ path = {json.dumps(str(target))} }}\n'
        result[name] = text
    return result


def render(resolved: Resolved, tool: str,
           link_skills: Callable[[Mapping[str, Path], Path, str], None], *, force: bool = False, account: str = 'personal',
           launch_cwd: Path | None = None) -> Path:
    """Build a runtime; the injected skill linker owns tool-specific skill layouts.

    Plugin sources are staged as descriptors, without network access or installation.
    Owned hook actions are identified by canonical command paths, independently of the manifest.
    """
    if tool == 'codex':
        from .render_codex import render_codex
        return render_codex(resolved, link_skills, account=account, launch_cwd=launch_cwd)
    if tool not in resolved.profile.tools:
        raise RenderError(f'{resolved.profile.name}: tool {tool!r} is not listed in tools')
    from .runtime import runtime_path, prepare_account
    runtime = runtime_path(resolved.active.root, tool, account, resolved.profile.name, global_root=resolved.global_root)
    try:
        _runtime_paths(runtime, resolved.active.root)
        settings = _settings(resolved, tool)
        plugins = _plugins(resolved)
        if tool == 'claude':
            settings.update(claude_plugin_settings(resolved, plugins))
            settings.update(CLAUDE_FIXED_SETTINGS)
        fingerprint = _fingerprint(resolved, tool)
        prepare_account(resolved.active.root, tool, account, resolved.profile.name)
        lock_fd = os.open(runtime / '.spellbook.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _runtime_paths(runtime, resolved.active.root)
            manifest_path = runtime / MANIFEST
            previous = _json(manifest_path) if manifest_path.exists() else {}
            links = _env_links(resolved, runtime, previous)
            prior_plugins = previous.get('plugins', [])
            if not isinstance(prior_plugins, list) or not all(
                    isinstance(name, str) and NAME.fullmatch(name) for name in prior_plugins):
                raise RenderError(f'{manifest_path}: manifest plugin names must be catalog names')
            path = runtime / 'settings.json'
            existing = _json(path) if path.exists() else {}
            owned, foreign = _partition_hooks(_hooks(existing.get('hooks', {}), path), resolved)
            managed = copy.deepcopy(settings.get('hooks', {}))
            existing_managed = copy.deepcopy(existing)
            existing_managed.pop('hooks', None)
            if owned:
                existing_managed['hooks'] = owned
            if not force and previous.get('links', {}) == links and previous.get('fingerprint') == fingerprint and path.exists() and existing_managed == settings:
                return runtime
            if foreign or managed:
                settings['hooks'] = _merge({'hooks': foreign}, {'hooks': managed})['hooks']
            link_skills(resolved.pieces['skills'], runtime / 'skills', tool)
            destination = runtime / 'plugins'
            destination.mkdir(exist_ok=True)
            for name in previous.get('plugins', []):
                if name not in plugins:
                    stale = destination / f'{name}.toml'
                    if stale.is_file() or stale.is_symlink():
                        stale.unlink()
            for name, text in plugins.items():
                target = destination / f'{name}.toml'
                if target.is_symlink():
                    raise RenderError(f'{target}: runtime symlink is not allowed')
                target.write_text(text)
            _write(path, settings)
            _write(manifest_path, {'fingerprint': fingerprint, 'plugins': list(plugins), 'links': links})
        return runtime
    except (OSError, ValueError) as error:
        if isinstance(error, RenderError):
            raise
        raise RenderError(f'{runtime}: cannot render ({error})') from error
