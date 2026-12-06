#!/bin/sh
# The pre-push security check, pushing from a throwaway repository to a throwaway bare remote.
SRC=$(cd "$(dirname "$0")/.." && pwd -P); fail=0
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
check() { if [ "$2" -eq 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
mkdir -p "$T/ai/engine/git-hooks" "$T/ai/local/scripts/git-hooks"
# Ordinary content tests need a scanner even when the owner requires one globally.
scanner="$T/ai/local/scripts/git-hooks/pre-push-scan"
printf '#!/bin/sh\ncat >/dev/null\nexit 0\n' >"$scanner"
chmod +x "$scanner"
cp "$SRC/engine/git-hooks/pre-push" "$T/ai/engine/git-hooks/" && cp "$SRC/engine/git-hooks/secret-patterns.ere" "$SRC/engine/git-hooks/home-path.ere" "$SRC/engine/git-hooks/overlay-list.sh" "$SRC/engine/git-hooks/validate-patterns.sh" "$SRC/engine/git-hooks/check-file-names.sh" "$SRC/engine/git-hooks/text-diff.py" "$SRC/engine/git-hooks/push-revisions.sh" "$T/ai/engine/git-hooks/"
cp "$SRC/engine/git-hooks/static-scan" "$SRC/engine/git-hooks/static-scan.py" "$T/ai/engine/git-hooks/"
cp -R "$SRC/engine/git-hooks/semgrep" "$T/ai/engine/git-hooks/"
mkdir -p "$T/tools"
printf '#!/bin/sh\nexit 0\n' >"$T/tools/gitleaks"
printf '#!/bin/sh\nprintf '\''{"results":[],"errors":[]}\\n'\''\n' >"$T/tools/semgrep"
chmod +x "$T/tools/"*
PATH="$T/tools:$PATH"; export PATH
GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1; export GIT_CONFIG_GLOBAL GIT_CONFIG_NOSYSTEM
printf 'acme-corp\n' >"$T/ai/local/denylist"
git init -q --bare "$T/remote.git"
R="$T/repo"; git init -q "$R" && git -C "$R" remote add origin "$T/remote.git"
ln -s "$T/ai/engine/git-hooks/pre-push" "$R/.git/hooks/pre-push"
NOREPLY=1+someone@users.noreply.github.com
git -C "$R" config user.name someone && git -C "$R" config user.email "$NOREPLY"
commit() { printf '%s\n' "$2" >"$R/$1" && git -C "$R" add "$1" && git -C "$R" commit -qm "${3:-x}" --no-verify; }
push() { git -C "$R" push -q origin HEAD:main >/dev/null 2>&1; }
reset_to_remote() { git -C "$R" reset -q --hard origin/main 2>/dev/null; }

commit a.md "a generic line"
( push ); check "clean first push passes (new branch, all history checked)" "$?"
git -C "$R" fetch -q origin
# A gitlink may reference an object absent from the superproject object store.
subsha=1111111111111111111111111111111111111111
git -C "$R" update-index --add --cacheinfo "160000,$subsha,catalog/plugins/spells"
git -C "$R" commit -qm 'add submodule' --no-verify
( push ); check "gitlink addition passes without reading submodule content" "$?"
git -C "$R" fetch -q origin
subsha=2222222222222222222222222222222222222222
git -C "$R" update-index --cacheinfo "160000,$subsha,catalog/plugins/spells"
git -C "$R" commit -qm 'bump submodule' --no-verify
( push ); check "gitlink pointer bump passes" "$?"
git -C "$R" fetch -q origin
commit b.md "key AKIA$(printf 'A%.0s' 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16)"
( ! push ); check "secret blocked" "$?"
commit c.md "harmless"; git -C "$R" rm -q b.md && git -C "$R" commit -qm cleanup --no-verify
( ! push ); check "secret added then removed in history still blocked" "$?"; reset_to_remote
commit d.md "see /Us""ers/someone/notes"
( ! push ); check "absolute home path blocked" "$?"; reset_to_remote
commit e.md "works at ACME-Corp"
( ! push ); check "denylist name in content blocked" "$?"; reset_to_remote
commit f.md "generic" "fix for acme-corp"
( ! push ); check "denylist name in commit message blocked" "$?"; reset_to_remote
commit g.md "mail me at someone@private-domain.$(printf dev)"
( ! push ); check "personal email in content blocked" "$?"; reset_to_remote
commit h.md "contact: you@example.com or me@host.invalid"
( push ); check "example.com and .invalid emails pass" "$?"; git -C "$R" fetch -q origin
git -C "$R" config user.email someone@private.invalid; commit i.md "generic"
( ! push ); check "non no-reply author email blocked" "$?"
git -C "$R" config --add pre-push.allowedEmail Someone@Private.Invalid
( push ); check "email in pre-push.allowedEmail passes (case-insensitive)" "$?"; git -C "$R" fetch -q origin
git -C "$R" config --unset-all pre-push.allowedEmail; git -C "$R" config user.email "$NOREPLY"
git -C "$R" config user.name acme-corp; commit i2.md "generic"
( push ); check "denylisted account name in a no-reply identity passes" "$?"; git -C "$R" fetch -q origin; git -C "$R" config user.name someone
commit j.md "key AKIA$(printf 'A%.0s' 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16)"
( ! PRE_PUSH_CHECK=off push ); check "environment variable cannot bypass hook" "$?"
reset_to_remote; git -C "$R" fetch -q origin
commit m.md "mail me at real@private-domain.$(printf dev) or you@example.com"
( ! push ); check "a real address on the same line as an allowed one is still blocked" "$?"; reset_to_remote
python3 -c "
import random, sys
random.seed(3)
sys.stdout.buffer.write(bytes([0xff, 0xd8]) + bytes(random.randrange(256) for _ in range(40000)) + bytes([0xe9, 0x80, 0xc3]))
" >"$R/a.jpg"; git -C "$R" add a.jpg && git -C "$R" commit -qm bin --no-verify
commit z.md "works at ACME-Corp"
( ! LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 push ); check "denylisted line after a binary file is blocked (UTF-8 locale)" "$?"; reset_to_remote
for name in 'sp ace.bin' id_rsa x.pem; do
  printf '\000acme-corp\n%s\n' "$(printf 'a%.0s' 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31)" >"$R/$name"
  git -C "$R" add "$name" && git -C "$R" commit -qm binary --no-verify
  case "$name" in
    'sp ace.bin') ( push ); check "binary content patterns pass" "$?"; git -C "$R" fetch -q origin ;;
    *) ( ! push ); check "binary credential filename $name blocked" "$?" ;;
  esac
  reset_to_remote
done
mkdir -p "$T/stubbin"; printf '#!/bin/sh\nexit 2\n' >"$T/stubbin/awk"; chmod +x "$T/stubbin/awk"
commit n.md "harmless"
( ! PATH="$T/stubbin:$PATH" push ); check "a failing awk blocks the push" "$?"; reset_to_remote
# Both stages consume identical input, including an empty/deletion-only push.
mkdir -p "$T/ai/local/scripts/git-hooks"
scanner="$T/ai/local/scripts/git-hooks/pre-push-scan"
printf '#!/bin/sh\nprintf "%%s\\n" "$@" >"$0.args"\ncat >"$0.stdin"\nexit "${SCAN_EXIT:-0}"\n' >"$scanner"
chmod +x "$scanner"
printf 'refs/heads/main 0000000000000000000000000000000000000000 refs/heads/main 0000000000000000000000000000000000000000\n' >"$T/input"
run_hook() { (cd "$R" && "$T/ai/engine/git-hooks/pre-push" origin "$T/remote.git" <"$T/input") >"$T/output" 2>&1; }
( run_hook && cmp "$T/input" "$scanner.stdin" ); check "scanner receives identical stdin" "$?"
printf '%s\n' origin "$T/remote.git" >"$T/args"
git -C "$R" rev-parse HEAD >"$T/head"
printf 'refs/heads/main %s refs/heads/main %s\n' "$(cat "$T/head")" "$(git -C "$R" rev-parse origin/main)" >"$T/input"
( run_hook && cmp "$T/input" "$scanner.stdin" ); check "scanner runs after a clean content stage" "$?"
( cmp "$T/args" "$scanner.args" ); check "scanner receives remote arguments" "$?"
( ! SCAN_EXIT=7 run_hook ); check "scanner failure blocks push" "$?"
chmod -x "$scanner"
( ! run_hook ); check "non-executable scanner refused" "$?"
chmod +x "$scanner"; mv "$scanner" "$T/scanner"; ln -s "$T/scanner" "$scanner"
( ! run_hook ); check "symlink scanner refused" "$?"
rm "$scanner"
( run_hook && grep -q "optional extra scanner missing; skipped" "$T/output" ); check "missing extra scanner is skipped" "$?"
# The embedded reader also exercises both settings with isolated account lookup.
mv "$T/scanner" "$scanner"
: >"$T/ai/engine/git-hooks/secret-patterns.ere"; commit k.md "generic"
( ! push ); check "empty secret patterns fail closed" "$?"
exit $fail
