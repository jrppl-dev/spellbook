# Project-specific development harness

A harness selects instructions and tools; an account selects login identity. Keep project names, account names, absolute paths and private recipe details in ignored `local/` files. Use neutral placeholders in tracked documentation.

## Recipe placement

Private profiles in `local/profiles/` shadow `profiles/` within each root. Trusted project recipes precede global recipes. Listing, showing, launching, syncing and folder mappings use these recipes; account namespace checks include them.

Keep a project recipe and its private pieces under ignored `local/` paths:

```text
local/profiles/project-dev.toml
local/rules/project/session.md
local/skills/<project-skill>/
local/plugins/project-plugin.toml
local/plugins/project-marketplace/.claude-plugin/marketplace.json
local/plugins/project-marketplace/plugins/<project-plugin>/
```

## Profile template

Replace placeholder names with local values. Keep project identifiers and resolved paths out of versioned files.

```toml
tools = ["claude"]
rules = ["core", "<project-rule>"]
skills = ["<project-skill>"]
hooks = ["boot", "guards"]
plugins = ["<project-plugin>"]
settings = ["permissions"]

[links]
"project.env" = "~/<project>/.env"
```

## Directory-backed plugin template

When a plugin source needs a marketplace manifest, keep a local descriptor and matching manifest together.

`local/plugins/project-plugin.toml`:

```toml
name = "<project-plugin>"
source = { path = "project-marketplace" }
marketplace = "<marketplace-name>"
plugins = ["<plugin-id>"]
```

`marketplace.json`:

```json
{
  "name": "<marketplace-name>",
  "owner": { "name": "<maintainer>" },
  "plugins": [{ "name": "<plugin-id>", "source": "./plugins/<project-plugin>" }]
}
```

Select the recipe from an owner terminal with an available account identifier:

```sh
spellbook use --account account-a project-dev
```

Keep credentials and installed plugin caches in their normal runtime locations. The [plugin installation notes](plugin-install.md) describe runtime installation behavior.
