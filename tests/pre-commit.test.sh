#!/bin/sh
# The core pre-commit guard, in a throwaway repository wired like ~/.spellbook.
SRC=$(cd "$(dirname "$0")/.." && pwd -P); fail=0
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
# Each assertion runs inline; check records its exit status.
check() { if [ "$2" -eq 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
mkdir -p "$T/engine/git-hooks" && cp "$SRC/engine/git-hooks/pre-commit" "$T/engine/git-hooks/" && cp "$SRC/engine/git-hooks/secret-patterns.ere" "$SRC/engine/git-hooks/home-path.ere" "$SRC/engine/git-hooks/home-dir-allow.ere" "$SRC/engine/git-hooks/overlay-list.sh" "$SRC/engine/git-hooks/validate-patterns.sh" "$SRC/engine/git-hooks/check-file-names.sh" "$SRC/engine/git-hooks/text-diff.py" "$T/engine/git-hooks/"
git -C "$T" init -q && git -C "$T" config core.hooksPath engine/git-hooks
git -C "$T" config user.email t@example.invalid && git -C "$T" config user.name t
printf '/local/\n' >"$T/.gitignore"
commit_file() { printf '%s\n' "$2" >"$T/$1" && git -C "$T" add -f "$1" && git -C "$T" commit -qm x >/dev/null 2>&1; }
discard_change() { git -C "$T" reset -q --hard 2>/dev/null; git -C "$T" rm -rq --cached local 2>/dev/null; rm -rf "$T/local"; }

commit_file ok.md "a generic rule"; check "clean change passes without a denylist" $?
home_path="/Us""ers/someone/x"
! commit_file home.md "see $home_path"; check "absolute home path blocked" $?; discard_change
commit_file url.md "https://example.edu/home/someone/page.html"; check "a URL with a /home/ segment passes" $?
: >"$T/engine/git-hooks/secret-patterns.ere"
! commit_file empty.md "generic rule"; check "empty secret-pattern file fails closed" $?; discard_change
printf " \n\t\n" >"$T/engine/git-hooks/secret-patterns.ere"
! commit_file whitespace.md "generic rule"; check "whitespace-only secret-pattern file fails closed" $?; discard_change
printf "broken(\n" >"$T/engine/git-hooks/secret-patterns.ere"
! commit_file malformed.md "generic rule"; check "malformed secret-pattern file fails closed" $?; discard_change
cp "$SRC/engine/git-hooks/secret-patterns.ere" "$T/engine/git-hooks/secret-patterns.ere"
! commit_file s.md "ghp_$(printf "a%.0s" 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31)"; check "secret blocked" $?; discard_change
mkdir -p "$T/local"; printf '# private names\nacme-corp\n\n' >"$T/local/denylist"
! commit_file d.md "works at ACME-Corp"; check "denylist name blocked, case-insensitive" $?; discard_change
mkdir -p "$T/local"; printf 'acme-corp\n' >"$T/local/denylist"
commit_file ok2.md "another generic rule"; check "clean change passes with a denylist" $?
! commit_file local/notes.md "x"; check "staged overlay file blocked" $?; discard_change
mkdir -p "$T/local"; printf '#only a comment\n\n' >"$T/local/denylist"
commit_file ok3.md "plain"; check "comment-only denylist blocks nothing" $?
printf 'acme-corp\n' >"$T/local/denylist"; printf 'acme-corp legacy\nkeep\n' >"$T/old.md"; git -C "$T" add old.md; git -C "$T" commit -q --no-verify -m seed
printf "keep\n" >"$T/old.md" && git -C "$T" commit -qam y >/dev/null 2>&1; check "removing a denied line is allowed" $?
discard_change; mkdir -p "$T/local" && git -C "$T/local" init -q && printf x >"$T/local/a" && git -C "$T/local" add a && git -C "$T/local" -c user.email=t@example.invalid -c user.name=t commit -qm x
! { git -C "$T" add -f local 2>/dev/null && git -C "$T" commit -qm z >/dev/null 2>&1; }; check "overlay as a nested repository (gitlink) blocked" $?
discard_change
! commit_file h2.md "HOME=$(printf /Us)ers/someone"; check "home path at the end of a line blocked" $?; discard_change
! commit_file pp.md "++ $home_path"; check "added line starting with ++ is still checked" $?; discard_change
! commit_file t.md "key sk-proj-$(printf "b%.0s" 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22)"; check "new token formats blocked" $?; discard_change
mkdir -p "$T/local"; printf 'foo(\n' >"$T/local/denylist"
! commit_file bad.md "anything"; check "unreadable denylist pattern fails closed" $?; discard_change
secret="ghp_$(printf "c%.0s" 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31)"
printf '%s\n' "$secret" >"$T/leak.md"; git -C "$T" add leak.md; report=$(git -C "$T" commit -qm s 2>&1)
printf "%s" "$report" | grep -q "leak.md" && ! printf "%s" "$report" | grep -q "$secret"; check "a matched secret is reported by file, never echoed" $?; discard_change

rep() { printf "%s" "$1" | awk -v n="$2" '{ s = ""; for (i = 0; i < n; i++) s = s $0; printf "%s", s }'; }
fmt=0
for sample in "AIza$(rep a 35)" "npm_$(rep b 36)" "glpat-$(rep c 20)" "sk_live_$(rep d 16)" "eyJ$(rep a 12).eyJ$(rep b 12).$(rep c 12)" "Authorization: Bearer $(rep e 32)"; do
  fmt=$((fmt + 1)); ! commit_file fmt.md "$sample"; check "secret format $fmt (Google, npm, access token, Stripe, JWT, Bearer) blocked" $?; discard_change
done
commit_file bearer.md "Authorization: Bearer <token>"; check "a short Bearer placeholder passes" $?
# Binary content: in a UTF-8 locale awk used to abort on the first invalid byte sequence and the hook then passed the lines after it.
make_binary() { python3 -c "
import random, sys
random.seed(7)
body = bytes(random.randrange(256) for _ in range(40000))
sys.stdout.buffer.write(bytes([0xff, 0xd8, 0xff, 0xe0]) + body + bytes([0xe9, 0x80]) + sys.argv[1].encode() + bytes([0xc3]))
" "$2" >"$T/$1"; }
commit_paths() { git -C "$T" add -f "$@" && LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 git -C "$T" commit -qm x >/dev/null 2>&1; }
mkdir -p "$T/local"; printf 'acme-corp\n' >"$T/local/denylist"
make_binary a.jpg "metadata"; printf 'works at ACME-Corp\n' >"$T/z.md"
! commit_paths a.jpg z.md; check "denylisted line after a binary file is still blocked (UTF-8 locale)" $?; discard_change
mkdir -p "$T/local"; printf 'acme-corp\n' >"$T/local/denylist"
make_binary b.jpg "owner acme-corp"
commit_paths b.jpg; check "denylisted name inside a binary file passes" $?; discard_change
make_binary c.jpg "token ghp_$(printf "d%.0s" 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31)"
! commit_paths c.jpg; check "secret inside a binary file is blocked" $?; discard_change
for name in id_rsa x.pem; do
  make_binary "$name" "plain"
  ! commit_paths "$name"; check "binary credential filename $name is blocked" $?; discard_change
done
make_binary d.jpg "plain"; printf 'generic text\n' >"$T/y.md"
commit_paths d.jpg y.md; check "clean binary plus text commits" $?
mkdir -p "$T/stubbin"; printf '#!/bin/sh\nexit 2\n' >"$T/stubbin/awk"; chmod +x "$T/stubbin/awk"
printf 'harmless\n' >"$T/x.md"; git -C "$T" add x.md
! PATH="$T/stubbin:$PATH" git -C "$T" commit -qm x >/dev/null 2>&1; check "a failing awk blocks the commit instead of passing it" $?; discard_change
# Home folders (policy-guards.md, Directories): only the harness's own folders and the tools' default locations.
mkdir -p "$T/a/local"
! commit_file a/local/x.md "generic"; check "local/ below the root is never committed" $?; discard_change
for ref in '~/projects/x' '$HOME/notes' '"$HOME"/notes' '${HOME}/notes' '__HOME__/notes' 'Path.home() / "notes"'; do
  ! commit_file dev.md "see $ref"; check "developer folder blocked: $ref" $?; discard_change
done
n=0
for ref in '~/.spellbook-foo/x' '~/.spell-x' '~/.claude-extra' '$HOME/.config/tool' '~/<dir>' '~/.<tool>-<slug>' 'see ~/.spellbook.'; do
  n=$((n + 1)); commit_file ok-home-$n.md "$ref"; check "allowed or placeholder passes: $ref" $?
done
printf '~/.spellbook and ~/notes\n' >"$T/two.md"; git -C "$T" add two.md; report=$(git -C "$T" commit -qm two 2>&1)
printf "%s" "$report" | grep -q "two.md: notes"; check "second reference on a line is checked and named" $?; discard_change
mkdir -p "$T/tests" "$T/docs"
commit_file tests/x.sh "HOME=\$T; cd \$HOME/dev"; check "test folder may name fixture folders" $?
commit_file x.test.sh "cd \$HOME/dev"; check "test file name (.test.) may name fixture folders" $?
commit_file test_x.py "cd \$HOME/dev"; check "test file name (test_) may name fixture folders" $?
mkdir -p "$T/docs"
! commit_file docs/x.md "cd \$HOME/dev"; check "the same line outside tests is blocked" $?; discard_change
mkdir -p "$T/local"; ! commit_file "local/$(printf "\303\251").md" "generic"; check "a quoted (non-ASCII) name under local/ is blocked" $?; discard_change
commit_file refs.md "git show HEAD~/x and http://a/~/b"; check "HEAD~/x and a URL path segment are not home references" $?
! commit_file p.md "Path.home()/\"notes\""; check "Path.home()/\"notes\" without spaces is blocked" $?; discard_change
mkdir -p "$T/sp ace"; printf '~/notes\n' >"$T/sp ace/x.md"; git -C "$T" add "sp ace/x.md"; report=$(git -C "$T" commit -qm sp 2>&1)
printf "%s" "$report" | grep -q "sp ace/x.md: notes"; check "a file name with a space is reported whole" $?; discard_change
mv "$T/engine/git-hooks/home-dir-allow.ere" "$T/allow.bak"
! commit_file m.md "generic"; check "missing home-folder allow list fails closed" $?; discard_change
: >"$T/engine/git-hooks/home-dir-allow.ere"
! commit_file e.md "generic"; check "empty home-folder allow list fails closed" $?; discard_change
printf 'broken(\n' >"$T/engine/git-hooks/home-dir-allow.ere"
! commit_file i.md "generic"; check "invalid home-folder allow list fails closed" $?; discard_change
mv "$T/allow.bak" "$T/engine/git-hooks/home-dir-allow.ere"
exit $fail
