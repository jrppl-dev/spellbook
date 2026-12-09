"""Folder trust shared by every provider, account and harness of the global harness.

A provider's trust click is kept only for a folder a session was launched in; kept folders are
written into each runtime's own trust store, so one acceptance stops the question everywhere.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

STORE = 'state/folder-trust.json'


def launch_folders(cwd: Path | None) -> set[str]:
    """The launch folder, its git top level and, for a linked worktree, its main repository root."""
    if cwd is None:
        return set()
    cwd = cwd.resolve()
    folders = {str(cwd)}
    git = subprocess.Popen(['git', '-C', str(cwd), 'rev-parse', '--path-format=absolute',
                            '--show-toplevel', '--git-common-dir'],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    output, _ = git.communicate()
    if git.returncode == 0:
        toplevel, common = (Path(line).resolve() for line in output.splitlines())
        folders.add(str(toplevel))
        if common.name == '.git' and _linked_worktree(toplevel, common):
            # Codex saves a linked worktree's trust under its main repository root.
            folders.add(str(common.parent))
    return folders


def _linked_worktree(toplevel: Path, common: Path) -> bool:
    """The main repository lists this worktree; a cloned repo cannot name another folder as its root."""
    if common == (toplevel / '.git').resolve():
        return False  # Not a linked worktree: the top level is the repository root.
    for gitdir in (common / 'worktrees').glob('*/gitdir'):
        try:
            if Path(gitdir.read_text().strip()).resolve() == (toplevel / '.git').resolve():
                return True
        except OSError:
            continue
    return False


def _read(global_root: Path) -> dict[str, set[str]]:
    try:
        data = json.loads((global_root / STORE).read_text())
    except (FileNotFoundError, ValueError):
        data = {}  # A damaged store starts fresh instead of failing every launch.
    lists = {}
    for name in ('launched', 'trusted'):
        values = data.get(name) if isinstance(data, dict) else None
        lists[name] = {value for value in values if isinstance(value, str) and value.startswith('/')} \
            if isinstance(values, list) else set()
    return lists


def _atomic(path: Path, text: str, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.spellbook-')
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _update(global_root: Path, change) -> dict[str, set[str]]:
    """Apply change to the store under its lock; write only when something changed."""
    state = global_root / 'state'
    state.mkdir(parents=True, exist_ok=True)
    fd = os.open(state / '.folder-trust.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = _read(global_root)
        after = {name: set(values) for name, values in before.items()}
        change(after)
        if after != before:
            text = json.dumps({name: sorted(values) for name, values in after.items()}, indent=2) + '\n'
            _atomic(global_root / STORE, text, 0o600)
        return after


def trusted_folders(global_root: Path) -> set[str]:
    return _read(global_root)['trusted']


def permitted_folders(global_root: Path) -> set[str]:
    """Folders whose trust a runtime may keep: launched or already trusted."""
    lists = _read(global_root)
    return lists['launched'] | lists['trusted']


def _codex_accepted(runtime: Path) -> set[str]:
    path = runtime / 'config.toml'
    if not path.is_file() or path.is_symlink():
        return set()
    projects = tomllib.loads(path.read_text()).get('projects', {})
    if not isinstance(projects, dict):
        return set()
    return {key for key, value in projects.items()
            if isinstance(value, dict) and value.get('trust_level') == 'trusted'}


def _claude_accepted(runtime: Path) -> set[str]:
    path = runtime / '.claude.json'
    if not path.is_file() or path.is_symlink():
        return set()
    data = json.loads(path.read_text())
    projects = data.get('projects', {}) if isinstance(data, dict) else {}
    if not isinstance(projects, dict):
        return set()
    return {key for key, value in projects.items()
            if isinstance(value, dict) and value.get('hasTrustDialogAccepted') is True}


def _runtimes(global_root: Path, tool: str):
    for runtime in sorted((global_root / 'runtime' / tool).glob('*/*')):
        if runtime.is_dir() and not runtime.is_symlink():
            yield runtime


def collect(global_root: Path) -> tuple[set[str], set[str]]:
    """Add every launched folder that some runtime accepted to the shared trusted list.

    Returns the trusted list and the folders some Claude runtime accepted itself.
    """
    accepted = {'codex': set(), 'claude': set()}
    for tool, read in (('codex', _codex_accepted), ('claude', _claude_accepted)):
        for runtime in _runtimes(global_root, tool):
            try:
                accepted[tool] |= read(runtime)
            except (OSError, ValueError):
                continue  # A damaged runtime contributes nothing.

    def keep(lists):
        lists['trusted'] |= (accepted['codex'] | accepted['claude']) & lists['launched']
    return _update(global_root, keep)['trusted'], accepted['claude']


def _apply_codex(global_root: Path, runtime: Path, folders: set[str]) -> None:
    from .render import MANIFEST, _write
    from .render_codex import _text, _toml, record_approvals

    config_path, manifest_path = runtime / 'config.toml', runtime / MANIFEST
    if not config_path.is_file() or not manifest_path.is_file():
        return
    # Bless what a running or finished session saved for permitted folders and managed hooks.
    record_approvals(runtime, extra_projects=permitted_folders(global_root))
    fd = os.open(runtime / '.spellbook.lock', os.O_WRONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if config_path.is_symlink() or manifest_path.is_symlink():
            return
        manifest = json.loads(manifest_path.read_text())
        content = config_path.read_bytes()
        if manifest.get('config_sha256') != hashlib.sha256(content).hexdigest():
            return  # Unblessed changes: the next render decides what survives.
        config = tomllib.loads(content.decode())
        projects = config.setdefault('projects', {})
        if not isinstance(projects, dict):
            return
        missing = folders - set(projects)  # An explicit local entry, such as "untrusted", wins.
        if not missing:
            return
        for folder in sorted(missing):
            projects[folder] = {'trust_level': 'trusted'}
        text = _toml(config)
        tomllib.loads(text)
        _text(config_path, text)
        manifest['config_sha256'] = hashlib.sha256(text.encode()).hexdigest()
        manifest['config_baseline'] = text
        _write(manifest_path, manifest)


def _apply_claude(runtime: Path, folders: set[str]) -> None:
    path = runtime / '.claude.json'
    if not path.is_file() or path.is_symlink():
        return  # Claude creates it on its first start; that start asks once.
    seen = path.stat()
    data = json.loads(path.read_text())
    projects = data.setdefault('projects', {}) if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return
    changed = False
    for folder in sorted(folders):
        entry = projects.setdefault(folder, {})
        if isinstance(entry, dict) and entry.get('hasTrustDialogAccepted') is not True:
            entry['hasTrustDialogAccepted'] = True
            changed = True
    if not changed:
        return
    now = path.stat()
    if (now.st_mtime_ns, now.st_size, now.st_ino) != (seen.st_mtime_ns, seen.st_size, seen.st_ino):
        return  # A running Claude saved meanwhile; never overwrite its state. The next launch retries.
    _atomic(path, json.dumps(data, indent=2), now.st_mode & 0o777)


def prepare(global_root: Path, tool: str, runtime: Path, cwd: Path | None = None) -> None:
    """Record the launch folder, gather accepted trust and write it into runtime; never blocks a launch."""
    try:
        global_root = global_root.resolve()
        runtime = runtime.resolve()
        if not runtime.is_relative_to(global_root / 'runtime' / tool):
            return  # Project harnesses and Orca-managed homes keep their own trust.
        folders = launch_folders(cwd)
        if folders:
            _update(global_root, lambda lists: lists['launched'].update(folders))
        trusted, claude_accepted = collect(global_root)
        if tool == 'codex':
            _apply_codex(global_root, runtime, trusted)
        elif tool == 'claude':
            # Claude trust also covers subfolders; Codex trust covers one folder. Share a Codex
            # acceptance with Claude only for a repository root, which is where Codex records it.
            _apply_claude(runtime, {folder for folder in trusted
                                    if folder in claude_accepted or (Path(folder) / '.git').exists()})
    except Exception as error:  # noqa: BLE001 - sharing trust must never block a launch.
        print(f'spellbook: warning: folder trust not shared ({type(error).__name__}: {error})', file=sys.stderr)
