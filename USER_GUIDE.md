# User Guide: running the monitor

This guide covers every command-line option of `monitor_risk_reversals.py`, ready-made run recipes, and the settings that can only be changed in code. For what the screener looks for and how to install, see the [README](README.md).

Run commands from the project folder with the project venv active and Schwab logged in (`schwab auth status` shows `authenticated: true`).

## Quick reference

```bash
python monitor_risk_reversals.py [options]
```

| Flag | Default | What it does |
|---|---|---|
| `-t`, `--tickers LIST` | `AAPL,NVDA,TSLA,MSFT` | Comma-separated symbols to scan |
| `-i`, `--interval SECONDS` | `300` | Pause between scans |
| `--once` | off | Scan one time and exit (also skips the market-hours check) |
| `--ignore-market-hours` | off | Keep scanning when the options market is closed |
| `--top N` | `25` | Maximum rows printed per scan |
| `--log FILE` | none | Append each new opportunity to a JSONL file |
| `--max-strike-diff DOLLARS` | `50` | Highlight rows where \|call strike − put strike\| is below this |
| `--max-distance-pct PERCENT` | `15` | Each leg's strike must be within this percent of spot |
| `--atm-iv-source {auto,quoted,calculated}` | `auto` | Where the flat ATM IV for the skew rule comes from |
| `--use-schwab-iv` | off | Use Schwab's IV for each leg instead of solving from mid price |
| `--no-color` | off | Turn off ANSI colors (the `<<< NARROW` marker stays) |
| `--schwab-bin PATH` | auto | Path to the `schwab` executable |
| `-h`, `--help` | | Show help |

## Options in detail

### Choosing what to scan

**`-t`, `--tickers`**: symbols separated by commas, no spaces: `-t SPY,QQQ,AMD`. Each ticker costs one option-chain call per scan, and a large list scans slowly. The symbol must be optionable; an unknown one logs a warning and is skipped.

**`-i`, `--interval`**: seconds between scans. The time a scan itself takes (a few seconds per ticker) is added on top. When the market is closed, the monitor sleeps at least 300 seconds between checks regardless of this value.

**`--once`**: runs one scan and exits. It skips the market-hours check, so it works at any time. Use it to test.

**`--ignore-market-hours`**: by default the loop only scans during the regular equity-options session (9:30 to 16:00 ET) and sleeps otherwise. Add this to scan anyway, for example to look at the last quotes after the close. Quotes outside the session are stale, so treat results with care.

### Filtering and highlighting

**`--max-distance-pct`**: both strikes must be within this percent of spot. At spot $343 and the default 15, strikes must fall between about $291 and $394. Lower it to focus on strikes near the money; raise it to allow wide risk reversals.

**`--max-strike-diff`**: highlights (it does not filter) any pair whose call and put strikes are less than this many dollars apart. Highlighted rows show in bold white on green and end with `<<< NARROW`. Every printed row also gets a `strike_diff` value.

**`--top`**: caps the rows printed in one scan. Rows are already sorted best first (largest `net_skew_edge`), so this shows the best N. It only limits what is printed; `--log` records every new opportunity.

**`--no-color`**: use when output goes to a file or a terminal that shows escape codes as junk. The `<<< NARROW` text marker still appears.

### Volatility inputs

**`--atm-iv-source`**: the skew rule compares each leg's market price with its Black-Scholes price at the expiry's flat at-the-money IV. This option decides where that ATM IV comes from. It is re-derived on every scan for each ticker and expiry, never fixed.

| Value | Behavior |
|---|---|
| `auto` | Schwab's quoted IV at the ATM strike; if missing, solve it from the ATM mid prices |
| `quoted` | Schwab's quoted IV only; expiries without one are skipped |
| `calculated` | Always solve it from the ATM mid prices |

The `atm_iv_source` column in the output shows which was used. If Schwab's quoted values look wrong, use `calculated`.

**`--use-schwab-iv`**: by default each leg's IV (used for delta and skew) is solved from its own mid price, which keeps every contract on the same method. This flag uses Schwab's per-contract IV instead. It does not affect the ATM IV; that is `--atm-iv-source`.

### Output and logging

**`--log FILE`**: appends one JSON object per new opportunity, with a `ts` timestamp plus every output column. Dates are written as text. Example reading it back:

```bash
python -c "import json; [print(r['ticker'], r['call_strike'], r['put_strike'], r['net_skew_edge']) for r in map(json.loads, open('hits.jsonl'))]"
```

An opportunity counts as new the first time its ticker, expiry and strikes appear in the current run. Restarting the monitor starts the memory over, so earlier hits can be logged again.

**Console output**: each scan prints one status line, for example `[17:10:16] 730 contracts scanned; 1 matches, 1 new`, then a table of the new rows only. The terminal bell sounds when there are new rows.

### Schwab CLI location

**`--schwab-bin`**: path to the `schwab` executable. If omitted, the monitor tries the `SCHWAB_BIN` environment variable, then `../SchwabMCP/schwab-cli/.venv/bin/schwab`, then `schwab` on your PATH. A path you pass explicitly that does not exist is an error.

## Run recipes

| Goal | Command |
|---|---|
| Test that everything works | `python monitor_risk_reversals.py --once` |
| Watch the default list during market hours | `python monitor_risk_reversals.py` |
| Check after hours with the last quotes | `python monitor_risk_reversals.py --once --ignore-market-hours` |
| Index ETFs, scan every 2 minutes | `python monitor_risk_reversals.py -t SPY,QQQ,IWM -i 120` |
| Only near-the-money structures | `python monitor_risk_reversals.py --max-distance-pct 8` |
| Allow wide structures, highlight tight ones | `python monitor_risk_reversals.py --max-distance-pct 25 --max-strike-diff 30` |
| Record every hit to a file | `python monitor_risk_reversals.py --log hits.jsonl --no-color` |
| Use calculated ATM IV only | `python monitor_risk_reversals.py --atm-iv-source calculated` |
| Show only the top 5 rows | `python monitor_risk_reversals.py --top 5` |
| Run in the background, keep a log | `nohup python monitor_risk_reversals.py --no-color --log hits.jsonl > monitor.out 2>&1 &` |
| Stop a background run | `kill -INT <pid>` (finishes the current request, then exits) |

## Settings that need a code edit

These screening thresholds have no command-line flag. They live in the `ScreenerConfig(...)` block in `main()` of `monitor_risk_reversals.py`. Defaults for settings not listed there are in `risk_reversal_screener.py`.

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

Edit, save, and restart the monitor for changes to apply. If you get no matches, the usual levers are `max_natural_net_debit` and `max_mid_abs_diff` (looser net-even test), `max_distance_pct` (allow wider strikes), and the open-interest and volume minimums.

## Reading the output

| Column | Meaning |
|---|---|
| `ticker`, `expiry`, `dte`, `spot` | Underlying, expiration date, days to expiry, spot price |
| `call_strike`, `put_strike` | The two legs: buy this call, sell this put |
| `call_bid/ask/mid`, `put_bid/ask/mid` | Quotes for each leg |
| `natural_net_debit` | Call ask − put bid. Negative means a credit even at the worst fills |
| `mid_net_debit` | Call mid − put mid. Near zero means "net even" |
| `call_delta`, `put_delta` | Black-Scholes deltas at each leg's own IV |
| `call_iv`, `put_iv` | IV solved from each leg's mid |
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
| Schwab auth failure | Prints a message and exits with code 3. Run `schwab auth login` and restart |
| Rate limit or other Schwab/API error | Warns, waits 30 s (doubling up to 10 min), and retries |
| One ticker fails (for example a bad symbol) | Warns and continues with the others |
| Request timeout | Warns and tries again next cycle |
| Market-hours lookup fails | Warns and assumes the market is open |
| `--schwab-bin` path missing | Exits with code 1 |

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Could not find the schwab CLI` | Install it (README step 1) or pass `--schwab-bin` / set `SCHWAB_BIN` |
| Exits with a Schwab auth message | `schwab auth login` again; the refresh token lasts about 7 days |
| `ModuleNotFoundError: pandas` | Activate the project venv and run `pip install pandas` |
| `market closed; sleeping` | Expected outside 9:30 to 16:00 ET; use `--ignore-market-hours` or `--once` |
| `0 contracts scanned` | Check the symbol is optionable and that `schwab option-chain get --symbol X` works by hand |
| Contracts scanned but no matches | Loosen the thresholds above, raise `--max-distance-pct`, and try `--atm-iv-source calculated` |
| Repeated `RATE_LIMITED` warnings | Raise `--interval` or scan fewer tickers |
| Garbled characters in a saved log | Use `--no-color` |

> Disclaimer: unofficial tooling, not financial advice. Verify any trade idea independently.
