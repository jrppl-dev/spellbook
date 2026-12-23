"""Collect profile rule files and format SessionStart context."""
from __future__ import annotations

import argparse
import json
import sys
from types import SimpleNamespace
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .trust import untrusted_notice


BOOT_BUDGET_CHARS = 9500


@dataclass(frozen=True)
class RuleFile:
    rule_set: str
    path: Path
    bytes: int
    tokens: int


def collect_rules(rule_sets: Mapping[str, Path], notices: list[str] | None = None) -> list[RuleFile]:
    rules = []
    for name, directory in rule_sets.items():
        if not directory.is_dir():
            raise ValueError(f'{directory}: rule set {name!r} must be a directory')
        canonical_directory = directory.resolve()
        for path in sorted(directory.glob('*.md')):
            try:
                canonical_path = path.resolve(strict=True)
                allowed = canonical_path.is_relative_to(canonical_directory) and canonical_path.is_file()
            except (OSError, RuntimeError):
                allowed = False
            if not allowed:
                if notices is not None:
                    notices.append(f'rule file {path.name} skipped: points outside its rule set')
                continue
            size = len(canonical_path.read_bytes())
            rules.append(RuleFile(name, canonical_path, size, size // 4))
    return rules


def rule_section(rule: RuleFile) -> str:
    return f'## {rule.rule_set}/{rule.path.name}\n\n{rule.path.read_text(encoding="utf-8")}'


def validate_core_budget(rules: list[RuleFile]) -> None:
    size = len('\n\n'.join(rule_section(rule) for rule in rules if rule.rule_set == 'core'))
    if size > BOOT_BUDGET_CHARS:
        raise ValueError(f'core rules boot context {size} chars exceeds budget {BOOT_BUDGET_CHARS}')


def build_context(rules: list[RuleFile], notices: list[str]) -> str:
    sections = [rule_section(rule) for rule in rules]
    context = '\n\n'.join([*notices, *sections])
    size = len(context)
    if size <= BOOT_BUDGET_CHARS:
        return context
    largest = sorted(range(len(rules)), key=lambda i: len(sections[i]), reverse=True)[:3]
    def names(indices):
        return ', '.join(f'{rules[i].rule_set}/{rules[i].path.name}' for i in indices)
    kept = list(range(len(rules)))
    dropped = []
    while True:
        warning = (f'WARNING: boot context {size} chars exceeds budget {BOOT_BUDGET_CHARS}; '
                   f'largest: {names(largest)}; dropped: {names(dropped) or "none"}')
        context = '\n\n'.join([warning, *notices, *(sections[i] for i in kept)])
        if len(context) <= BOOT_BUDGET_CHARS:
            print(warning, file=sys.stderr)
            return context
        candidate = next((i for i in reversed(kept) if rules[i].rule_set != 'core'), None)
        if candidate is None:
            print(warning, file=sys.stderr)
            raise ValueError('boot context cannot fit budget while preserving core rules and notices')
        kept.remove(candidate)
        dropped.append(candidate)


def merge_project_rules(profile_rules: Mapping[str, Path], project_rules: Mapping[str, Path]) -> Mapping[str, Path]:
    if 'core' in project_rules:
        print(f'core rule set {project_rules["core"]} ignored: core is global-only', file=sys.stderr)
    return {**profile_rules, **{name: path for name, path in project_rules.items() if name != 'core'}}


def main(argv, stdin, stdout, resolver, update_notice=lambda root: None) -> int:
    parser = argparse.ArgumentParser(prog='boot-hook')
    parser.add_argument('--harness', required=True, type=Path)
    parser.add_argument('--profile', required=True)
    args = parser.parse_args(argv)
    event = json.load(stdin)
    if not isinstance(event, dict) or not isinstance(event.get('cwd'), str) or not event['cwd']:
        raise ValueError('SessionStart: cwd must be a nonempty absolute path')
    cwd = Path(event['cwd'])
    if not cwd.is_absolute():
        raise ValueError('SessionStart: cwd must be an absolute path')
    global_root = Path(__file__).resolve().parents[2]
    active = resolver.resolve(cwd, global_root, Path.home())
    harness = args.harness.resolve()
    if harness not in (global_root, active.root.resolve()):
        raise ValueError(f'{harness}: harness is neither global nor the trusted active install')
    selected = active if harness == active.root.resolve() else SimpleNamespace(
        root=harness, scope='global', ignored=())
    resolved = resolver.resolve_profile(selected, args.profile, global_root)
    rule_sets = resolved.pieces['rules']
    if harness != active.root.resolve() and active.scope == 'project':
        project_profile = resolver.project_profile(active)
        if project_profile is not None:
            project = resolver.resolve_profile(active, project_profile, global_root)
            rule_sets = merge_project_rules(rule_sets, project.pieces['rules'])
    notices = [untrusted_notice(path) for path in active.ignored]
    context = build_context(collect_rules(rule_sets, notices), notices)
    output = {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': context}}
    message = update_notice(global_root)
    if message:
        output['systemMessage'] = message
    json.dump(output, stdout)
    stdout.write('\n')
    return 0
