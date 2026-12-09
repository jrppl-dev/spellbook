"""CLI orchestration for rendering and launching profile runtimes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

from .path_shim import real_binary, link_projects
from .resolve import resolve, resolve_profile
from .folder_profiles import selected_context, selection_details
from .render import render
from .render_plugins import ensure_plugins_installed, prepare_plugins
from .skills import link_skills
from .trust import untrusted_notice
from .tool_enable import add_tool


def runtime_dir(root: Path, tool: str, account=None, profile=None) -> Path:
    """Resolve the folder selection without rendering or starting the tool."""
    from .runtime import runtime_path
    active = resolve(Path.cwd(), root, Path.home())
    account, profile = selected_context(active, Path.cwd(), account, profile, global_root=root)
    resolved = resolve_profile(active, profile, root)
    if tool not in resolved.profile.tools:
        raise ValueError(f'{profile}: tool {tool!r} is not listed in tools')
    return runtime_path(active.root, tool, account, profile, global_root=root)


def launch(root: Path, tool: str, argv: list[str]) -> int:
    profile = None
    account = None
    forwarded = []
    iterator = iter(argv)
    for arg in iterator:
        if arg == '--':
            forwarded.extend(iterator)
            break
        option, equal, value = arg.partition('=')
        if option in ('--account', '--harness', '--profile'):
            if option == '--profile':
                print('spellbook: --profile is deprecated; use --harness', file=sys.stderr)
            value = value if equal else next(iterator, None)
            if value is None:
                raise ValueError(f'{option} requires a name')
            if option == '--account':
                account = value
            else:
                profile = value
        else:
            forwarded.append(arg)
    if shutil.which('python3') is None:
        raise ValueError('python3 must be on PATH for the safety guards')
    executable = real_binary(tool, root / "engine")
    if executable is None:
        print(f'spellbook: {tool} is not on PATH: real binary not found (excluding engine/bin)', file=sys.stderr)
        return 127
    active = resolve(Path.cwd(), root, Path.home())
    for path in active.ignored:
        print(untrusted_notice(path), file=sys.stderr)
    selection = selection_details(active, Path.cwd(), account, profile, global_root=root)
    account, profile = selection.account, selection.harness
    resolved = resolve_profile(active, profile, root)
    if tool not in resolved.profile.tools:
        from .owner import owner_terminal
        if not owner_terminal():
            raise ValueError(f'{profile}: tool {tool!r} is not listed in tools; '
                             f'from your terminal run: spellbook add-tool {tool} --harness {profile}')
        add_tool(root, tool, profile)
        resolved = resolve_profile(active, profile, root)
    print(selection.summary(tool, active.scope), file=sys.stderr)
    prepare_plugins(resolved)
    runtime = render(resolved, tool, link_skills, account=account, launch_cwd=Path.cwd())
    from .folder_trust import prepare as share_folder_trust
    share_folder_trust(root, tool, runtime, Path.cwd())
    if tool == 'claude':
        ensure_plugins_installed(runtime, resolved=resolved)
    if tool == 'codex':
        from .render_codex import warn_if_no_hook_reviews
        warn_if_no_hook_reviews(runtime)
    marker = runtime / '.spellbook-launched'
    if not marker.exists():
        print(f'spellbook: log in once for {tool} in {runtime}', file=sys.stderr)
    env = dict(os.environ)
    env['SPELLBOOK_SESSION'] = '1'
    env['CLAUDE_CONFIG_DIR' if tool == 'claude' else 'CODEX_HOME'] = str(runtime)
    shim = env.pop('SPELLBOOK_PATH_SHIM', None) == tool
    if shim:
        if tool == 'claude':
            link_projects(runtime)
        os.execve(executable, [executable, *forwarded], env)
    if tool == 'codex':
        from .render_codex import approval_baseline, record_approvals
        launch_cwd = Path.cwd()
        baseline = approval_baseline(runtime)
    result = subprocess.run([executable, *forwarded], env=env)
    if tool == 'codex':
        from .runtime import recover_codex_login
        recover_codex_login(runtime)
        record_approvals(runtime, baseline, launch_cwd)
    if result.returncode == 0:
        marker.touch()
    return result.returncode


def init_project(directory: Path) -> None:
    from .profile import KINDS
    from .storage import write_text

    confirm_owner_change(directory)
    harness = directory.resolve() / '.spellbook'
    if harness.exists() or harness.is_symlink():
        raise ValueError(f'{harness}: project harness already exists')
    for relative in ('profiles', 'local', 'state', 'runtime', *(f'catalog/{kind}' for kind in KINDS)):
        (harness / relative).mkdir(parents=True, exist_ok=True)
    write_text(harness / '.gitignore', '/local/\n/runtime/\n/state/\n')


def use(root: Path, name: str, account: str = 'personal') -> None:
    from .folder_profiles import use_profile

    active = resolve(Path.cwd(), root, Path.home())
    resolve_profile(active, name, root)
    use_profile(active, Path.cwd(), name, account, global_root=root)


def sync(root: Path, profile: str | None, tool: str | None, force: bool, account: str | None = None) -> None:
    active = resolve(Path.cwd(), root, Path.home())
    account, profile = selected_context(active, Path.cwd(), account, profile, global_root=root)
    resolved = resolve_profile(active, profile, root)
    from .boot import collect_rules, validate_core_budget
    validate_core_budget(collect_rules(resolved.pieces['rules']))
    from . import owner
    from .render_codex import record_approvals
    is_owner = ('SPELLBOOK_SESSION' not in os.environ and sys.stdin.isatty()
                and not owner.agent_ancestor())
    prepare_plugins(resolved)
    for selected in ((tool,) if tool else resolved.profile.tools):
        if selected == 'codex' and is_owner:
            from .runtime import prepare_account
            record_approvals(prepare_account(active.root, 'codex', account, resolved.profile.name), cwd=Path.cwd())
        runtime = render(resolved, selected, link_skills, force=force, account=account)
        if selected == 'claude':
            ensure_plugins_installed(runtime, resolved=resolved)
        print(runtime)


from .owner import confirm_owner_change
