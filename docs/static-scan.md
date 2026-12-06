# Static scan

The scanner is versioned in `engine/git-hooks/static-scan`. The pre-push hook
runs it after the content and metadata checks and before the optional
owner-local extension.

## Requirements and policy

- Supported minimums: Gitleaks 8.30.1 and Semgrep 1.187.0, on `PATH`.
- `pre-push.requireScanner` governs whether both tools must be present. When it
  is false, a missing tool skips the built-in stage with one line.
- The policy reader uses the real account home from `pwd.getpwuid`. It reads
  `.gitconfig` and `.config/git/config` with explicit `--file` paths and a
  Git-free environment. Either file set to true requires the scanner. A read
  error in either file blocks.
- The hook has no environment bypass. The owner's escape hatch is
  `git push --no-verify` in their own terminal. Literal legacy bypass
  assignments are blocked by the text guard.

## Target selection

- Ref input is replayed through `push-revisions.sh`. Content and static stages
  share this selection, including when fetch and push URLs differ.
- New refs scan the full history of the pushed commit. Tracking refs and remote
  advertisements are untrusted and cannot exclude commits.
- Updated refs scan `remote_sha..local_sha`. Deleted refs have no commits. The
  range helper makes no remote queries.
- Every Git command uses `--literal-pathspecs`, so glob characters in file names
  cannot change target selection.

## Gitleaks

- Scans each `git log` range with `--redact` and its default detector
  configuration.
- Forces text patches, disables textconv and external diffs, and includes
  first-parent merge diffs.
- Repository allow directives and ignore files cannot suppress findings. The
  explicit ignore path is an empty file. Gitleaks 8.30.1 also reads the source
  ignore file regardless of that flag
  ([upstream](https://github.com/gitleaks/gitleaks/blob/v8.30.1/cmd/root.go#L279-L299)),
  so it runs against a private Git view of the same object database.
- Findings come from the redacted JSON report. Only the rule and
  `commit:file:line` are printed.

## Semgrep

- Scans regular blobs changed in every pushed commit, including intermediate
  commits and merge changes, extracted into temporary snapshots. Gitlinks and
  symlinks are skipped. Uncommitted files are never read.
- `nosem` suppression is disabled, the target size limit is removed, and the
  snapshot root has an explicit empty `.semgrepignore`.
- Pushed `.semgrep`-prefixed path components are copied under neutralized
  `_semgrep` names, keeping extensions so the code is still scanned. Existing
  underscore prefixes are escaped to avoid collisions. Findings map back to the
  original Git paths.
- Any skipped target blocks. Metrics and version checks are disabled. Rules are
  local; nothing is fetched from the registry.

## Rules

Vendored rules in `engine/git-hooks/semgrep/` are a bounded static baseline, not
data-flow analysis. They cover:

- hardcoded credential assignments, including token, private_key and
  client_secret names, and AWS access-key patterns;
- Python shell execution, `os.popen`, and insecure tempfile creation;
- `pickle.load`/`loads` and `yaml.load` without `SafeLoader`;
- shell `eval`, and piping downloads into a shell.

`eval(input(...))` and `exec(input(...))` are ERROR. Other dynamic evaluation is
WARNING. ERROR findings block; WARNING findings print. Reports show rule IDs and
committed locations only; scanner output never exposes matched secrets.

## Failure handling

Bad revisions, subprocess failures, malformed output and Semgrep analysis
errors fail closed.

## Tests

Unit tests stub the tools through `PATH` and isolate Git configuration. Policy
tests patch only the account lookup and read temporary config files. Real-tool
integration tests skip with an explicit message only when Gitleaks or Semgrep is
absent.
