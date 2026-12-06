# Rule sets

A profile selects rule set names with `rules = ["core", "style-senior"]` and
includes the boot hook. Core is optional; vanilla selects no rules.

- `core/`: shared judgment, authorization, privacy and reporting rules.
- `style-senior/`: preserving coding instructions when configuring output styles.
  The senior persona is a local preference; the engineering checklist stays in
  the standards skill.

Personal rules live in `<harness>/local/rules/<name>/`, with Markdown files inside
that directory. Keep them unversioned and explicitly select the rule set in a
profile. For example, copy a private draft to `local/rules/personal/rules.md` and
select `personal`. No shared `personal/` set ships here: the reviewed preferences
belong to the installation owner.

Rule text does not configure tools. Hook implementation and matcher limitations
belong in catalog/hooks (T4); Codex templates, settings, plugin wiring and hook
lifecycle belong to T9 (with boot injection in T3). The senior engineering
checklist stays with the standards skill (T5). Local hook and settings choices
need their corresponding local configuration, not just a rule file.

The full profile's `personal` reference requires that local rule set to be
installed before rendering. It is intentionally not filled with private defaults.

Migration basis: R0 rule review and its final owner sign-off, 2026-11-25.
That sign-off keeps the current-turn fact-checking mandate in core, restores
project AGENTS.md discovery, retires the old Orca account-wrapper guard, and
fixes global guard ownership and vanilla's minimal guard bundle.

Run `tests/run`: the rule test checks required core files and every core Markdown
file for non-empty content, then prints UTF-8 bytes and a rough token estimate
(bytes divided by four, rounded up). It does not validate semantic compliance or
claim an exact tokenizer count.
