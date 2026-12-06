# Installed vendors

Third-party skills are installed into the ignored catalog store, never committed.
Run `spellbook vendor install` from an owner terminal (TTY, outside an agent
session). It confirms the installation folder before fetching anything. Tests
use local fake sources and do not access the network.

`skills-cli.conf` pins the installer package and find-skills source file;
`skills-cli.skills` pins reviewed skill trees and, where applicable, patched
trees. `skills.buckets` selects provider-specific directories. The maintained
caveman and speak skills remain tracked and are never overwritten by this command.
`ecc.conf` pins the ECC archive; only skill entries from `ecc.allow` are installed.
`impeccable.conf` pins its installer archive. These manifests and patches were
ported from the previous harness. `installed.trees` adds final-tree pins for
find-skills, ECC and the two impeccable provider builds from the reviewed store.

All npm archives are fetched without lifecycle scripts and their actual bytes
are checked before execution/extraction. Installers run with a temporary HOME;
the impeccable installer may add hooks there, never to the owner's tool homes.
Every selected tree is checked before and after its patch, including executable
bits and symlink targets. Fetch, copy, patch and verification happen in temporary
directories. Each verified tree is published by rename with a backup and rollback on publish
failure. Fetch, patch and digest failures preserve the previous install and exit
nonzero. Symlinks escaping the skill directory are rejected.
`skills add <repo>` installs upstream HEAD, which may move: a mismatch requires
review and a manifest bump rather than bypassing verification. Update pins only after reviewing upstream changes.

Skills outside these manifests (for example local Orca/Unity integrations) are
owner-managed installations. They are ignored too and are not fetched here.

## Installer execution policy

All npm invocations set `npm_config_ignore_scripts=true` (and its uppercase
variant). After archive integrity verification, executable package tarballs are
inspected for runtime, optional and peer dependencies. Currently only packages
with no such dependencies are accepted. The verified JavaScript binary is run
directly with Node from an extracted temporary directory: no npx or dependency
installation occurs. Bundled/shrinkwrapped dependency verification is not yet
implemented, so archives declaring dependencies fail closed too.

Inspection of the actual pinned registry tarballs, with bytes matching the
committed SHA-512 pins, found:

- skills 1.7.2 declares tar and yaml dependencies, has no bundled dependencies
  and no npm-shrinkwrap.json.
- impeccable 4.5.2 declares five optional platform packages, has no bundled
  dependencies and no npm-shrinkwrap.json.

Both vendors therefore **fail closed before execution** under the current pins.
A reviewed dependency-free package or a committed integrity lock with a separate
safe installation implementation is required to enable them. Existing installed
skills are preserved. ECC is only extracted and does not execute package code;
no ECC patch is applied. Tests use local package fixtures, never the network.

## Offline seed at cut-over

Run `spellbook vendor seed --from /path/to/installed/skills` in an owner terminal.
The source is the old skills store with `shared/<name>`, `claude/<name>` and
`codex/<name>` directories. A separate catalog-shaped store (`<name>` or
`<name>/<tool>`) is also accepted. The source path is resolved canonically;
paths inside the destination harness's own catalog are refused, including aliases.
The maintained caveman and speak skills are never replaced.

Seed uses the final pins: the fourth column for patched skills, otherwise the
third column, plus the full-tree pins in `installed.trees`. In particular,
find-skills uses its final full-tree digest, never its SKILL.md-only digest.
Each source is copied privately through `install_tree(source, dest, pin, pin)`;
only the staged copy is hashed. No npm, network, patches or source code execute.
Escaping links and special files are refused. A missing or mismatching skill is
reported as skipped, preserves any working install, and does not stop checks of
other skills. Any skipped skill makes the command exit nonzero. Successful
verified trees are published by rename with the existing rollback protection.

Pin provenance: no `skills-cli.skills` digest was recomputed for this rebuild;
its rows were copied from the legacy manifest. That manifest records hashes of
reviewed installed copies, rather than upstream commit identifiers. Independent
upstream review was not repeated during this port. The `installed.trees` pins
were computed from migrated old-store copies in T16 (including find-skills after
its local patch, ECC and provider-specific impeccable builds), rather than newly
reviewed upstream trees. Seed confirms equality with those recorded installations;
it does not upgrade their provenance to a fresh upstream review.
