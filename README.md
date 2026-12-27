# RiskReversalMonitor

## Purpose

RiskReversalMonitor watches for **bullish risk-reversal** option opportunities in real time. It runs continuously, pulls live spot prices and option chains from Schwab through the `schwab` CLI in the sibling [`SchwabMCP`](../SchwabMCP) project, screens them against configurable rules, and prints (and optionally logs) each new opportunity as it appears.

A bullish risk reversal is the sale of an out-of-the-money put plus the purchase of an out-of-the-money call, same ticker and same expiry. Ideally it costs roughly nothing, so you get upside exposure financed by the downside risk you take on through the short put.

How it works, per scan:

1. Fetch the option chain for each ticker from Schwab, limited to the configured expiry window.
2. Drop contracts with no valid market and any mini or non-standard options.
3. Run the screener (`risk_reversal_screener.py`) to find net-even call/put pairs.
4. Print only opportunities not already shown, highlighting pairs whose call and put strikes are close together.
5. Sleep, then repeat. Scans are skipped while the options market is closed.

The watchlist can be your own tickers, a file, or the top holdings of ETFs such as QQQ and SPY refreshed daily. With `--log`, every scan is recorded so `rr_top.py` can show the opportunities live, with changes since they first appeared.

> Read-only: the monitor only fetches quotes and option chains. It never places orders.

| File | Purpose |
|---|---|
| `monitor_risk_reversals.py` | Continuous monitor (Schwab data). Run this. |
| `etf_watchlist.py` | Builds a daily watchlist from the top holdings of ETFs (QQQ and SPY by default) via Yahoo Finance and State Street, merging share classes of the same company. Used by `--etf-watchlist`. |
| `run_monitor.sh` | Runs the monitor with daily log rotation (one `hits-DATE.jsonl` and one `monitor-DATE.log` per day, old files deleted). The recommended way to run it. |
| `run_viewer.sh` | Runs the live alert viewer on the daily logs; follows today's file and switches at midnight. |
| `rr_top.py` | `top`-style live viewer for the monitor's `--log` file. See the User Guide. |
| `USER_GUIDE.md` | All command-line options, run recipes, output columns, troubleshooting. |
| `risk_reversal_screener.py` | Screening logic (`OptionContract`, `ScreenerConfig`, `SkewHistoryRow`, `screen_bullish_risk_reversals`). Included in this repo. |

## Screener rules

> `risk_reversal_screener.py` was written for this project (the original was not available), so these rules are exactly what the code does.

**Input filtering (in `monitor_risk_reversals.py`):**

1. The option chain is requested only for expiries within `min_dte`–`max_dte` days (default 90–270).
2. A contract needs `bid > 0`, `ask > 0` and `ask >= bid`.
3. Mini and non-standard options are skipped.

**Leg checks (`screen_bullish_risk_reversals`).** A contract can be used as a leg only if all of these hold:

| Check | Rule |
|---|---|
| Out of the money | Call: strike > spot. Put: strike < spot |
| Distance from spot | \|strike − spot\| / spot is at most `max_strike_distance_pct` (default 15%) |
| Open interest and volume | At least `min_open_interest` (250) and `min_volume` (50) |
| Spread | (ask − bid) / mid is at most `max_spread_pct_of_mid` (15%) |
| Delta | \|delta\| between `min_abs_delta` (0.10) and `max_abs_delta` (0.45), using the leg's IV |

**Pairing rules**, applied per ticker and expiry. Every qualifying call is combined with every qualifying put, so one expiry can produce many pairs, including wide ones:

1. Natural net debit (buy the call at the ask, sell the put at the bid) is at most `max_natural_net_debit` (default $0.50 per share). A negative number is a credit.
2. Call mid and put mid differ by at most `max_mid_abs_diff` ($0.25): "net even" at mid prices.
3. The **skew overcharge rule** (below) is positive for the sold put and for the pair.
4. Every pair that passes is returned, sorted by largest `net_skew_edge`, then smallest \|mid net debit\|.

**Skew overcharge rule:**

- *Premise:* the at-the-money (ATM) implied volatility is the market's cleanest estimate of how much the stock will actually move. Investors constantly buy out-of-the-money puts for crash protection, so those puts trade at IVs well above ATM IV and cost more than they "should".
- *Baseline:* the flat ATM IV is **never a fixed number** (it might be 10% one day and 20% another). It is re-derived from live data on every scan, separately for each ticker and expiry, at the strike nearest spot (call and put averaged), using all quoted contracts for that expiry, not only those that pass the liquidity filters. Source (`--atm-iv-source`, reported per row as `atm_iv_source`):
  - `auto` (default): Schwab's market-quoted IV for the ATM contracts (the chain's per-contract `volatility`) when available, otherwise calculated.
  - `quoted`: Schwab-quoted only; expiries without a quoted ATM IV are skipped.
  - `calculated`: Black-Scholes IV solved from the ATM mid prices.
- *Overcharge:* each leg is priced with Black-Scholes at that single flat ATM IV (`call_flat_price`, `put_flat_price`: what it would cost without skew). `skew premium = market mid − flat-vol price` is the extra dollars per share paid purely because of skew (`call_skew_premium`, `put_skew_premium`).
- *Rule:* you sell the put, so you want it to be the overpriced leg. A pair passes only if `put_skew_premium > min_put_skew_premium` and `net_skew_edge = put_skew_premium − call_skew_premium > min_net_skew_edge` (both default 0). Pairs are ranked by `net_skew_edge`, largest first.

**Worked example** (AAPL, 23-Dec-2026, expiry 17-Jun-2027 at 176 days, spot $342.74, quoted ATM IV 22.97%):

| | Buy 390 call | Sell 300 put |
|---|---|---|
| Strike vs spot | +13.8% | −12.5% |
| Market mid | $8.975 | $8.825 |
| Price at flat 22.97% IV | $8.255 | $4.658 |
| Skew premium (mid − flat price) | +$0.72 | +$4.17 |

- Net at mid: $8.975 − $8.825 = +$0.15 debit, and at the worst fills (call ask $9.15 − put bid $8.65) +$0.50, so both net-even limits pass.
- The put carries $4.17 of skew premium against $0.72 on the call, so `net_skew_edge` = $4.17 − $0.72 = **$3.45 per share**. You collect far more skew overcharge on the put you sell than you pay on the call you buy.
- The strikes are $90 apart, so this pair is not highlighted at the default `--max-strike-diff` of 50.

**Thresholds (`ScreenerConfig`).** Two have command-line flags: `max_strike_distance_pct` (`--max-distance-pct`, entered as a percent) and `atm_iv_source` (`--atm-iv-source`). The rest are set in `main()` of `monitor_risk_reversals.py` or the defaults in `risk_reversal_screener.py`; see the [User Guide](USER_GUIDE.md).

| Parameter | Default | Rule |
|---|---|---|
| `min_dte` / `max_dte` | 90 / 270 | Legs must expire inside this window |
| `min_open_interest` | 250 | Each leg needs at least this open interest |
| `min_volume` | 50 | Each leg needs at least this daily volume |
| `max_spread_pct_of_mid` | 0.15 | Each leg's (ask − bid) / mid must not exceed 15% |
| `max_natural_net_debit` | 0.50 | Call ask − put bid, per share, must be at most this |
| `max_mid_abs_diff` | 0.25 | \|call mid − put mid\| must be at most this |
| `risk_free_rate` | 0.04 | Used for Black-Scholes IV and delta |
| `max_strike_distance_pct` | 0.15 | Each leg's strike must be within this fraction of spot (0.15 = 15%) |
| `min_abs_delta` / `max_abs_delta` | 0.10 / 0.45 | Each leg's \|delta\| must be in this range (keeps legs away from near-worthless or deep in-the-money-like strikes; adjust to taste) |
| `min_put_skew_premium` | 0.0 | Sold put's skew premium (market mid − price at flat ATM IV) must exceed this, per share |
| `min_net_skew_edge` | 0.0 | Put skew premium − call skew premium must exceed this, per share |
| `atm_iv_source` | `auto` | `auto`, `quoted` or `calculated`; see the baseline above |
| `min_skew_history` | 20 | History rows needed before a skew percentile is reported |

**Greeks and skew:** each leg uses Schwab's quoted IV by default. If Schwab has none for a leg, IV is solved from the leg's mid price with Black-Scholes (spot, strike, time, risk-free rate, dividend yield). `call_iv_source` and `put_iv_source` show which was used, and `--solve-iv` forces the mid-price solve for every leg. Delta comes from that IV. Skew = put IV − call IV. `skew_percentile` is the share of historical skew values for that ticker at or below the current skew; it is `NaN` until there are `min_skew_history` rows. The monitor currently passes an empty history, so it is always `NaN`.

**Output columns:** `ticker, expiry, dte, spot, call_strike, put_strike, call_bid, call_ask, put_bid, put_ask, call_mid, put_mid, natural_net_debit, mid_net_debit, call_delta, put_delta, call_iv, put_iv, call_iv_source, put_iv_source, atm_iv, atm_iv_source, call_flat_price, put_flat_price, call_skew_premium, put_skew_premium, net_skew_edge, skew, skew_percentile, call_oi, put_oi, call_volume, put_volume`.

**Highlighting rule (in `monitor_risk_reversals.py`):** each printed result gets a `strike_diff` column, `|call strike − put strike|`. When it is below `--max-strike-diff` (default $50), the row is shown in bold white on green and ends with `<<< NARROW`. It uses the `call_strike` and `put_strike` output columns.

**Tuning:** if nothing matches, the usual levers are `max_natural_net_debit` and `max_mid_abs_diff` (looser net-even test), `--max-distance-pct` (wider strikes), the open-interest, volume and spread limits, and the delta range. If too many wide, low-quality pairs match, tighten `--max-distance-pct` or `min_net_skew_edge`.

**Behavior notes:**

- Only opportunities not already shown in the current run are printed. With `--log`, every scan and all of its matches are written to a JSONL file, which `rr_top.py` displays live. With a `{date}` in the log path (as `run_monitor.sh` does) there is one file per day, and each new day starts fresh: opportunities that persist overnight are reported as new again in the new day's file.
- The terminal output shows new opportunities only, and the terminal beeps when there are new ones. Restarting resets this memory.
- `--etf-watchlist` monitors the de-duplicated top 10 companies of QQQ and SPY (at most 20 symbols; GOOGL and GOOG count once), refreshed once a day.
- Each scan makes one option-chain call per ticker. Keep the interval and ticker list modest to avoid Schwab rate limits; the monitor backs off automatically on errors.
- Dividend yield is taken from each ticker's option chain on every scan; if it is missing, 0 is used.
- Scans run only during the regular equity-options session (9:30 to 16:00 ET) unless `--ignore-market-hours` or `--once` is used. While the market is closed the monitor sleeps and logs no scans (it still prints a `market closed; sleeping` line each check).
- On a rate limit or other Schwab error the monitor waits and retries, starting at 30 seconds and doubling up to 10 minutes. A bad symbol is skipped with a warning.
- The Schwab refresh token lasts 7 days and cannot be renewed automatically. The monitor warns for the last 24 hours and exits with code 3 once it expires; run `schwab auth login` again.
- Share-class tickers such as `BRK.B` are converted to the form Schwab requires (`BRK/B`).

## Installation and running guide

### Prerequisites

- Python 3.11+
- A Schwab developer app with the Trader API and Market Data API products, and a registered HTTPS callback URL
- `pandas`, plus `yfinance` only if you use `--etf-watchlist`

### 1. Install the Schwab CLI (one time)

```bash
cd ../SchwabMCP/schwab-cli
python3 -m venv .venv && . .venv/bin/activate
pip install .
schwab --version
```

The monitor looks for `../SchwabMCP/schwab-cli/.venv/bin/schwab` by default. To use a different binary, pass `--schwab-bin PATH` or set `SCHWAB_BIN`.

### 2. Set Schwab credentials

```bash
export SCHWAB_APP_KEY=...
export SCHWAB_APP_SECRET=...
export SCHWAB_REDIRECT_URI='https://your-host.example/callback'   # must match the registered URL exactly
```

Never commit these.

### 3. Log in to Schwab

Either method works (run with the venv active, or use the full path to `schwab`):

- **Paste method**
  ```bash
  schwab auth url                                   # open result.authorize_url in a browser and approve
  schwab auth login --redirect-url '<URL the browser lands on>'
  ```
- **Listener method** (callback forwarded to `127.0.0.1:8080`)
  ```bash
  schwab auth login --listen
  ```

Verify:

```bash
schwab auth status      # authenticated should be true
schwab quote list --symbols AAPL
```

The access token (about 30 minutes) refreshes automatically. The refresh token expires after about 7 days and cannot be renewed without logging in again. The monitor prints a warning when less than 24 hours remain (repeated hourly, and shown in `rr_top`), and exits with an auth error once it expires; run `schwab auth login` again.

### 4. Set up this project

```bash
cd ../RiskReversalMonitor
python3 -m venv .venv && . .venv/bin/activate
pip install pandas yfinance     # yfinance is needed only for --etf-watchlist
```

### 5. Smoke test with a single scan

```bash
python monitor_risk_reversals.py --once --ignore-market-hours
```

You should see a line like `[12:34:56] 1840 contracts scanned; 3 matches, 3 new`, followed by a results table if there are matches.

### 6. Run continuously, with daily log rotation

In one terminal, the monitor (defaults to the top companies of QQQ and SPY; any monitor options can be added):

```bash
./run_monitor.sh
```

In a second terminal, the live alert viewer:

```bash
./run_viewer.sh
```

`run_monitor.sh` writes `logs/hits-YYYY-MM-DD.jsonl` (scan and match records) and `logs/monitor-YYYY-MM-DD.log` (console output), starts a fresh pair of files at local midnight without restarting (no `hits` file is created on days with no scans), and deletes files older than 14 days. `run_viewer.sh` reads today's `hits` file, switches to the new day's file by itself at midnight, and shows the newest earlier day while today's file doesn't exist yet (overnight, weekends). Stop either with Ctrl-C. Details, settings (`LOG_DIR`, `RETAIN_DAYS`) and options are in the [User Guide](USER_GUIDE.md#daily-log-rotation-run_monitorsh-and-run_viewersh).

To run the Python programs directly instead, without rotation: `python monitor_risk_reversals.py` (Ctrl-C to stop).

### More options

Every flag (tickers, `--tickers-file`, `--etf-watchlist`, interval, distance and strike-difference limits, ATM IV source, logging and more), run recipes, the output columns and troubleshooting are in the **[User Guide](USER_GUIDE.md)**. For example:

```bash
python monitor_risk_reversals.py -t SPY,QQQ,AMD -i 120 --max-distance-pct 10 --log hits.jsonl
```

> Disclaimer: unofficial tooling, not financial advice. Verify any trade idea independently.
