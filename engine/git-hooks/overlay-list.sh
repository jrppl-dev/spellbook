#!/bin/sh
# Prints the entries of a list file in the machine overlay (local/<name>): one per line, without comments
# or blank lines, trimmed, a leading ~ expanded and a trailing / dropped. Prints nothing when the overlay has no such file.
repo="$(cd "$(dirname "$0")/../.." && pwd -P)"
# A hook run by git carries GIT_DIR and friends of the repository being committed or pushed (absolute from a worktree), which would
# override -C and read that repository's overlay instead of this harness's: clear them for this lookup.
common_dir=$(unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_PREFIX
  git -C "$repo" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || common_dir=
case "$(basename "$common_dir")" in
  .git) repo=$(dirname "$common_dir") ;;
esac
list="$repo/local/${1:?usage: overlay-list.sh <name>}"
[ -f "$list" ] || exit 0
[ -r "$list" ] || { echo "overlay-list: cannot read $list" >&2; exit 1; }
sed -e 's/[[:space:]]*#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d' -e "s|^~|$HOME|" -e 's|\(.\)/$|\1|' "$list"
