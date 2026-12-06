#!/usr/bin/env bash
# Claude Code status line (terminal only, costs no model tokens). Reads the status JSON on stdin. Needs jq.
# Row 1: account, model, context, 5h and weekly quota. Row 2: skills, agents and MCP servers used this session.
# Every segment degrades to nothing when its data is absent.
set -u
in=$(cat)
# Remove Unicode C0, DEL and C1 before shell substitution or terminal output.
clean='gsub("[\u0000-\u001f\u007f-\u009f]"; "")'

fmt_epoch() { date -r "$1" +%H:%M 2>/dev/null || date -d "@$1" +%H:%M; }   # BSD, then GNU
# color by used%: green <70, yellow <90, red otherwise
col() { local p=${1%.*}; if [ "$p" -ge 90 ]; then printf '\033[31m'; elif [ "$p" -ge 70 ]; then printf '\033[33m'; else printf '\033[32m'; fi; }
rst=$'\033[0m'
want_slug=""

# Runtime layout: <root>/runtime/claude/<account>/<harness>.
row1=""
config=${CLAUDE_CONFIG_DIR:-}; config=${config%/}
case "$config" in
  */runtime/claude/*/*)
    harness=${config##*/}; parent=${config%/*}; account=${parent##*/}
    if [[ "$account" =~ ^[a-z0-9][a-z0-9_-]*$ && "$harness" =~ ^[a-z0-9][a-z0-9_-]*$ && "${parent%/*}" == */runtime/claude ]]; then
      row1="👤 $account/$harness"
    fi ;;
esac
command -v jq >/dev/null 2>&1 || exit 0
[ -n "$in" ] || exit 0
# One jq pass reads every field: one per line, control characters removed, empty when absent.
# tok is the real token count of the last request (input + cache creation + cache read).
{ IFS= read -r model; IFS= read -r ctx; IFS= read -r p5; IFS= read -r r5; IFS= read -r p7
  IFS= read -r win; IFS= read -r tok; IFS= read -r tp; IFS= read -r cwd; } < <(printf '%s' "$in" | jq -r "
  [ .model.display_name, .context_window.used_percentage,
    .rate_limits.five_hour.used_percentage, .rate_limits.five_hour.resets_at, .rate_limits.seven_day.used_percentage,
    .context_window.context_window_size,
    (.context_window.current_usage | if type == \"object\" then ((.input_tokens // 0) + (.cache_creation_input_tokens // 0) + (.cache_read_input_tokens // 0)) else null end),
    .transcript_path, (.workspace.current_dir // .cwd) ]
  | .[] | if . == null then \"\" elif type == \"string\" then $clean else tostring end" 2>/dev/null)
[ -n "$model" ] && row1+=" · 🤖 $model"

# Handoff bar. Every call re-sends the whole context, so cost per turn grows with the tokens sent, whatever the
# window size; sessions past ~150k are where the quota drains. Thresholds are therefore absolute tokens.
# Override with HANDOFF_WARN and HANDOFF_AT; the spell harness-tokens skill reads HANDOFF_AT as its projection limit.
HANDOFF_WARN=${HANDOFF_WARN:-100000}
HANDOFF_AT=${HANDOFF_AT:-150000}
# Without current_usage, estimate from used_percentage x window size and mark it with "~": the estimate
# overstated real usage (120k shown while /context reported 43k).
est=""
if [ -z "$tok" ] && [ -n "$ctx" ] && [ -n "$win" ]; then
  tok=$(awk -v p="$ctx" -v s="$win" 'BEGIN { printf "%d", p * s / 100 }'); est="~"
fi
if [ -n "$tok" ]; then
  filled=$(awk -v t="$tok" -v a="$HANDOFF_AT" 'BEGIN { n = int(t * 10 / a); if (n > 10) n = 10; print n }')
  bar=""; for i in 1 2 3 4 5 6 7 8 9 10; do [ "$i" -le "$filled" ] && bar+="▓" || bar+="░"; done
  # The window percentage only decides when tokens are estimated; real tokens win otherwise.
  if [ "$tok" -ge "$HANDOFF_AT" ] || { [ -n "$est" ] && [ "${ctx%.*}" -ge 90 ]; }; then
    c=$'\033[31m'; note=" 🔴 handoff now"; want_slug=1
  elif [ "$tok" -ge "$HANDOFF_WARN" ]; then c=$'\033[33m'; note=" ⚠ plan handoff"; want_slug=1
  else c=$'\033[32m'; note=""; fi
  row1+=" · 🧠 ${c}${bar} ${est}$((tok / 1000))k/$((HANDOFF_AT / 1000))k${note}${rst}"
elif [ -n "$ctx" ]; then
  row1+=" · 🧠 $(col "$ctx")${ctx%.*}%${rst} ctx"
fi
if [ -n "$p5" ]; then
  row1+=" · ⏳ 5h $(col "$p5")$((100 - ${p5%.*}))% left${rst}"
  [ -n "$r5" ] && row1+=" (resets $(fmt_epoch "$r5"))"
fi
[ -n "$p7" ] && row1+=" · 📅 week $(col "$p7")$((100 - ${p7%.*}))% left${rst}"

# Skills, subagents and MCP servers called in this session, from the transcript's tool_use blocks.
used=""
if [ -n "$tp" ] && [ -f "$tp" ]; then
  # The transcript grows by whole messages and is re-read on every refresh (and every 60 s): keep the result per transcript size,
  # in a per-user directory that must be ours (the cached text is printed to the terminal).
  size=$(wc -c <"$tp" | tr -d ' ')
  cdir=${TMPDIR:-/tmp}/cc-statusline-$(id -u); cache=$cdir/$(printf '%s' "$tp" | cksum | cut -d' ' -f1)
  usable=""; if [ -d "$cdir" ] && [ -O "$cdir" ] && [ ! -L "$cdir" ]; then usable=1; fi
  if [ -n "$usable" ] && [ -f "$cache" ] && [ "$(head -n 1 "$cache")" = "$size" ]; then
    # Recheck cached text too: it may predate sanitization or have been poisoned.
    used=$(tail -n +2 "$cache" | jq -Rrs "$clean" 2>/dev/null | LC_ALL=C tr -d '\000-\037\177')
  else
    used=$(grep -F '"tool_use"' "$tp" 2>/dev/null | jq -r '
      .message.content[]? | select(.type == "tool_use") |
      if .name == "Skill" then "📚 " + (.input.skill // empty)
      elif (.name == "Agent" or .name == "Task") then "🤝 " + (.input.subagent_type // "general-purpose")
      elif (.name | startswith("mcp__")) then "🔌 " + (.name | split("__")[1])
      else empty end | gsub("[\u0000-\u001f\u007f-\u009f]"; "")' 2>/dev/null \
      | awk '!seen[$0]++ { k = $1; sub(/^[^ ]+ /, ""); list[k] = list[k] (list[k] == "" ? "" : ", ") $0; if (!(k in order)) order[k] = ++n }
        END { for (k in order) slot[order[k]] = k; for (i = 1; i <= n; i++) printf "%s%s %s", (i > 1 ? " · " : ""), slot[i], list[slot[i]] }')
    ( umask 077; mkdir -p "$cdir" && [ -O "$cdir" ] && [ ! -L "$cdir" ] && printf '%s\n%s\n' "$size" "$used" >"$cache.$$" && mv "$cache.$$" "$cache" ) 2>/dev/null
  fi
fi

printf '%s\n' "$row1"
printf '%s\n' "${used:-🧰 none used}"
# Handoff command with a slug from the git branch (unless default), else the first words of the first prompt.
if [ -n "$want_slug" ]; then
  slugify() { tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]\{1,\}/-/g; s/^-//; s/-$//' | cut -c1-40 | sed 's/-$//'; }
  br=$(git -C "${cwd:-.}" symbolic-ref --short HEAD 2>/dev/null)
  case "$br" in main|master|"") slug="" ;; *) slug=$(printf '%s' "$br" | slugify) ;; esac
  if [ -z "$slug" ] && [ -n "$tp" ] && [ -f "$tp" ]; then
    slug=$(grep -F '"type":"user"' "$tp" 2>/dev/null | jq -r 'select(.isMeta != true) | .message.content
      | if type == "string" then . else (map(select(.type == "text") | .text) | join(" ")) end
      | select(length > 0 and (startswith("<") | not))' 2>/dev/null | head -1 \
      | awk '{ for (i = 1; i <= 4 && i <= NF; i++) printf "%s ", $i }' | slugify)
  fi
  printf '%s\n' "📋 copy: /spell:handoff ${slug:-<slug>}"
fi
exit 0
