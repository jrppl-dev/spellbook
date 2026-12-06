# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems.

Report privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Only the maintainer can see the report.

Include what you found, how to reproduce it, and the impact you expect.

## Scope

In scope:

- Bypasses of the guards and git hooks (for example running a blocked command, writing to a protected path, skipping a pre-commit or pre-push check).
- Hooks, shims or install steps that run untrusted code or leak credentials.
- Secrets or personal data committed to the repository.

Out of scope: issues in Claude Code, Codex or third-party plugins themselves; report those to their maintainers.

## What to expect

You should get a first reply within 7 days. Fixes are released on `main`; there are no maintained older versions.
