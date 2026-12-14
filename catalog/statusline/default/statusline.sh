#!/usr/bin/env bash
# Claude Code status line (terminal only, costs no model tokens). Reads the status JSON on stdin. Needs jq.
# One short row per group, each padded with the theme's filler to the terminal width (matrix theme titles shown):
#   OPERATOR (account, login email) · CONSTRUCT (model, context signal) · UPLINK (5h and weekly quota left)
#   · PROGRAMS (skills, agents and MCP servers used this session) · EXIT (handoff command, only when due).
# Width: STATUSLINE_WIDTH, else COLUMNS, else the controlling terminal; unknown width means no padding.
# Every segment degrades to nothing when its data is absent.
# Colors, titles, notes, gauge glyphs, sep, label() and filler() come from themes/<name>.sh.
set -u
in=$(cat)
# Remove Unicode C0, DEL and C1 before shell substitution or terminal output.
clean='gsub("[\u0000-\u001f\u007f-\u009f]"; "")'

fmt_epoch() { date -r "$1" +%H:%M 2>/dev/null || date -d "@$1" +%H:%M; }   # BSD, then GNU
rst=$'\033[0m'
piece=${BASH_SOURCE[0]%/*}; [ "$piece" = "${BASH_SOURCE[0]}" ] && piece=.
piece=$(cd "$piece" && pwd -P)   # builtins only: the script must run with a bare PATH
# Theme: STATUSLINE_THEME, else the name `spellbook theme` saved, else matrix. A bad name or missing file falls back
# to matrix, so the status line never breaks; the state file only names a theme file inside this piece.
theme=${STATUSLINE_THEME:-}
if [ -z "$theme" ]; then
  root=${SPELLBOOK_ROOT:-$piece/../../..}
  { IFS= read -r theme <"$root/state/statusline-theme"; } 2>/dev/null
fi
[[ "$theme" =~ ^[a-z0-9][a-z0-9_-]*$ && -f "$piece/themes/$theme.sh" ]] || theme=matrix
. "$piece/themes/$theme.sh"
# severity_color <used%>: ok <70, warn <90, bad otherwise
severity_color() { local p=${1%.*}; if [ "$p" -ge 90 ]; then printf '%s' "$c_bad"; elif [ "$p" -ge 70 ]; then printf '%s' "$c_warn"; else printf '%s' "$c_ok"; fi; }
GAUGE=20
# gauge <filled 0-GAUGE> <color>: filled glyphs in the given color, the empty part in the frame color
gauge() {
  local i on="" off=""
  for (( i = 1; i <= GAUGE; i++ )); do [ "$i" -le "$1" ] && on+="$g_on" || off+="$g_off"; done
  printf '%s%s%s%s%s' "$2" "$on" "$c_frame" "$off" "$rst"
}
# title <word>: right-column cell title, padded to the wider of the SIGNAL and WEEK titles so both gauges align
title_width=$(( ${#t_signal} > ${#t_week} ? ${#t_signal} : ${#t_week} ))
title() { printf '%s%s%s%*s' "$c_dim" "$1" "$rst" $(( title_width - ${#1} )) ''; }
# visible <text>: terminal cells, color codes excluded
visible() { printf '%s' "$1" | sed $'s/\033\\[[0-9;]*m//g' | LC_ALL=en_US.UTF-8 wc -m | tr -d ' '; }
# pad <text> <cells>: right-pad with spaces to the given visible width
pad() { local n; n=$(( $2 - $(visible "$1") )); printf '%s%*s' "$1" $(( n > 0 ? n : 0 )) ''; }
want_slug=""

# emit <row>: print the row, then the theme's filler to the fill width after a two-cell gap
emit() {
  local cells
  cells=$(( fill - $(visible "$1") - 2 ))
  if [ "$fill" -gt 0 ] && [ "$cells" -gt 0 ]; then printf '%s  %s\n' "$1" "$(filler "$cells")"; else printf '%s\n' "$1"; fi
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
if [ -n "$operator" ]; then add_row "$t_operator" "${c_text}${operator}${rst}" "${email:+${c_hi}${email}${rst}}"
elif [ -n "$email" ]; then add_row "$t_operator" "${c_hi}${email}${rst}" ""; fi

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
    c=$c_bad; note=" $n_exit"; want_slug=1
  elif [ "$tok" -ge "$HANDOFF_WARN" ]; then c=$c_warn; note=" $n_plan"; want_slug=1
  else c=$c_ok; note=""; fi
  signal="$(title "$t_signal") $(gauge "$filled" "$c") ${c}${est}$((tok / 1000))k/$((HANDOFF_AT / 1000))k${note}${rst}"
elif [ -n "$ctx" ]; then
  c=$(severity_color "$ctx")
  signal="$(title "$t_signal") $(gauge $(( ${ctx%.*} * GAUGE / 100 )) "$c") ${c}${ctx%.*}% ${t_ctx}${rst}"
fi
[ -n "$model$signal" ] && add_row "$t_construct" "${model:+${c_hi}${model}${rst}}" "$signal"

# Quota left: the 5h and weekly limits drain as they are used.
five=""; week=""
if [ -n "$p5" ]; then
  left=$((100 - ${p5%.*})); c=$(severity_color "$p5")
  five="${c_dim}${t_five}${rst} $(gauge $((left * GAUGE / 100)) "$c") ${c}${left}%${rst}"
  [ -n "$r5" ] && five+=" ${c_dim}${t_reset}${rst} ${c_text}$(fmt_epoch "$r5")${rst}"
fi
if [ -n "$p7" ]; then
  left=$((100 - ${p7%.*})); c=$(severity_color "$p7")
  week="$(title "$t_week") $(gauge $((left * GAUGE / 100)) "$c") ${c}${left}%${rst}"
fi
[ -n "$five$week" ] && add_row "$t_uplink" "$five" "$week"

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
add_row "$t_programs" "${c_text}${used:-$n_none}${rst}" ""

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
  add_row "$t_exit" "${c_warn}copy: /spell:handoff ${slug:-<slug>}${rst}" ""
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
