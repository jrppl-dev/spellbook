"""Profile: a recipe naming which catalog pieces a session gets.

A profile file is TOML in profiles/<name>.toml. Only `tools` is required; every piece kind defaults to none.
This module only parses and checks the file. Whether each named piece exists is resolved later (render).
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

KINDS = ("rules", "skills", "hooks", "plugins", "settings", "statusline")
TOOLS = ("claude", "codex")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
# Rules reach the model only through the boot hook, so a profile with rules must also pick it.
BOOT_HOOK = "boot"


class ProfileError(ValueError):
    """The profile file is missing, unreadable or breaks a rule; the message names the file and the rule."""


@dataclass(frozen=True)
class Profile:
    name: str
    tools: tuple[str, ...]
    rules: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    hooks: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    settings: tuple[str, ...] = ()

    links: tuple[tuple[str, str], ...] | None = None
    statusline: str | None = None

    def pieces(self, kind: str) -> tuple[str, ...]:
        if kind not in KINDS:
            raise KeyError(kind)
        if kind == "statusline":
            return (self.statusline,) if self.statusline else ()
        return getattr(self, kind)


def load_profile(path: Path) -> Profile:
    name = path.stem
    if not NAME.fullmatch(name):
        raise ProfileError(f"{path}: profile name {name!r} must be lowercase letters, digits, - or _")
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ProfileError(f"{path}: no such profile") from None
    except tomllib.TOMLDecodeError as error:
        raise ProfileError(f"{path}: not valid TOML ({error})") from None

    unknown = sorted(set(data) - {"tools", "links", *KINDS})
    if unknown:
        raise ProfileError(f"{path}: unknown keys {unknown}; allowed: tools, {', '.join(KINDS)}")

    tools = _names(path, "tools", data.get("tools"), allowed=TOOLS)
    if not tools:
        raise ProfileError(f"{path}: tools must name at least one of {list(TOOLS)}")
    pieces = {kind: _names(path, kind, data.get(kind, [])) for kind in KINDS if kind != "statusline"}
    statusline = data.get("statusline")
    if statusline is not None and (not isinstance(statusline, str) or not NAME.fullmatch(statusline)):
        raise ProfileError(f"{path}: statusline must be one piece name")
    pieces["statusline"] = statusline
    if pieces["rules"] and BOOT_HOOK not in pieces["hooks"]:
        raise ProfileError(f"{path}: rules are injected by the {BOOT_HOOK!r} hook; add it to hooks or drop the rules")
    links = data.get("links")
    if links is not None:
        if not isinstance(links, dict):
            raise ProfileError(f"{path}: links must be a table")
        for key, target in links.items():
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.env", key):
                raise ProfileError(f"{path}: invalid links name {key!r}; expected a lowercase .env name")
            if not isinstance(target, str) or not Path(target).expanduser().is_absolute():
                raise ProfileError(f"{path}: links target must be absolute or ~-expanded")
        links = tuple(links.items())
    return Profile(name=name, tools=tools, links=links, **pieces)


def _names(path: Path, key: str, value, allowed: tuple[str, ...] | None = None) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ProfileError(f"{path}: {key} must be a list of names")
    for item in value:
        if not NAME.fullmatch(item):
            raise ProfileError(f"{path}: {key} entry {item!r} must be lowercase letters, digits, - or _")
        if allowed is not None and item not in allowed:
            raise ProfileError(f"{path}: {key} entry {item!r} is not one of {list(allowed)}")
    if len(set(value)) != len(value):
        raise ProfileError(f"{path}: {key} lists a name twice")
    return tuple(value)
