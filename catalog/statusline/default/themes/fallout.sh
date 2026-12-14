# Fallout theme: amber phosphor terminal. Rows start with a "> " prompt, gauges are solid blocks, quota is
# AP (5h) and HP (week), context is RADS, and a dotted scanline fills each row to the terminal width.
# A theme sets the palette by role, the titles and notes, the gauge glyphs, sep, label() and filler().
c_frame=$'\033[38;5;94m'; c_dim=$'\033[38;5;136m'; c_text=$'\033[38;5;214m'; c_hi=$'\033[1;38;5;222m'
c_ok=$c_text; c_warn=$'\033[38;5;226m'; c_bad=$'\033[38;5;196m'
g_on=█; g_off=░
t_operator=DWELLER; t_construct=TERMINAL; t_uplink=STATUS; t_programs=PERKS; t_exit=EVAC
t_signal=RADS; t_five=AP; t_week=HP; t_reset=refill; t_ctx=rads
n_exit='!! RADIATION CRITICAL'; n_plan='! RADS RISING'; n_none='no perks equipped'
sep="${c_frame} | ${rst}"
# label <NAME>: terminal prompt and padded upper-case label
label() { printf '%s> %s%-9s%s' "$c_hi" "$c_dim" "$1" "$rst"; }
# filler <cells>: a static dotted scanline in the frame color
filler() {
  local i out=""
  for (( i = 0; i < $1; i++ )); do (( i % 2 )) && out+=" " || out+="·"; done
  printf '%s%s%s' "$c_frame" "$out" "$rst"
}
