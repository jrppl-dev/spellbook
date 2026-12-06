# Policy Guards

## Authorization
- Destructive operations, external writes and external messages need explicit user approval for that action, within the requested scope. Never expose credentials.
- Dangerous decisions default to no. Before seeking informed authorization, explain risk, reach and safer alternative. Applies to widening trust or effects that cannot be cleanly undone: inbound access, new tools or credentials, privileged access from untrusted input, disabling guards or checks, public exposure, data loss.

## Commits
- No secrets or credentials in commits or code. Never bypass hooks (--no-verify, git commit -n, core.hooksPath or equivalent). Fix a blocked commit.
- Stage files by name. Read the staged list before committing.
- Check harness instruction files and session material for personal data before committing or publishing them.

## Directories and guards
- Versioned harness and plugin files use repository-relative paths, conventional ~/.spellbook paths and configured tools' default locations. Resolve catalog/, profiles/, runtime/ and state/ relative to the selected harness. Never embed installation paths.
- Developer-specific directories, identities, employer systems, accounts, connectors, tokens and read-only procedures belong in unversioned local/. Personal rule sets live at local/rules/<name>/ and the profile must select them explicitly.
- Safety guards always come from the global install. A trusted project install may add guards, never replace global ones. Vanilla includes only the git-hook bypass guard; self-review and the PR-comment ban are optional pieces.
