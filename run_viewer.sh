#!/usr/bin/env bash
# Live alert viewer (rr_top) for the monitor's daily log files.
#
#   ./run_viewer.sh                       # follow today's log; switches automatically at midnight
#   ./run_viewer.sh 2026-12-23            # look at one past day's log
#   ./run_viewer.sh --plain               # print the table once and exit
#   ./run_viewer.sh --max-strike-diff 30  # any rr_top.py options
#   ./run_viewer.sh 2026-12-23 --plain    # a past day, printed once
#
# Reads $LOG_DIR/hits-YYYY-MM-DD.jsonl written by run_monitor.sh. While today's file does not
# exist yet (overnight, weekends, before the first scan) it shows the newest earlier day, marked
# STALE, then moves to today's file as soon as it appears.
#
# Environment (all optional):
#   LOG_DIR   log directory                  (default: logs)
#   PYTHON    python interpreter             (default: .venv/bin/python, else python3)

set -u
cd "$(dirname "$0")" || exit 1

LOG_DIR="${LOG_DIR:-logs}"
if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=.venv/bin/python; else PYTHON=python3; fi
fi

# Optional first argument: a specific day, YYYY-MM-DD.
if [ $# -gt 0 ] && printf '%s' "$1" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'; then
  FILE="$LOG_DIR/hits-$1.jsonl"
  shift
  if [ ! -f "$FILE" ]; then
    echo "run_viewer.sh: no log for that day: $FILE" >&2
    echo "Available days:" >&2
    ls "$LOG_DIR" 2>/dev/null | sed -n 's/^hits-\(.*\)\.jsonl$/  \1/p' >&2
    exit 1
  fi
else
  FILE="$LOG_DIR/hits-{date}.jsonl"
fi

exec "$PYTHON" rr_top.py "$FILE" "$@"
