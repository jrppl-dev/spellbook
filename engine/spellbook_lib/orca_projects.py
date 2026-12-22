"""Per-repository Spellbook profile selections for Orca agent launches."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import urlsplit, urlunsplit

from . import owner
from .profile import NAME
from .storage import write_text

STORE = Path('local/orca-projects')
_SCP_REMOTE = re.compile(r'^(?:[^/@:]+@)?(?P<host>\[[^]]+\]|[^/:]+):(?P<path>.+)$')
_WINDOWS_PATH = re.compile(r'^[a-zA-Z]:[\\/]')


class NotARepository(ValueError):
    """The path is outside every Git repository, as opposed to Git failing to answer."""


@dataclass(frozen=True)
class ProjectMatch:
    kind: str
    key: str
    account: str
    harness: str


@dataclass(frozen=True)
class RepositoryMapping:
    key: str
    match: ProjectMatch | None


def _directory(path: Path) -> Path:
    value = path.expanduser().resolve()
    return value.parent if value.is_file() else value


def normalize_remote_url(remote: str, *, base: Path | None = None) -> str | None:
    """Normalize common Git remote forms without retaining userinfo or query secrets."""
    remote = remote.strip()
    if not remote:
        return None

    parsed = urlsplit(remote)
    if not parsed.scheme and not parsed.netloc:
        scp = None if _WINDOWS_PATH.match(remote) else _SCP_REMOTE.fullmatch(remote)
        if scp:
            host = scp.group('host').strip('[]').lower()
            path = '/' + scp.group('path').split('?', 1)[0].split('#', 1)[0].lstrip('/')
            return urlunsplit(('ssh', host, _strip_git_suffix(path), '', ''))
        if remote.startswith('/') or remote.startswith(('./', '../')) or base is not None:
            local = Path(remote).expanduser()
            if not local.is_absolute():
                local = (base or Path.cwd()) / local
            return _strip_file_url(local.resolve().as_uri())
        return None

    scheme = parsed.scheme.lower()
    if scheme == 'file':
        host = (parsed.hostname or '').lower()
        return _strip_file_url(urlunsplit(('file', host, _strip_git_suffix(parsed.path), '', '')))
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower()
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    if port is not None and not (scheme == 'https' and port == 443) and not (scheme == 'http' and port == 80):
        host = f'{host}:{port}'
    path = _strip_git_suffix(parsed.path)
    return urlunsplit((scheme, host, path, '', ''))


def _strip_git_suffix(path: str) -> str:
    path = path.rstrip('/')
    return path[:-4] if path.lower().endswith('.git') else path


def _strip_file_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit(('file', parsed.netloc.lower(), _strip_git_suffix(parsed.path), '', ''))


def _git(directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    for key in ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM'):
        if key in os.environ:
            environment[key] = os.environ[key]
    environment['GIT_TERMINAL_PROMPT'] = '0'
    # project_key tells "not a git repository" apart by message text, so it must stay untranslated.
    environment['LC_ALL'] = 'C'
    environment.pop('LANGUAGE', None)
    try:
        return subprocess.run(['git', '-C', str(directory), *arguments], env=environment,
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'{directory}: cannot identify Git repository ({type(error).__name__})') from error


def project_key(path: Path | str) -> str:
    """Return the origin identity of the main repository for a worktree or nested path."""
    directory = _directory(Path(path))
    common = _git(directory, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if common.returncode:
        error = NotARepository if 'not a git repository' in common.stderr.lower() else ValueError
        raise error(f'{directory}: not inside a Git repository')
    common_dir = Path(common.stdout.strip()).resolve()

    # The first listed worktree is the main checkout, including for a linked worktree.
    listed = _git(directory, 'worktree', 'list', '--porcelain')
    main_repo = next((Path(line[len('worktree '):]).resolve()
                      for line in listed.stdout.splitlines() if line.startswith('worktree ')), None)
    if main_repo is None:
        bare = _git(directory, 'rev-parse', '--is-bare-repository')
        top = _git(directory, 'rev-parse', '--show-toplevel')
        if bare.returncode == 0 and bare.stdout.strip() == 'true':
            main_repo = common_dir
        elif top.returncode == 0:
            main_repo = Path(top.stdout.strip()).resolve()
        else:
            main_repo = common_dir.parent if common_dir.name == '.git' else directory

    origin = _git(main_repo, 'remote', 'get-url', 'origin')
    if origin.returncode == 0:
        normalized = normalize_remote_url(origin.stdout.splitlines()[0], base=main_repo)
        if normalized:
            return normalized
    return f'path:{main_repo.resolve()}'


def normalize_group_key(prefix: str) -> str:
    """Normalize a group prefix and return its stored ``/*`` key."""
    value = prefix.strip()
    if value == '*':
        raise ValueError('group prefix must name a host or absolute path')
    if value.endswith('/*'):
        value = value[:-2]
    if not value or '*' in value:
        raise ValueError('group wildcard must appear only at the end as /*')

    if value.startswith('path:'):
        path = value[len('path:'):]
        if not Path(path).is_absolute():
            raise ValueError('path group prefix must be absolute')
        normalized = Path(path).resolve()
        if normalized == Path(normalized.anchor):
            raise ValueError('path group prefix must be below the filesystem root')
        return f'path:{normalized.as_posix()}/*'

    if value.startswith('/'):
        raise ValueError('remote group prefix must include a host segment')
    if _SCP_REMOTE.fullmatch(value):
        remote = normalize_remote_url(value)
        parsed = urlsplit(remote or '')
    elif '://' in value:
        parsed = urlsplit(value)
    else:
        parsed = urlsplit(f'//{value}')
    try:
        host = parsed.hostname
        _ = parsed.port
    except ValueError as error:
        raise ValueError('invalid remote group prefix') from error
    if not host or parsed.query or parsed.fragment:
        raise ValueError('remote group prefix must include a host and contain no query or fragment')
    path = _strip_git_suffix(parsed.path)
    if any(segment in ('.', '..') for segment in path.split('/')):
        raise ValueError('remote group prefix cannot contain dot path segments')
    host_path = host.lower() + path
    return f'{host_path}/*'


def _remote_host_path(key: str) -> str | None:
    parsed = urlsplit(key)
    if not parsed.scheme or not parsed.netloc or not parsed.hostname:
        return None
    return parsed.hostname.lower() + _strip_git_suffix(parsed.path)


def _group_matches(group_key: str, project_key: str) -> bool:
    prefix = group_key[:-2]
    if prefix.startswith('path:'):
        if not project_key.startswith('path:'):
            return False
        candidate = project_key[len('path:'):]
        prefix_path = prefix[len('path:'):].rstrip('/')
    else:
        candidate = _remote_host_path(project_key) or ''
        prefix_path = prefix
    return (len(candidate) > len(prefix_path) + 1 and
            candidate.startswith(prefix_path) and candidate[len(prefix_path)] == '/')


def select_project_mapping(project_key_value: str,
                           projects: dict[str, tuple[str, str]]) -> ProjectMatch | None:
    """Select an exact override before the most specific matching group."""
    if project_key_value in projects:
        return ProjectMatch('exact', project_key_value, *projects[project_key_value])
    matches = [key for key in projects if key.endswith('/*') and _group_matches(key, project_key_value)]
    if not matches:
        return None
    key = max(matches, key=lambda value: len(value[:-2]))
    return ProjectMatch('group', key, *projects[key])


def read_projects(root: Path) -> dict[str, tuple[str, str]]:
    """Read and validate the unversioned repository-to-account/profile map."""
    path = root / STORE
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return {}
    projects: dict[str, tuple[str, str]] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        try:
            words = shlex.split(line)
            if len(words) != 3 or not words[0] or not all(NAME.fullmatch(word) for word in words[1:]):
                raise ValueError('expected <project-key> <account> <harness>')
            key, account_name, harness = words
            if '*' in key:
                if not key.endswith('/*'):
                    raise ValueError('group wildcard must end in /*')
                key = normalize_group_key(key)
            if key in projects:
                raise ValueError(f'duplicate project key {key!r}')
            projects[key] = (account_name, harness)
        except ValueError as error:
            raise ValueError(f'{path}:{number}: {error}') from error
    return projects


def list_projects(root: Path) -> dict[str, tuple[str, str]]:
    return read_projects(root.resolve())


def set_project(root: Path, path: Path | str, harness: str, account_name: str = 'personal') -> str:
    owner.confirm_owner_change(root)
    root = root.resolve()
    directory = _directory(Path(path))
    key = project_key(directory)
    _validate_names(account_name, harness)
    from .resolve import resolve
    active = resolve(directory, root, Path.home())
    _validate_selection(active, root, account_name, harness)
    projects = read_projects(root)
    projects[key] = (account_name, harness)
    _write_projects(root, projects)
    return key


def _validate_names(account_name: str, harness: str) -> None:
    if not isinstance(account_name, str) or not NAME.fullmatch(account_name):
        raise ValueError(f'invalid account name {account_name!r}')
    if not isinstance(harness, str) or not NAME.fullmatch(harness):
        raise ValueError(f'invalid profile name {harness!r}')


def _validate_selection(active, root: Path, account_name: str, harness: str) -> None:
    from .resolve import resolve_profile
    from .runtime import validate_selection

    validate_selection(active.root, root, account_name, harness)
    resolve_profile(active, harness, root)


def set_group(root: Path, prefix: str, harness: str, account_name: str = 'personal') -> str:
    owner.confirm_owner_change(root)
    root = root.resolve()
    key = normalize_group_key(prefix)
    _validate_names(account_name, harness)

    from .resolve import Active

    _validate_selection(Active(root, 'global'), root, account_name, harness)
    projects = read_projects(root)
    projects[key] = (account_name, harness)
    _write_projects(root, projects)
    return key


def unset_project(root: Path, path: Path | str) -> str:
    owner.confirm_owner_change(root)
    root = root.resolve()
    key = project_key(path)
    projects = read_projects(root)
    if key in projects:
        del projects[key]
        _write_projects(root, projects)
    return key


def unset_group(root: Path, prefix: str) -> str:
    owner.confirm_owner_change(root)
    root = root.resolve()
    key = normalize_group_key(prefix)
    projects = read_projects(root)
    if key in projects:
        del projects[key]
        _write_projects(root, projects)
    return key


def _write_projects(root: Path, projects: dict[str, tuple[str, str]]) -> None:
    lines = [f'{shlex.quote(key)} {account_name} {harness}\n'
             for key, (account_name, harness) in sorted(projects.items())]
    write_text(root / STORE, ''.join(lines))


def repository_mapping(root: Path, path: Path | str) -> RepositoryMapping:
    key = project_key(_directory(Path(path)))
    return RepositoryMapping(key, select_project_mapping(key, read_projects(root)))


def repository_selection(root: Path, path: Path | str) -> ProjectMatch | None:
    """Return the repository mapping for a launch folder, skipping Git when nothing is mapped."""
    if not read_projects(root):
        return None
    try:
        return repository_mapping(root, path).match
    except NotARepository:
        return None


def resolve_project(root: Path, path: Path | str) -> dict:
    """Resolve a mapping to rendered runtimes; an unmapped repository has no override."""
    from .folder_trust import prepare as share_folder_trust
    from .resolve import resolve, resolve_profile
    from .render import render
    from .runtime import validate_selection
    from .skills import link_skills

    root = root.resolve()
    directory = _directory(Path(path))
    mapping = repository_mapping(root, directory)
    match = mapping.match
    if match is None:
        return {'key': mapping.key, 'mapped': False, 'account': None, 'harness': None,
                'matched': None, 'matched_key': None, 'env': {}}

    active = resolve(directory, root, Path.home())
    validate_selection(active.root, root, match.account, match.harness)
    resolved = resolve_profile(active, match.harness, root)
    environment = {}
    for tool in resolved.profile.tools:
        runtime = render(resolved, tool, link_skills, account=match.account)
        share_folder_trust(root, tool, runtime)
        variable = 'CLAUDE_CONFIG_DIR' if tool == 'claude' else 'CODEX_HOME'
        environment[variable] = str(runtime)
    return {'key': mapping.key, 'mapped': True, 'account': match.account, 'harness': match.harness,
            'matched': match.kind, 'matched_key': match.key, 'env': environment}
