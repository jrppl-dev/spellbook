# Launching and runtime details

The README covers everyday use. This page holds the details.

## Launching

- Run `engine/spellbook` directly, or source `engine/init.zsh` to get `spellbook`, `claude` and `codex` shell functions.
- Put `export PATH="$HOME/.spellbook/engine/bin:$PATH"` last in `~/.zshrc` so editors such as PhpStorm find the shims. Give scripts and launchd jobs the same `PATH`.
- Building a runtime needs Python 3.11+. The shims look for `python3` in absolute `PATH` entries, then `/opt/homebrew/bin/python3`, then `/usr/local/bin/python3`. Passing through to an already-built runtime also works with macOS Python 3.9.
- A launch sets its runtime variables only for the tool it starts. Claude gets `CLAUDE_CONFIG_DIR`; Codex gets `CODEX_HOME` and its native runtime files.
- `--profile` is a deprecated alias for `--harness` and prints a warning. Arguments after `--` go to the tool unchanged.
- Codex may skip hooks you have not reviewed. If the launcher reports no local reviews, open `/hooks` in Codex before relying on boot or guards. spellbook never approves hooks for you. Codex's own sandbox and approval settings stay separate.

## Logins and runtime folders

- Every account folder carries a `.spellbook-account` marker. Folders without it, including the old `runtime/<tool>/<profile>/` layout, are refused with instructions to move or remove them by hand. Nothing is migrated automatically.
- Different accounts always get separate runtime folders. Claude has one login per account and profile; its keychain login is tied to the folder path, so moving the folder means logging in again.
- Codex profiles link `auth.json` to the account's shared `runtime/codex/<account>/auth.json`. If Codex replaces the link with a regular file, the launcher keeps the newer login of the same account and restores the link.

See [accounts](accounts.md) for the full rules.

## Shims (`engine/bin/claude`, `engine/bin/codex`)

- A shim uses the current folder's account and profile, unless the tool's config-home variable already names a built runtime under the global install or a trusted project.
- With `SPELLBOOK_SESSION=orca`, shims also accept Orca's own homes: `claude-profiles/<id>/home` and `codex-accounts/<id>/home` under the real account's `Library/Application Support/orca/`. They find that folder from the account database, not `$HOME`, and reject symlinks that escape it.
- An empty, missing or unknown home goes through spellbook, which builds guarded settings first. The shim then replaces itself with the tool, keeping the caller's process ID.
- Claude shims link missing project transcript folders into `~/.claude/projects` for PhpStorm. Existing entries stay: the first account to launch in a folder owns its link. Interactive shell launches do not create these links.
- Codex shims use `exec`, so they cannot record hook approvals after the tool exits. Use `spellbook codex` or the shell function when you need that.

## Updates

- Only an install that is a Git clone on branch `main` is checked. Other branches and detached checkouts are left alone.
- The launch prompt needs your own terminal with input and output attached. Piped, scripted and agent launches are never asked.
- An update fast-forwards to the exact commit you were shown, then moves the spells submodule to its pin. The launch then restarts itself on the new engine.
- Local edits are never overwritten. If an update touches a file you changed, `main` has commits of your own, or the spells folder has local work, the update stops and the launch continues on the current version.
- If you decline, launches do not ask about that version again; they ask when a newer one appears. `spellbook update` always asks, and chat sessions keep showing the notice.
- If the spells folder is left behind its pin, for example after an interrupted update, `spellbook update` offers to finish it.
- A failed check never stops a launch, and each download gives up after 10 seconds. New spells are downloaded before the question. The next automatic check is an hour later; `spellbook update` checks at once.
- An update can change guards and hooks, which run on your machine. Use the printed `git diff` command to review it before answering `y`.

## Status lines

**Claude Code** (`catalog/statusline/default/`)

- A Claude profile selects a status line with `statusline = "default"`. `full` selects it; `partial` and `vanilla` do not.
- Status line pieces live in `local/statusline/<name>/` (preferred) or `catalog/statusline/<name>/`. Each has a `claude.json` manifest and a script inside the piece.
- The manifest needs `type: "command"`, a `command` that uses `{piece}/...` as a whole shell word, and a positive whole-number `refreshInterval` in seconds.
- Project profiles cannot select or define status lines. Settings fragments cannot set `statusLine`.
- The default status line takes its colors and layout from `themes/<name>.sh`. Select one with `spellbook theme <name>`, which saves the name in `state/statusline-theme`. `STATUSLINE_THEME` overrides the saved name. An unknown name falls back to `matrix`. See [Status line themes](../README.md#-status-line-themes).
- The default status line shows the account and profile, model, context use, quota left, and the skills, agents and MCP servers used in the session. It prints nothing without `jq` or input.
- The context bar counts the real tokens of the last request. It warns at `HANDOFF_WARN` (default 100k) and says "handoff now" at `HANDOFF_AT` (default 150k), with a ready `/spell:handoff <slug>` command. When the exact count is missing it estimates from the window percentage and marks the number with `~`.

**Codex** (`catalog/settings/codex-preferences.json`)

- Codex has no command status line. The `full` profile configures its built-in footer (`codex.tui.status_line`): model and reasoning, context used, window size, 5-hour and weekly limits, and Git branch. See the [settings README](../catalog/settings/README.md).

## Env links

Global profiles (in `profiles/` or `local/profiles/`) can link `.env` files into each runtime:

```toml
[links]
"project.env" = "~/<project>/.env"
```

- Link names match `^[a-z0-9][a-z0-9_-]*\.env$`. Targets must be absolute or start with `~`, and must resolve outside spellbook's runtime folders. A missing target warns but still links.
- Project profiles cannot declare `[links]`.
- Removing a declaration removes only the link spellbook created, and only while it still points at the recorded target. Links never replace regular files.
- Targets inside `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh` or `~/.netrc`, or matching a `Read(...)` deny rule in `catalog/settings/permissions.json`, are refused. See [credential links](guards-threat-model.md#credential-links).

## Orca

```sh
spellbook orca --account <account> --harness full
```

- Quit Orca with Cmd+Q first. Run the command in your own terminal and type the install folder's name to confirm. Agent sessions are refused.
- Orca always uses global profiles: the flags you pass, or the default account and `full`. It ignores the current folder and folder mappings. The profile must include Claude.
- spellbook builds each tool in the profile, then opens Orca with `CLAUDE_CONFIG_DIR`, `CODEX_HOME` (when Codex is included) and `SPELLBOOK_SESSION=orca`.
- Orca works from a copy of the settings: quit and relaunch it after changing profiles or hook configuration. Changes to guard scripts apply at once.
- Before building, Orca keeps Codex approvals for spellbook-managed hooks only. An owner-run `sync` also keeps project approvals for its folder or Git root.
