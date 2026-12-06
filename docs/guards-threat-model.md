# Agent guards: threat model

## What the guards are

The guards inspect text in agent tool calls (Claude PreToolUse and native
Codex hooks) to stop honest mistakes and direct or common indirect tampering.
They inspect commands and paths without running the requested program to
discover its effects.

The protected controls include Git hooks and configuration, installed spellbook
sources, runtime configuration, the trust list and folder mappings, CI skip
markers in commit and PR text, and `.github/workflows/secret-scan.yml`.
Checks cover supported redirects and command operands, path normalization,
symlinks and hardlink aliases, protected ancestors, configuration overrides,
and literal input to mutating `xargs` commands. Unresolved inputs in these
supported forms fail closed. Read-only inspection remains available.
Commands after a literal `cd DIR &&` chain are resolved in `DIR`, as with
`git -C DIR`; literal `env -C DIR` / `env --chdir` is resolved the same way
for that command, and an unresolvable chdir fails closed for Git policy checks.
Argument text of a non-Git command, such as an Orca message,
is data: only Git `config`, `-c` and `--config-env` forms change Git
configuration.

### Scanner controls

- Writes to pre-push configuration are owner-only: set, unset, add, replace,
  section removal, `--edit`/`-e`, explicit config files, inline configuration
  and `GIT_CONFIG_*` assignments. Reads keep the get/list allowance.
- Scanner directory and executable names are owner-only text terms. The block
  message explains that the scanner runs automatically from the pre-push hook.
  Agents validate through `engine/git-hooks/pre-push` and never invoke the
  private scanner directly.
- Shell source protection covers `mv`, `rm`, `chmod`, `chown`, `ln`, `cp`
  destinations, and `find` deletion or `rm` execution against spellbook source
  directories and scanner parents. Home notation, case and path components are
  normalized. Reads and `cp` sources stay allowed, except scanner names.

### Credential links

The renderer case-folds canonical credential path components, and both sides of
`Read(...)` deny glob comparisons, before accepting environment links. This
covers exact, directory and wildcard denies with differing case.

## What the guards are not

These checks are **not a sandbox**. Accepted residual classes:

- Interpreter one-liners, such as `python -c`, `node -e`, and `perl -e`, can
  hide file writes or other effects inside program text.
- Scripts run from files, including `sh file` and `sed e file`, can perform
  actions whose contents the tool-call guard does not inspect.
- Rsync `--partial-dir` can create temporary files inside destination subfolders;
  the guard checks the named destination-relative directory, but does not model
  every per-file subfolder used by rsync.
- An unfamiliar wrapper can hide Git in an attached option value, such as
  `unknownwrap --opt=git`. Standalone Git words behind wrappers are inspected;
  the guard does not infer execution from arbitrary option values.
- Arbitrary variable indirection can assemble commands, paths, or metadata
  that the guard cannot recover from the visible call.
- Messages reused from revisions (`git commit -C/-c` and cherry-pick) can
  carry text that is not inspected. Commit, merge and tag `-F`/`--file` inputs
  are inspected for CI skip markers; unreadable files and stdin fail closed.
- Other content-from-file writes, archives and recursive copies can hide changes.
  This includes `git apply`, `git am`,
  `git stash pop`, `git pull`, `cp -r`, `tar -x`, `unzip`, and rsync without
  `--delete` into the repository. Commit templates (`git commit -t/--template`)
  are not inspected either. Commit, merge and tag with an editor override
  (`GIT_EDITOR`, `EDITOR`, `VISUAL` or `-c core.editor`) and no `-m` or `-F`
  fail closed.
- Revision content applied by history operations (`git revert`, `git merge`,
  `git cherry-pick`, `git rebase`, `git stash pop`, and `git commit-tree` plus
  `git update-ref`) can bring back an older `.github/workflows/secret-scan.yml`.
  Only `reset --hard`, `checkout`/`restore` with a source, `read-tree -u` and
  `checkout-index` with paths compare the workflow against `HEAD`; pathspec `.`
  is the repository worktree even when Git's cwd is a subdirectory. Commit,
  merge, cherry-pick, revert, rebase and am also check that the index (and, for
  commit, the worktree) still carries `HEAD`'s workflow, so whole-index
  replacements are stopped at the recorded commit. The weekly all-refs scan
  below is the backstop.
- Branch switches (`git switch`, `git checkout <branch>`) check out that
  branch's own workflow. This is legitimate and not compared against `HEAD`.
- A fresh clone has no installed repository hook. A push from that clone can
  reach GitHub without the local pre-push checks. `git -C <copied gitdir>`
  falls under this same accepted class.

Passing a guard does not prove safety or absence of secrets. Installed
repository hooks and the private scanner add checks but leave these residual
classes.

## The security floor

The GitHub secret-scan workflow is the floor, including the weekly full scan
of all refs (`--all`), covering branches and tags. Tag batches are covered by
this weekly scan. Without branch rules that require the workflow, nothing
enforces it before changes reach `main`. The agent guards protect the workflow file and reject visible workflow-skip
directives, but this does not make CI a pre-upload barrier.

**A CI finding means the secret is already on GitHub: rotate it.** Revoke or
replace the exposed credential; deleting the file or rewriting Git history
does not revoke the secret.

## Review rule

A new bypass inside an accepted residual class is recorded as a known limit;
it does not block the change. A bypass of a direct or common indirect form
that the guards claim to cover is a defect: reproduce it, add a regression
test, and fix it before approval. Changes to the accepted threat model are
owner decisions, rather than an implicit expansion of the guard's promises.
