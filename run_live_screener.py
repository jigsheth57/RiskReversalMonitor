from __future__ import annotations

from datetime import date
import math
from typing import Iterable, Optional

import yfinance as yf

from risk_reversal_screener import (
    OptionContract,
    ScreenerConfig,
    SkewHistoryRow,
    screen_bullish_risk_reversals,
)


def _safe_int(val, default: int = 0) -> int:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return default
    return int(val)


def _safe_float(val, default: Optional[float] = 0.0) -> Optional[float]:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return default
    return float(val)


def fetch_yfinance_contracts(
    tickers: Iterable[str],
    as_of: date,
    cfg: ScreenerConfig,
    include_yf_iv: bool = False,
) -> list[OptionContract]:
    """
    Pulls live spot prices and option chains from Yahoo Finance via yfinance.
    By default, leaves iv/Greeks as None so hydrate_contract() computes them
    consistently from mid prices using Black-Scholes.
    """
    contracts: list[OptionContract] = []

    for symbol in tickers:
        ticker = yf.Ticker(symbol)

        # 1. Get spot price (fast_info avoids pulling full historical table)
        try:
            spot = ticker.fast_info.get("lastPrice") or ticker.fast_info.get("previousClose")
        except Exception:
            spot = None

        if not spot or spot <= 0:
            hist = ticker.history(period="5d")
            if hist.empty:
                print(f"[SKIP] {symbol}: could not determine spot price")
                continue
            spot = float(hist["Close"].iloc[-1])

        # 2. Optional dividend yield (Yahoo returns e.g. 0.005 for 0.5%)
        div_yield = 0.0
        try:
            info_q = ticker.info.get("dividendYield")
            if info_q is not None and not math.isnan(info_q):
                div_yield = float(info_q)
        except Exception:
            pass

        # 3. Filter expirations to the configured DTE window before downloading chains
        try:
            expirations = ticker.options
        except Exception:
            print(f"[SKIP] {symbol}: no options data available")
            continue

        valid_exps = [
            exp_str for exp_str in expirations
            if cfg.min_dte <= (date.fromisoformat(exp_str) - as_of).days <= cfg.max_dte
        ]
        if not valid_exps:
            print(f"[SKIP] {symbol}: no expirations in {cfg.min_dte}-{cfg.max_dte} DTE")
            continue

        for exp_str in valid_exps:
            exp_date = date.fromisoformat(exp_str)
            try:
                chain = ticker.option_chain(exp_str)
            except Exception as exc:
                print(f"[WARN] {symbol} {exp_str}: {exc}")
                continue

            for opt_type, df in (("CALL", chain.calls), ("PUT", chain.puts)):
                if df is None or df.empty:
                    continue

                for row in df.itertuples(index=False):
                    bid = _safe_float(getattr(row, "bid", None), default=0.0) or 0.0
                    ask = _safe_float(getattr(row, "ask", None), default=0.0) or 0.0
                    oi = _safe_int(getattr(row, "openInterest", None), default=0)
                    vol = _safe_int(getattr(row, "volume", None), default=0)
                    strike = _safe_float(getattr(row, "strike", None), default=0.0) or 0.0

                    # Skip quotes with no market before constructing objects
                    if bid <= 0 or ask <= 0 or ask < bid:
                        continue

                    iv = None
                    if include_yf_iv:
                        raw_iv = _safe_float(getattr(row, "impliedVolatility", None), default=None)
                        if raw_iv is not None and raw_iv > 0:
                            iv = raw_iv

                    contracts.append(
                        OptionContract(
                            ticker=symbol.upper(),
                            spot=float(spot),
                            expiry=exp_date,
                            option_type=opt_type,
                            strike=strike,
                            bid=bid,
                            ask=ask,
                            open_interest=oi,
                            volume=vol,
                            iv=iv,
                            dividend_yield=div_yield,
                        )
                    )

    return contracts


if __name__ == "__main__":
    as_of = date.today()
    tickers = ["AAPL", "NVDA", "TSLA", "MSFT"]

    cfg = ScreenerConfig(
        min_dte=90,
        max_dte=270,
        min_open_interest=250,
        min_volume=50,
        max_spread_pct_of_mid=0.15,
        max_natural_net_debit=0.50,
        max_mid_abs_diff=0.25,
        risk_free_rate=0.04,
    )

    print(f"Fetching live options chains for {tickers}...")
    contracts = fetch_yfinance_contracts(tickers, as_of=as_of, cfg=cfg, include_yf_iv=False)
    print(f"Loaded {len(contracts)} quoted contracts. Screening...")

    # Pass an empty list until you build a local historical skew CSV/DB
    skew_history: list[SkewHistoryRow] = []

    results = screen_bullish_risk_reversals(contracts, skew_history, as_of=as_of, cfg=cfg)
    if results.empty:
        print("No matching net-even risk reversals found. Try widening max_natural_net_debit or max_mid_abs_diff.")
    else:
        print(results.head(25).to_string(index=False))