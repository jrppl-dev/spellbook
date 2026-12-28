# 🪄📖 spellbook

> [!WARNING]
> **Spellbook is deprecated.** It is replaced by [Spells](https://github.com/jrppl-dev/spells), where development continues.

<p align="center"><img src="docs/img/gandalf-shall-not-pass.jpg" alt="Gandalf raising his staff: You shall not pass!" width="480"></p>

<p align="center"><em>🧙 One spellbook, many wands. Swap the wand, keep the spells.</em></p>

**spellbook sets up Claude Code and Codex for you.** You keep your rules, skills, hooks and settings in one place. spellbook builds a ready-to-run home folder for each tool, each login and each setup you choose, then launches the tool in it.

- **One copy of everything.** Write a rule or skill once; every setup that wants it gets it.
- **Many setups.** A *profile* picks which pieces a session gets: everything, a little, or nothing.
- **Many logins.** An *account* keeps each login separate, so work and personal sessions never mix.
- **Safety on by default.** *Guards* check risky tool calls, and a pre-push scan stops secrets leaving your machine.

## 📑 Contents

- [Quick start](#-quick-start)
- [Words used here](#-words-used-here)
- [Everyday use](#-everyday-use)
- [Commands](#%EF%B8%8F-commands)
- [Profiles](#-profiles)
- [Accounts and folder mappings](#-accounts-and-folder-mappings)
- [Orca project profiles](#orca-project-profiles)
- [Status line themes](#-status-line-themes)
- [Safety](#%EF%B8%8F-safety)
- [Maintaining spells](#-maintaining-spells)
- [Roadmap](#%EF%B8%8F-roadmap)
- [Further reading](#-further-reading)

## 🚀 Quick start

<p align="center"><img src="docs/img/gandalf-install.jpg" alt="Setup dialog: The wizard will now install your software. Gandalf at a laptop: Hold on..." width="280"></p>

1. Clone with the spells submodule:
   ```sh
   git clone --recurse-submodules <spellbook repo URL> ~/.spellbook
   ```
2. Put spellbook on your `PATH`. Add this as the **last** line of `~/.zshrc`:
   ```sh
   export PATH="$HOME/.spellbook/engine/bin:$PATH"
   ```
3. Launch a tool:
   ```sh
   spellbook claude      # or: spellbook codex
   ```
   The first launch reminds you to log in. spellbook never logs in for you.

You need **Python 3.11+**. The checked-in `full` profile also expects your own private pieces under `local/` (see [Profiles](#-profiles)); `partial` and `vanilla` work out of the box.

## 📖 Words used here

| Word | Meaning |
|---|---|
| **Piece** | One reusable item: a rule set, skill, hook, plugin, settings file or status line. Lives in `catalog/`. |
| **Profile** (also *harness*) | A TOML recipe that picks pieces. `full`, `partial` and `vanilla` ship in `profiles/`. |
| **Account** | A login identity, such as `personal` or `work`. Each account has its own login and runtime folders. |
| **Runtime** | The folder a tool actually runs in: `runtime/<tool>/<account>/<profile>/`. Built by spellbook, git-ignored. |
| **Folder mapping** | A line saying "in this folder, use this account and profile". Written by `spellbook use`. |
| **Owner operation** | A command that changes trust or setup. It needs you at a real terminal and refuses to run inside an agent session. |

```text
~/.spellbook/
├── catalog/      # every piece, one copy each (rules, skills, hooks, plugins, settings, statusline)
│   └── plugins/spells   # the spells skills repo, a git submodule
├── profiles/     # full / partial / vanilla
├── engine/       # the spellbook CLI, its library and git hooks
├── docs/         # detailed references
├── tests/        # tests/run runs the Python suite
├── local/        # git-ignored: your private pieces, profiles, trusted folders, mappings
├── runtime/      # git-ignored: built tool homes
└── state/        # git-ignored: drafts, logs, backups
```

```mermaid
flowchart LR
  profile["profile\n(which pieces)"] --> build["spellbook\nresolves and builds"]
  catalog["catalog/ and local/\n(the pieces)"] --> build
  build --> runtime["runtime/tool/account/profile/\n(the tool runs here)"]
```

When a session starts, the **boot** hook gives the tool your rules. During the session, **guards** check each tool call and block risky ones. They do not run on your prompts.

## 🧭 Everyday use

<p align="center"><img src="docs/img/gandalf-grin.jpg" alt="Gandalf grinning" width="360"></p>

```sh
spellbook claude                          # launch with this folder's account and profile
spellbook claude --harness vanilla        # launch with a different profile, once
spellbook codex --account work            # launch Codex with another login
spellbook use vanilla                     # from now on, use vanilla in this folder (owner)
spellbook sync                            # rebuild runtimes after you change pieces
```

- Other arguments pass through to the tool. Put them after `--` when they clash with spellbook's own flags, for example a tool's own `--profile`: `spellbook codex -- --profile x`.
- `engine/bin/claude` and `engine/bin/codex` are shims: editors such as PhpStorm can call them directly and still get the right setup. Details in [launching](docs/launching.md).
- Codex may skip hooks you have not reviewed. If the launcher says "no local Codex hook reviews", open `/hooks` in Codex before relying on boot or guards.

### Staying up to date

- `spellbook claude` and `spellbook codex` check GitHub at most once an hour. When `main` has something new, they list the commits and ask `y/N` before installing.
- Sessions that cannot ask, such as Orca chats, get a one-line notice instead when their profile has the `boot` hook. Then run `spellbook update` in your own terminal.
- Nothing installs without your `y`. After a no, launches ask again only when there is something newer. See [updates](docs/launching.md#updates).

## ⌨️ Commands

| Command | What it does | Who |
|---|---|---|
| `spellbook claude` / `spellbook codex` | Build the runtime if needed, then launch the tool in it. Accepts `--account`, `--harness`, and tool arguments after `--`. | anyone |
| `spellbook list` | List every profile you can use here (shipped, private and project). | anyone |
| `spellbook show <profile>` | Show which pieces a profile selects. | anyone |
| `spellbook runtime-dir claude` | Print the runtime folder that a launch would use. Builds and launches nothing. | anyone |
| `spellbook sync` | Rebuild runtimes from their profiles. `--harness`, `--account` and `--tool` narrow it; `--force` rebuilds even when nothing changed. | anyone |
| `spellbook add <kind> <name>` | Add a piece to your draft profile, e.g. `add skill tdd`. Adding a rule also adds the boot hook. | anyone |
| `spellbook save <name>` | Save the draft as a new profile. Never overwrites an existing one. | owner |
| `spellbook use [--account a] <profile>` | Map the current folder to a profile (and account, default `personal`). | owner |
| `spellbook add-tool codex --harness <profile>` | Add Claude or Codex to an existing profile. Shared rules and skills carry over; tool-specific settings do not. | owner |
| `spellbook init [folder]` | Create a project harness (`<folder>/.spellbook/`) for project-specific pieces. | owner |
| `spellbook trust <folder>` / `untrust <folder>` | Allow or stop a project harness from being used. Untrusted project harnesses are ignored. | owner |
| `spellbook vendor install` | Download the pinned third-party skills, check each one against its reviewed fingerprint, and install the ones that match. | owner |
| `spellbook vendor seed --from <folder>` | Install third-party skills **without downloading**, by copying them from a folder where they are already installed (for example, an older setup). Each copy is checked against the same reviewed fingerprints; anything that does not match is skipped and reported. | owner |
| `spellbook orca` | Start the Orca app with a global profile. Quit Orca first. | owner |
| `spellbook update` | Check GitHub now, list what changed, and install it after you answer `y`. | owner |
| `spellbook theme [name]` | Without a name, list the Claude status line themes (`*` marks the active one). With a name, switch to that theme. | anyone |

**Owner operations** ask you to type a folder's name to confirm (`save` and `update` show what will change and ask `y/N` instead), and refuse to run inside agent sessions. Agents can still use `add`, `list`, `show`, `sync` and launches.

Both `vendor` commands print `installed N, unchanged M, skipped K` and keep any working install when something fails. See [vendor installation](docs/vendor-install.md).

## 📜 Profiles

A profile is a small TOML file:

```toml
tools    = ["claude"]          # required: claude and/or codex
rules    = ["core"]            # rules need the "boot" hook
skills   = ["tdd"]
hooks    = ["boot", "guards"]
plugins  = []
settings = ["permissions"]
```

- **Where pieces come from:** `local/<kind>/` first, then `catalog/<kind>/`. Project pieces come before global ones. Guards and permissions always come from the global catalog, so a project cannot weaken them.
- **Private profiles:** put them in `local/profiles/`. They shadow shipped profiles of the same name and appear in `list`, `show` and mappings.
- **Making one:** `spellbook add ...` edits a draft in `state/draft.toml` (started from your current profile); `spellbook save <name>` turns it into a profile; `spellbook sync` builds it.
- **Project harness:** a project can have its own `<project>/.spellbook/` with the same layout minus `engine/`. The nearest trusted one above the current folder is used. See [project harness](docs/project-harness.md) and [plugin installation](docs/plugin-install.md).

## 🧙 Accounts and folder mappings

- `--account` picks the login; `--harness` picks the profile. Account names cannot reuse a profile name.
- **How a launch chooses:** a flag wins; otherwise the nearest folder mapping; otherwise the default account `personal` and the `full` profile. The launcher prints what it chose and why.
- **Mappings** are lines of `<path> <account> <profile>` in `local/` (global) or the project harness. `spellbook use` writes them for you.
- Each account has its own runtime folders, so logins never mix. Moving a Claude runtime folder means logging in again.

```sh
cd /path/to/project
spellbook use --account work vanilla     # owner terminal
spellbook claude                         # work + vanilla
spellbook codex --account personal       # personal + vanilla
```

### Example: a game-development session

A launch with the `personal` account and the `game-de` profile. The status line's `OPERATOR` row shows the account and harness the launch picked (login email hidden):

<p align="center"><img src="docs/img/game-de-session.jpg" alt="Claude Code session whose status line reads OPERATOR personal/game-de" width="720"></p>

The same session's `/skills` list shows what that profile adds: the game plugins (game studio, Sculta, Unity, Unreal) and the profile's own skills (`caveman`, `game-development`, `grilling`, `research`, `tdd`):

<p align="center"><img src="docs/img/game-de-skills.jpg" alt="Claude Code /skills list with game plugin skills and the profile's user skills boxed" width="720"></p>

More in [accounts and harnesses](docs/accounts.md).

## Orca project profiles

For Orca agent launches in terminals, install and enable `engine/orca-plugin`. The plugin looks for `~/.spellbook/engine/spellbook` by default; if Spellbook is installed elsewhere, set the plugin's **Spellbook executable path** setting to its absolute executable path. Then map a repository from an owner terminal:

```sh
spellbook orca-project set /path/to/repository vanilla --account work
spellbook orca-project list
spellbook orca-project resolve /path/to/repository
```

The mapping follows the repository's origin URL, or its main checkout path when there is no origin, so Git worktrees share it. `spellbook orca-project unset <path>` removes it. `resolve` leaves the mapping unchanged but renders the selected runtimes before printing their environment. A mapped launch uses the account's normal runtime and login; an unmapped repository keeps Orca's existing environment. Running sessions are unchanged.

Use group mappings for repositories beneath a shared namespace:

```sh
spellbook orca-project set-group github.com/example-org vanilla --account work
spellbook orca-project set-group path:/absolute/team partial
spellbook orca-project unset-group github.com/example-org
```

The stored wildcard keys end in `/*`. Remote groups use `host/path/*` and match across URL schemes, credentials and ports; path groups use `path:/absolute/path/*`. An exact repository mapping wins, then the longest matching group prefix. Matching respects path segments and excludes the prefix itself.

In Orca's command palette, choose **Map this project to a Spellbook profile**. The plugin opens a terminal and types a shell-quoted `spellbook orca-project set <workspace-path> '<profile>'` command without executing it. Replace `<profile>`, press Enter, then confirm the owner prompt by typing the requested folder name in that terminal. The plugin does not answer the prompt or run the mapping command for you. The launch hook currently covers agent CLIs in terminals; Orca does not fire it for graphical native chats.

## 🎨 Status line themes

The Claude status line (`catalog/statusline/default`) comes in themes. A theme sets the colors and the layout: row and gauge titles, gauge glyphs, separators, row markers and the filler after each row. Every theme shows the same data.

| Theme | Look |
|---|---|
| `matrix` (default) | Green on black. Rows `OPERATOR`, `CONSTRUCT`, `UPLINK`, `PROGRAMS` and `EXIT`, with thin line gauges. Katakana "digital rain" fills each row. |
| `fallout` | Amber phosphor terminal. Rows start with a `> ` prompt: `DWELLER`, `TERMINAL`, `STATUS`, `PERKS` and `EVAC`. Context shows as `RADS`, and the 5-hour and weekly quotas as `AP` and `HP`, with block gauges. A dotted scanline fills each row. |

**Change the theme.** Run it in a shell, or inside Claude Code with a `!` prefix:

```sh
spellbook theme            # list themes; * marks the active one
spellbook theme fallout    # switch
! spellbook theme matrix   # same, from the Claude Code prompt
```

- The new theme shows on the next status line refresh (at most 60 seconds). No relaunch or `sync` is needed.
- The command costs no model tokens: only a skill or slash command would send text to the model.
- The choice is saved in `state/statusline-theme` and applies to every Claude profile that uses the status line.
- To try a theme in one shell only, set `STATUSLINE_THEME=<name>`. It overrides the saved choice.
- An unknown or missing theme falls back to `matrix`, so the status line never breaks.

**Add a theme.** Copy `catalog/statusline/default/themes/matrix.sh` to `themes/<name>.sh` and change it. Use lower-case letters, digits, `-` and `_` in the name. The theme must sit in the `themes/` folder of the status line piece that your profile uses, or that piece shows `matrix` instead. A theme file sets every one of these (a missing one blanks the status line):

- colors by role: `c_frame`, `c_dim`, `c_text`, `c_hi`, `c_ok`, `c_warn` and `c_bad`;
- titles and notes: the `t_*` and `n_*` variables;
- gauge glyphs `g_on` and `g_off`, and the separator `sep`;
- `label()` (row marker and title) and `filler()` (what fills the row).

## 🛡️ Safety

**Guards** inspect agent tool calls and block risky ones, such as skipping Git hooks or editing spellbook's own controls. They are a safety net, not a sandbox. Read the [threat model](docs/guards-threat-model.md) for what they cover and what they knowingly do not.

**Pre-push scan.** `engine/git-hooks/pre-push` checks every push before it leaves your machine:

- content checks for secrets, private paths and personal data;
- **Gitleaks 8.30.1+** over the pushed commits and **Semgrep 1.187.0+** over the changed files, with offline rules;
- a brand-new branch is scanned in full, so a secret added and later removed still blocks.

ERROR findings block the push; WARNING findings print. Install both scanners on your `PATH`. To make them required, run `git config --global pre-push.requireScanner true`. Agents cannot skip the hook. Details in [static scan](docs/static-scan.md).

**GitHub.** A secret-scan workflow runs on every push and weekly over all history. It finds secrets after upload, so a finding means: **rotate the secret immediately**, then clean the history.

## ✨ Maintaining spells

- Commit and push inside `catalog/plugins/spells` first, then commit the updated submodule pointer in spellbook.
- Install `engine/git-hooks/pre-push` in the spells repo too; spellbook's hook does not cover it.
- `build/` and `state/spells.json` stay machine-only. `sync` rebuilds the Claude copy of the spells when it is stale.

## 🗺️ Roadmap

Work in progress and planned:

- [x] Add multiple statusline themes and templates: see [Status line themes](#-status-line-themes)

## 📚 Further reading

| Document | Covers |
|---|---|
| [launching.md](docs/launching.md) | launch details, shims, status lines, env links, Orca |
| [accounts.md](docs/accounts.md) | accounts, profiles, mappings and logins |
| [project-harness.md](docs/project-harness.md) | per-project setup |
| [plugin-install.md](docs/plugin-install.md) | how plugins get installed |
| [vendor-install.md](docs/vendor-install.md) | third-party skills: install and seed |
| [guards-threat-model.md](docs/guards-threat-model.md) | what the guards cover and accept |
| [static-scan.md](docs/static-scan.md) | the pre-push scan in depth |
| [spells README](catalog/plugins/spells/README.md) | the skills repo |

<p align="center"><em>🌟 Spells cast with care: every guard on, every hook honoured.</em></p>
