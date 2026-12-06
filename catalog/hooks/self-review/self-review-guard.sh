#!/bin/sh
# Exit 2 blocks `git commit` (any option spelling; merge, cherry-pick and revert are not gated) while a DESIGN.md exists in the notes directory and the self-review, plan review or independent review is incomplete.
# The off switch is for the user's own shell; git-hooks-guard.py blocks an agent from setting it. Without jq the command cannot be read, so it is blocked.
[ "${SELF_REVIEW_GUARD:-on}" = off ] && exit 0
command -v jq >/dev/null 2>&1 || { echo "self-review-guard: jq is missing, so this command could not be checked; install jq." >&2; exit 2; }
in=$(cat)
cmd=$(printf '%s' "$in" | jq -r 'if type != "object" then error("hook input must be an object") else .tool_input.command // empty end') || { echo "self-review-guard: unreadable hook input; command blocked" >&2; exit 2; }
# Is `commit` the subcommand of some git call in the command? Split into simple commands, drop quotes and brackets so `sh -c "git ..."` and
# `$(git ...)` are read too, then skip git's own options (those taking a value skip it as well): --no-pager, -P, -c k=v, -C dir, --git-dir=x ...
is_git_commit() {
  printf '%s\n' "$1" | tr ';&|' '\n\n\n' | sed "s/[[:space:]\"'\`(){}]/ /g" | awk '
    BEGIN { n = split("-C -c --git-dir --work-tree --namespace --super-prefix --config-env --exec-path --attr-source", v, " "); for (k = 1; k <= n; k++) takes[v[k]] = 1 }
    { for (i = 1; i <= NF; i++) if ($i == "git" || $i ~ /\/git$/) {
        j = i + 1
        while (j <= NF && $j ~ /^-/) j += ($j in takes) ? 2 : 1
        if ($j == "commit") found = 1
      } }
    END { exit found ? 0 : 1 }'
}
is_git_commit "$cmd" || exit 0
cwd=$(printf '%s' "$in" | jq -r '.cwd // empty')
# The commit's repository, not the session's: `git -C <dir>` or a leading `cd <dir> &&` (or `;`) wins over the cwd.
# Both patterns are anchored so text inside a commit message cannot match.
target=$(printf '%s' "$cmd" | head -n 1 | sed -nE 's/^[[:space:]]*cd +("([^"]+)"|'"'"'([^'"'"']+)'"'"'|([^ ;&]+)) *(&&|;).*/\2\3\4/p')
[ -n "$target" ] || target=$(printf '%s' "$cmd" | head -n 1 | sed -nE 's/^([^"'"'"']*[;&|] *)?git +-C +("([^"]+)"|'"'"'([^'"'"']+)'"'"'|([^ ]+)) +commit.*/\3\4\5/p')
case $target in
  "~") target=$HOME ;;
  "~/"*) target=$HOME/${target#\~/} ;;
  /*|"") ;;
  *) target=${cwd:-.}/$target ;;
esac
[ -n "$target" ] && [ -d "$target" ] && cwd=$target
dir=$("$(dirname "$0")/../../../engine/git-hooks/agent-notes-dir.sh" "${cwd:-.}") || { echo "self-review-guard: notes lookup failed; command blocked" >&2; exit 2; }
[ -n "$dir" ] || { echo "self-review-guard: empty notes directory; command blocked" >&2; exit 2; }
[ -f "$dir/DESIGN.md" ] || exit 0
file="$dir/SELF_REVIEW.md"
missing=""
for label in "Duplicated Code" "Primitive Obsession" "Mysterious Name" "Feature Envy" "Repeated Switches" "Speculative Generality" "Comments" "Mutable Data" "Mock-heavy tests" "Layer leak" "Regression"; do
  grep -qE "^[-* ]*${label}: (clean|fixed): .+" "$file" 2>/dev/null || missing="$missing, $label"
done
grep -qE '^Plan review: passed: .+' "$dir/DESIGN.md" 2>/dev/null || missing="$missing, Plan review line in DESIGN.md"
grep -qE '^Must-fix: 0[[:space:]]*$' "$dir/REVIEW.md" 2>/dev/null || missing="$missing, REVIEW.md with 'Must-fix: 0'"
[ -z "$missing" ] && exit 0
echo "Self-review incomplete in $file. Missing or malformed: ${missing#, }. Write one line per item as '<label>: clean: <evidence>' or '<label>: fixed: <what>', then retry the commit." >&2
exit 2
