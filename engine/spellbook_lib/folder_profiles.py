"""Folder-to-profile mappings shared by terminal launch and boot integration."""
from dataclasses import dataclass
from pathlib import Path

from .owner import confirm_owner_change
import shlex

from .profile import NAME
from .storage import write_text


def read_profiles(active) -> dict[Path, tuple[str, str]]:
    path = active.root / 'local/folder-profiles'
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return {}
    base = active.root.parent
    profiles = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        try:
            words = shlex.split(line)
            if len(words) == 2:
                words.insert(1, 'personal')
            if len(words) != 3 or not all(NAME.fullmatch(word) for word in words[1:]):
                raise ValueError('expected <folder> <account> <harness>')
            folder = Path(words[0])
            if active.scope == 'project':
                if folder.is_absolute() or not (base / folder).resolve().is_relative_to(base):
                    raise ValueError('project mapping must be relative and inside the project')
                folder = (base / folder).resolve()
            elif not folder.is_absolute():
                raise ValueError('global mapping must use an absolute folder')
            profiles[folder.resolve()] = (words[1], words[2])
        except ValueError as error:
            raise ValueError(f'{path}:{number}: {error}') from error
    return profiles


def folder_selection(active, cwd: Path) -> tuple[str, str] | None:
    profiles = read_profiles(active)
    return next((profiles[folder] for folder in (cwd.resolve(), *cwd.resolve().parents)
                 if folder in profiles), None)



def selected_profile(active, cwd: Path, override: str | None = None, *, global_root=None) -> str:
    return selection_details(active, cwd, harness=override, global_root=global_root).harness


def project_profile(active) -> str | None:
    if active.scope != 'project':
        return None
    value = read_profiles(active).get(active.root.parent)
    return value[1] if value else None


def use_profile(active, cwd: Path, name: str, account: str = 'personal', *, global_root=None) -> None:
    confirm_owner_change(cwd)

    profiles = read_profiles(active)
    from .runtime import validate_selection
    validate_selection(active.root, global_root or active.root, account, name)
    if not NAME.fullmatch(name):
        raise ValueError(f'invalid profile name {name!r}')
    profiles[cwd.resolve()] = (account, name)
    lines = []
    for folder, (account, profile) in sorted(profiles.items()):
        key = str(folder.relative_to(active.root.parent)) if active.scope == 'project' else str(folder)
        lines.append(f'{shlex.quote(key)} {account} {profile}\n')
    write_text(active.root / 'local/folder-profiles', ''.join(lines))


@dataclass(frozen=True)
class Selection:
    account: str
    harness: str
    account_source: str
    harness_source: str

    def summary(self, tool: str, scope: str) -> str:
        return (f'spellbook: {tool} account={self.account} ({self.account_source}); '
                f'harness={self.harness} ({self.harness_source}); scope={scope}')


def selection_details(active, cwd: Path, account=None, harness=None, *, global_root=None) -> Selection:
    from .resolve import Active
    from .runtime import validate_selection

    root = global_root or active.root
    primary = folder_selection(active, cwd)
    inherits_global = active.scope == 'project' and root != active.root
    inherited = folder_selection(Active(root, 'global', ()), cwd) if inherits_global else None
    if account is None and primary and inherited and primary[0] != inherited[0]:
        raise ValueError(f'account selection differs: project maps to {primary[0]!r}, '
                         f'global maps to {inherited[0]!r}; pass --account explicitly')
    repository = None
    if not (primary or inherited) and (account is None or harness is None):
        from .orca_projects import repository_selection
        match = repository_selection(root, cwd)
        repository = (match.account, match.harness) if match else None
    sources = ((f'{active.scope} mapping', primary), ('global mapping', inherited),
               ('orca mapping', repository), ('default', ('personal', 'full')))
    source, (mapped_account, mapped_harness) = next(
        (label, selection) for label, selection in sources if selection)
    result = Selection(mapped_account if account is None else account,
                       mapped_harness if harness is None else harness,
                       source if account is None else '--account',
                       source if harness is None else '--harness')
    validate_selection(active.root, root, result.account, result.harness)
    return result


def selected_context(active, cwd: Path, account=None, harness=None, *, global_root=None) -> tuple[str, str]:
    selection = selection_details(active, cwd, account, harness, global_root=global_root)
    return selection.account, selection.harness


def folder_profile(active, cwd: Path) -> str | None:
    value = folder_selection(active, cwd)
    return value[1] if value else None
