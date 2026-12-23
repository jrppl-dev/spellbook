"""Find spellbook releases on origin/main and install them once the owner agrees."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from .owner import Declined, confirm_owner_yes, owner_terminal, require_owner_terminal
from .storage import write_text

RELEASE_BRANCH = 'main'
SPELLS = 'catalog/plugins/spells'
DECLINED_RELEASE = 'state/update-declined'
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


def _spells_are_behind(root: Path) -> bool:
    spells = root / SPELLS
    return ((spells / '.git').exists()
            and _git(spells, 'rev-parse', 'HEAD') != _git(root, 'rev-parse', '--verify', f'HEAD:{SPELLS}'))


def _prepare_spells(root: Path, release: str) -> None:
    """Get the spells a release pins before moving to them: a launch refuses spells that are off their pin."""
    spells = root / SPELLS
    if not (spells / '.git').exists():
        return
    pin = _git(root, 'rev-parse', '--verify', f'{release}:{SPELLS}')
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


def _install_spells(root: Path) -> None:
    _git(root, 'submodule', 'update', '--quiet', '--', SPELLS, timeout=INSTALL_TIMEOUT_SECONDS)


def _install(root: Path, update: Update) -> None:
    """Fast-forward to the commit the owner was shown; Git refuses when that would overwrite local edits."""
    _git(root, 'merge', '--ff-only', '--no-autostash', '--quiet', update.commit, timeout=INSTALL_TIMEOUT_SECONDS)
    try:
        _install_spells(root)
    except ValueError as error:
        print(f'spellbook: updated, but the spells were not: {error}\n'
              'Run "spellbook update" to finish.', file=sys.stderr)
        return
    print(f'spellbook: updated to {update.commit[:7]}', file=sys.stderr)


def _confirm_and_install(root: Path, update: Update) -> None:
    if not _git_succeeds(root, 'merge-base', '--is-ancestor', 'HEAD', update.commit):
        raise ValueError(f'{root} has commits that are not on origin/{RELEASE_BRANCH}; update it by hand')
    _prepare_spells(root, update.commit)
    confirm_owner_yes(f'{_describe(root, update)}\nInstall it now?')
    _install(root, update)


def _confirm_and_finish_spells(root: Path) -> None:
    _prepare_spells(root, 'HEAD')
    confirm_owner_yes(f'spellbook is up to date, but {root / SPELLS} is not at the version it needs.\nUpdate it now?')
    _install_spells(root)
    print('spellbook: spells updated', file=sys.stderr)


def _was_declined(root: Path, update: Update) -> bool:
    try:
        return (root / DECLINED_RELEASE).read_text() == update.commit
    except FileNotFoundError:
        return False


def offer_update(root: Path) -> bool:
    """Ask before a launch. Return whether spellbook changed; no failure here may stop the launch."""
    if not (sys.stdout.isatty() and sys.stderr.isatty() and owner_terminal()):
        return False
    try:
        update = find_update(root)
        if update is None or _was_declined(root, update):
            return False
        started_at = _git(root, 'rev-parse', 'HEAD')
        try:
            _confirm_and_install(root, update)
        except Declined:
            write_text(root / DECLINED_RELEASE, update.commit)
            print('spellbook: not updated; launches ask again when there is something newer. '
                  'To install this one, run "spellbook update".', file=sys.stderr)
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
    if update is not None:
        _confirm_and_install(root, update)
    elif _spells_are_behind(root):
        _confirm_and_finish_spells(root)
    else:
        print('spellbook: already up to date', file=sys.stderr)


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
