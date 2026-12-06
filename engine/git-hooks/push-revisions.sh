#!/bin/sh
# Emit rev-list arguments for each pushed ref. New refs scan their full history:
# neither tracking refs nor destination advertisements are trusted exclusions.
is_null() { case $1 in *[!0]*) return 1 ;; esac; }
while read -r local_ref local_sha remote_ref remote_sha; do
  is_null "$local_sha" && continue
  if is_null "$remote_sha"; then
    printf '%s %s\n' "$local_sha" "$local_sha"
  else
    printf '%s %s..%s\n' "$local_sha" "$remote_sha" "$local_sha"
  fi
done
