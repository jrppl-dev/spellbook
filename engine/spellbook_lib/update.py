"""Find spellbook releases on origin/main and install them once the owner agrees."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from .owner import confirm_owner_yes, owner_terminal, require_owner_terminal

RELEASE_BRANCH = 'main'
SPELLS = 'catalog/plugins/spells'
FETCH_INTERVAL_SECONDS = 3600
FETCH_TIMEOUT_SECONDS = 10
INSTALL_TIMEOUT_SECONDS = 120
LISTED_CHANGES = 15


@dataclass(frozen=True)
class Update:
    commit: str
    commits_behind: int


def _printable(text: str) -> str:
    """Commit subjects and Git errors come from the remote: drop terminal escape sequences."""
    return ''.join(char if char.isprintable() or char in '\n\t' else '?' for char in text)


def _git(root: Path, *arguments: str, timeout: int = FETCH_TIMEOUT_SECONDS) -> str:
    env = {name: value for name, value in os.environ.items()
           if name not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')}
    env['GIT_TERMINAL_PROMPT'] = '0'
    try:
        # Fetches get no terminal, so ssh cannot ask for a passphrase and outlive the timeout. Other commands keep
        # it: Git needs to receive Ctrl-C itself to remove its lock files.
        result = subprocess.run(['git', '-C', str(root), *arguments], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors='replace', timeout=timeout,
                                start_new_session=arguments[0] == 'fetch')
    except subprocess.TimeoutExpired:
        raise ValueError(f'git {arguments[0]} timed out after {timeout} seconds') from None
    if result.returncode != 0:
        raise ValueError(_printable(result.stderr.strip()) or f'git {arguments[0]} failed')
    return result.stdout.strip()


def _git_succeeds(root: Path, *arguments: str) -> bool:
    try:
        _git(root, *arguments)
    except ValueError:
        return False
    return True


def _follows_releases(root: Path) -> bool:
    if not (root / '.git').exists():
        return False
    try:
        return _git(root, 'symbolic-ref', '--short', 'HEAD') == RELEASE_BRANCH
    except ValueError:
        return False  # Detached HEAD: a deliberately pinned install.


def _fetch_is_due(stamp: Path) -> bool:
    try:
        return not 0 <= time.time() - stamp.stat().st_mtime < FETCH_INTERVAL_SECONDS
    except FileNotFoundError:
        return True


def find_update(root: Path, *, fetch_now: bool = False) -> Update | None:
    if not _follows_releases(root):
        return None
    stamp = root / 'state/update-check'
    if fetch_now or _fetch_is_due(stamp):
        stamp.parent.mkdir(exist_ok=True)
        stamp.touch()  # Before the fetch, so an offline machine waits once per interval.
        _git(root, 'fetch', '--quiet', '--no-recurse-submodules', 'origin', RELEASE_BRANCH)
    commit = _git(root, 'rev-parse', '--verify', f'refs/remotes/origin/{RELEASE_BRANCH}')
    behind = int(_git(root, 'rev-list', '--count', f'HEAD..{commit}'))
    return Update(commit, behind) if behind else None


def _prepare_spells(root: Path, update: Update) -> None:
    """Get the pinned spells before spellbook moves: a launch refuses spells that are off their pin."""
    spells = root / SPELLS
    if not (spells / '.git').exists():
        return
    pin = _git(root, 'rev-parse', '--verify', f'{update.commit}:{SPELLS}')
    if not _git_succeeds(spells, 'cat-file', '-e', f'{pin}^{{commit}}'):
        _git(spells, 'fetch', '--quiet', 'origin')
        _git(spells, 'cat-file', '-e', f'{pin}^{{commit}}')
    current_pin = _git(root, 'rev-parse', '--verify', f'HEAD:{SPELLS}')
    unedited = not _git(spells, 'status', '--porcelain', '--untracked-files=no')
    released = (_git(spells, 'rev-parse', 'HEAD') == current_pin
                or _git_succeeds(spells, 'merge-base', '--is-ancestor', 'HEAD', pin))
    if not (unedited and released):
        raise ValueError(f'{spells} has local work; commit and push it or undo it, then update again')
    _git(spells, 'read-tree', '--dry-run', '-m', '-u', 'HEAD', pin)  # Fails if an untracked file is in the way.


def _describe(root: Path, update: Update) -> str:
    changes = _git(root, 'log', '--no-merges', f'--max-count={LISTED_CHANGES}', '--format=- %h %s',
                   f'HEAD..{update.commit}')
    return (f'spellbook: update available (new commits: {update.commits_behind}; '
            f'up to {LISTED_CHANGES} shown, merges left out)\n{_printable(changes)}\n'
            f'Review it: git -C {shlex.quote(str(root))} diff --submodule=diff HEAD {update.commit[:12]}')


def _install(root: Path, update: Update) -> None:
    """Fast-forward to the commit the owner was shown; Git refuses when that would overwrite local edits."""
    _git(root, 'merge', '--ff-only', '--no-autostash', '--quiet', update.commit, timeout=INSTALL_TIMEOUT_SECONDS)
    try:
        _git(root, 'submodule', 'update', '--quiet', '--', SPELLS, timeout=INSTALL_TIMEOUT_SECONDS)
    except ValueError as error:
        print(f'spellbook: updated, but the spells were not: {error}\n'
              f'Run: git -C {shlex.quote(str(root))} submodule update --init', file=sys.stderr)
        return
    print(f'spellbook: updated to {update.commit[:7]}', file=sys.stderr)


def _confirm_and_install(root: Path, update: Update) -> None:
    if not _git_succeeds(root, 'merge-base', '--is-ancestor', 'HEAD', update.commit):
        raise ValueError(f'{root} has commits that are not on origin/{RELEASE_BRANCH}; update it by hand')
    _prepare_spells(root, update)
    confirm_owner_yes(f'{_describe(root, update)}\nInstall it now?')
    _install(root, update)


def offer_update(root: Path) -> bool:
    """Ask before a launch. Return whether spellbook changed; no failure here may stop the launch."""
    if not (sys.stdout.isatty() and sys.stderr.isatty() and owner_terminal()):
        return False
    try:
        update = find_update(root)
        if update is None:
            return False
        started_at = _git(root, 'rev-parse', 'HEAD')
        try:
            _confirm_and_install(root, update)
        except (ValueError, OSError) as error:
            print(f'spellbook: not updated: {error}', file=sys.stderr)
        # Another launch may have updated while this one waited for its answer.
        return _git(root, 'rev-parse', 'HEAD') != started_at
    except (ValueError, OSError) as error:
        print(f'spellbook: update check failed: {error}', file=sys.stderr)
        return False


def update_now(root: Path) -> None:
    require_owner_terminal()
    if not _follows_releases(root):
        raise ValueError(f'{root}: updates need a Git clone on branch {RELEASE_BRANCH}')
    update = find_update(root, fetch_now=True)
    if update is None:
        print('spellbook: already up to date', file=sys.stderr)
        return
    _confirm_and_install(root, update)


def session_notice(root: Path) -> str | None:
    """One line for sessions that cannot be asked, such as Orca chats."""
    try:
        update = find_update(root)
    except (ValueError, OSError):
        return None
    if update is None:
        return None
    return (f'spellbook: update available (new commits: {update.commits_behind}). '
            'Run "spellbook update" in your own terminal.')
