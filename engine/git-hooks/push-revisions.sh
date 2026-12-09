#!/bin/sh
# Emit rev-list arguments for each pushed ref. New refs scan their full history:
# neither tracking refs nor destination advertisements are trusted exclusions.
# The owner may name already-reviewed commits (pre-push.<remote>.reviewedCommit, for
# example a merge commit the host created); a new ref then skips those that are its ancestors.
set -f   # Config values are split into words, never expanded as file patterns.
is_null() { case $1 in *[!0]*) return 1 ;; esac; }
reviewed=""
if git config --get "remote.$1.url" >/dev/null 2>&1; then
  for value in $(git config --get-all "pre-push.$1.reviewedCommit" 2>/dev/null); do
    commit=$(git rev-parse --verify --quiet "$value^{commit}") && reviewed="$reviewed $commit"
  done
fi
while read -r local_ref local_sha remote_ref remote_sha; do
  is_null "$local_sha" && continue
  if is_null "$remote_sha"; then
    exclusions=""
    for commit in $reviewed; do
      git merge-base --is-ancestor "$commit" "$local_sha" 2>/dev/null && exclusions="$exclusions ^$commit"
    done
    printf '%s %s%s\n' "$local_sha" "$local_sha" "$exclusions"
  else
    printf '%s %s..%s\n' "$local_sha" "$remote_sha" "$local_sha"
  fi
done
