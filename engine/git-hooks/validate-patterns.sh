#!/bin/sh
file=${1:?usage: validate-patterns.sh <pattern-file>}
[ -r "$file" ] || exit 1
count=$(awk 'NF { count++ } END { print count+0 }' "$file") || exit 1
[ "$count" -gt 0 ] || exit 1
grep -E -f "$file" /dev/null >/dev/null 2>&1
status=$?
[ "$status" -le 1 ]
