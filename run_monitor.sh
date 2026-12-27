#!/usr/bin/env bash
# Run the risk-reversal monitor with daily log rotation.
#
#   ./run_monitor.sh                      # default: --etf-watchlist (top companies of QQQ + SPY)
#   ./run_monitor.sh -t AAPL,NVDA -i 120  # any monitor_risk_reversals.py options
#
# Writes, one file per day (the date is taken when each line is written, so rotation happens
# at local midnight with no restart):
#   $LOG_DIR/hits-YYYY-MM-DD.jsonl     scan and match records (what run_viewer.sh / rr_top.py read)
#   $LOG_DIR/monitor-YYYY-MM-DD.log    the monitor's console output (stdout and stderr)
# Files older than RETAIN_DAYS days are deleted.
#
# Environment (all optional):
#   LOG_DIR        log directory                       (default: logs)
#   RETAIN_DAYS    days of logs to keep                (default: 14)
#   PYTHON         python interpreter                  (default: .venv/bin/python, else python3)
#   ECHO           set to 1 to also show output on the terminal
#
# Stop with Ctrl-C (foreground) or `kill -INT <pid>` / `kill <pid>`: the monitor finishes its
# current request and exits.

set -u
cd "$(dirname "$0")" || exit 1

LOG_DIR="${LOG_DIR:-logs}"
RETAIN_DAYS="${RETAIN_DAYS:-14}"
ECHO="${ECHO:-0}"
if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=.venv/bin/python; else PYTHON=python3; fi
fi
[ $# -eq 0 ] && set -- --etf-watchlist

mkdir -p "$LOG_DIR" || { echo "cannot create $LOG_DIR" >&2; exit 1; }

prune_old_logs() {
  find "$LOG_DIR" -type f \( -name 'hits-*.jsonl' -o -name 'monitor-*.log' \) \
    -mtime +"$RETAIN_DAYS" -delete 2>/dev/null
}

# Reads the monitor's output on stdin and appends each line to today's console log. Ignores
# INT/TERM so it keeps draining until the monitor closes the pipe (no lost final lines).
rotate_console_log() {
  trap '' INT TERM
  local current="" today line
  while IFS= read -r line; do
    today=$(date +%F)
    if [ "$today" != "$current" ]; then
      current=$today
      prune_old_logs
    fi
    printf '%s\n' "$line" >> "$LOG_DIR/monitor-$today.log"
    [ "$ECHO" = "1" ] && printf '%s\n' "$line"
  done
}

echo "run_monitor.sh: logs in $LOG_DIR (hits-DATE.jsonl, monitor-DATE.log), keeping $RETAIN_DAYS days" >&2
echo "run_monitor.sh: starting: $PYTHON monitor_risk_reversals.py --log $LOG_DIR/hits-{date}.jsonl $*" >&2

"$PYTHON" -u monitor_risk_reversals.py --log "$LOG_DIR/hits-{date}.jsonl" --no-color "$@" \
  > >(rotate_console_log) 2>&1 &
MON_PID=$!

# Forward stop signals to the monitor so it exits cleanly; the loop below keeps waiting until it does.
trap 'kill -INT "$MON_PID" 2>/dev/null' INT TERM
while kill -0 "$MON_PID" 2>/dev/null; do
  wait "$MON_PID" 2>/dev/null
done
trap - INT TERM
wait "$MON_PID" 2>/dev/null
STATUS=$?
sleep 1  # let the log writer drain the last lines
exit "$STATUS"
