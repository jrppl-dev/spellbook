#!/bin/sh
# Input is a NUL-delimited Git name list, including empty credential files.
work=$(mktemp) || exit 1
trap 'rm -f "$work"' EXIT
tr '\000' '\n' <"${1:?usage: check-file-names.sh <nul-name-list>}" >"$work" || exit 1
grep -Ei '(^|/)(\.env|id_rsa[^/]*|[^/]*\.(pem|p12|pfx|keystore))$' "$work" >&2
status=$?
[ "$status" -eq 1 ]
