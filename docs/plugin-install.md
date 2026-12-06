# Plugin installation

## Runtime installation

Enabled plugin settings declare intent. They do not populate Claude's
installation registry or cache. Launch, sync and Orca run a shared installer
after rendering Claude settings:

- It reads `installed_plugins.json`, registers missing marketplaces and installs
  each missing enabled plugin in user scope, with `CLAUDE_CONFIG_DIR` set to
  that runtime. Disabled plugins are skipped.
- It resolves the executable on `PATH` and runs it directly, bypassing shell
  functions.
- Registration or installation errors stop the operation and name the runtime
  and command.
- Marketplace prompts are never accepted automatically. Interactive-only plugin
  sources fail visibly on closed stdin.
- An entry counts as installed only if it is a nonempty list of objects with a
  nonempty string `installPath`. Malformed entries trigger installation.
- A registered marketplace whose source differs from the rendered
  `extraKnownMarketplaces` is refused, even if the plugin is already installed.

Both registry files, `plugins/known_marketplaces.json` and
`plugins/installed_plugins.json`, are runtime controls. The write guard protects
them for every account and harness.

## Trusted project plugins

Trusted project plugins may ship hooks and MCP servers. Each successful project
plugin install prints a one-line notice with its native plugin ID.

## Prepare commands

A plugin descriptor may declare `prepare`, a command that builds the plugin
source before use. The spells marketplace is the pinned `catalog/plugins/spells`
submodule; its descriptor runs `bin/skills-sync --claude-if-stale`.

`prepare` is accepted only on:

- descriptors directly in the global `local/plugins` store;
- global catalog descriptors in `catalog/plugins` whose path source is a
  registered Git submodule with a gitlink in the harness index.

Rules:

- Project descriptors are refused. A catalog alias into `local/`, or a local
  alias into the catalog, is refused. Authorization uses the lexical lookup
  origin recorded before symlink resolution, plus canonical containment in the
  store.
- The descriptor needs a local path source that stays inside its store.
- `prepare` is a nonempty argv list of strings. The first item is a relative
  executable path whose canonical target stays inside the source directory.
  Absolute paths and escaping symlinks are refused. No shell interprets argv.
- Descriptor names must match their selected piece names. All prepare commands
  are validated before any runs, so one bad descriptor stops every builder.

Sync, terminal launches and Orca run each selected prepare command once per
operation, before rendering and before the installed check. The command runs in
the canonical source directory with stdin closed and a 120-second timeout. An
error stops the operation; a nonzero exit reports the builder's stderr. There is
no SessionStart rebuild or background job.

## Shell wrappers

Shell wrappers embed their absolute executable path in each function body,
quoted with zsh's `qq` encoding. They work when shell snapshots discard global
variables, and when the path contains spaces or newlines. The source path comes
from raw `funcsourcetrace`, not `%N` prompt expansion.
