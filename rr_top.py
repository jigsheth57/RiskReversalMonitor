#!/usr/bin/env python3
"""
rr_top: a `top`-style live view of the risk-reversal opportunities in the monitor's --log file.

    python monitor_risk_reversals.py --log hits.jsonl        # terminal 1
    python rr_top.py hits.jsonl                              # terminal 2

Daily log files: use {date} in the path (see run_monitor.sh and run_viewer.sh):
    python monitor_risk_reversals.py --log "logs/hits-{date}.jsonl"
    python rr_top.py "logs/hits-{date}.jsonl"                # follows today's file, switches at midnight

Each monitor scan appends a scan record plus every current match. rr_top tails the file and shows,
for each opportunity (ticker, expiry, call strike, put strike), its latest numbers, how they have
moved since it was first seen, and whether it is still matching in the most recent scan.

Keys:  q quit   s next sort column   r reverse sort   a show/hide gone rows   space pause
Status: NEW = first appeared in the latest scan   LIVE = matching now   gone = matched earlier, not now
Green rows have |call strike - put strike| below --max-strike-diff.
"""
from __future__ import annotations

import argparse
import curses
import glob
import json
import os
import sys
import time
from datetime import datetime
from typing import Optional

SORTS = [  # (label, key function on a row dict, default descending)
    ("edge", lambda r: r["rec"].get("net_skew_edge", 0.0), True),
    ("ticker", lambda r: (r["rec"].get("ticker", ""), r["rec"].get("expiry", "")), False),
    ("gap", lambda r: r["gap"], False),
    ("dte", lambda r: r["rec"].get("dte", 0), False),
    ("net", lambda r: abs(r["rec"].get("mid_net_debit", 0.0)), False),
    ("d_edge", lambda r: r["d_edge"], True),
    ("age", lambda r: r["first_ts"], False),
]


def parse_ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}m"
    if seconds < 172800:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d"


def resolve_path(template: str, today: Optional[datetime] = None) -> str:
    """
    Turn a path with {date} into the file to read now. Today's file if it exists; otherwise the
    newest earlier file matching the pattern (so the view isn't blank overnight or on weekends);
    otherwise today's name (to wait for it). A path without {date} is returned unchanged.
    """
    if "{date}" not in template:
        return template
    today_path = template.replace("{date}", (today or datetime.now()).strftime("%Y-%m-%d"))
    if os.path.exists(today_path):
        return today_path
    found = sorted(glob.glob(template.replace("{date}", "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]")))
    return found[-1] if found else today_path


class Book:
    """Incrementally parses the JSONL log into the latest state of every opportunity."""

    def __init__(self, path: str):
        self.path = path
        self.offset = 0
        self.hits: dict[tuple, dict] = {}
        self.latest_scan: Optional[dict] = None
        self.latest_scan_id: Optional[str] = None
        self.bad_lines = 0

    def switch(self, path: str) -> None:
        """Start reading a different file (for example after the daily log rolls over)."""
        if path != self.path:
            self.__init__(path)

    def feed(self) -> bool:
        """Read any newly appended complete lines. Returns True if anything changed."""
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return False
        if size < self.offset:  # file truncated or replaced: start over
            self.__init__(self.path)
        if size == self.offset:
            return False
        with open(self.path, "rb") as fh:
            fh.seek(self.offset)
            chunk = fh.read()
        end = chunk.rfind(b"\n")
        if end < 0:  # partial line still being written
            return False
        self.offset += end + 1
        for raw in chunk[: end + 1].splitlines():
            if raw.strip():
                try:
                    self._apply(json.loads(raw))
                except (json.JSONDecodeError, TypeError, ValueError):
                    self.bad_lines += 1
        return True

    def _apply(self, rec: dict) -> None:
        kind = rec.get("type", "hit")  # records from older logs have no type: treat as hits
        scan_id = rec.get("scan_id") or rec.get("ts")
        if kind == "scan":
            self.latest_scan, self.latest_scan_id = rec, scan_id
            return
        if kind != "hit" or "call_strike" not in rec:
            return
        if self.latest_scan_id is None or (scan_id or "") > self.latest_scan_id:
            self.latest_scan_id = scan_id
        key = (rec.get("ticker"), str(rec.get("expiry")), rec.get("call_strike"), rec.get("put_strike"))
        ts = parse_ts(rec.get("ts", ""))
        cur = self.hits.get(key)
        if cur is None:
            self.hits[key] = {"first_ts": ts, "first_edge": rec.get("net_skew_edge", 0.0),
                              "first_net": rec.get("mid_net_debit", 0.0), "scan_id": scan_id, "rec": rec}
        else:
            cur["rec"], cur["scan_id"] = rec, scan_id

    def rows(self) -> list[dict]:
        out = []
        for h in self.hits.values():
            rec = h["rec"]
            live = h["scan_id"] == self.latest_scan_id
            is_new = live and h["first_ts"] == parse_ts(rec.get("ts", ""))
            out.append({
                "rec": rec, "live": live, "new": is_new, "first_ts": h["first_ts"],
                "gap": abs(rec.get("call_strike", 0.0) - rec.get("put_strike", 0.0)),
                "d_edge": rec.get("net_skew_edge", 0.0) - h["first_edge"],
                "d_net": rec.get("mid_net_debit", 0.0) - h["first_net"],
            })
        return out

    def status(self, now: float) -> dict:
        sc = self.latest_scan or {}
        last = parse_ts(sc.get("ts", "")) if sc else max((h["first_ts"] for h in self.hits.values()), default=0.0)
        interval = sc.get("interval", 300)
        age = now - last if last else None
        return {"last": last, "age": age, "interval": interval, "contracts": sc.get("contracts"),
                "tickers": sc.get("tickers"), "matches": sc.get("matches"),
                "token_hours": sc.get("refresh_token_hours_left"),
                "stale": age is not None and age > 2 * interval + 30}


HEADER = (f"{'ST':<5}{'TICKER':<7}{'EXPIRY':<11}{'DTE':>4}{'SPOT':>9}{'CALL K':>8}{'PUT K':>8}{'GAP':>6}"
          f"{'NET(mid)':>9}{'NAT':>7}{'EDGE':>7}{'dEDGE':>7}{'C_IV':>6}{'P_IV':>6}{'ATM':>6}{'SEEN':>6}")


def format_row(r: dict, now: float) -> str:
    c = r["rec"]
    st = "NEW" if r["new"] else ("LIVE" if r["live"] else "gone")
    return (f"{st:<5}{str(c.get('ticker', ''))[:6]:<7}{str(c.get('expiry', ''))[:10]:<11}"
            f"{c.get('dte', 0):>4}{c.get('spot', 0.0):>9.2f}{c.get('call_strike', 0.0):>8.1f}"
            f"{c.get('put_strike', 0.0):>8.1f}{r['gap']:>6.0f}{c.get('mid_net_debit', 0.0):>+9.2f}"
            f"{c.get('natural_net_debit', 0.0):>+7.2f}{c.get('net_skew_edge', 0.0):>7.2f}{r['d_edge']:>+7.2f}"
            f"{c.get('call_iv', 0.0) * 100:>5.1f}%{c.get('put_iv', 0.0) * 100:>5.1f}%"
            f"{c.get('atm_iv', 0.0) * 100:>5.1f}%{fmt_age(now - r['first_ts']):>6}")


def summary_line(book: Book, st: dict, sort_label: str, desc: bool, rows: list[dict], show_gone: bool,
                 paused: bool, now: float) -> str:
    live = sum(r["live"] for r in rows)
    if st["last"]:
        scan = f"last scan {datetime.fromtimestamp(st['last']):%H:%M:%S} ({fmt_age(st['age'])} ago)"
        if st["stale"]:
            scan += " STALE"
    else:
        scan = "waiting for first scan"
    bits = [os.path.basename(book.path), scan]
    if st["contracts"] is not None:
        bits.append(f"{st['tickers']} tickers, {st['contracts']} contracts")
    bits.append(f"{live} live / {len(rows) - live} gone{'' if show_gone else ' (hidden)'}")
    bits.append(f"sort: {sort_label}{'↓' if desc else '↑'}")
    th = st.get("token_hours")
    if th is not None and th < 24:
        bits.append("SCHWAB LOGIN EXPIRES IN %.1fh" % th if th > 0 else "SCHWAB LOGIN EXPIRED")
    if paused:
        bits.append("PAUSED")
    return " | ".join(bits)


def ordered(rows: list[dict], sort_idx: int, desc: bool, show_gone: bool) -> list[dict]:
    rows = [r for r in rows if r["live"] or show_gone]
    key = SORTS[sort_idx][1]
    rows.sort(key=key, reverse=desc)
    rows.sort(key=lambda r: not r["live"])  # stable: live rows first
    return rows


def plain(book: Book, args) -> None:
    book.switch(resolve_path(args.file))
    book.feed()
    now = time.time()
    rows = ordered(book.rows(), 0, True, args.show_gone)
    st = book.status(now)
    print(summary_line(book, st, "edge", True, book.rows(), args.show_gone, False, now))
    print(HEADER)
    for r in rows:
        mark = "  <<< NARROW" if r["live"] and r["gap"] < args.max_strike_diff else ""
        print(format_row(r, now) + mark)
    if book.bad_lines:
        print(f"({book.bad_lines} unreadable lines skipped)")


def run_tui(stdscr, book: Book, args) -> None:
    curses.curs_set(0)
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_GREEN)   # narrow gap
    curses.init_pair(2, curses.COLOR_YELLOW, -1)                  # new
    curses.init_pair(3, curses.COLOR_RED, -1)                     # stale
    curses.init_pair(4, curses.COLOR_CYAN, -1)                    # summary
    stdscr.timeout(250)
    sort_idx, desc, show_gone, paused = 0, SORTS[0][2], args.show_gone, False
    last_read = 0.0
    rows: list[dict] = []
    while True:
        now = time.time()
        if not paused and now - last_read >= args.refresh:
            book.switch(resolve_path(args.file))  # follows the daily log across midnight
            book.feed()
            last_read = now
        rows_all = book.rows()
        rows = ordered(list(rows_all), sort_idx, desc, show_gone)
        st = book.status(now)

        stdscr.erase()
        h, w = stdscr.getmaxyx()

        def put(y: int, text: str, attr: int = 0) -> None:
            if 0 <= y < h:
                try:
                    stdscr.addnstr(y, 0, text, max(0, w - 1), attr)
                except curses.error:
                    pass

        put(0, "rr_top - risk reversal monitor", curses.A_BOLD)
        put(1, summary_line(book, st, SORTS[sort_idx][0], desc, rows_all, show_gone, paused, now),
            curses.color_pair(3) | curses.A_BOLD
            if st["stale"] or (st.get("token_hours") is not None and st["token_hours"] < 24)
            else curses.color_pair(4))
        put(3, HEADER, curses.A_REVERSE)
        body = h - 5
        for i, r in enumerate(rows[:max(0, body)]):
            line = format_row(r, now)
            if r["gap"] < args.max_strike_diff and r["live"]:
                attr = curses.color_pair(1) | curses.A_BOLD
            elif r["new"]:
                attr = curses.color_pair(2) | curses.A_BOLD
            elif not r["live"]:
                attr = curses.A_DIM
            else:
                attr = 0
            put(4 + i, line, attr)
        if not rows:
            put(5, "No opportunities yet. Waiting for the monitor to log a scan..." if not book.hits
                else "No live opportunities in the latest scan (press 'a' to show gone rows).")
        if len(rows) > body > 0:
            put(h - 2, f"... {len(rows) - body} more rows (enlarge the window)", curses.A_DIM)
        put(h - 1, "q quit  s sort  r reverse  a gone rows  space pause   "
                   "green=gap<%g  yellow=new" % args.max_strike_diff, curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q"), 27):
            return
        if ch in (ord("s"), ord("S")):
            sort_idx = (sort_idx + 1) % len(SORTS)
            desc = SORTS[sort_idx][2]
        elif ch in (ord("r"), ord("R")):
            desc = not desc
        elif ch in (ord("a"), ord("A")):
            show_gone = not show_gone
        elif ch == ord(" "):
            paused = not paused


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", default="hits.jsonl",
                    help="JSONL log written by the monitor's --log. A {date} in the path (e.g. "
                         "logs/hits-{date}.jsonl) follows today's file, switches at midnight, and falls back to "
                         "the newest earlier file while today's does not exist yet")
    ap.add_argument("--refresh", type=float, default=1.0, help="seconds between file checks (default 1)")
    ap.add_argument("--max-strike-diff", type=float, default=50.0,
                    help="highlight rows with |call strike - put strike| below this (default 50)")
    ap.add_argument("--show-gone", action="store_true", help="start with gone rows visible")
    ap.add_argument("--plain", action="store_true", help="print the table once and exit (also used when not a terminal)")
    args = ap.parse_args()

    book = Book(resolve_path(args.file))
    if args.plain or not sys.stdout.isatty():
        plain(book, args)
        return 0
    try:
        curses.wrapper(run_tui, book, args)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
