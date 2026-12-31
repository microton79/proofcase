#!/bin/bash
# proofcase gate supervisor — start | stop | restart | ensure | watchdog | status
# The gate is the whole site (UI + API + evidence runner), so it must come back by
# itself after a crash or a container restart. `ensure` is health-checked, not pgrep'd:
# a hung process holding :8330 is treated as down.
set -u
GATE=/opt/data/proofcase
PORT="${PC_PORT:-8330}"
PY=/opt/data/venv/bin/python
# canonical origin for robots.txt / llms.txt / sitemap.xml / canonical links
export PC_PUBLIC_BASE="${PC_PUBLIC_BASE:-https://proofcase.mryoung79.de}"
# local settings that must not be committed (.env is gitignored): PC_REVIEW,
# PC_ADMIN_TOKEN, PC_VOTES_PER_NET, PC_RECHECK ...
if [ -f "$GATE/.env" ]; then set -a; . "$GATE/.env"; set +a; fi
PIDF=$GATE/run/gate.pid
WDPID=$GATE/run/watchdog.pid
LOG=$GATE/cache/gate.log
mkdir -p "$GATE/run" "$GATE/cache"

healthy() {
  "$PY" - "$PORT" <<'EOF' >/dev/null 2>&1
import sys, urllib.request
port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
EOF
}

start() {
  if healthy; then echo "gate already healthy on :$PORT"; return 0; fi
  cd "$GATE" || return 1
  nohup "$PY" -m gate.server >>"$LOG" 2>&1 &
  echo $! > "$PIDF"
  for _ in $(seq 1 25); do
    if healthy; then echo "$(date '+%F %T') gate up (pid $(cat "$PIDF")) on :$PORT" >>"$LOG"; return 0; fi
    sleep 0.4
  done
  echo "$(date '+%F %T') gate FAILED to answer /health" >>"$LOG"
  return 1
}

stop() {
  if [ -f "$PIDF" ]; then kill "$(cat "$PIDF")" 2>/dev/null; fi
  # match the module name with a bracket so this script never kills its own shell
  pkill -f "m gate[.]server" 2>/dev/null
  rm -f "$PIDF"
  sleep 1
}

case "${1:-ensure}" in
  start)    start ;;
  stop)     stop; echo "gate stopped" ;;
  restart)  stop; start ;;
  status)   if healthy; then echo "up on :$PORT"; else echo "down"; fi ;;
  ensure)   healthy || { sleep 2; healthy || start; } ;;
  watchdog)
    if [ -f "$WDPID" ] && kill -0 "$(cat "$WDPID")" 2>/dev/null; then
      echo "gate watchdog already running (pid $(cat "$WDPID"))"; exit 0
    fi
    echo $$ > "$WDPID"
    trap 'rm -f "$WDPID"; exit 0' TERM INT EXIT
    echo "$(date '+%F %T') gate watchdog up (pid $$)" >>"$LOG"
    while true; do
      healthy || { echo "$(date '+%F %T') gate down, restarting" >>"$LOG"; start; }
      sleep 20
    done
    ;;
  *) echo "usage: $0 {start|stop|restart|ensure|watchdog|status}"; exit 2 ;;
esac
