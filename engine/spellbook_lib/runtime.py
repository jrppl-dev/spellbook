"""Marked account homes and account-local Codex credential recovery."""
import fcntl
from contextlib import contextmanager
import os
from pathlib import Path

from .profile import NAME

ACCOUNT_MARKER = '.spellbook-account'


def account_name(name: str) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f'invalid account name {name!r}')
    return name


def is_account(directory: Path) -> bool:
    marker = directory / ACCOUNT_MARKER
    return directory.is_dir() and not directory.is_symlink() and marker.is_file() and not marker.is_symlink()


def validate_selection(root: Path, global_root: Path, account: str, harness: str) -> None:
    from .trust import read_trusted
    account_name(account)
    if not isinstance(harness, str) or not NAME.fullmatch(harness):
        raise ValueError(f'invalid profile name {harness!r}')
    roots = {root, global_root, *(project / '.spellbook' for project in read_trusted(global_root))}
    harnesses = {path.stem for base in roots for folder in ('profiles', 'local/profiles')
                 for path in (base / folder).glob('*.toml')}
    if account == harness or account in harnesses:
        raise ValueError(f'account {account!r} conflicts with a harness name; choose a different account')
    for base in roots:
        for tool in ('claude', 'codex'):
            if is_account(base / 'runtime' / tool / harness):
                raise ValueError(f'harness {harness!r} conflicts with an account name; choose a different harness')


def runtime_path(root: Path, tool: str, account: str, harness: str, *, global_root=None) -> Path:
    validate_selection(root, global_root or root, account, harness)
    return root / 'runtime' / tool / account / harness


def require_account(directory: Path) -> None:
    if not is_account(directory):
        raise ValueError(f'{directory}: unmarked runtime folder; remove or move it by hand before retrying')


def prepare_account(root: Path, tool: str, account: str, harness: str) -> Path:
    from .render import _prepare_runtime, _runtime_paths
    runtime = runtime_path(root, tool, account, harness)
    _prepare_runtime(root, runtime)
    directory = root / 'runtime' / tool
    directory.mkdir(parents=True, exist_ok=True)
    with account_lock(directory):
        legacy = directory / harness
        if legacy.exists() or legacy.is_symlink():
            raise ValueError(f'{legacy}: old-layout runtime folder; remove or move it by hand before retrying')
        _runtime_paths(runtime, root)
        if runtime.parent.exists():
            require_account(runtime.parent)
        else:
            runtime.parent.mkdir()
            (runtime.parent / ACCOUNT_MARKER).touch(exist_ok=False)
        runtime.mkdir(exist_ok=True)
        if tool == 'codex':
            share_codex_login(runtime)
    return runtime


def share_codex_login(runtime: Path) -> None:
    require_account(runtime.parent)
    shared = runtime.parent / 'auth.json'
    login = runtime / 'auth.json'
    if shared.is_symlink() or (shared.exists() and not shared.is_file()):
        raise ValueError(f'{shared}: shared login must be a regular file')
    if login.is_symlink():
        if os.readlink(login) != '../auth.json':
            raise ValueError(f'{login}: unexpected login symlink')
        return
    if login.exists():
        if not login.is_file():
            raise ValueError(f'{login}: login must be a regular file')
        if not shared.exists() or login.stat().st_mtime_ns > shared.stat().st_mtime_ns:
            os.replace(login, shared)
        else:
            login.unlink()
    login.symlink_to('../auth.json')


@contextmanager
def account_lock(directory: Path):
    fd = os.open(directory / '.accounts.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def recover_codex_login(runtime: Path) -> None:
    from .render import _runtime_paths
    _runtime_paths(runtime, runtime.parents[3])
    with account_lock(runtime.parent.parent):
        _runtime_paths(runtime, runtime.parents[3])
        share_codex_login(runtime)
