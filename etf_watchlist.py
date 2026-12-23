#!/usr/bin/env python3
"""
Build a watchlist from the top holdings of ETFs (default: QQQ and SPY), using Yahoo Finance
(via the `yfinance` package). The top N of each ETF are merged and de-duplicated, so the list
has at most N * len(etfs) symbols (20 for the default 10 + 10).

The result is cached in a text file that the monitor can read like any --tickers-file. The file
records the day it was generated, and refresh_if_stale() only re-downloads when that day is not
today, so the holdings are fetched at most once per day.

Standalone:
    python etf_watchlist.py                    # refresh etf_watchlist.txt if not already done today
    python etf_watchlist.py --force --top 10   # refresh now
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path
from typing import Optional

DEFAULT_ETFS = ["QQQ", "SPY"]
DEFAULT_FILE = "etf_watchlist.txt"
STAMP = re.compile(r"^#\s*generated:\s*(\d{4}-\d{2}-\d{2})", re.M)


def fetch_top_holdings(etf: str, top_n: int) -> list[tuple[str, float]]:
    """[(symbol, weight_fraction), ...] for the ETF's top holdings, largest first."""
    import yfinance as yf  # imported lazily so the monitor runs without it unless this feature is used

    df = yf.Ticker(etf).funds_data.top_holdings
    if df is None or df.empty:
        raise RuntimeError(f"Yahoo Finance returned no holdings for {etf}")
    pairs = [(str(sym).upper(), float(w)) for sym, w in zip(df.index, df["Holding Percent"])]
    return pairs[:top_n]


def build_watchlist(etfs: list[str], top_n: int) -> dict[str, dict[str, float]]:
    """
    {symbol: {etf: weight}} merged across ETFs, in first-seen order (each ETF's top N, then
    the next ETF's, skipping symbols already present). Raises if any ETF cannot be fetched, so
    a partial list never replaces a good one.
    """
    merged: dict[str, dict[str, float]] = {}
    for etf in etfs:
        for sym, weight in fetch_top_holdings(etf, top_n):
            merged.setdefault(sym, {})[etf] = weight
    return merged


def write_watchlist(path: Path, merged: dict[str, dict[str, float]], etfs: list[str], top_n: int) -> None:
    lines = [
        f"# generated: {date.today().isoformat()}",
        f"# top {top_n} holdings of {', '.join(etfs)} (Yahoo Finance), de-duplicated: {len(merged)} symbols",
    ]
    for sym, weights in merged.items():
        note = ", ".join(f"{etf} {w * 100:.1f}%" for etf, w in weights.items())
        lines.append(f"{sym}  # {note}")
    path.write_text("\n".join(lines) + "\n")


def generated_on(path: Path) -> Optional[date]:
    try:
        m = STAMP.search(path.read_text())
        return date.fromisoformat(m.group(1)) if m else None
    except OSError:
        return None


def refresh_if_stale(
    path: Path, etfs: list[str] = DEFAULT_ETFS, top_n: int = 10, force: bool = False
) -> bool:
    """
    Regenerate `path` unless it was already generated today. Returns True if it was refreshed.
    On failure, an existing file is kept (and the exception re-raised for the caller to log);
    with no existing file the exception propagates and the caller must stop.
    """
    if not force and generated_on(path) == date.today():
        return False
    merged = build_watchlist(etfs, top_n)  # may raise; nothing is written in that case
    write_watchlist(path, merged, etfs, top_n)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--etfs", default=",".join(DEFAULT_ETFS), help="comma-separated ETF tickers (default QQQ,SPY)")
    ap.add_argument("--top", type=int, default=10, help="holdings to take from each ETF (default 10)")
    ap.add_argument("--out", default=DEFAULT_FILE, help=f"output file (default {DEFAULT_FILE})")
    ap.add_argument("--force", action="store_true", help="refresh even if already generated today")
    args = ap.parse_args()

    etfs = [e.strip().upper() for e in args.etfs.split(",") if e.strip()]
    out = Path(args.out)
    try:
        refreshed = refresh_if_stale(out, etfs, args.top, args.force)
    except Exception as exc:  # noqa: BLE001
        print(f"Failed to build watchlist: {exc}", file=sys.stderr)
        return 1
    print(("Refreshed " if refreshed else "Already up to date: ") + str(out))
    print(out.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
