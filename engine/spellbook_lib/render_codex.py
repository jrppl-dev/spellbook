"""Codex CODEX_HOME rendering; credentials and sessions are runtime-owned."""
from __future__ import annotations

import fcntl
import json
import hashlib
import sys
import re
import os
import tempfile
import tomllib
from pathlib import Path

from .folder_trust import launch_folders as _allowed_projects, permitted_folders, trusted_folders
from .profile import NAME
from .render import (MANIFEST, RenderError, _env_links, _fingerprint, _hooks, _json, _merge,
                     _partition_hooks, _plugins, _runtime_paths, _settings, _write)
from .render_plugins import codex_plugin_config


def _text(path: Path, text: str) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.spellbook-')
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _toml(value: dict, prefix: tuple[str, ...] = ()) -> str:
    text = ''
    scalars = {key: item for key, item in value.items() if not isinstance(item, dict)}
    if prefix:
        text += '[' + '.'.join(json.dumps(key) for key in prefix) + ']\n'
    text += ''.join(f'{json.dumps(key)} = {json.dumps(item)}\n' for key, item in scalars.items())
    for key, item in value.items():
        if isinstance(item, dict):
            text += '\n' + _toml(item, (*prefix, key))
    return text


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _paths(runtime: Path, root: Path) -> None:
    _runtime_paths(runtime, root)
    for name in ('config.toml', 'hooks.json'):
        if (runtime / name).is_symlink():
            raise RenderError(f'{runtime / name}: runtime symlink is not allowed')


def _managed_config(settings: dict, plugin_config: dict) -> dict:
    """The config.toml content spellbook owns, before approvals and Codex UI state are carried."""
    config = _merge({'cli_auth_credentials_store': 'file'}, plugin_config)
    # Claude permission expressions have no native Codex equivalent.
    if 'model' in settings:
        if not isinstance(settings['model'], str):
            raise RenderError('Codex model setting must be a string')
        config['model'] = settings['model']
    if 'env' in settings:
        if not isinstance(settings['env'], dict) or not all(isinstance(value, str) for value in settings['env'].values()):
            raise RenderError('Codex env settings must be strings')
        config['shell_environment_policy'] = {'set': settings['env']}
    config = _merge(config, settings.get('codex', {}))
    tomllib.loads(_toml(config))
    return config


def render_codex(resolved, link_skills, *, account='personal', launch_cwd: Path | None = None) -> Path:
    if 'codex' not in resolved.profile.tools:
        raise RenderError(f'{resolved.profile.name}: tool codex is not listed in tools')
    from .runtime import runtime_path, prepare_account
    runtime = runtime_path(resolved.active.root, 'codex', account, resolved.profile.name, global_root=resolved.global_root)
    try:
        _paths(runtime, resolved.active.root)
        settings = _settings(resolved, 'codex')
        plugins = _plugins(resolved)
        fingerprint = _fingerprint(resolved, 'codex')
        config = _managed_config(settings, codex_plugin_config(resolved, plugins))
        prepare_account(resolved.active.root, 'codex', account, resolved.profile.name)
        # Folder trust is shared only between runtimes of the global harness.
        shared = runtime.resolve().is_relative_to((resolved.global_root / 'runtime').resolve())
        shared_folders = permitted_folders(resolved.global_root) if shared else set()
        fd = os.open(runtime / '.spellbook.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _paths(runtime, resolved.active.root)
            config_path = runtime / 'config.toml'
            hooks_path = runtime / 'hooks.json'
            existing = _json(hooks_path) if hooks_path.exists() else {}
            owned, foreign = _partition_hooks(_hooks(existing.get('hooks', {}), hooks_path), resolved)
            managed = settings.get('hooks', {})
            previous = _json(runtime / MANIFEST) if (runtime / MANIFEST).exists() else {}
            links = _env_links(resolved, runtime, previous)
            prior_plugins = previous.get('plugins', [])
            if not isinstance(prior_plugins, list) or not all(isinstance(name, str) and NAME.fullmatch(name) for name in prior_plugins):
                raise RenderError(f'{runtime / MANIFEST}: invalid plugin names')
            for name in plugins:
                if (runtime / 'plugins' / f'{name}.toml').is_symlink():
                    raise RenderError(f"{runtime / 'plugins' / name}: runtime symlink is not allowed")
            current_config = tomllib.loads(config_path.read_text()) if config_path.exists() else None
            config_hash = _sha256(config_path)
            hooks_hash = _sha256(hooks_path)
            config_trusted = config_hash is not None and previous.get('config_sha256') == config_hash
            hooks_trusted = hooks_hash is not None and previous.get('hooks_sha256') == hooks_hash
            if config_trusted and current_config:
                if 'projects' in current_config:
                    config['projects'] = current_config['projects']
                if isinstance(current_config.get('hooks'), dict) and 'state' in current_config['hooks']:
                    config['hooks'] = {'state': current_config['hooks']['state']}
            elif current_config:
                # A session saves approvals while it runs, and Orca sessions never pass the launcher:
                # keep those for launched or shared-trusted folders and for managed hooks.
                config.update(_running_session_approvals(config_path, previous,
                                                         _allowed_projects(launch_cwd) | shared_folders))
            if current_config and (config_trusted or _matches_baseline(config_path, previous)):
                ui_state = _codex_ui_state(current_config)
                if ui_state:
                    config['tui'] = {**config.get('tui', {}), **ui_state}
            if shared:
                projects = config.setdefault('projects', {})
                for folder in sorted(trusted_folders(resolved.global_root) - set(projects)):
                    projects[folder] = {'trust_level': 'trusted'}
                if not projects:
                    del config['projects']
            if foreign and not hooks_trusted:
                print(f'spellbook: warning: {hooks_path} changed; dropping foreign hooks', file=sys.stderr)
                foreign = {}
            hooks = _merge({'hooks': foreign}, {'hooks': managed})
            managed_keys = _managed_hook_keys(runtime, hooks['hooks'], managed)
            if (previous.get('config_baseline') == (config_path.read_text() if config_path.exists() else None)
                    and previous.get('managed_hook_keys') == managed_keys
                    and previous.get('links', {}) == links
                    and previous.get('fingerprint') == fingerprint and current_config == config
                    and owned == managed and config_trusted and hooks_trusted):
                return runtime
            config_text = _toml(config)
            tomllib.loads(config_text)
            link_skills(resolved.pieces['skills'], runtime / 'skills', 'codex')
            destination = runtime / 'plugins'
            destination.mkdir(exist_ok=True)
            for name in prior_plugins:
                stale = destination / f'{name}.toml'
                if name not in plugins and (stale.is_file() or stale.is_symlink()):
                    stale.unlink()
            for name, text in plugins.items():
                _text(destination / f'{name}.toml', text)
            if current_config != config:
                _text(config_path, config_text)
            if existing != hooks:
                _write(hooks_path, hooks)
            _write(runtime / MANIFEST, {'fingerprint': fingerprint, 'plugins': list(plugins), 'links': links,
                                        'config_sha256': _sha256(config_path), 'hooks_sha256': _sha256(hooks_path),
                                        'managed_hook_keys': managed_keys, 'config_baseline': config_path.read_text()})
        return runtime
    except (OSError, ValueError) as error:
        if isinstance(error, RenderError):
            raise
        raise RenderError(f'{runtime}: cannot render ({error})') from error


def _managed_hook_keys(runtime: Path, hooks: dict, managed: dict) -> list[str]:
    keys = []
    for event, groups in hooks.items():
        label = re.sub(r'(?<!^)(?=[A-Z])', '_', event).lower()
        for group_index, group in enumerate(groups):
            for action_index, action in enumerate(group['hooks']):
                if any(action in candidate['hooks'] and
                       {k: v for k, v in group.items() if k != 'hooks'} ==
                       {k: v for k, v in candidate.items() if k != 'hooks'}
                       for candidate in managed.get(event, [])):
                    keys.append(f'{runtime.resolve() / "hooks.json"}:{label}:{group_index}:{action_index}')
    return keys


def warn_if_no_hook_reviews(runtime: Path) -> None:
    """An empty local review record does not establish that managed hooks are inactive."""
    manifest = _json(runtime / MANIFEST)
    keys = manifest.get('managed_hook_keys', [])
    state = tomllib.loads((runtime / 'config.toml').read_text()).get('hooks', {}).get('state', {})
    if keys and not any(key in state for key in keys):
        print('spellbook: no local Codex hook reviews recorded for this runtime; '
              'check /hooks before relying on boot or guards', file=sys.stderr)


def approval_baseline(runtime: Path):
    """Snapshot the rendered content and manifest before starting Codex."""
    return ((runtime / 'config.toml').read_bytes(), (runtime / MANIFEST).read_bytes())


# Codex keeps its own UI state (screen reader detection, new-model notices) in [tui], beside the
# status_line spellbook renders. That state is not an approval: it must neither stop approvals from
# being carried nor be erased by a render, or Codex asks again on every launch.
SPELLBOOK_TUI_KEYS = ('status_line',)


def _codex_ui_state(config: dict) -> dict:
    tui = config.get('tui')
    if not isinstance(tui, dict):
        return {}
    return {key: value for key, value in tui.items() if key not in SPELLBOOK_TUI_KEYS}


def _without_approvals(content: bytes) -> dict:
    config = tomllib.loads(content.decode())
    projects = config.pop('projects', {})
    if not isinstance(projects, dict):
        raise ValueError('projects must be a table')
    hooks = config.get('hooks', {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get('state', {}), dict):
        raise ValueError('hooks.state must be a table')
    hooks.pop('state', None)
    if not hooks:
        config.pop('hooks', None)
    if isinstance(config.get('tui'), dict):
        config['tui'] = {key: value for key, value in config['tui'].items() if key in SPELLBOOK_TUI_KEYS}
        if not config['tui']:
            del config['tui']
    return config


def _matches_baseline(config_path: Path, manifest: dict) -> bool:
    """config.toml differs from the rendered baseline only by approvals and Codex UI state."""
    baseline = manifest.get('config_baseline')
    if not isinstance(baseline, str):
        return False
    try:
        return _without_approvals(baseline.encode()) == _without_approvals(config_path.read_bytes())
    except (OSError, ValueError):
        return False


def _permitted_approvals(before: dict, after: dict, allowed_projects: set[str], allowed_hooks: list[str]) -> dict:
    """The approvals of before, plus those changed in after that the allowlists permit."""
    old_hooks, new_hooks = before.get('hooks', {}), after.get('hooks', {})
    permitted = {}
    for name, old, new, allowed in (('projects', before.get('projects', {}), after.get('projects', {}), allowed_projects),
                                    ('state', old_hooks.get('state', {}), new_hooks.get('state', {}), set(allowed_hooks))):
        kept = dict(old)
        kept.update({key: value for key, value in new.items() if value != old.get(key) and key in allowed})
        if kept:
            permitted[name] = kept
    return permitted


def _running_session_approvals(config_path: Path, manifest: dict, allowed_projects: set[str]) -> dict:
    """Approval tables to carry when config.toml differs from the rendered baseline only by permitted approvals."""
    baseline = manifest.get('config_baseline')
    if not isinstance(baseline, str):
        return {}
    try:
        current = config_path.read_bytes()
        if _without_approvals(baseline.encode()) != _without_approvals(current):
            return {}
        permitted = _permitted_approvals(tomllib.loads(baseline), tomllib.loads(current.decode()),
                                         allowed_projects, manifest.get('managed_hook_keys', []))
    except (OSError, ValueError):
        return {}
    approvals = {}
    if 'projects' in permitted:
        approvals['projects'] = permitted['projects']
    if 'state' in permitted:
        approvals['hooks'] = {'state': permitted['state']}
    return approvals


def record_approvals(runtime: Path, baseline=None, cwd: Path | None = None,
                     extra_projects: set[str] = frozenset()) -> None:
    """Bless managed hook approvals; cwd (its git roots) and extra_projects also permit folder trust."""
    try:
        if baseline is None:
            manifest_bytes = (runtime / MANIFEST).read_bytes()
            stored = json.loads(manifest_bytes).get('config_baseline')
            if not isinstance(stored, str):
                return
            baseline = (stored.encode(), manifest_bytes)
        allowed_projects = _allowed_projects(cwd) | set(extra_projects)
        before, manifest_bytes = baseline
        fd = os.open(runtime / '.spellbook.lock', os.O_WRONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (runtime / 'config.toml').is_symlink() or (runtime / MANIFEST).is_symlink():
                return
            if (runtime / MANIFEST).read_bytes() != manifest_bytes:
                return
            manifest = json.loads(manifest_bytes)
            if manifest.get('config_sha256') != hashlib.sha256(before).hexdigest():
                return
            after = (runtime / 'config.toml').read_bytes()
            if after != before and _without_approvals(before) == _without_approvals(after):
                old = tomllib.loads(before.decode())
                new = tomllib.loads(after.decode())
                for key, value in new.get('projects', {}).items():
                    if value != old.get('projects', {}).get(key) and key not in allowed_projects:
                        return
                allowed_hooks = manifest.get('managed_hook_keys', [])
                for key, value in new.get('hooks', {}).get('state', {}).items():
                    if value != old.get('hooks', {}).get('state', {}).get(key) and key not in allowed_hooks:
                        return
                manifest['config_sha256'] = hashlib.sha256(after).hexdigest()
                manifest['config_baseline'] = after.decode()
                _write(runtime / MANIFEST, manifest)
    except (OSError, ValueError):
        # A damaged or concurrently replaced runtime must lose trust on render.
        return
