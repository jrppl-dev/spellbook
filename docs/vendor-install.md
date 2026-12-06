# Vendor installation

**Vendor skills** are third-party skills that spellbook can install for you,
such as `find-skills` or the ECC skills. They are not stored in this repository.
Instead, the repository keeps a **pin** for each one: the exact version and a
fingerprint (digest) of the reviewed files. A skill is installed only if its
files match that fingerprint.

There are two ways to get them:

| Command | Use it when | Network |
|---|---|---|
| `spellbook vendor install` | Normal case: download the pinned versions and install the ones that match. | yes |
| `spellbook vendor seed --from <folder>` | You already have these skills installed somewhere, for example in an older setup, and want to reuse them without downloading. | no |

Both are owner operations: run them in your own terminal, not from an agent.
Both print `installed N, unchanged M, skipped K` and leave a working install in
place if anything fails.

The spells skills are separate: they come from the `catalog/plugins/spells`
submodule. See `engine/vendors/README.md` for where each pin came from and how
to update one.

## Install

`spellbook vendor install` downloads the pinned npm archives and skills.

- It requires confirmation from an owner terminal before fetching.
- It verifies actual archive bytes and skill tree digests. Tree hashes include
  executable bits and symlink targets.
- Patches must apply and produce the reviewed final digest.
- A failed fetch, patch or digest check keeps the working install. Verified
  replacements are published by rename, with rollback on error.
- Provider-specific builds use their catalog tool subdirectories. Installers run
  with temporary tool homes.
- It reports installed, unchanged and skipped totals, and each skip. Identical
  verified trees stay unchanged. Maintained forks count as skips. Rejected trees
  return nonzero.

## Execution policy

- No `npx`. npm scripts are disabled in the installer environment.
- Only verified dependency-free tarballs may run their Node binary: no
  `node_modules` entries and no `npm-shrinkwrap.json`. Other packages fail
  closed before execution, pending dependency-free packaging or an
  integrity-locked dependency installer. Current status per package is in
  `engine/vendors/README.md`.
- ECC is extracted without scripts or patches.
- Skill symlinks that escape their tree are rejected.

## Seed (offline)

`spellbook vendor seed --from <folder>` copies vendor skills from a folder where
they are already installed, instead of downloading them. It does not create or
change pins: each copied skill must match its existing pin, or it is skipped.

```sh
spellbook vendor seed --from ~/<old-setup>/skills
```

- It checks each skill against its final pin (after any patch), copies it into a
  private staging folder, and fingerprints only that copy.
- The folder can use the old store layout (`shared/<name>`, `claude/<name>`,
  `codex/<name>`) or a catalog layout (`<name>` or `<name>/<tool>`). A folder
  inside spellbook's own catalog is refused.
- It rejects special files and escaping links, and keeps working installs on
  failure.
- It reports each skipped skill and returns nonzero if any were skipped.
- It is owner-gated and never runs npm, network operations or source code.

## Tests

Vendor tests use synthetic skill trees, synthetic stores and local fake fetches.
They need no network and no installed vendors.
