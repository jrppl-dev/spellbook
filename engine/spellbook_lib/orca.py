"""Start Orca with an owner-selected global harness."""
from pathlib import Path
import subprocess
import sys

from . import owner
from .folder_trust import prepare as share_folder_trust
from .resolve import Active, resolve_profile
from .render import render
from .render_plugins import ensure_plugins_installed, prepare_plugins
from .skills import link_skills
from .render_codex import record_approvals, warn_if_no_hook_reviews


def launch_orca(root: Path, profile: str | None = None, *, account: str | None = None, runner=subprocess.run) -> int:
    owner.confirm_owner_change(root)
    root = root.resolve()
    from .runtime import prepare_account
    active = Active(root, 'global')
    selected_account = 'personal' if account is None else account
    selected_harness = 'full' if profile is None else profile
    resolved = resolve_profile(active, selected_harness, root)
    if 'claude' not in resolved.profile.tools:
        raise ValueError(f'{resolved.profile.name}: Orca requires claude in tools')
    running = runner(['pgrep', '-x', 'Orca'], stdout=subprocess.DEVNULL)
    if running.returncode == 0:
        raise ValueError('quit Orca (Cmd+Q) first; spellbook orca must start it so it gets the profile')
    if running.returncode != 1:
        raise ValueError('pgrep failed; cannot determine whether Orca is running')
    print(f'spellbook: Orca account={selected_account} ({"default" if account is None else "--account"}); '
          f'harness={selected_harness} ({"default" if profile is None else "--harness"}); '
          'scope=global (folder mappings ignored)', file=sys.stderr)
    prepare_plugins(resolved, runner=runner)
    command = ['open', '-a', 'Orca']
    for tool in resolved.profile.tools:
        if tool == 'codex':
            record_approvals(prepare_account(root, tool, selected_account, resolved.profile.name))
        runtime = render(resolved, tool, link_skills, account=selected_account)
        share_folder_trust(root, tool, runtime)
        if tool == 'claude':
            ensure_plugins_installed(runtime, resolved=resolved, runner=runner)
        else:
            warn_if_no_hook_reviews(runtime)
        variable = 'CLAUDE_CONFIG_DIR' if tool == 'claude' else 'CODEX_HOME'
        command.extend(['--env', f'{variable}={runtime}'])
    command.extend(['--env', 'SPELLBOOK_SESSION=orca'])
    return runner(command).returncode
