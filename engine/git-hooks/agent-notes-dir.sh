#!/bin/sh
# Prints the agent notes directory (DESIGN.md, SELF_REVIEW.md, REVIEW.md) for the repository at $1 (default: cwd).
# $AGENT_NOTES_DIR wins; otherwise <harness>/state/notes/<repository>/<branch> (<harness> is $SPELLBOOK_ROOT, else this checkout), outside every repository so the notes
# are never committed. Prints nothing outside a git repository.
[ -n "${AGENT_NOTES_DIR:-}" ] && { printf '%s\n' "$AGENT_NOTES_DIR"; exit 0; }
repo_dir=${1:-.}
common=$(git -C "$repo_dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || exit 0
# Worktrees share the common dir, so every worktree of one repository gets the same name: <repo>/.git or a bare <repo>.git.
case $(basename "$common") in
  .git) repository=$(basename "$(dirname "$common")") ;;
  *) repository=$(basename "$common" .git) ;;
esac
branch=$(git -C "$repo_dir" symbolic-ref --quiet --short HEAD 2>/dev/null) \
  || branch="detached-$(git -C "$repo_dir" rev-parse --short HEAD 2>/dev/null)"
ai_home=${SPELLBOOK_ROOT:-$(cd "$(dirname "$0")/../.." && pwd -P)}
printf '%s\n' "$ai_home/state/notes/$repository/$(printf '%s' "$branch" | tr '/' '_')"
