#!/usr/bin/env python3
"""
Build a watchlist from the top holdings of ETFs (default: QQQ and SPY). The top N *companies*
of each ETF are merged and de-duplicated, so the list has at most N * len(etfs) symbols (20 for
the default 10 + 10).

Share classes of one company count once (e.g. GOOGL and GOOG: the higher-weighted class is kept,
and the next holding takes the freed slot). That needs holdings deeper than Yahoo's top 10, so
SPY is read from State Street's full daily holdings file (SSGA), falling back to Yahoo Finance
(via the `yfinance` package) if that fails; other ETFs use Yahoo, which can only supply 10, so an
ETF whose top 10 contains two share classes of one company yields 9 names.

The result is cached in a text file that the monitor can read like any --tickers-file. The file
records the day it was generated, and refresh_if_stale() only re-downloads when that day is not
today, so the holdings are fetched at most once per day.

Standalone:
    python etf_watchlist.py                    # refresh etf_watchlist.txt if not already done today
    python etf_watchlist.py --force --top 10   # refresh now
"""
from __future__ import annotations

import argparse
import io
import re
import sys
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from typing import Optional

DEFAULT_ETFS = ["QQQ", "SPY"]
DEFAULT_FILE = "etf_watchlist.txt"

# Issuer files with the full holdings list (needed to backfill when share classes are merged).
SSGA_URLS = {
    "SPY": "https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx",
}

# Extra share classes -> the class that represents the company. Whichever class ranks higher in an
# ETF is kept; this map just says two tickers are the same company.
SHARE_CLASS_OF = {
    "GOOG": "GOOGL",   # Alphabet
    "FOX": "FOXA",     # Fox Corp
    "NWS": "NWSA",     # News Corp
    "UA": "UAA",       # Under Armour
    "BRK-A": "BRK-B", "BRK.A": "BRK-B", "BRK.B": "BRK-B",  # Berkshire Hathaway
    "BF-A": "BF-B", "BF.A": "BF-B", "BF.B": "BF-B",        # Brown-Forman
    "LEN-B": "LEN", "LEN.B": "LEN",                         # Lennar
}
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,5}$")


def company_of(symbol: str) -> str:
    return SHARE_CLASS_OF.get(symbol, symbol)


def _xlsx_rows(data: bytes) -> list[list[str]]:
    """Minimal stdlib reader for the first sheet of an .xlsx file (strings and numbers as text)."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    rows = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter("{%s}row" % ns["m"]):
        cells = {}
        for c in row.findall("m:c", ns):
            col = re.match(r"[A-Z]+", c.get("r")).group()
            v = c.find("m:v", ns)
            if v is None:
                continue
            cells[col] = shared[int(v.text)] if c.get("t") == "s" else v.text
        if cells:
            width = max(ord(k[0]) - 64 for k in cells)
            rows.append([cells.get(chr(65 + i), "") for i in range(width)])
    return rows


def fetch_ssga_holdings(etf: str) -> list[tuple[str, float]]:
    """Full holdings of an SSGA ETF as [(symbol, weight_fraction)], largest first."""
    req = urllib.request.Request(SSGA_URLS[etf], headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = _xlsx_rows(resp.read())
    header_idx = next(i for i, r in enumerate(rows) if "Ticker" in r and "Weight" in r)
    ti, wi = rows[header_idx].index("Ticker"), rows[header_idx].index("Weight")
    out = []
    for r in rows[header_idx + 1:]:
        if len(r) <= max(ti, wi):
            continue
        sym = r[ti].strip().upper()
        try:
            w = float(r[wi]) / 100.0  # SSGA weights are percents
        except ValueError:
            continue
        if _TICKER.match(sym) and sym not in ("USD", "CASH"):
            out.append((sym, w))
    if len(out) < 50:
        raise RuntimeError(f"unexpected SSGA holdings file for {etf} ({len(out)} rows)")
    return sorted(out, key=lambda p: p[1], reverse=True)
STAMP = re.compile(r"^#\s*generated:\s*(\d{4}-\d{2}-\d{2})", re.M)


def fetch_yahoo_holdings(etf: str) -> list[tuple[str, float]]:
    """Top 10 holdings from Yahoo Finance as [(symbol, weight_fraction)], largest first."""
    import yfinance as yf  # imported lazily so the monitor runs without it unless this feature is used

    df = yf.Ticker(etf).funds_data.top_holdings
    if df is None or df.empty:
        raise RuntimeError(f"Yahoo Finance returned no holdings for {etf}")
    return [(str(sym).upper(), float(w)) for sym, w in zip(df.index, df["Holding Percent"])]


def fetch_holdings(etf: str) -> tuple[list[tuple[str, float]], str]:
    """(ranked holdings, source name). Prefers the issuer's full file; falls back to Yahoo's top 10."""
    if etf in SSGA_URLS:
        try:
            return fetch_ssga_holdings(etf), "State Street"
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] {etf}: State Street file failed ({exc}); using Yahoo Finance top 10", file=sys.stderr)
    return fetch_yahoo_holdings(etf), "Yahoo Finance"


def top_companies(holdings: list[tuple[str, float]], top_n: int) -> list[tuple[str, float]]:
    """First top_n holdings with at most one share class per company (higher-ranked class kept)."""
    seen: set[str] = set()
    out = []
    for sym, w in holdings:
        co = company_of(sym)
        if co in seen:
            continue
        seen.add(co)
        out.append((sym, w))
        if len(out) == top_n:
            break
    return out


def build_watchlist(etfs: list[str], top_n: int) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    """
    ({symbol: {etf: weight}}, {etf: source}). Each ETF contributes its top N companies; ETFs are
    merged in order, and a company already present under another class is not added twice.
    Raises if any ETF cannot be fetched, so a partial list never replaces a good one.
    """
    merged: dict[str, dict[str, float]] = {}
    company_symbol: dict[str, str] = {}  # company -> symbol already in the list
    sources: dict[str, str] = {}
    for etf in etfs:
        holdings, sources[etf] = fetch_holdings(etf)
        for sym, weight in top_companies(holdings, top_n):
            sym = company_symbol.setdefault(company_of(sym), sym)  # reuse the class already listed
            merged.setdefault(sym, {})[etf] = weight
    return merged, sources


def write_watchlist(path: Path, merged: dict[str, dict[str, float]], etfs: list[str], top_n: int,
                    sources: dict[str, str]) -> None:
    lines = [
        f"# generated: {date.today().isoformat()}",
        f"# top {top_n} companies of {', '.join(etfs)} ("
        + ", ".join(f"{e}: {sources[e]}" for e in etfs)
        + f"), share classes merged, de-duplicated: {len(merged)} symbols",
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
    merged, sources = build_watchlist(etfs, top_n)  # may raise; nothing is written in that case
    write_watchlist(path, merged, etfs, top_n, sources)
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
