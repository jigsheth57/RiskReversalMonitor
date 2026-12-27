#!/usr/bin/env python3
"""
Continuously monitor for bullish risk-reversal opportunities using real-time
Schwab market data via the `schwab` CLI (../SchwabMCP/schwab-cli).

Replaces the earlier yfinance-based run_live_screener.py. The screening logic is
unchanged: it still comes from risk_reversal_screener (OptionContract,
ScreenerConfig, SkewHistoryRow, screen_bullish_risk_reversals).

Prereqs:
  * `schwab auth login ...` done (access token refreshes automatically; the
    refresh token lasts ~7 days, after which you must log in again).
  * SCHWAB_APP_KEY / SCHWAB_APP_SECRET exported.

Usage:
  python monitor_risk_reversals.py                       # defaults
  python monitor_risk_reversals.py -t AAPL,NVDA -i 120   # custom tickers / 2 min
  python monitor_risk_reversals.py --tickers-file watchlist.txt
  python monitor_risk_reversals.py --etf-watchlist       # top 10 of QQQ + SPY, refreshed daily
  python monitor_risk_reversals.py --once                # single pass
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

import etf_watchlist
from risk_reversal_screener import (
    OptionContract,
    ScreenerConfig,
    SkewHistoryRow,
    screen_bullish_risk_reversals,
)

DEFAULT_SCHWAB_BIN = (
    Path(__file__).resolve().parent.parent / "SchwabMCP" / "schwab-cli" / ".venv" / "bin" / "schwab"
)

# Exit-code meanings from the schwab CLI that should stop the monitor.
EXIT_AUTH = 3
EXIT_RATE_LIMITED = 7


class SchwabError(RuntimeError):
    def __init__(self, code: str, message: str, exit_code: int):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.exit_code = exit_code


# --------------------------------------------------------------------------- #
# Schwab CLI wrapper
# --------------------------------------------------------------------------- #
def resolve_schwab_bin(explicit: Optional[str]) -> str:
    if explicit and not Path(explicit).exists():
        sys.exit(f"--schwab-bin {explicit} does not exist.")
    for cand in (explicit, os.environ.get("SCHWAB_BIN"), str(DEFAULT_SCHWAB_BIN), shutil.which("schwab")):
        if cand and Path(cand).exists():
            return str(cand)
    sys.exit("Could not find the `schwab` CLI. Pass --schwab-bin or set SCHWAB_BIN.")


def run_schwab(schwab_bin: str, *args: str, timeout: int = 60) -> dict:
    """Run a schwab command and return the envelope's `result`."""
    proc = subprocess.run(
        [schwab_bin, *args, "--format", "json", "--quiet"],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "LLM": "true"},  # never prompt interactively
        start_new_session=True,  # Ctrl-C must not kill an in-flight request; we stop between calls
    )
    try:
        env = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise SchwabError("BAD_OUTPUT", (proc.stderr or proc.stdout)[:300], proc.returncode or 1)
    if not env.get("ok"):
        err = env.get("error") or {}
        raise SchwabError(err.get("code", "UNKNOWN"), err.get("message", ""), proc.returncode)
    return env["result"]


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #
def _f(val, default: float = 0.0) -> float:
    try:
        x = float(val)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(x) else x


_SHARE_CLASS = re.compile(r"^([A-Z]+)[.\-]([A-Z])$")


def schwab_symbol(symbol: str) -> str:
    """Schwab writes share classes with a slash (BRK/B); watchlists use BRK.B or BRK-B."""
    m = _SHARE_CLASS.match(symbol.upper())
    return f"{m.group(1)}/{m.group(2)}" if m else symbol.upper()


def fetch_schwab_contracts(
    schwab_bin: str,
    tickers: Iterable[str],
    as_of: date,
    cfg: ScreenerConfig,
    div_yields: dict[str, float],
    use_quoted_iv: bool = True,
) -> list[OptionContract]:
    """
    One option-chain call per ticker, restricted to the configured DTE window.
    iv is left None by default so the screener computes it consistently from
    mid prices, matching the yfinance version's behaviour.
    """
    contracts: list[OptionContract] = []
    from_date = (as_of + timedelta(days=cfg.min_dte)).isoformat()
    to_date = (as_of + timedelta(days=cfg.max_dte)).isoformat()

    for symbol in tickers:
        try:
            chain = run_schwab(
                schwab_bin, "option-chain", "get",
                "--symbol", schwab_symbol(symbol),
                "--contract-type", "ALL",
                "--from-date", from_date,
                "--to-date", to_date,
                timeout=120,
            )
        except SchwabError as exc:
            if exc.exit_code in (EXIT_AUTH, EXIT_RATE_LIMITED):
                raise
            print(f"[WARN] {symbol}: {exc}", file=sys.stderr)
            continue

        if chain.get("status") not in (None, "SUCCESS"):
            print(f"[SKIP] {symbol}: chain status {chain.get('status')}")
            continue

        underlying = chain.get("underlying") or {}  # often null unless the underlying quote is requested
        spot = _f(chain.get("underlyingPrice")) or _f(underlying.get("mark")) or _f(underlying.get("last"))
        # Chain-level dividendYield is a percent (0.315 = 0.315%); prefer it over the separate quote lookup.
        chain_dy = chain.get("dividendYield")
        if chain_dy is not None:
            div_yields[symbol.upper()] = _f(chain_dy) / 100.0
        if spot <= 0:
            print(f"[SKIP] {symbol}: could not determine spot price")
            continue

        for opt_type, key in (("CALL", "callExpDateMap"), ("PUT", "putExpDateMap")):
            for exp_key, strikes in (chain.get(key) or {}).items():
                # keys look like "2027-03-19:84"
                exp_date = date.fromisoformat(exp_key.split(":")[0])
                if not (cfg.min_dte <= (exp_date - as_of).days <= cfg.max_dte):
                    continue
                for quotes in strikes.values():
                    for q in quotes:
                        if q.get("isNonStandard") or q.get("isMini"):
                            continue
                        bid = _f(q.get("bid", q.get("bidPrice")))
                        ask = _f(q.get("ask", q.get("askPrice")))
                        if bid <= 0 or ask <= 0 or ask < bid:
                            continue
                        # Schwab's market-quoted IV (percent; <=0 or NaN means unavailable). Always
                        # passed as quoted_iv so the screener can use it as the day's ATM IV.
                        v = _f(q.get("volatility"), 0.0)
                        quoted_iv = v / 100.0 if v > 0 else None
                        iv = quoted_iv if use_quoted_iv else None  # None -> screener solves IV from mid
                        contracts.append(
                            OptionContract(
                                ticker=symbol.upper(),
                                spot=spot,
                                expiry=exp_date,
                                option_type=opt_type,
                                strike=_f(q.get("strikePrice")),
                                bid=bid,
                                ask=ask,
                                open_interest=int(_f(q.get("openInterest"))),
                                volume=int(_f(q.get("totalVolume"))),
                                iv=iv,
                                quoted_iv=quoted_iv,
                                dividend_yield=div_yields.get(symbol.upper(), 0.0),
                            )
                        )
    return contracts


# --------------------------------------------------------------------------- #
# Monitoring loop
# --------------------------------------------------------------------------- #
REFRESH_WARN_SECONDS = 24 * 3600  # warn when the Schwab refresh token has less than this left
REFRESH_WARN_REPEAT = 3600  # ...and repeat the warning at most this often


def refresh_token_seconds_left(schwab_bin: str) -> Optional[float]:
    """Seconds until the Schwab refresh token expires (local check, no network), or None if unknown."""
    try:
        left = run_schwab(schwab_bin, "auth", "status").get("refresh_token_expires_in_s")
        return float(left) if left is not None else None
    except Exception:  # noqa: BLE001 - purely advisory
        return None


def refresh_token_warning(left: Optional[float]) -> Optional[str]:
    """Warning text if the refresh token is close to expiring, else None."""
    if left is None or left >= REFRESH_WARN_SECONDS:
        return None
    if left <= 0:
        return "Schwab refresh token has EXPIRED. Run `schwab auth login`."
    expires = datetime.fromtimestamp(time.time() + left)
    return (f"Schwab refresh token expires in {left / 3600:.1f}h (at {expires:%a %Y-%m-%d %H:%M}). "
            f"The monitor will stop then. Run `schwab auth login` to renew.")


def market_is_open(schwab_bin: str) -> bool:
    """True if the equity-options regular session is open right now (fails open on errors)."""
    try:
        # `market-hours get --market option` is rejected by Schwab; `list` works.
        res = run_schwab(schwab_bin, "market-hours", "list", "--markets", "option")
        info = (res.get("option") or {}).get("EQO") or {}  # equity options only (not index options)
        if not info.get("isOpen"):
            return False
        for sess in (info.get("sessionHours") or {}).get("regularMarket", []):
            start = datetime.fromisoformat(sess["start"])
            end = datetime.fromisoformat(sess["end"])
            if start <= datetime.now(start.tzinfo) <= end:
                return True
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] market-hours check failed, assuming open: {exc}", file=sys.stderr)
        return True


def find_strike_columns(columns) -> tuple[Optional[str], Optional[str]]:
    """Guess the call-strike and put-strike columns of the screener output."""
    call = put = None
    for c in columns:
        lc = str(c).lower()
        if "strike" not in lc:
            continue
        if "call" in lc and call is None:
            call = c
        elif "put" in lc and put is None:
            put = c
    return call, put


def format_results(df, max_strike_diff: float, color: bool) -> str:
    """Render results; rows with |call strike - put strike| < max_strike_diff are highlighted."""
    call_col, put_col = find_strike_columns(df.columns)
    lines = df.to_string(index=False).split("\n")
    if call_col is None or put_col is None:
        print(f"[WARN] could not find call/put strike columns in {list(df.columns)}; no highlighting",
              file=sys.stderr)
        return "\n".join(lines)
    diffs = (df[call_col].astype(float) - df[put_col].astype(float)).abs().tolist()
    out = [lines[0] + "   strike_diff"]  # header
    for line, diff in zip(lines[1:], diffs):
        if diff < max_strike_diff:
            text = f"{line}   {diff:.2f} <<< NARROW"
            out.append(f"\033[1;97;42m{text}\033[0m" if color else text)
        else:
            out.append(f"{line}   {diff:.2f}")
    return "\n".join(out)


DEFAULT_TICKERS = "AAPL,NVDA,TSLA,MSFT"


def load_tickers(tickers_arg: Optional[str], tickers_file: Optional[str], use_default: bool = True) -> list[str]:
    """
    Build the ticker list from -t and/or --tickers-file (combined, de-duplicated, order kept).
    The file may have one symbol per line and/or comma/space separated symbols; `#` starts a comment.
    With neither given, DEFAULT_TICKERS is used.
    """
    raw: list[str] = []
    if tickers_arg:
        raw += tickers_arg.replace(",", " ").split()
    if tickers_file:
        for line in Path(tickers_file).read_text().splitlines():
            raw += line.split("#", 1)[0].replace(",", " ").split()
    if not raw and not tickers_file and use_default:
        raw = DEFAULT_TICKERS.split(",")
    out: list[str] = []
    for sym in (r.upper() for r in raw):
        if sym not in out:
            out.append(sym)
    return out


def resolve_tickers(args, previous: Optional[list[str]] = None) -> list[str]:
    """
    Full ticker list = ETF top-holdings watchlist (if --etf-watchlist; refreshed at most once per
    day) followed by -t / --tickers-file symbols, de-duplicated. With nothing selected, the
    default list is used. On a failed ETF refresh the previous cached file is kept.
    """
    out: list[str] = []
    if args.etf_watchlist:
        etfs = [e.strip().upper() for e in args.etf_watchlist.split(",") if e.strip()]
        path = Path(args.etf_watchlist_file)
        try:
            if etf_watchlist.refresh_if_stale(path, etfs, args.etf_top):
                print(f"[{datetime.now():%H:%M:%S}] ETF watchlist refreshed ({path})")
        except Exception as exc:  # noqa: BLE001
            if not path.exists():
                raise
            print(f"[WARN] ETF watchlist refresh failed, using cached {path}: {exc}", file=sys.stderr)
        out += load_tickers(None, str(path), use_default=False)
    if args.tickers or args.tickers_file or not args.etf_watchlist:
        out += load_tickers(args.tickers, args.tickers_file)
    return list(dict.fromkeys(out))


def log_path_for(template: str, now: datetime) -> str:
    """Expand {date} in a --log path to today's date (YYYY-MM-DD), giving one file per day."""
    return template.replace("{date}", now.strftime("%Y-%m-%d"))


def write_scan_log(path: str, now: datetime, interval: int, tickers: list[str], n_contracts: int,
                   results, is_new: list[bool], token_hours_left: Optional[float] = None) -> None:
    """
    Append one scan record and one hit record per current match to a JSONL file.
    Every scan is logged (not only new hits) so a viewer such as rr_top.py can show live data.
      {"type":"scan","scan_id":...,"ts":...,"interval":...,"tickers":N,"contracts":N,"matches":N,
       "refresh_token_hours_left":float|null}
      {"type":"hit","scan_id":...,"ts":...,"new":bool, ...all output columns...}
    """
    scan_id = now.isoformat()
    lines = [json.dumps({"type": "scan", "scan_id": scan_id, "ts": scan_id, "interval": interval,
                         "tickers": len(tickers), "contracts": n_contracts, "matches": len(results),
                         "refresh_token_hours_left": token_hours_left})]
    for rec, new_flag in zip(results.to_dict("records"), is_new):
        lines.append(json.dumps({"type": "hit", "scan_id": scan_id, "ts": scan_id, "new": new_flag, **rec},
                                default=str))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as fh:
        fh.write("\n".join(lines) + "\n")


def row_key(row) -> tuple:
    """Identity of an opportunity, used to alert only on new ones."""
    d = row._asdict() if hasattr(row, "_asdict") else dict(row)
    return tuple(str(d[k]) for k in sorted(d) if any(s in k.lower() for s in ("ticker", "expiry", "strike")))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-t", "--tickers", default=None,
                    help=f"comma-separated symbols (default {DEFAULT_TICKERS} if no file is given)")
    ap.add_argument("--tickers-file", default=None,
                    help="text file of symbols (one per line or comma-separated, # comments); "
                         "re-read every scan; combined with -t if both are given")
    ap.add_argument("--etf-watchlist", nargs="?", const="QQQ,SPY", default=None, metavar="ETFS",
                    help="also monitor the top holdings of these ETFs (default QQQ,SPY), de-duplicated and "
                         "refreshed once a day from Yahoo Finance (needs `pip install yfinance`)")
    ap.add_argument("--etf-top", type=int, default=10, help="holdings taken from each ETF (default 10)")
    ap.add_argument("--etf-watchlist-file", default="etf_watchlist.txt", help="cache file for the ETF watchlist")
    ap.add_argument("-i", "--interval", type=int, default=300, help="seconds between scans (default 300)")
    ap.add_argument("--once", action="store_true", help="scan once and exit")
    ap.add_argument("--ignore-market-hours", action="store_true", help="scan even when the market is closed")
    ap.add_argument("--top", type=int, default=25, help="rows to display")
    ap.add_argument("--max-strike-diff", type=float, default=50.0,
                    help="highlight results where |call strike - put strike| is below this (default 50)")
    ap.add_argument("--max-distance-pct", type=float, default=15.0,
                    help="each leg's strike must be within this %% of spot (default 15)")
    ap.add_argument("--no-color", action="store_true", help="disable ANSI highlighting (marker text still shown)")
    ap.add_argument("--schwab-bin", default=None)
    ap.add_argument("--atm-iv-source", choices=["auto", "quoted", "calculated"], default="auto",
                    help="flat ATM IV for the skew rule: Schwab-quoted, calculated from mids, or auto (quoted else calculated)")
    ap.add_argument("--solve-iv", action="store_true",
                    help="solve each leg's IV from its mid price instead of using Schwab's quoted IV "
                         "(Schwab's IV is the default; mid-price solving is the fallback when it is missing)")
    ap.add_argument("--log", default=None, help="append every scan (a scan record plus all current matches, flagged new or not) to this JSONL file; a {date} in the path becomes YYYY-MM-DD, giving one file per day (e.g. logs/hits-{date}.jsonl); view live with rr_top.py")
    args = ap.parse_args()

    sys.stdout.reconfigure(line_buffering=True)  # show progress immediately when redirected (nohup, > file)

    schwab_bin = resolve_schwab_bin(args.schwab_bin)
    try:
        tickers = resolve_tickers(args)
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"Cannot build ticker list: {exc}")
    if not tickers:
        sys.exit("No tickers to monitor.")

    cfg = ScreenerConfig(
        min_dte=90,
        max_dte=270,
        min_open_interest=250,
        min_volume=50,
        max_spread_pct_of_mid=0.15,
        max_natural_net_debit=0.50,
        max_mid_abs_diff=0.25,
        risk_free_rate=0.04,
        atm_iv_source=args.atm_iv_source,
        max_strike_distance_pct=args.max_distance_pct / 100.0,
    )
    skew_history: list[SkewHistoryRow] = []

    stop = False

    def _stop(*_):
        nonlocal stop
        if not stop:
            print("\nStopping after current step...")
        stop = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    seen: set[tuple] = set()
    log_path: Optional[str] = None  # today's log file when --log contains {date}
    div_yields: dict[str, float] = {}  # filled per ticker from each chain's dividendYield
    backoff = 0
    token_left: Optional[float] = None
    last_token_warn = 0.0

    shown = tickers if len(tickers) <= 12 else tickers[:12] + [f"... (+{len(tickers) - 12} more)"]
    print(f"Monitoring {shown} every {args.interval}s via {schwab_bin}. Ctrl-C to stop.")
    while not stop:
        now = datetime.now()
        as_of = date.today()
        wait = args.interval
        token_left = refresh_token_seconds_left(schwab_bin)
        warning = refresh_token_warning(token_left)
        if warning and time.monotonic() - last_token_warn >= REFRESH_WARN_REPEAT:
            print(f"[{now:%H:%M:%S}] [WARN] {warning}", file=sys.stderr)
            last_token_warn = time.monotonic()
        try:
            if not args.once and not args.ignore_market_hours and not market_is_open(schwab_bin):
                print(f"[{now:%H:%M:%S}] market closed; sleeping")
                wait = max(args.interval, 300)
            else:
                if args.tickers_file or args.etf_watchlist:  # pick up file edits / daily ETF refresh
                    try:
                        new_list = resolve_tickers(args)
                        if new_list and new_list != tickers:
                            print(f"[{now:%H:%M:%S}] ticker list changed: {len(new_list)} symbols")
                            tickers = new_list
                    except Exception as exc:  # noqa: BLE001
                        print(f"[WARN] cannot rebuild ticker list, keeping previous: {exc}", file=sys.stderr)
                contracts = fetch_schwab_contracts(
                    schwab_bin, tickers, as_of, cfg, div_yields, use_quoted_iv=not args.solve_iv
                )
                if stop:  # interrupted mid-scan: discard the partial result
                    break
                results = screen_bullish_risk_reversals(contracts, skew_history, as_of=as_of, cfg=cfg)
                backoff = 0
                if args.log:
                    new_path = log_path_for(args.log, now)
                    if log_path is not None and new_path != log_path:
                        seen.clear()  # a new day's log starts fresh: opportunities are "new" again in it
                        print(f"[{now:%H:%M:%S}] new day: logging to {new_path}")
                    log_path = new_path
                keys = [row_key(r) for r in results.itertuples(index=False)]
                is_new = [k not in seen for k in keys]
                seen.update(keys)
                new = results[is_new] if len(results) else results
                if results.empty:
                    print(f"[{now:%H:%M:%S}] {len(contracts)} contracts scanned; no matches")
                else:
                    print(f"[{now:%H:%M:%S}] {len(contracts)} contracts scanned; "
                          f"{len(results)} matches, {len(new)} new")
                    if len(new):
                        print("\a" + format_results(new.head(args.top), args.max_strike_diff, not args.no_color))
                if args.log:
                    write_scan_log(log_path, now, args.interval, tickers, len(contracts), results, is_new,
                                   None if token_left is None else round(token_left / 3600, 2))
        except SchwabError as exc:
            if exc.exit_code == EXIT_AUTH:
                print(f"[FATAL] Schwab auth problem ({exc}). Run `schwab auth login` and restart.", file=sys.stderr)
                return 3
            backoff = min(backoff * 2 or 30, 600)
            wait = backoff
            print(f"[WARN] {exc}; retrying in {wait}s", file=sys.stderr)
        except subprocess.TimeoutExpired:
            print("[WARN] schwab command timed out; will retry next cycle", file=sys.stderr)

        if args.once:
            break
        # Interruptible sleep
        end = time.monotonic() + wait
        while not stop and time.monotonic() < end:
            time.sleep(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
