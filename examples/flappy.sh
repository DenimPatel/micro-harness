#!/usr/bin/env bash
# =============================================================================
#  flappy.sh  --  Flappy Bird, playable in a terminal.
#
#  Pure Bash + ANSI escape sequences.  No libraries, no ncurses, no `tput`,
#  no external programs in the game loop (not even `sleep`).
#
#  Controls
#     SPACE (or any other key) .... flap / start / play again after dying
#     R ........................... back to the title screen (after dying)
#     Q ........................... quit
#
#  Environment
#     FLAPPY_ASCII=1 .......... use plain ASCII art (if your terminal mangles
#                               block characters)
# =============================================================================

set -u
export LC_NUMERIC=C          # so $EPOCHREALTIME always uses a '.'

# ------------------------------------------------------------------ palette --
E=$'\e'
CSI="${E}["
RESET="${CSI}0m"
BOLD="${CSI}1m"
DIM="${CSI}2m"
RED="${CSI}91m"
GREEN="${CSI}92m"
YELLOW="${CSI}93m"
CYAN="${CSI}96m"
WHITE="${CSI}97m"

if [[ ${FLAPPY_ASCII:-0} == 1 ]]; then
  BLOCK='#'; BIRD_CH='>'; GROUND_CH='='
else
  BLOCK='█'; BIRD_CH='>'; GROUND_CH='▀'
fi

# ------------------------------------------------------------------ physics --
SP=1000                 # sub-pixel units per character cell
FRAME_US=50000          # 50 ms per frame  ->  20 FPS
GRAVITY=100             # sub-pixels per frame^2
FLAP_VY=-710            # sub-pixels per frame  (upward kick)
MAX_FALL=1700           # terminal velocity
PIPE_SPEED=380          # sub-pixels per frame  (0.38 columns/frame)
PIPE_W=2                # pipe width in columns
PIPE_SPACING=14         # columns between pipe pairs

# -------------------------------------------------------------------- state --
STATE=0                 # 0 = ready, 1 = playing, 2 = dead
bird_y=0                # bird position, in sub-pixel row units
vy=0
score=0
best=0
pipe_x=()               # left edge of each pipe pair, sub-pixel column units
pipe_top=()             # first free row of the gap
pipe_scored=()          # 0/1 - already counted?
H=24; W=80
GAP_H=6
PLAY_TOP=1              # first playable row (row 0 is the HUD)
PLAY_BOT=22             # last playable row (row H-1 is the ground)
BIRD_X=20
SPACES=""
GROUND_LINE=""
SAVED_STTY=""

# ------------------------------------------------------------------ helpers --
now_us() {              # -> REPLY (microseconds)
  if [[ -n ${EPOCHREALTIME:-} ]]; then
    local t=$EPOCHREALTIME
    REPLY=$(( ${t/./} ))
  else
    REPLY=$(( $(date +%s%N) / 1000 ))
  fi
}

center() {              # center TEXT WIDTH -> REPLY (0-based column)
  REPLY=$(( ( $2 - ${#1} ) / 2 ))
  (( REPLY < 0 )) && REPLY=0
}

cleanup() {
  printf '%s' "${CSI}?7h${CSI}?25h${CSI}?1049l" 2>/dev/null
  [[ -n $SAVED_STTY ]] && stty "$SAVED_STTY" 2>/dev/null
}

fatal() {
  cleanup
  printf '%s\n' "$*" >&2
  exit 1
}

# ------------------------------------------------------------------- setup ---
init_term() {
  [[ -t 0 && -t 1 ]] || fatal "flappy.sh needs an interactive terminal (a tty)."

  local sz
  sz=$(stty size 2>/dev/null) || sz=""
  if [[ -z $sz ]]; then H=24; W=80; else H=${sz% *}; W=${sz#* }; fi
  [[ $H =~ ^[0-9]+$ ]] || H=24
  [[ $W =~ ^[0-9]+$ ]] || W=80

  W=$(( W - 1 ))               # never write into the very last column: that
                               # keeps the frame one cell short of the edge so
                               # no terminal can ever auto-wrap / scroll on us
  (( W > 110 )) && W=110       # keep the field a sane size on huge terminals
  (( H > 45  )) && H=45

  (( W < 44 )) && fatal "Terminal too narrow: need at least 44 columns (have $W)."
  (( H < 16 )) && fatal "Terminal too short: need at least 16 rows (have $H)."

  SAVED_STTY=$(stty -g 2>/dev/null) || fatal "Cannot read terminal settings."
  trap cleanup EXIT INT TERM
  stty -echo -icanon min 1 time 0 2>/dev/null || fatal "Cannot configure the terminal."

  printf '%s' "${CSI}?1049h${CSI}?25l${CSI}?7l${CSI}2J${CSI}H"

  PLAY_TOP=1
  PLAY_BOT=$(( H - 2 ))
  GAP_H=$(( H / 4 ))
  (( GAP_H < 4 )) && GAP_H=4
  (( GAP_H > 8 )) && GAP_H=8
  (( GAP_H > (PLAY_BOT - PLAY_TOP) / 2 )) && GAP_H=$(( (PLAY_BOT - PLAY_TOP) / 2 ))

  BIRD_X=$(( W / 4 ))
  (( BIRD_X < 4 )) && BIRD_X=4
  (( BIRD_X > W - 12 )) && BIRD_X=$(( W - 12 ))

  printf -v SPACES '%*s' "$W" ''
  printf -v GROUND_LINE '%*s' "$W" ''
  GROUND_LINE=${GROUND_LINE// /$GROUND_CH}
  GROUND_LINE="${YELLOW}${GROUND_LINE}${RESET}"
}

load_best() {
  local f="${XDG_STATE_HOME:-$HOME/.local/state}/flappy_best" v
  if [[ -r $f ]]; then
    read -r v < "$f" 2>/dev/null || v=0
    [[ $v =~ ^[0-9]+$ ]] && best=$v
  fi
}

save_best() {
  local f="${XDG_STATE_HOME:-$HOME/.local/state}/flappy_best"
  mkdir -p "${f%/*}" 2>/dev/null || return 0
  printf '%s\n' "$best" > "$f" 2>/dev/null || true
}

# ------------------------------------------------------------------- round ---
reset_round() {
  STATE=0
  vy=0
  score=0
  pipe_x=(); pipe_top=(); pipe_scored=()
  bird_y=$(( ((PLAY_TOP + PLAY_BOT) / 2) * SP ))
}

spawn_pipe() {
  local min=$(( PLAY_TOP + 1 ))
  local max=$(( PLAY_BOT - GAP_H - 1 ))
  (( max < min )) && max=$min
  local top=$(( min + RANDOM % (max - min + 1) ))
  pipe_x+=( $(( W * SP )) )
  pipe_top+=( "$top" )
  pipe_scored+=( 0 )
}

die() {
  (( STATE == 2 )) && return
  STATE=2
  if (( score > best )); then best=$score; save_best; fi
  printf '\a' >/dev/tty 2>/dev/null || true
}

# ------------------------------------------------------------------- logic ---
step() {
  local i n px row

  case $STATE in
    0)                                   # ---- waiting for the first flap --
      return
      ;;
    1)                                   # ---- playing ---------------------
      vy=$(( vy + GRAVITY ))
      (( vy > MAX_FALL )) && vy=$MAX_FALL
      bird_y=$(( bird_y + vy ))

      # ceiling
      if (( bird_y < PLAY_TOP * SP )); then
        bird_y=$(( PLAY_TOP * SP ))
        (( vy < 0 )) && vy=0
      fi

      row=$(( bird_y / SP ))

      # ground
      if (( row >= PLAY_BOT + 1 )); then
        bird_y=$(( PLAY_BOT * SP ))
        die
        return
      fi

      # pipes
      n=${#pipe_x[@]}
      for (( i = 0; i < n; i++ )); do
        px=$(( pipe_x[i] / SP ))
        if (( px <= BIRD_X && BIRD_X < px + PIPE_W )); then
          if (( row < pipe_top[i] || row >= pipe_top[i] + GAP_H )); then
            die
            return
          fi
        fi
      done

      # move + score + cull pipes
      for (( i = 0; i < n; i++ )); do
        pipe_x[i]=$(( pipe_x[i] - PIPE_SPEED ))
        if (( pipe_scored[i] == 0 && pipe_x[i] + PIPE_W * SP <= BIRD_X * SP )); then
          pipe_scored[i]=1
          score=$(( score + 1 ))
        fi
      done
      while (( ${#pipe_x[@]} > 0 )) && (( pipe_x[0] + PIPE_W * SP < 0 )); do
        pipe_x=("${pipe_x[@]:1}")
        pipe_top=("${pipe_top[@]:1}")
        pipe_scored=("${pipe_scored[@]:1}")
      done

      # spawn
      local n2=${#pipe_x[@]}
      if (( n2 == 0 )) || (( pipe_x[n2-1] <= (W - PIPE_SPACING) * SP )); then
        spawn_pipe
      fi
      ;;
    2)                                   # ---- falling after death ---------
      if (( bird_y / SP < PLAY_BOT )); then
        vy=$(( vy + GRAVITY ))
        (( vy > MAX_FALL )) && vy=$MAX_FALL
        bird_y=$(( bird_y + vy ))
        if (( bird_y > PLAY_BOT * SP )); then
          bird_y=$(( PLAY_BOT * SP ))
          vy=0
        fi
      fi
      ;;
  esac
}

# ------------------------------------------------------------------- input ---
handle_key() {
  local k=$1
  case $k in
    q|Q) cleanup; exit 0 ;;
    r|R) if [[ $STATE == 2 ]]; then reset_round; fi; return ;;
  esac
  case $STATE in
    0) STATE=1; vy=$FLAP_VY ;;
    1) vy=$FLAP_VY ;;
    2) reset_round; STATE=1; vy=$FLAP_VY ;;   # SPACE / any key = play again
  esac
}

# ------------------------------------------------------------------ render ---
FRAME=""
draw() {
  local row i c col px n bird_row line out
  local -a pcol=()
  n=${#pipe_x[@]}
  for (( i = 0; i < n; i++ )); do pcol[i]=$(( pipe_x[i] / SP )); done
  bird_row=$(( bird_y / SP ))
  (( bird_row < 0 )) && bird_row=0
  (( bird_row > H - 1 )) && bird_row=$(( H - 1 ))

  out="${CSI}H"

  for (( row = 0; row < H; row++ )); do
    if (( row == H - 1 )); then
      out+="$GROUND_LINE"
    else
      line=$SPACES
      for (( i = 0; i < n; i++ )); do
        px=${pcol[i]}
        (( px >= W || px + PIPE_W <= 0 )) && continue
        (( row < pipe_top[i] || row >= pipe_top[i] + GAP_H )) || continue
        for (( c = 0; c < PIPE_W; c++ )); do
          col=$(( px + c ))
          (( col < 0 || col >= W )) && continue
          line="${line:0:col}#${line:col+1}"
        done
      done
      if (( row == bird_row )); then
        line="${line:0:BIRD_X}@${line:BIRD_X+1}"
      fi
      line=${line//#/$GREEN$BLOCK$RESET}
      line=${line//@/$YELLOW$BOLD$BIRD_CH$RESET}
      out+="$line"
    fi
    (( row < H - 1 )) && out+=$'\r\n'
  done

  # ---- HUD + overlays (printed with cursor addressing, on top of the field)
  local hud
  printf -v hud ' SCORE %d ' "$score"
  center "$hud" "$W"
  out+="${CSI}1;$(( REPLY + 1 ))H${BOLD}${WHITE}${hud}${RESET}"

  if (( STATE == 0 )); then
    local m1="F L A P P Y   B I R D"
    center "$m1" "$W"
    out+="${CSI}$(( (PLAY_TOP+PLAY_BOT)/2 ));$(( REPLY + 1 ))H${BOLD}${CYAN}${m1}${RESET}"
    local m2="press SPACE to flap"
    center "$m2" "$W"
    out+="${CSI}$(( (PLAY_TOP+PLAY_BOT)/2 + 2 ));$(( REPLY + 1 ))H${WHITE}${m2}${RESET}"
    local m3="Q = quit"
    center "$m3" "$W"
    out+="${CSI}$(( H - 1 ));$(( REPLY + 1 ))H${DIM}${m3}${RESET}"
  elif (( STATE == 2 )); then
    local g1="G A M E   O V E R"
    center "$g1" "$W"
    out+="${CSI}$(( (PLAY_TOP+PLAY_BOT)/2 - 2 ));$(( REPLY + 1 ))H${BOLD}${RED}${g1}${RESET}"
    local g2="score $score   best $best"
    center "$g2" "$W"
    out+="${CSI}$(( (PLAY_TOP+PLAY_BOT)/2 ));$(( REPLY + 1 ))H${BOLD}${WHITE}${g2}${RESET}"
    local g3="SPACE = play again    Q = quit"
    center "$g3" "$W"
    out+="${CSI}$(( (PLAY_TOP+PLAY_BOT)/2 + 2 ));$(( REPLY + 1 ))H${WHITE}${g3}${RESET}"
  fi

  FRAME=$out
}

render() {
  printf '%s' "$FRAME"
}

# -------------------------------------------------------------------- main ---
main() {
  init_term
  load_best
  reset_round

  local next_frame key tmo cur steps
  now_us
  next_frame=$(( REPLY + FRAME_US ))

  while :; do
    # ---- wait for a key, up to the start of the next frame ----
    while :; do
      now_us
      local rem=$(( next_frame - REPLY ))
      (( rem <= 0 )) && break
      printf -v tmo '%d.%06d' $(( rem / 1000000 )) $(( rem % 1000000 ))
      if read -t "$tmo" -n1 -s key; then
        handle_key "$key"
        now_us
        (( REPLY >= next_frame )) && break
      else
        break
      fi
    done
    [[ -z ${key:-} ]] || key=""

    # ---- advance the simulation (fixed timestep, catch up if we're late) ----
    now_us; cur=$REPLY
    steps=0
    while (( cur >= next_frame && steps < 5 )); do
      step
      next_frame=$(( next_frame + FRAME_US ))
      (( steps++ ))
    done
    (( cur > next_frame + 5 * FRAME_US )) && next_frame=$(( cur + FRAME_US ))

    draw
    render
  done
}

main "$@"
