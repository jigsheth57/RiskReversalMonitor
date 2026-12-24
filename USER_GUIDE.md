# User Guide: running the monitor

This guide covers every command-line option of `monitor_risk_reversals.py`, ready-made run recipes, and the settings that can only be changed in code. For what the screener looks for and how to install, see the [README](README.md).

Run commands from the project folder with the project venv active and Schwab logged in (`schwab auth status` shows `authenticated: true`).

## Typical setup

Most people run two terminals. In the first, the monitor, watching the top holdings of QQQ and SPY and recording every scan:

```bash
python monitor_risk_reversals.py --etf-watchlist --log hits.jsonl
```

In the second, the live view of that file:

```bash
python rr_top.py hits.jsonl
```

Add `--ignore-market-hours` to the first command to try it after the close (the quotes are then the last ones of the day). Log in to Schwab first (`schwab auth login`); the login lasts 7 days, and both the monitor and `rr_top` warn when under 24 hours remain.

## Quick reference

```bash
python monitor_risk_reversals.py [options]
```

| Flag | Default | What it does |
|---|---|---|
| `-t`, `--tickers LIST` | `AAPL,NVDA,TSLA,MSFT` | Comma-separated symbols to scan (the default applies only if no file is given either) |
| `--etf-watchlist [ETFS]` | off | Also monitor the top companies held by these ETFs (just the flag = `QQQ,SPY`), refreshed once a day from Yahoo Finance and State Street |
| `--etf-top N` | `10` | Companies taken from each ETF |
| `--etf-watchlist-file FILE` | `etf_watchlist.txt` | Where the ETF list is cached |
| `--tickers-file FILE` | none | Text file of symbols to scan; re-read every scan; combined with `-t` if both are given |
| `-i`, `--interval SECONDS` | `300` | Pause between scans |
| `--once` | off | Scan one time and exit (also skips the market-hours check) |
| `--ignore-market-hours` | off | Keep scanning when the options market is closed |
| `--top N` | `25` | Maximum rows printed per scan |
| `--log FILE` | none | Append every scan (scan record plus all current matches) to a JSONL file; watch it live with `rr_top.py` |
| `--max-strike-diff DOLLARS` | `50` | Highlight rows where \|call strike − put strike\| is below this |
| `--max-distance-pct PERCENT` | `15` | Each leg's strike must be within this percent of spot |
| `--atm-iv-source {auto,quoted,calculated}` | `auto` | Where the flat ATM IV for the skew rule comes from |
| `--solve-iv` | off | Solve each leg's IV from its mid price instead of using Schwab's quoted IV (the default; solving is the automatic fallback) |
| `--no-color` | off | Turn off ANSI colors (the `<<< NARROW` marker stays) |
| `--schwab-bin PATH` | auto | Path to the `schwab` executable |
| `-h`, `--help` | | Show help |

## Options in detail

### Choosing what to scan

**`-t`, `--tickers`**: symbols separated by commas, no spaces: `-t SPY,QQQ,AMD`. Each ticker costs one option-chain call per scan, and a large list scans slowly (see `--tickers-file` for long lists). The symbol must be optionable; an unknown one logs a warning and is skipped. Share classes can be written `BRK.B`, `BRK-B` or `BRK/B`; the monitor converts them to the slash form Schwab requires.

**`--tickers-file`**: a plain text file listing symbols, for longer or changing watchlists:

```
# watchlist.txt
AAPL
NVDA, MSFT      # comma- or space-separated also works
spy
```

Blank lines are ignored, `#` starts a comment, case does not matter, and duplicates are dropped. If you also pass `-t`, the two lists are combined (`-t` symbols first). The file is re-read at the start of every scan, so you can add or remove symbols while the monitor runs; it prints `ticker list changed` when that happens. If the file can't be read mid-run, the previous list is kept with a warning. A missing or empty file at startup is an error (exit code 1).

**`--etf-watchlist`**: builds the watchlist from the top holdings of ETFs (Yahoo Finance, plus State Street's file for SPY). With no value it uses `QQQ,SPY`; you can pass others, for example `--etf-watchlist SPY,QQQ,IWM`.
- The top N companies (`--etf-top`, default 10) of each ETF are merged and de-duplicated. For QQQ and SPY that is at most 20 symbols, and usually fewer because the two overlap heavily (13 on 23-Dec-2026).
- Share classes of one company count once: GOOGL and GOOG are the same company, so only the higher-weighted class is kept and the next holding takes the freed slot (the same applies to FOXA/FOX, NWSA/NWS, UAA/UA, BRK-A/BRK-B, BF-A/BF-B and LEN/LEN-B). To fill the slot, SPY is read from State Street's full daily holdings file; if that fails, it falls back to Yahoo, which only supplies a top 10, so SPY would then have 9 names. QQQ and other ETFs use Yahoo (top 10 only), so an ETF whose top 10 contains two classes of one company also yields 9.
- The list is cached in `etf_watchlist.txt`, which records the day it was generated (and each symbol's ETF weights as comments). The monitor re-downloads it only when that day is not today, checked at startup and at the start of every scan, so a monitor left running overnight picks up the new day's list. The file is safe to open and read; don't edit it, since it is overwritten on refresh.
- If a refresh fails (Yahoo unavailable, bad ETF symbol), the monitor keeps the cached list and warns. With no cached file at startup, it exits with an error.
- It can be combined with `-t` and `--tickers-file`; those symbols are added after the ETF symbols, and duplicates are dropped.
- Requires `pip install yfinance`. Holdings data comes from third parties (Yahoo Finance, and State Street for SPY) and can lag the fund issuers' latest files. The header of `etf_watchlist.txt` records which source each ETF used.
- To build or inspect the list without running the monitor: `python etf_watchlist.py` (add `--force` to refresh now, `--top`, `--etfs`, `--out`).

**`-i`, `--interval`**: seconds between scans. The time a scan itself takes (a few seconds per ticker) is added on top. When the market is closed, the monitor sleeps at least 300 seconds between checks regardless of this value.

**`--once`**: runs one scan and exits. It skips the market-hours check, so it works at any time. Use it to test.

**`--ignore-market-hours`**: by default the loop only scans during the regular equity-options session (9:30 to 16:00 ET) and sleeps otherwise. Add this to scan anyway, for example to look at the last quotes after the close. Quotes outside the session are stale, so treat results with care.

### Filtering and highlighting

**`--max-distance-pct`**: both strikes must be within this percent of spot. At spot $343 and the default 15, strikes must fall between about $291 and $394. Lower it to focus on strikes near the money; raise it to allow wide risk reversals.

**`--max-strike-diff`**: highlights (it does not filter) any pair whose call and put strikes are less than this many dollars apart. Highlighted rows show in bold white on green and end with `<<< NARROW`. Every printed row also gets a `strike_diff` value.

**`--top`**: caps the rows printed in one scan. Rows are already sorted best first (largest `net_skew_edge`), so this shows the best N. It only limits what is printed; `--log` records every match.

**`--no-color`**: use when output goes to a file or a terminal that shows escape codes as junk. The `<<< NARROW` text marker still appears.

### Volatility inputs

**`--atm-iv-source`**: the skew rule compares each leg's market price with its Black-Scholes price at the expiry's flat at-the-money IV. This option decides where that ATM IV comes from. It is re-derived on every scan for each ticker and expiry, never fixed.

| Value | Behavior |
|---|---|
| `auto` | Schwab's quoted IV at the ATM strike; if missing, solve it from the ATM mid prices |
| `quoted` | Schwab's quoted IV only; expiries without one are skipped |
| `calculated` | Always solve it from the ATM mid prices |

The `atm_iv_source` column in the output shows which was used. If Schwab's quoted values look wrong, use `calculated`.

**`--solve-iv`**: by default each leg's IV (used for its delta and for skew) is Schwab's quoted IV for that contract. When Schwab has none for a leg (missing, zero or negative), the monitor solves it from that leg's mid price with Black-Scholes instead. The `call_iv_source` and `put_iv_source` columns show which was used (`quoted` or `calculated`). Add `--solve-iv` to ignore Schwab's IV and solve every leg from its mid price, which puts every contract on one method. The two can differ noticeably: on a live AAPL pair, Schwab's call IV was 25.9% against 24.0% from the mid, and the put 27.5% against 29.6%. The skew premium itself (market mid minus the flat-ATM-IV price) does not depend on leg IV; leg IV affects delta, the delta filter and the `skew` column. The flat ATM IV is chosen separately by `--atm-iv-source`.

### Output and logging

**`--log FILE`**: appends to a JSONL file after every scan: one `scan` record (`scan_id`, `ts`, `interval`, `tickers`, `contracts`, `matches`, `refresh_token_hours_left`), then one `hit` record for **every current match** with the same `scan_id`, a `new` true/false flag, and every output column. Dates are written as text. Scans with no matches still write the scan record, which is how a viewer knows the monitor is alive. The file grows with every scan (about 20 lines per scan for a 20-symbol list), so rotate or delete it now and then. Reading it back:

```bash
python -c "import json; [print(r['ticker'], r['call_strike'], r['put_strike'], r['net_skew_edge']) for r in map(json.loads, open('hits.jsonl')) if r['type']=='hit' and r['new']]"
```

An opportunity counts as new the first time its ticker, expiry and strikes appear in the current run. Restarting the monitor starts the memory over, so earlier hits can be flagged new again. While the market is closed and the monitor is sleeping, nothing is written (unless `--ignore-market-hours` is set). To watch the log live, use `rr_top.py` (below).

**Console output**: each scan prints one status line, for example `[17:10:16] 730 contracts scanned; 1 matches, 1 new`, then a table of the new rows only. The terminal bell sounds when there are new rows.

### Schwab CLI location

**`--schwab-bin`**: path to the `schwab` executable. If omitted, the monitor tries the `SCHWAB_BIN` environment variable, then `../SchwabMCP/schwab-cli/.venv/bin/schwab`, then `schwab` on your PATH. A path you pass explicitly that does not exist is an error.

## Live view: rr_top

`rr_top.py` is a `top`-style viewer for the monitor's `--log` file. Run the monitor with `--log hits.jsonl` in one terminal and the viewer in another:

```bash
python rr_top.py hits.jsonl
```

It reads only new lines appended to the file (about once a second), so it stays light, and it needs no dependencies beyond the Python standard library. It shows one row per opportunity (ticker, expiry, call strike, put strike) with the latest numbers from the most recent scan in which it matched.

| Column | Meaning |
|---|---|
| `ST` | `NEW` first seen in the latest scan; `LIVE` matching in the latest scan; `gone` matched earlier but not in the latest scan |
| `TICKER` ... `PUT K`, `GAP` | Underlying, expiry, days to expiry, spot, strikes, and \|call strike − put strike\| |
| `NET(mid)`, `NAT` | Call mid − put mid, and call ask − put bid (per share) |
| `EDGE` | Current `net_skew_edge` |
| `dEDGE` | Change in `EDGE` since the opportunity was first seen |
| `C_IV`, `P_IV`, `ATM` | Call IV, put IV, flat ATM IV |
| `SEEN` | How long ago it was first seen |

The header line shows the file, the time of the last scan and how long ago it was, ticker and contract counts, live and gone counts, and the sort order. If the Schwab refresh token has under 24 hours left, the header shows `SCHWAB LOGIN EXPIRES IN X.Xh` in red (the monitor records the time left in each scan record). If the last scan is older than twice the scan interval plus 30 seconds, it shows `STALE` in red: the monitor has stopped, is sleeping with the market closed, or is failing.

Rows with a strike gap under `--max-strike-diff` (default 50) are green, and new rows are yellow. Gone rows are hidden at first and dim when shown.

| Key | Action |
|---|---|
| `q` | Quit |
| `s` | Cycle the sort column: edge, ticker, gap, dte, net, dEDGE, age |
| `r` | Reverse the sort |
| `a` | Show or hide gone rows |
| `space` | Pause or resume reading the file |

Options: `--refresh SECONDS` (file check interval, default 1), `--max-strike-diff DOLLARS` (default 50), `--show-gone` (start with gone rows visible), `--plain` (print the table once and exit; also used automatically when output is not a terminal, so you can pipe or redirect it). Rows that don't fit the window are cut off at the bottom with a count, so enlarge the terminal to see them all. Log files from older versions that have no scan records still load; their hits are treated as one-off hits.

## Run recipes

| Goal | Command |
|---|---|
| Test that everything works | `python monitor_risk_reversals.py --once` |
| Watch the default list during market hours | `python monitor_risk_reversals.py` |
| Check after hours with the last quotes | `python monitor_risk_reversals.py --once --ignore-market-hours` |
| Top 10 of QQQ and SPY (up to 20 symbols), refreshed daily | `python monitor_risk_reversals.py --etf-watchlist` |
| Top 5 of QQQ, SPY and IWM | `python monitor_risk_reversals.py --etf-watchlist QQQ,SPY,IWM --etf-top 5` |
| ETF top holdings plus your own symbols | `python monitor_risk_reversals.py --etf-watchlist -t PLTR,COIN` |
| Scan a watchlist file (editable while running) | `python monitor_risk_reversals.py --tickers-file watchlist.txt` |
| Watchlist file plus extra symbols | `python monitor_risk_reversals.py --tickers-file watchlist.txt -t SPY,QQQ` |
| Index ETFs, scan every 2 minutes | `python monitor_risk_reversals.py -t SPY,QQQ,IWM -i 120` |
| Only near-the-money structures | `python monitor_risk_reversals.py --max-distance-pct 8` |
| Allow wide structures, highlight tight ones | `python monitor_risk_reversals.py --max-distance-pct 25 --max-strike-diff 30` |
| Record every scan to a file, then watch it in a second terminal | `python monitor_risk_reversals.py --log hits.jsonl` and `python rr_top.py hits.jsonl` |
| Same, ignoring market hours (after the close) | `python monitor_risk_reversals.py --etf-watchlist --log hits.jsonl --ignore-market-hours` |
| Use calculated ATM IV only | `python monitor_risk_reversals.py --atm-iv-source calculated` |
| Show only the top 5 rows | `python monitor_risk_reversals.py --top 5` |
| Run in the background, keep a log | `nohup python monitor_risk_reversals.py --no-color --log hits.jsonl > monitor.out 2>&1 &` |
| Stop a background run | `pkill -INT -f monitor_risk_reversals.py`, or `kill -INT <pid>` (finishes the current request, then exits) |

## Settings that need a code edit

These screening thresholds have no command-line flag. The first group lives in the `ScreenerConfig(...)` block in `main()` of `monitor_risk_reversals.py`; the rest take their defaults from `risk_reversal_screener.py` and can be added to that block. (`max_strike_distance_pct` and `atm_iv_source` are already set from `--max-distance-pct` and `--atm-iv-source`.)

| Setting | Default | Effect |
|---|---|---|
| `min_dte`, `max_dte` | 90, 270 | Expiry window in days |
| `min_open_interest` | 250 | Minimum open interest per leg |
| `min_volume` | 50 | Minimum daily volume per leg |
| `max_spread_pct_of_mid` | 0.15 | Maximum bid/ask spread as a fraction of mid, per leg |
| `max_natural_net_debit` | 0.50 | Maximum cost of buying the call at the ask and selling the put at the bid, per share |
| `max_mid_abs_diff` | 0.25 | Maximum difference between call mid and put mid, per share |
| `risk_free_rate` | 0.04 | Rate used in Black-Scholes |
| `min_abs_delta`, `max_abs_delta` | 0.10, 0.45 | Allowed \|delta\| range for each leg |
| `min_put_skew_premium` | 0.0 | Sold put must be overpriced by more than this vs flat ATM IV |
| `min_net_skew_edge` | 0.0 | Put premium minus call premium must exceed this |
| `min_skew_history` | 20 | Rows of skew history needed before `skew_percentile` is filled in (the monitor supplies no history yet, so it stays `NaN`) |

Edit, save, and restart the monitor for changes to apply. If you get no matches, the usual levers are `max_natural_net_debit` and `max_mid_abs_diff` (looser net-even test), `--max-distance-pct` (allow wider strikes), the open-interest, volume and spread limits, and the delta range. If too many wide pairs match, tighten `--max-distance-pct` or raise `min_net_skew_edge`. The rules behind these settings are in the [README](README.md#screener-rules).

## Reading the output

| Column | Meaning |
|---|---|
| `ticker`, `expiry`, `dte`, `spot` | Underlying, expiration date, days to expiry, spot price |
| `call_strike`, `put_strike` | The two legs: buy this call, sell this put |
| `call_bid/ask/mid`, `put_bid/ask/mid` | Quotes for each leg |
| `natural_net_debit` | Call ask − put bid. Negative means a credit even at the worst fills |
| `mid_net_debit` | Call mid − put mid. Near zero means "net even" |
| `call_delta`, `put_delta` | Black-Scholes deltas at each leg's own IV |
| `call_iv`, `put_iv` | Each leg's IV: Schwab's quoted IV, or solved from the mid if Schwab has none |
| `call_iv_source`, `put_iv_source` | `quoted` (Schwab) or `calculated` (solved from mid) |
| `atm_iv`, `atm_iv_source` | The day's flat ATM IV for that expiry and where it came from |
| `call_flat_price`, `put_flat_price` | Leg price if volatility were flat at `atm_iv` (no skew) |
| `call_skew_premium`, `put_skew_premium` | Market mid − flat price: the dollars paid for skew |
| `net_skew_edge` | `put_skew_premium − call_skew_premium`: extra premium collected on the put leg beyond what you pay on the call. Results are sorted by this, largest first |
| `skew`, `skew_percentile` | Put IV − call IV; percentile vs history (blank/`NaN` until history is supplied, which the monitor does not do yet) |
| `call_oi`, `put_oi`, `call_volume`, `put_volume` | Open interest and volume for each leg |
| `strike_diff` | \|call strike − put strike\|, with `<<< NARROW` when below `--max-strike-diff` |

Prices are per share; one contract is 100 shares.

## Exit codes and what the monitor does on errors

| Situation | Behavior |
|---|---|
| Ctrl-C or `kill -INT/-TERM` | Finishes the current request, discards a partial scan, exits 0 |
| Schwab refresh token under 24 hours from expiry | Prints a `[WARN] Schwab refresh token expires in X.Xh (at <time>)` line to stderr at startup and again at most once an hour. The monitor keeps running until the token actually expires |
| Schwab auth failure (including expired refresh token) | Prints a message and exits with code 3. Run `schwab auth login` and restart |
| Rate limit or other Schwab/API error | Warns, waits 30 s (doubling up to 10 min), and retries |
| One ticker fails (for example a bad symbol) | Warns and continues with the others |
| Request timeout | Warns and tries again next cycle |
| Market-hours lookup fails | Warns and assumes the market is open |
| `--schwab-bin` path missing | Exits with code 1 |
| `--tickers-file` missing or empty at startup | Exits with code 1 |
| `--etf-watchlist` refresh fails | Keeps the cached list and warns; exits with code 1 only if there is no cached file |

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Could not find the schwab CLI` | Install it (README step 1) or pass `--schwab-bin` / set `SCHWAB_BIN` |
| Exits with a Schwab auth message | `schwab auth login` again; the refresh token lasts about 7 days and cannot be renewed automatically. The monitor warns for the last 24 hours |
| `ModuleNotFoundError: pandas` or `yfinance` | Activate the project venv and run `pip install pandas yfinance` (yfinance only for `--etf-watchlist`) |
| `market closed; sleeping` | Expected outside 9:30 to 16:00 ET; use `--ignore-market-hours` or `--once` |
| `0 contracts scanned` | Check the symbol is optionable and that `schwab option-chain get --symbol X` works by hand |
| Contracts scanned but no matches | Loosen the thresholds above, raise `--max-distance-pct`, and try `--atm-iv-source calculated` |
| Repeated `RATE_LIMITED` warnings | Raise `--interval` or scan fewer tickers |
| Garbled characters in a saved log | Use `--no-color` |
| `rr_top` says "waiting for first scan" | The monitor has not logged a scan yet: it may still be on its first scan, sleeping with the market closed (add `--ignore-market-hours`), or writing to a different file |
| `rr_top` shows `STALE` | The last scan is older than twice the interval plus 30 s: the monitor stopped, is sleeping with the market closed, or is failing. Check its console output |
| `rr_top` shows `SCHWAB LOGIN EXPIRES IN X.Xh` | Under 24 hours of Schwab login left; run `schwab auth login` before it expires |
| A symbol like `BRK.B` is skipped | Update to the current monitor; Schwab needs `BRK/B` and the monitor converts `BRK.B` and `BRK-B` automatically |
| ETF watchlist has fewer symbols than expected | Two ETFs overlap heavily, so the merged list is usually under 20. If State Street's SPY file failed, SPY falls back to Yahoo's top 10 and loses a name per merged share class; check `etf_watchlist.txt` for the sources used |

> Disclaimer: unofficial tooling, not financial advice. Verify any trade idea independently.
