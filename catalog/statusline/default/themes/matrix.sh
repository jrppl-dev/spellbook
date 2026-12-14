# Matrix theme: green on black, katakana "digital rain" fills each row to the terminal width.
# A theme sets the palette by role, the titles and notes, the gauge glyphs, sep, label() and filler().
c_frame=$'\033[38;5;22m'; c_dim=$'\033[38;5;28m'; c_text=$'\033[38;5;46m'; c_hi=$'\033[1;38;5;157m'
c_ok=$c_text; c_warn=$'\033[38;5;214m'; c_bad=$'\033[38;5;196m'
g_on=━; g_off=━
t_operator=OPERATOR; t_construct=CONSTRUCT; t_uplink=UPLINK; t_programs=PROGRAMS; t_exit=EXIT
t_signal=SIGNAL; t_five=5H; t_week=WEEK; t_reset=reset; t_ctx=ctx
n_exit='!! FIND AN EXIT'; n_plan='! PLAN HANDOFF'; n_none='none loaded'
sep="${c_frame} ┃ ${rst}"
# label <NAME>: block marker and padded upper-case label
label() { printf '%s▌%s%-10s%s' "$c_text" "$c_dim" "$1" "$rst"; }

rain_glyphs=(0 1 0 1 ｱ ｲ ｳ ｴ ｵ ｶ ｷ ｸ ｹ ｺ ｻ ｼ ｽ ｾ ｿ ﾀ ﾁ ﾂ ﾃ ﾄ ﾅ ﾆ ﾇ ﾈ ﾉ ﾊ ﾋ ﾌ ﾍ ﾎ ﾏ ﾐ ﾑ ﾒ ﾓ ﾔ ﾕ ﾖ ﾗ ﾘ ﾙ ﾚ ﾛ ﾜ ﾝ 7 Z :)
# filler <cells>: random glyphs, mostly dark, a few bright heads
filler() {
  local i out="" r
  for (( i = 0; i < $1; i++ )); do
    r=$((RANDOM % 40))
    if [ "$r" -eq 0 ]; then out+="$c_text"; elif [ "$r" -lt 5 ]; then out+="$c_dim"; else out+="$c_frame"; fi
    out+="${rain_glyphs[RANDOM % ${#rain_glyphs[@]}]}"
  done
  printf '%s%s' "$out" "$rst"
}
