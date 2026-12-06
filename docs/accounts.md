# Accounts and harnesses

An account identifies a login. A harness selects profile files.

## Resolution

- Terminal launches and sync resolve account and harness independently: the
  nearest folder mapping first, then the configured default account and profile.
- Orca ignores the working directory and folder mappings. It uses explicit flags
  or the configured defaults, with global recipes only.
- Folder maps accept two or three columns. Owner-gated `spellbook use` writes
  path, account and harness.
- `--profile` is a deprecated alias and prints a warning. Arguments after `--`
  belong to the launched tool.

## Account directories

- Every new account directory gets a regular `.spellbook-account` marker file.
  Only marked directories are accounts.
- Unmarked and old-layout runtime folders are refused with a one-line
  instruction to remove or move them by hand. There is no automatic migration.
- An account name cannot equal any global, local or trusted project harness
  name, and a harness name cannot equal an existing account name. Resolution and
  `spellbook use` enforce both directions.

## Credentials

Claude keeps one login per home. Its keychain login is tied to the runtime
folder path, so moving a runtime folder requires a new login.

Codex harness homes link `auth.json` to their account's shared file.
Preparation and post-run recovery run under the tool lock. If a regular file
replaces the link, its nanosecond mtime is compared only with the same account's
shared file:

- newer credentials atomically replace the shared file;
- a missing shared file is populated;
- older or equal replacements are discarded.

The symlink is then restored. Unexpected symlinks and nonregular credential
files are refused. Recovery never reads credentials from another account.

Guards protect shared credentials, account markers, harness controls and old
runtime control paths. Approval capture follows the chosen home.

## Naming

Versioned examples use placeholder account and harness names. Project-specific
identifiers belong in ignored `local/` files.
