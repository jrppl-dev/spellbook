# Source this file to route terminal tools through spellbook.
typeset -g _spellbook_executable="${${funcsourcetrace[1]%:*}:A:h}/spellbook"

# Shell snapshots preserve function bodies but may discard global variables.
eval 'spellbook() { command '${(qq)_spellbook_executable}' "$@"; }'
eval 'claude() { command '${(qq)_spellbook_executable}' claude "$@"; }'
eval 'codex() { command '${(qq)_spellbook_executable}' codex "$@"; }'
unset _spellbook_executable
