#!/usr/bin/env python3
"""Protect installed harness sources and agent control files from model edits.

See the [guards threat model](../../../docs/guards-threat-model.md) for coverage and accepted limits.
"""
import json
import os
import sys
from pathlib import Path

SOURCE_DIRS = {'engine', 'catalog', 'profiles', 'local'}


def folded(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def installed_roots() -> tuple[Path, ...]:
    global_root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(global_root / 'engine'))
    from spellbook_lib.trust import read_trusted
    return (global_root, *((project / '.spellbook').resolve() for project in read_trusted(global_root)))


def fixed_files(cwd: Path, target: Path) -> tuple[Path, ...]:
    home = Path.home()
    files = [home / '.gitconfig', home / '.config/git/config',
             home / '.claude/settings.json', home / '.claude/settings.local.json']
    if os.environ.get('GIT_CONFIG_GLOBAL'):
        files.append(Path(os.environ['GIT_CONFIG_GLOBAL']).expanduser().absolute())
    if os.environ.get('CLAUDE_CONFIG_DIR'):
        files.append(Path(os.environ['CLAUDE_CONFIG_DIR']).expanduser().absolute() / 'settings.json')
    if os.environ.get('CODEX_HOME'):
        codex_home = Path(os.environ['CODEX_HOME']).expanduser().absolute()
        files.extend(codex_home / name for name in ('config.toml', 'hooks.json', 'auth.json', 'AGENTS.md', 'rules'))
    for parent in {cwd, *cwd.parents, target.parent, *target.parent.parents}:
        pointer = parent / '.git'
        if pointer.exists():
            files.append(parent / '.github/workflows/secret-scan.yml')
        if pointer.is_file():
            files.append(pointer)
            content = pointer.read_text().strip()
            if not content.startswith('gitdir: '):
                raise ValueError('invalid gitdir pointer')
            gitdir = Path(content.removeprefix('gitdir: '))
            if not gitdir.is_absolute():
                gitdir = pointer.parent / gitdir
            files.append(gitdir.resolve() / 'commondir')
    return tuple(files)


def codex_control(parts: tuple[str, ...]) -> bool:
    return parts in (('config.toml',), ('hooks.json',), ('auth.json',), ('agents.md',)) or parts[:1] == ('rules',)


def runtime_control(parts: tuple[str, ...]) -> bool:
    if len(parts) < 4 or parts[0] != 'runtime':
        return False
    if len(parts) == 4 and parts[-1] == '.spellbook-account':
        return True
    if len(parts) >= 3 and parts[-1] in {'settings.json', 'config.toml'}:
        return True
    if (parts[1] == 'claude' and len(parts) in (5, 6) and parts[-2] == 'plugins'
            and parts[-1] in {'known_marketplaces.json', 'installed_plugins.json'}):
        return True
    return parts[1] == 'codex' and (codex_control(parts[3:]) or codex_control(parts[4:]))


def protected(path: Path, roots: tuple[Path, ...], files: tuple[Path, ...]) -> bool:
    parts = folded(path)
    if any(parts == folded(file) or parts == folded(file.resolve()) for file in files):
        return True
    for file in files:
        if file.name.casefold() == 'rules' and any(
                parts[:len(prefix)] == prefix for prefix in (folded(file), folded(file.resolve()))):
            return True
    for i, part in enumerate(parts):
        tail = parts[i + 1:]
        # Protect directory entries too: copying or moving a directory can replace the scan.
        if part == '.github' and tail in ((), ('workflows',), ('workflows', 'secret-scan.yml')):
            return True
        if part == '.claude' and tail in (('settings.json',), ('settings.local.json',)):
            return True
        if part == '.codex' and codex_control(tail):
            return True
        if part == '.git' or part.endswith('.git'):
            if not tail:
                return True
            if tail in (('config',), ('config.worktree',)) or tail[:1] in (('hooks',), ('info',)):
                return True
            if len(tail) == 3 and tail[0] == 'worktrees' and tail[2] in {'config', 'config.worktree', 'commondir'}:
                return True
        if part == '.spellbook':
            if tail[:1] and tail[0] in SOURCE_DIRS:
                return True
            if runtime_control(tail):
                return True
    git_config = folded(Path.home() / '.config/git')
    if parts[:len(git_config)] == git_config:
        return True
    for root in roots:
        prefix = folded(root)
        if parts[:len(prefix)] != prefix:
            continue
        tail = parts[len(prefix):]
        if tail and tail[0] in SOURCE_DIRS:
            return True
        if runtime_control(tail):
            return True
    return False


def identity(path: Path):
    try:
        stat = path.stat()
        return stat.st_dev, stat.st_ino
    except (FileNotFoundError, NotADirectoryError):
        return None


def protected_alias(path: Path, cwd: Path, roots: tuple[Path, ...], files: tuple[Path, ...],
                    directories: tuple[Path, ...] = ()) -> bool:
    target = identity(path)
    if target is None:
        return False
    candidates = list(files)
    for parent in (cwd, *cwd.parents, path.parent, *path.parent.parents):
        candidates.extend(parent / name for name in ('.git/config', '.git/config.worktree',
                                                     '.claude/settings.json', '.claude/settings.local.json'))
    if any(identity(candidate) == target for candidate in candidates):
        return True
    # Hard links can have unrelated names; walk relevant trees only for multiply linked files.
    if path.stat().st_nlink < 2:
        return False
    directory_prefixes = {folded(candidate) for directory in directories
                          for candidate in (directory, directory.resolve())}
    visited = set()
    for root in (*roots, cwd, *directories):
        for directory, dirs, names in os.walk(root, followlinks=True, onerror=raise_walk_error):
            directory = Path(directory)
            inode = identity(directory)
            if inode in visited:
                dirs[:] = []
                continue
            visited.add(inode)
            for name in names:
                candidate = directory / name
                in_control_directory = any(
                    folded(candidate)[:len(prefix)] == prefix
                    for prefix in directory_prefixes)
                if (protected(candidate, roots, files) or in_control_directory) and identity(candidate) == target:
                    return True
    return False


def raise_walk_error(error):
    raise error


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        data = payload['tool_input']
        raw = data.get('file_path') or data.get('notebook_path')
        if not isinstance(raw, str) or not raw:
            raise ValueError('write payload needs a path')
        cwd = Path(payload.get('cwd') or os.getcwd()).resolve()
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = cwd / path
        roots, files = installed_roots(), fixed_files(cwd, path)
        if (protected(path.absolute(), roots, files) or protected(path.resolve(), roots, files)
                or protected_alias(path, cwd, roots, files)):
            print('write-guard: protected Git or harness control file; write blocked', file=sys.stderr)
            return 2
        return 0
    except Exception:
        print('write-guard: invalid input or guard fault; write blocked', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
