# Skill store

One directory per skill; profiles list catalog directory names. Shared skills have
`<name>/SKILL.md`. Tool variants have `<name>/claude/SKILL.md` or
`<name>/codex/SKILL.md`; a matching variant takes precedence over the shared entry.
A missing variant with no shared entry fails, naming the skill and tool.

Only caveman and speak are committed. Third-party skill directories remain on
disk but are ignored by git. Run `spellbook vendor install` in an owner terminal
to fetch the reviewed pins in `engine/vendors/`; see its README for verification
and update rules. Provider builds go under the matching tool directory.
The separate spells repository uses a placeholder in `../plugins/spells.toml`.
Set its real source in `<global>/local/plugins/spells.toml` (git-ignored); the
local descriptor takes precedence over the catalog descriptor.

`spellbook_lib.skills.link_skills(skills, dest, tool)` receives resolved catalog
directories from the renderer, chooses variants, and reconciles only symlinks.
Regular files and directories are preserved; a selected name colliding with one
fails before changes. The caller owns the runtime skills directory: all stale
symlinks in it are removed. Repeating the call leaves matching links untouched.
Concurrent writers to one runtime directory must be serialized by the caller.
Filesystem failures propagate; retry reconciles any partial link changes.

`skill_costs(skills, tool)` takes resolved catalog skill directories and selects
the same tool variant or shared entry as `link_skills` through one shared helper. Each immutable result contains name,
meta_tokens, body_tokens. Estimates use UTF-8 bytes // 4 separately per segment;
frontmatter includes its opening and closing delimiter lines. Without frontmatter
all bytes count as body. Unterminated frontmatter and unreadable files fail.
These are approximate costs, not tokenizer measurements or actual injected tokens.
Only frontmatter contributes to the discovery estimate; bodies load on demand.

Reference estimates for the reviewed vendor installation (tests use synthetic
local skill fixtures so a fresh checkout needs no downloads):

| Profile | Skills | Frontmatter tokens | Body tokens |
|---|---:|---:|---:|
| full | 3 | 160 | 1473 |
| partial | 2 | 113 | 1001 |
| vanilla | 0 | 0 | 0 |

Totals cover explicitly selected catalog skills only. Plugin skills (including
spells), client-generated listing wrappers, rules and supporting files are not
included: the external plugin is not fetched by this module.
