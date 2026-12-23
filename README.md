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

> Read-only: the monitor only fetches quotes and option chains. It never places orders.

| File | Purpose |
|---|---|
| `monitor_risk_reversals.py` | Continuous monitor (Schwab data). Run this. |
| `risk_reversal_screener.py` | Screening logic (`OptionContract`, `ScreenerConfig`, `SkewHistoryRow`, `screen_bullish_risk_reversals`). Included in this repo. |

## Screener rules

> `risk_reversal_screener.py` was written for this project (the original was not available), so these rules are exactly what the code does.

**Input filtering (in `monitor_risk_reversals.py`):**

1. Expiry must be within `min_dte`–`max_dte` days (default 90–270).
2. A contract needs `bid > 0`, `ask > 0` and `ask >= bid`.
3. Mini and non-standard options are skipped.

**Pairing rules (`screen_bullish_risk_reversals`)**, applied per ticker and expiry:

1. Call leg is out of the money (strike > spot); put leg is out of the money (strike < spot).
2. Each leg passes the liquidity and quality checks below.
3. Natural net debit (buy call at ask, sell put at bid) is at most `max_natural_net_debit`.
4. Call mid and put mid differ by at most `max_mid_abs_diff` ("net even" at mid prices).
5. **Skew overcharge rule** (below) must be positive for the sold put and for the pair.
6. Every call/put combination that passes is returned, sorted by largest `net_skew_edge`, then smallest |mid net debit|.

**Skew overcharge rule:**

- *Premise:* the at-the-money (ATM) implied volatility is the market's cleanest estimate of how much the stock will actually move. Investors constantly buy out-of-the-money puts for crash protection, so those puts trade at IVs well above ATM IV and cost more than they "should".
- *Baseline:* the flat ATM IV is **never a fixed number** (it might be 10% one day and 20% another). It is re-derived from live data on every scan, separately for each ticker and expiry, at the strike nearest spot (call and put averaged), using all quoted contracts for that expiry, not only those that pass the liquidity filters. Source (`--atm-iv-source`, reported per row as `atm_iv_source`):
  - `auto` (default): Schwab's market-quoted IV for the ATM contracts (the chain's per-contract `volatility`) when available, otherwise calculated.
  - `quoted`: Schwab-quoted only; expiries without a quoted ATM IV are skipped.
  - `calculated`: Black-Scholes IV solved from the ATM mid prices.
- *Overcharge:* each leg is priced with Black-Scholes at that single flat ATM IV (`call_flat_price`, `put_flat_price`: what it would cost without skew). `skew premium = market mid − flat-vol price` is the extra dollars per share paid purely because of skew (`call_skew_premium`, `put_skew_premium`).
- *Rule:* you sell the put, so you want it to be the overpriced leg. A pair passes only if `put_skew_premium > min_put_skew_premium` and `net_skew_edge = put_skew_premium − call_skew_premium > min_net_skew_edge` (both default 0). Pairs are ranked by `net_skew_edge`, largest first.

**Thresholds (`ScreenerConfig`, set in `main()` of `monitor_risk_reversals.py`):**

| Parameter | Default | Rule |
|---|---|---|
| `min_dte` / `max_dte` | 90 / 270 | Legs must expire inside this window |
| `min_open_interest` | 250 | Each leg needs at least this open interest |
| `min_volume` | 50 | Each leg needs at least this daily volume |
| `max_spread_pct_of_mid` | 0.15 | Each leg's (ask − bid) / mid must not exceed 15% |
| `max_natural_net_debit` | 0.50 | Call ask − put bid, per share, must be at most this |
| `max_mid_abs_diff` | 0.25 | \|call mid − put mid\| must be at most this |
| `risk_free_rate` | 0.04 | Used for Black-Scholes IV and delta |
| `min_abs_delta` / `max_abs_delta` | 0.10 / 0.45 | Each leg's \|delta\| must be in this range (my addition; adjust to taste) |
| `min_put_skew_premium` | 0.0 | Sold put's skew premium (market mid − price at flat ATM IV) must exceed this, per share |
| `min_net_skew_edge` | 0.0 | Put skew premium − call skew premium must exceed this, per share |
| `atm_iv_source` | `auto` | `auto`, `quoted` or `calculated`; see the baseline above |
| `min_skew_history` | 20 | History rows needed before a skew percentile is reported |

**Greeks and skew:** IV is solved from each leg's mid price with Black-Scholes (spot, strike, time, risk-free rate, dividend yield) unless IV is supplied (`--use-schwab-iv`). Delta comes from that IV. Skew = put IV − call IV. `skew_percentile` is the share of historical skew values for that ticker at or below the current skew; it is `NaN` until there are `min_skew_history` rows. The monitor currently passes an empty history, so it is always `NaN`.

**Output columns:** `ticker, expiry, dte, spot, call_strike, put_strike, call_bid, call_ask, put_bid, put_ask, call_mid, put_mid, natural_net_debit, mid_net_debit, call_delta, put_delta, call_iv, put_iv, atm_iv, atm_iv_source, call_flat_price, put_flat_price, call_skew_premium, put_skew_premium, net_skew_edge, skew, skew_percentile, call_oi, put_oi, call_volume, put_volume`.

**Highlighting rule (in `monitor_risk_reversals.py`, verified):** each printed result gets a `strike_diff` column, `|call strike − put strike|`. When it is below `--max-strike-diff` (default $50), the row is shown in bold white on green and ends with `<<< NARROW`. It uses the `call_strike` and `put_strike` output columns.

**Tuning:** if nothing matches, widen `max_natural_net_debit` or `max_mid_abs_diff`.

**Behavior notes:**

- Only opportunities not already shown in the current run are printed (and logged), and the terminal beeps when there are new ones. Restarting resets this memory.
- Each scan makes one option-chain call per ticker. Keep the interval and ticker list modest to avoid Schwab rate limits; the monitor backs off automatically on errors.
- Dividend yields are fetched once per day; if the lookup fails, 0 is used.

## Installation and running guide

### Prerequisites

- Python 3.11+
- A Schwab developer app with the Trader API and Market Data API products, and a registered HTTPS callback URL
- `pandas` (the only third-party dependency)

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

The access token refreshes automatically. The refresh token expires after about 7 days; when `refresh_token_expires_in_s` hits 0, or the monitor exits with an auth error, log in again.

### 4. Set up this project

```bash
cd ../RiskReversalMonitor
python3 -m venv .venv && . .venv/bin/activate
pip install pandas
```

### 5. Smoke test with a single scan

```bash
python monitor_risk_reversals.py --once --ignore-market-hours
```

You should see a line like `[12:34:56] 1840 contracts scanned; 3 matches, 3 new`, followed by a results table if there are matches.

### 6. Run continuously

```bash
python monitor_risk_reversals.py
```

Stop with Ctrl-C.

### Options

| Flag | Default | Description |
|---|---|---|
| `-t, --tickers` | `AAPL,NVDA,TSLA,MSFT` | Comma-separated symbols |
| `-i, --interval` | `300` | Seconds between scans |
| `--once` | off | Scan once and exit |
| `--ignore-market-hours` | off | Scan even when the options market is closed (otherwise it sleeps) |
| `--top` | `25` | Max rows printed per scan |
| `--log FILE` | none | Append each new opportunity to a JSONL file |
| `--max-strike-diff` | `50` | Highlight results where \|call strike − put strike\| is below this many dollars |
| `--no-color` | off | Disable ANSI color highlighting (the `<<< NARROW` marker is still shown) |
| `--atm-iv-source` | `auto` | Flat ATM IV for the skew rule: `auto` (Schwab-quoted, else calculated), `quoted`, or `calculated` |
| `--use-schwab-iv` | off | Use Schwab's IV instead of recomputing from mid prices |
| `--schwab-bin PATH` | auto | Path to the `schwab` executable |

Example:

```bash
python monitor_risk_reversals.py -t SPY,QQQ,AMD -i 120 --log hits.jsonl
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `Could not find the schwab CLI` | Do step 1, or pass `--schwab-bin` / set `SCHWAB_BIN` |
| `Schwab auth problem` and exit | Log in again (step 3) |
| `ModuleNotFoundError: pandas` | Activate the project venv and `pip install pandas` |
| `RATE_LIMITED` warnings | Increase `--interval` or reduce tickers |
| No scans, "market closed" | Expected outside market hours; use `--ignore-market-hours` to test |
| Always zero matches | Loosen the thresholds above; verify with `--once --ignore-market-hours` |

> Disclaimer: unofficial tooling, not financial advice. Verify any trade idea independently.
