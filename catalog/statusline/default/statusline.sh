#!/usr/bin/env bash
# Claude Code status line (terminal only, costs no model tokens). Reads the status JSON on stdin. Needs jq.
# Green-on-black "digital rain" look. One short row per group, each padded with rain to the terminal width:
#   OPERATOR (account, login email) · CONSTRUCT (model, context signal) · UPLINK (5h and weekly quota left)
#   · PROGRAMS (skills, agents and MCP servers used this session) · EXIT (handoff command, only when due).
# Width: STATUSLINE_WIDTH, else COLUMNS, else the controlling terminal; unknown width means no padding.
# Every segment degrades to nothing when its data is absent.
set -u
in=$(cat)
# Remove Unicode C0, DEL and C1 before shell substitution or terminal output.
clean='gsub("[\u0000-\u001f\u007f-\u009f]"; "")'

fmt_epoch() { date -r "$1" +%H:%M 2>/dev/null || date -d "@$1" +%H:%M; }   # BSD, then GNU
rst=$'\033[0m'
dark=$'\033[38;5;22m'; dim=$'\033[38;5;28m'; green=$'\033[38;5;46m'; glow=$'\033[1;38;5;157m'
amber=$'\033[38;5;214m'; red=$'\033[38;5;196m'
# color by used%: green <70, amber <90, red otherwise
col() { local p=${1%.*}; if [ "$p" -ge 90 ]; then printf '%s' "$red"; elif [ "$p" -ge 70 ]; then printf '%s' "$amber"; else printf '%s' "$green"; fi; }
GAUGE=20
# gauge <filled 0-GAUGE> <color>: one continuous line, the empty part in dark green
gauge() {
  local i on="" off=""
  for (( i = 1; i <= GAUGE; i++ )); do [ "$i" -le "$1" ] && on+="━" || off+="━"; done
  printf '%s%s%s%s%s' "$2" "$on" "$dark" "$off" "$rst"
}
# label <NAME>: block marker and padded upper-case label
label() { printf '%s▌%s%-10s%s' "$green" "$dim" "$1" "$rst"; }
sep="${dark} ┃ ${rst}"
# visible <text>: terminal cells, color codes excluded
visible() { printf '%s' "$1" | sed $'s/\033\\[[0-9;]*m//g' | LC_ALL=en_US.UTF-8 wc -m | tr -d ' '; }
# pad <text> <cells>: right-pad with spaces to the given visible width
pad() { local n; n=$(( $2 - $(visible "$1") )); printf '%s%*s' "$1" $(( n > 0 ? n : 0 )) ''; }
want_slug=""

rain_glyphs=(0 1 0 1 ｱ ｲ ｳ ｴ ｵ ｶ ｷ ｸ ｹ ｺ ｻ ｼ ｽ ｾ ｿ ﾀ ﾁ ﾂ ﾃ ﾄ ﾅ ﾆ ﾇ ﾈ ﾉ ﾊ ﾋ ﾌ ﾍ ﾎ ﾏ ﾐ ﾑ ﾒ ﾓ ﾔ ﾕ ﾖ ﾗ ﾘ ﾙ ﾚ ﾛ ﾜ ﾝ 7 Z :)
# rain <cells>: random glyphs, mostly dark, a few bright heads
rain() {
  local i out="" r
  for (( i = 0; i < $1; i++ )); do
    r=$((RANDOM % 40))
    if [ "$r" -eq 0 ]; then out+="$green"; elif [ "$r" -lt 5 ]; then out+="$dim"; else out+="$dark"; fi
    out+="${rain_glyphs[RANDOM % ${#rain_glyphs[@]}]}"
  done
  printf '%s%s' "$out" "$rst"
}
# emit <row>: print the row, then rain to the fill width after a two-cell gap
emit() {
  local cells
  cells=$(( fill - $(visible "$1") - 2 ))
  if [ "$fill" -gt 0 ] && [ "$cells" -gt 0 ]; then printf '%s  %s\n' "$1" "$(rain "$cells")"; else printf '%s\n' "$1"; fi
}

# Runtime layout: <root>/runtime/claude/<account>/<harness>.
operator=""
config=${CLAUDE_CONFIG_DIR:-}; config=${config%/}
case "$config" in
  */runtime/claude/*/*)
    harness=${config##*/}; parent=${config%/*}; account=${parent##*/}
    if [[ "$account" =~ ^[a-z0-9][a-z0-9_-]*$ && "$harness" =~ ^[a-z0-9][a-z0-9_-]*$ && "${parent%/*}" == */runtime/claude ]]; then
      operator="$account/$harness"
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
# The status JSON carries no account; Claude Code keeps the login in .claude.json (config dir, else home).
email=$(jq -r ".oauthAccount.emailAddress // empty | strings | $clean" "${config:-$HOME}/.claude.json" 2>/dev/null)

width=${STATUSLINE_WIDTH:-${COLUMNS:-}}
case "$width" in ''|0|*[!0-9]*) width=$({ stty size </dev/tty; } 2>/dev/null | cut -d' ' -f2) ;; esac
case "$width" in ''|0|*[!0-9]*) width=0 ;; esac
# Claude Code indents the status line; keep a margin so a full row is never cut with an ellipsis.
fill=$(( width > 4 ? width - 4 : 0 ))

# Each row has a label, a left cell and an optional right cell; right cells start in one aligned column.
labels=(); lefts=(); rights=()
add_row() { labels+=("$1"); lefts+=("$2"); rights+=("$3"); }
if [ -n "$operator" ]; then add_row OPERATOR "${green}${operator}${rst}" "${email:+${glow}${email}${rst}}"
elif [ -n "$email" ]; then add_row OPERATOR "${glow}${email}${rst}" ""; fi

# Handoff gauge. Every call re-sends the whole context, so cost per turn grows with the tokens sent, whatever the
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
signal=""
if [ -n "$tok" ]; then
  filled=$(awk -v t="$tok" -v a="$HANDOFF_AT" -v g="$GAUGE" 'BEGIN { n = int(t * g / a); if (n > g) n = g; print n }')
  # The window percentage only decides when tokens are estimated; real tokens win otherwise.
  if [ "$tok" -ge "$HANDOFF_AT" ] || { [ -n "$est" ] && [ "${ctx%.*}" -ge 90 ]; }; then
    c=$red; note=" !! FIND AN EXIT"; want_slug=1
  elif [ "$tok" -ge "$HANDOFF_WARN" ]; then c=$amber; note=" ! PLAN HANDOFF"; want_slug=1
  else c=$green; note=""; fi
  signal="${dim}SIGNAL${rst} $(gauge "$filled" "$c") ${c}${est}$((tok / 1000))k/$((HANDOFF_AT / 1000))k${note}${rst}"
elif [ -n "$ctx" ]; then
  c=$(col "$ctx")
  signal="${dim}SIGNAL${rst} $(gauge $(( ${ctx%.*} * GAUGE / 100 )) "$c") ${c}${ctx%.*}% ctx${rst}"
fi
[ -n "$model$signal" ] && add_row CONSTRUCT "${model:+${glow}${model}${rst}}" "$signal"

# Quota left: the 5h and weekly limits drain as they are used.
five=""; week=""
if [ -n "$p5" ]; then
  left=$((100 - ${p5%.*})); c=$(col "$p5")
  five="${dim}5H${rst} $(gauge $((left * GAUGE / 100)) "$c") ${c}${left}%${rst}"
  [ -n "$r5" ] && five+=" ${dim}reset${rst} ${green}$(fmt_epoch "$r5")${rst}"
fi
if [ -n "$p7" ]; then
  left=$((100 - ${p7%.*})); c=$(col "$p7")
  # Padded to the width of "SIGNAL" so both right-column gauges start in the same cell.
  week="${dim}WEEK${rst}   $(gauge $((left * GAUGE / 100)) "$c") ${c}${left}%${rst}"
fi
[ -n "$five$week" ] && add_row UPLINK "$five" "$week"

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
      if .name == "Skill" then "SKILL " + (.input.skill // empty)
      elif (.name == "Agent" or .name == "Task") then "AGENT " + (.input.subagent_type // "general-purpose")
      elif (.name | startswith("mcp__")) then "MCP " + (.name | split("__")[1])
      else empty end | gsub("[\u0000-\u001f\u007f-\u009f]"; "")' 2>/dev/null \
      | awk '!seen[$0]++ { k = $1; sub(/^[^ ]+ /, ""); list[k] = list[k] (list[k] == "" ? "" : ", ") $0; if (!(k in order)) order[k] = ++n }
        END { for (k in order) slot[order[k]] = k; for (i = 1; i <= n; i++) printf "%s%s %s", (i > 1 ? " ┃ " : ""), slot[i], list[slot[i]] }')
    ( umask 077; mkdir -p "$cdir" && [ -O "$cdir" ] && [ ! -L "$cdir" ] && printf '%s\n%s\n' "$size" "$used" >"$cache.$$" && mv "$cache.$$" "$cache" ) 2>/dev/null
  fi
fi
add_row PROGRAMS "${green}${used:-none loaded}${rst}" ""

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
  add_row EXIT "${amber}copy: /spell:handoff ${slug:-<slug>}${rst}" ""
fi

# The right column starts after the widest left cell that has a right cell beside it.
column=0
for i in "${!labels[@]}"; do
  [ -n "${rights[i]}" ] || continue
  w=$(visible "${lefts[i]}"); [ "$w" -gt "$column" ] && column=$w
done
for i in "${!labels[@]}"; do
  left=${lefts[i]} right=${rights[i]}
  if [ -z "$right" ]; then cells=$left
  elif [ -z "$left" ]; then cells=$right
  else cells="$(pad "$left" "$column")$sep$right"; fi
  emit "$(label "${labels[i]}") $cells"
done
exit 0
