# RiskReversalMonitor

Continuously scans for bullish risk-reversal option opportunities using real-time market data from Schwab, via the `schwab` CLI in the sibling [`SchwabMCP`](../SchwabMCP) project.

| File | Purpose |
|---|---|
| `monitor_risk_reversals.py` | Continuous monitor (Schwab data). Run this. |
| `run_live_screener.py` | Original one-shot screener using Yahoo Finance. |
| `risk_reversal_screener.py` | Screening logic (`OptionContract`, `ScreenerConfig`, `SkewHistoryRow`, `screen_bullish_risk_reversals`). **Must be in this folder; not currently present.** |

> Read-only: the monitor only fetches quotes and option chains. It never places orders.

## Prerequisites

- Python 3.11+
- A Schwab developer app with the Trader API and Market Data API products, and a registered HTTPS callback URL
- `pandas` and whatever else `risk_reversal_screener.py` needs

## Step-by-step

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
pip install pandas        # plus any other dependencies of risk_reversal_screener.py
```

Confirm `risk_reversal_screener.py` is in this folder.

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

## Options

| Flag | Default | Description |
|---|---|---|
| `-t, --tickers` | `AAPL,NVDA,TSLA,MSFT` | Comma-separated symbols |
| `-i, --interval` | `300` | Seconds between scans |
| `--once` | off | Scan once and exit |
| `--ignore-market-hours` | off | Scan even when the options market is closed (otherwise it sleeps) |
| `--top` | `25` | Max rows printed per scan |
| `--log FILE` | none | Append each new opportunity to a JSONL file |
| `--max-strike-diff` | `50` | Highlight results where \|call strike − put strike\| is below this many dollars (adds a `strike_diff` column and a `<<< NARROW` marker) |
| `--no-color` | off | Disable ANSI color highlighting (the `<<< NARROW` marker is still shown) |
| `--use-schwab-iv` | off | Use Schwab's IV instead of recomputing from mid prices |
| `--schwab-bin PATH` | auto | Path to the `schwab` executable |

Examples:

```bash
python monitor_risk_reversals.py -t SPY,QQQ,AMD -i 120 --log hits.jsonl
```

## Tuning the screen

Screening thresholds are in the `ScreenerConfig(...)` block in `main()` of `monitor_risk_reversals.py`:

- `min_dte` / `max_dte`: expiration window (90–270 days)
- `min_open_interest`, `min_volume`: liquidity filters
- `max_spread_pct_of_mid`: maximum bid/ask spread as a fraction of mid
- `max_natural_net_debit`, `max_mid_abs_diff`: how close to "net even" the trade must be
- `risk_free_rate`

If nothing matches, try widening `max_natural_net_debit` or `max_mid_abs_diff`.

## Screener rules

> **Status: partly documented.** `risk_reversal_screener.py` is not in this folder, so the exact selection and ranking logic could not be read. The rules below are what the `ScreenerConfig` thresholds define, with my interpretation of each. Items marked *(unverified)* come from parameter names only. Update this section against the real module.

**Strategy:** bullish risk reversal = sell an out-of-the-money put and buy an out-of-the-money call, same ticker and same expiry, ideally for roughly zero net cost.

**Input filtering (done in `monitor_risk_reversals.py`, verified):**

1. Expiry must be within `min_dte`–`max_dte` days (default 90–270).
2. Contract must have `bid > 0`, `ask > 0` and `ask >= bid`.
3. Mini and non-standard options are skipped.

**Screener thresholds (`ScreenerConfig`):**

| Parameter | Default | Rule *(unverified interpretation)* |
|---|---|---|
| `min_dte` / `max_dte` | 90 / 270 | Legs must expire inside this window |
| `min_open_interest` | 250 | Each leg needs at least this open interest |
| `min_volume` | 50 | Each leg needs at least this daily volume |
| `max_spread_pct_of_mid` | 0.15 | Each leg's (ask − bid) / mid must not exceed 15% |
| `max_natural_net_debit` | 0.50 | Buying the call at the ask and selling the put at the bid must cost at most $0.50 per share |
| `max_mid_abs_diff` | 0.25 | Call mid and put mid must differ by at most $0.25 ("net even" at mid prices) |
| `risk_free_rate` | 0.04 | Used with spot and dividend yield for Black-Scholes IV and Greeks, computed from mid prices |

**Not yet documented (need the module):**

- How the call and put strikes are chosen (delta targets, moneyness, equal distance from spot).
- How matching pairs are ranked and which columns are output.
- How `SkewHistoryRow` data is used. The monitor passes an empty history, so any skew-percentile logic is inactive.

## Behavior notes

- Only opportunities not already shown in the current run are printed (and logged), and the terminal beeps when there are new ones. Restarting resets this memory.
- Each scan makes one option-chain call per ticker. Keep the interval and ticker list modest to avoid Schwab rate limits; the monitor backs off automatically on errors.
- Dividend yields are fetched once per day; if the lookup fails, 0 is used.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Could not find the schwab CLI` | Do step 1, or pass `--schwab-bin` / set `SCHWAB_BIN` |
| `Schwab auth problem` and exit | Log in again (step 3) |
| `ModuleNotFoundError: risk_reversal_screener` | Put `risk_reversal_screener.py` in this folder |
| `RATE_LIMITED` warnings | Increase `--interval` or reduce tickers |
| No scans, "market closed" | Expected outside market hours; use `--ignore-market-hours` to test |
| Always zero matches | Loosen the thresholds above; verify with `--once --ignore-market-hours` |

> Disclaimer: unofficial tooling, not financial advice. Verify any trade idea independently.
