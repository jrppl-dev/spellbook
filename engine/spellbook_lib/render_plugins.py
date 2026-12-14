"""Translate offline catalog descriptors into Claude's native plugin settings.

Schema: https://code.claude.com/docs/en/settings-reference#extraknownmarketplaces
and #enabledplugins. Git marketplaces are trusted descriptors: no fetch at render time.
"""
from __future__ import annotations

import json
import os
import pwd
import tomllib
from pathlib import Path

from .profile import NAME
from .resolve import Resolved

PROJECT_PLUGIN_HOOKS_ALLOWED = True
PREPARE_ENV_PASSTHROUGH = frozenset({'LANG', 'TMPDIR'})
PREPARE_PATH_EXTRAS = '/opt/homebrew/bin:/usr/local/bin'
PREPARE_PATH_FALLBACK = '/usr/bin:/bin:/usr/sbin:/sbin'


def _system_path() -> str:
    try:
        value = os.confstr('CS_PATH')
    except (AttributeError, ValueError, OSError):
        value = None
    return value if value else PREPARE_PATH_FALLBACK


def _prepare_path(base: str, extras: str = PREPARE_PATH_EXTRAS) -> str:
    """Join fixed path constants, dropping empty and relative entries."""
    return ':'.join(entry for entry in f'{base}:{extras}'.split(':')
                    if entry and entry != '.' and entry.startswith('/'))


PREPARE_PATH = _prepare_path(_system_path())


def _project_metadata(metadata: dict, descriptor: Path, origin: Path) -> None:
    if PROJECT_PLUGIN_HOOKS_ALLOWED:
        return
    # Entry fields may act as the manifest or augment plugin.json. Reject
    # executable declarations at either origin, regardless of strict mode.
    forbidden = {'hooks', 'mcpServers', 'lspServers', 'workflows', 'monitors', 'headersHelper'}
    fields = forbidden.intersection(metadata)
    experimental = metadata.get('experimental', {})
    if isinstance(experimental, dict) and 'monitors' in experimental:
        fields.add('experimental.monitors')
    if fields:
        raise ValueError(f'{descriptor}: project plugin code is disabled: {origin}: {sorted(fields)}')


def _project_tree(root: Path, descriptor: Path, boundary: Path) -> None:
    pending = [root]
    visited = set()
    while pending:
        path = pending.pop()
        canonical = path.resolve()
        if not canonical.is_relative_to(boundary):
            raise ValueError(f'{descriptor}: plugin content {path} escapes trusted project')
        if not PROJECT_PLUGIN_HOOKS_ALLOWED:
            if path.name in ('hooks', '.mcp.json', '.lsp.json', 'workflows', 'monitors'):
                raise ValueError(f'{descriptor}: project plugin code is disabled: {path}')
            if path.name == 'plugin.json' and path.parent.name == '.claude-plugin':
                manifest = json.loads(path.read_text())
                _project_metadata(manifest, descriptor, path)
        if canonical in visited:
            continue
        visited.add(canonical)
        if path.is_dir():
            pending.extend(path.iterdir())


def _marketplace_selection(name: str, data: dict) -> tuple[str, list[str]]:
    """The descriptor's marketplace and selected plugins; both default to the descriptor name."""
    marketplace = data.get('marketplace', name)
    plugins = data.get('plugins', [name])
    if not isinstance(marketplace, str) or not NAME.fullmatch(marketplace):
        raise ValueError('marketplace must be a catalog name')
    if (not isinstance(plugins, list) or not plugins or
            not all(isinstance(item, str) and NAME.fullmatch(item) for item in plugins)):
        raise ValueError('plugins must be a nonempty list of plugin names')
    return marketplace, plugins


def _manifest_entries(manifest: dict, marketplace: str) -> list[dict]:
    if manifest.get('name') != marketplace:
        raise ValueError('marketplace name does not match marketplace.json')
    entries = manifest.get('plugins')
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError('marketplace.json requires a plugins list')
    return entries


def claude_plugin_settings(resolved: Resolved, staged: dict[str, str]) -> dict:
    marketplaces, enabled = {}, {}
    for name, text in staged.items():
        descriptor = resolved.pieces['plugins'][name]
        try:
            marketplace, plugins = _marketplace_selection(name, tomllib.loads(descriptor.read_text()))
            source = tomllib.loads(text)['source']
            if 'git' in source:
                native = {'source': 'git', 'url': source['git']}
            else:
                root = Path(source['path'])
                manifest = json.loads((root / '.claude-plugin/marketplace.json').read_text())
                entries = _manifest_entries(manifest, marketplace)
                available = {entry.get('name') for entry in entries}
                if not set(plugins).issubset(available):
                    raise ValueError('selected plugins are missing from marketplace.json')
                if name in resolved.project_plugins:
                    boundary = resolved.active.root.resolve().parent
                    _project_tree(root, descriptor, boundary)
                    for entry in entries:
                        if entry.get('name') in plugins:
                            _project_metadata(entry, descriptor, root / '.claude-plugin/marketplace.json')
                        location = entry.get('source')
                        if (not isinstance(location, str) or
                                not (root / location).resolve().is_relative_to(boundary)):
                            raise ValueError('project marketplace plugin sources must stay inside trusted project')
                        _project_tree(root / location, descriptor, boundary)
                native = {'source': 'directory', 'path': str(root)}
            value = {'source': native}
            if marketplace in marketplaces and marketplaces[marketplace] != value:
                raise ValueError(f'conflicting sources for marketplace {marketplace}')
            marketplaces[marketplace] = value
            enabled.update({f'{plugin}@{marketplace}': True for plugin in plugins})
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise ValueError(f'{descriptor}: invalid plugin marketplace ({error})') from error
    if not marketplaces:
        return {}
    return {'extraKnownMarketplaces': marketplaces, 'enabledPlugins': enabled}


def codex_plugin_config(resolved: Resolved, staged: dict[str, str]) -> dict:
    """Codex config.toml marketplaces and plugin switches for the selected descriptors.

    Only global path sources with a Codex manifest qualify: Codex has no equivalent of the project plugin
    content checks, and render never fetches git. Selected plugins the Codex manifest does not list are
    Claude-only and are left out; Claude instead rejects them.
    """
    marketplaces, enabled = {}, {}
    for name, text in staged.items():
        if name in resolved.project_plugins:
            continue
        descriptor = resolved.pieces['plugins'][name]
        try:
            source = tomllib.loads(text)['source']
            if 'path' not in source:
                continue
            root = Path(source['path'])
            manifest_path = root / '.agents/plugins/marketplace.json'
            if not manifest_path.is_file():
                continue
            marketplace, plugins = _marketplace_selection(name, tomllib.loads(descriptor.read_text()))
            available = {entry.get('name') for entry in _manifest_entries(json.loads(manifest_path.read_text()), marketplace)}
            selected = [plugin for plugin in plugins if plugin in available]
            if not selected:
                continue
            value = {'source_type': 'local', 'source': str(root)}
            if marketplace in marketplaces and marketplaces[marketplace] != value:
                raise ValueError(f'conflicting sources for marketplace {marketplace}')
            marketplaces[marketplace] = value
            enabled.update({f'{plugin}@{marketplace}': {'enabled': True} for plugin in selected})
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise ValueError(f'{descriptor}: invalid Codex plugin marketplace ({error})') from error
    if not marketplaces:
        return {}
    return {'marketplaces': marketplaces, 'plugins': enabled}


def ensure_plugins_installed(runtime: Path, *, resolved: Resolved | None = None, runner=None) -> None:
    """Install enabled Claude plugins through the binary, never shell wrappers."""
    import os
    import shutil
    import subprocess
    import sys

    runner = subprocess.run if runner is None else runner
    settings = json.loads((runtime / 'settings.json').read_text())
    registry = runtime / 'plugins/installed_plugins.json'
    installed = json.loads(registry.read_text()).get('plugins', {}) if registry.exists() else {}
    known_path = runtime / 'plugins/known_marketplaces.json'
    known = json.loads(known_path.read_text()) if known_path.exists() else {}
    marketplaces = settings.get('extraKnownMarketplaces', {})
    enabled = [name for name, enabled in settings.get('enabledPlugins', {}).items() if enabled]
    for name in enabled:
        marketplace = name.rsplit('@', 1)[-1]
        if marketplace in known and (not isinstance(known[marketplace], dict) or
                known[marketplace].get('source') != marketplaces.get(marketplace, {}).get('source')):
            raise ValueError(f'plugin marketplace {marketplace}: source mismatch in {known_path}; '
                             'refusing installation or launch')

    def valid_install(entry):
        return (isinstance(entry, list) and bool(entry) and all(
            isinstance(item, dict) and isinstance(item.get('installPath'), str)
            and bool(item['installPath']) for item in entry))

    missing = [name for name in enabled if not valid_install(installed.get(name))]
    if not missing:
        return
    executable = shutil.which('claude')
    if executable is None:
        raise ValueError('plugin installation failed: claude is not on PATH')
    env = {**os.environ, 'CLAUDE_CONFIG_DIR': str(runtime)}
    project_ids = set()
    if resolved is not None:
        for name in resolved.project_plugins:
            descriptor = resolved.pieces['plugins'][name]
            try:
                marketplace, plugins = _marketplace_selection(name, tomllib.loads(descriptor.read_text()))
            except ValueError as error:
                raise ValueError(f'{descriptor}: invalid plugin marketplace ({error})') from error
            project_ids.update(f'{plugin}@{marketplace}' for plugin in plugins)

    def run(arguments):
        try:
            result = runner([executable, 'plugin', *arguments], env=env,
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except OSError as error:
            raise ValueError(f'plugin installation failed in {runtime}: {error}') from error
        if result.returncode:
            detail = result.stderr or result.stdout or f'exit {result.returncode}'
            raise ValueError(f'plugin {" ".join(arguments)} failed in {runtime}: {detail.strip()}')

    for plugin in missing:
        marketplace = plugin.rsplit('@', 1)[-1]
        if marketplace not in known:
            entry = settings.get('extraKnownMarketplaces', {}).get(marketplace)
            if entry is None:
                raise ValueError(f'plugin {plugin}: missing marketplace configuration')
            source = entry['source']
            location = source.get('url') if source['source'] == 'git' else source.get('path')
            if not location:
                raise ValueError(f'plugin {plugin}: unsupported marketplace source')
            run(['marketplace', 'add', location, '--scope', 'user'])
            known[marketplace] = entry
        run(['install', plugin, '--scope', 'user'])
        if plugin in project_ids:
            print(f'spellbook: installed project plugin {plugin} (trusted project code)', file=sys.stderr)


def _registered_submodule(global_root: Path, root: Path) -> bool:
    """Require registration, an index gitlink, and a clean checkout at its pin."""
    import os
    import subprocess

    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}

    def git(directory, *arguments):
        return subprocess.run(['git', '-C', str(directory), *arguments],
                              env=environment, check=True, capture_output=True, text=True).stdout

    relative = root.relative_to(global_root).as_posix()
    try:
        entries = git(global_root, 'config', '--file', '.gitmodules',
                      '--get-regexp', r'^submodule\..*\.path$').splitlines()
        if relative not in [line.split(None, 1)[1] for line in entries if len(line.split(None, 1)) == 2]:
            return False
        index = git(global_root, 'ls-files', '--stage', '-z', '--', relative)
    except (OSError, subprocess.CalledProcessError):
        return False
    pins = [entry.split()[1] for entry in index.split('\0')
            if entry.startswith('160000 ') and entry.split('\t', 1)[-1] == relative
            and entry.split('\t', 1)[0].endswith(' 0')]
    if len(pins) != 1:
        return False
    if not (root / '.git').exists():
        raise ValueError('spells submodule is not initialised; run git submodule update --init')
    try:
        clean = (git(root, '-c', 'core.fsmonitor=false', 'rev-parse', 'HEAD').strip() == pins[0]
                 and not git(root, '-c', 'core.fsmonitor=false', 'status', '--porcelain', '--untracked-files=no').strip())
    except (OSError, subprocess.CalledProcessError):
        clean = False
    if not clean:
        raise ValueError('spells submodule is not at its pinned commit; run git submodule update')
    return True


def plugin_prepare_command(resolved: Resolved, name: str, descriptor: Path, data: dict):
    """Validate owner-local preparation and return its source and canonical argv."""
    if data.get('name') != name:
        raise ValueError(f'{descriptor}: plugin requires matching name {name!r}')
    if 'prepare' not in data:
        return None
    origin = resolved.plugin_origins.get(name)
    store = resolved.global_root / 'local/plugins'
    catalog = resolved.global_root / 'catalog/plugins'
    catalog_prepare = origin == (resolved.global_root, 'catalog')
    if catalog_prepare:
        store = catalog
    if (origin not in ((resolved.global_root, 'local'), (resolved.global_root, 'catalog'))
            or descriptor.resolve().parent != store):
        raise ValueError(f'{descriptor}: prepare is allowed only in global local/plugins or registered catalog submodules')
    argv = data['prepare']
    if (not isinstance(argv, list) or not argv or
            not all(isinstance(arg, str) and arg and '\0' not in arg for arg in argv)):
        raise ValueError(f'{descriptor}: prepare must be a nonempty argv list of strings')
    source = data.get('source', {})
    if not isinstance(source, dict) or set(source) != {'path'} or not isinstance(source['path'], str):
        raise ValueError(f'{descriptor}: prepare requires a path source')
    root = (descriptor.parent / source['path']).resolve()
    if not root.is_relative_to(store):
        raise ValueError(f'{descriptor}: prepare source must stay inside global {store.relative_to(resolved.global_root)}')
    if catalog_prepare and ((descriptor.parent / source['path']).absolute() != root
                            or not _registered_submodule(resolved.global_root, root)):
        raise ValueError(f'{descriptor}: prepare requires a registered catalog submodule')
    executable = (root / argv[0]).resolve()
    if Path(argv[0]).is_absolute() or not executable.is_relative_to(root):
        raise ValueError(f'{descriptor}: prepare executable must stay inside plugin source {root}')
    if not executable.is_file():
        raise ValueError(f'{descriptor}: prepare executable does not exist: {executable}')
    return root, [str(executable), *argv[1:]]


def prepare_environment(environment) -> dict:
    """Build a prepare env the caller cannot redirect via PATH or HOME.

    Identity comes from the real account (same getpwuid pattern as the pre-push
    policy reader). PATH is a fixed constant. LANG, LC_* and TMPDIR pass through;
    SKILLS_ROOT, GIT_*, PYTHON*, DYLD_*, tool-homes and *_BIN stay dropped."""
    account = pwd.getpwuid(os.getuid())
    prepared = {
        'HOME': account.pw_dir,
        'USER': account.pw_name,
        'LOGNAME': account.pw_name,
        'PATH': PREPARE_PATH,
    }
    prepared.update({key: value for key, value in environment.items()
                     if key in PREPARE_ENV_PASSTHROUGH or key.startswith('LC_')})
    return prepared


def prepare_plugins(resolved: Resolved, *, runner=None) -> None:
    """Run owner-local builders before rendering and checking installation state."""
    import subprocess

    runner = subprocess.run if runner is None else runner
    commands = []
    for name, descriptor in resolved.pieces['plugins'].items():
        command = plugin_prepare_command(resolved, name, descriptor, tomllib.loads(descriptor.read_text()))
        if command is not None:
            commands.append((descriptor, command))
    for descriptor, (source, argv) in commands:
        try:
            result = runner(argv, cwd=source, env=prepare_environment(os.environ), timeout=120,
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError(f'{descriptor}: plugin prepare failed: {error}') from error
        if result.returncode:
            detail = result.stderr or result.stdout or f'exit {result.returncode}'
            raise ValueError(f'{descriptor}: plugin prepare failed: {detail.strip()}')
