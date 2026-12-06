"""Reconcile a runtime skill directory from resolved profile selections."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .profile import NAME, TOOLS


class SkillError(ValueError):
    """A skill cannot be linked or measured; the message names the input."""


def _skill_targets(skills: Mapping[str, Path], tool: str) -> dict[str, Path]:
    if tool not in TOOLS:
        raise SkillError(f"skills: unknown tool {tool!r}")
    targets = {}
    for name, source in skills.items():
        if not NAME.fullmatch(name):
            raise SkillError(f"{source}: invalid skill name {name!r}")
        variant = source / tool
        target = variant if (variant / 'SKILL.md').is_file() else source
        if not (target / 'SKILL.md').is_file():
            raise SkillError(f"{source}: skill {name!r} has no SKILL.md for {tool}")
        targets[name] = target.resolve()
    return targets


def link_skills(skills: Mapping[str, Path], dest: Path, tool: str) -> None:
    """Add selected links, remove stale links, and preserve regular entries."""
    targets = _skill_targets(skills, tool)
    if dest.is_symlink():
        raise SkillError(f"{dest}: skills destination must not be a symlink")
    for name in targets:
        link = dest / name
        if link.exists() and not link.is_symlink():
            raise SkillError(f"{link}: skill {name!r} conflicts with a non-link entry")
    dest.mkdir(parents=True, exist_ok=True)
    for entry in dest.iterdir():
        if entry.is_symlink() and entry.name not in skills:
            entry.unlink()
    for name, target in targets.items():
        link = dest / name
        if link.is_symlink():
            if link.resolve() == target:
                continue
            link.unlink()
        link.symlink_to(target, target_is_directory=True)


@dataclass(frozen=True)
class SkillCost:
    name: str
    meta_tokens: int
    body_tokens: int


def skill_costs(skills: Mapping[str, Path], tool: str) -> list[SkillCost]:
    """Estimate frontmatter and body tokens for the same tool targets used by linking."""
    costs = []
    for name, source in _skill_targets(skills, tool).items():
        path = source / 'SKILL.md'
        try:
            content = path.read_bytes()
        except OSError as error:
            raise SkillError(f"{path}: cannot measure skill {name!r}: {error}") from error
        lines = content.splitlines(keepends=True)
        meta_bytes = 0
        if lines and lines[0].strip() == b'---':
            for index, line in enumerate(lines[1:], start=1):
                if line.strip() == b'---':
                    meta_bytes = sum(map(len, lines[:index + 1]))
                    break
            else:
                raise SkillError(f"{path}: unterminated frontmatter")
        costs.append(SkillCost(name, meta_bytes // 4, (len(content) - meta_bytes) // 4))
    return costs
