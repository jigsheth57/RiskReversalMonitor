"""
Bullish risk-reversal screener.

A bullish risk reversal = buy an OTM call + sell an OTM put (same ticker, same
expiry), ideally for roughly zero net cost.

Public API (used by monitor_risk_reversals.py):
    OptionContract, ScreenerConfig, SkewHistoryRow, screen_bullish_risk_reversals

Pure Python plus pandas; Black-Scholes is implemented with math.erf (no scipy).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from typing import Iterable, Optional

import pandas as pd


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class OptionContract:
    ticker: str
    spot: float
    expiry: date
    option_type: str  # "CALL" or "PUT"
    strike: float
    bid: float
    ask: float
    open_interest: int = 0
    volume: int = 0
    iv: Optional[float] = None  # annualized, fraction (0.30 = 30%)
    dividend_yield: float = 0.0  # annualized, fraction
    delta: Optional[float] = None

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def spread_pct_of_mid(self) -> float:
        mid = self.mid
        return (self.ask - self.bid) / mid if mid > 0 else math.inf


@dataclass(frozen=True)
class SkewHistoryRow:
    """One historical observation of skew (put IV - call IV) for a ticker."""
    ticker: str
    as_of: date
    skew: float


@dataclass
class ScreenerConfig:
    min_dte: int = 90
    max_dte: int = 270
    min_open_interest: int = 250
    min_volume: int = 50
    max_spread_pct_of_mid: float = 0.15
    max_natural_net_debit: float = 0.50  # call ask - put bid, per share
    max_mid_abs_diff: float = 0.25  # |call mid - put mid|, per share
    risk_free_rate: float = 0.04
    min_abs_delta: float = 0.10  # each leg's |delta| must be in [min, max]
    max_abs_delta: float = 0.45
    min_skew_history: int = 20  # rows needed before a skew percentile is reported


# --------------------------------------------------------------------------- #
# Black-Scholes
# --------------------------------------------------------------------------- #
def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _d1(s: float, k: float, t: float, r: float, q: float, sigma: float) -> float:
    return (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * math.sqrt(t))


def bs_price(option_type: str, s: float, k: float, t: float, r: float, q: float, sigma: float) -> float:
    d1 = _d1(s, k, t, r, q, sigma)
    d2 = d1 - sigma * math.sqrt(t)
    if option_type == "CALL":
        return s * math.exp(-q * t) * _norm_cdf(d1) - k * math.exp(-r * t) * _norm_cdf(d2)
    return k * math.exp(-r * t) * _norm_cdf(-d2) - s * math.exp(-q * t) * _norm_cdf(-d1)


def bs_delta(option_type: str, s: float, k: float, t: float, r: float, q: float, sigma: float) -> float:
    d1 = _d1(s, k, t, r, q, sigma)
    if option_type == "CALL":
        return math.exp(-q * t) * _norm_cdf(d1)
    return -math.exp(-q * t) * _norm_cdf(-d1)


def implied_vol(
    option_type: str, price: float, s: float, k: float, t: float, r: float, q: float,
    lo: float = 1e-4, hi: float = 5.0,
) -> Optional[float]:
    """Bisection IV solve. Returns None if the price is outside no-arbitrage bounds."""
    if min(price, s, k, t) <= 0:
        return None
    if bs_price(option_type, s, k, t, r, q, lo) > price or bs_price(option_type, s, k, t, r, q, hi) < price:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if bs_price(option_type, s, k, t, r, q, mid) < price:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-6:
            break
    return 0.5 * (lo + hi)


def hydrate_contract(c: OptionContract, as_of: date, cfg: ScreenerConfig) -> Optional[OptionContract]:
    """Return the contract with iv and delta filled in (IV from mid price unless supplied).
    Returns None if IV cannot be determined."""
    t = (c.expiry - as_of).days / 365.0
    if t <= 0:
        return None
    iv = c.iv if c.iv and c.iv > 0 else implied_vol(
        c.option_type, c.mid, c.spot, c.strike, t, cfg.risk_free_rate, c.dividend_yield
    )
    if iv is None:
        return None
    delta = bs_delta(c.option_type, c.spot, c.strike, t, cfg.risk_free_rate, c.dividend_yield, iv)
    return replace(c, iv=iv, delta=delta)


# --------------------------------------------------------------------------- #
# Screening
# --------------------------------------------------------------------------- #
def _leg_ok(c: OptionContract, cfg: ScreenerConfig) -> bool:
    return (
        c.open_interest >= cfg.min_open_interest
        and c.volume >= cfg.min_volume
        and c.spread_pct_of_mid <= cfg.max_spread_pct_of_mid
        and cfg.min_abs_delta <= abs(c.delta) <= cfg.max_abs_delta
    )


def _skew_percentile(ticker: str, skew: float, history: Iterable[SkewHistoryRow], cfg: ScreenerConfig) -> float:
    vals = [h.skew for h in history if h.ticker.upper() == ticker.upper()]
    if len(vals) < cfg.min_skew_history:
        return float("nan")
    return sum(v <= skew for v in vals) / len(vals)


COLUMNS = [
    "ticker", "expiry", "dte", "spot",
    "call_strike", "put_strike",
    "call_bid", "call_ask", "put_bid", "put_ask",
    "call_mid", "put_mid",
    "natural_net_debit", "mid_net_debit",
    "call_delta", "put_delta", "call_iv", "put_iv",
    "skew", "skew_percentile",
    "call_oi", "put_oi", "call_volume", "put_volume",
]


def screen_bullish_risk_reversals(
    contracts: Iterable[OptionContract],
    skew_history: Iterable[SkewHistoryRow],
    as_of: date,
    cfg: ScreenerConfig,
) -> pd.DataFrame:
    """
    Rules, applied per (ticker, expiry):
      1. Expiry within [min_dte, max_dte] days of as_of.
      2. Call leg is OTM (strike > spot); put leg is OTM (strike < spot).
      3. Each leg: open interest >= min_open_interest, volume >= min_volume,
         (ask-bid)/mid <= max_spread_pct_of_mid, |delta| in [min_abs_delta, max_abs_delta]
         (delta from Black-Scholes using IV solved from the mid price).
      4. Natural net debit (buy call at ask, sell put at bid) <= max_natural_net_debit.
      5. |call mid - put mid| <= max_mid_abs_diff  ("net even" at mid prices).
    Output is sorted by |mid net debit|, then natural net debit.
    Skew = put IV - call IV; skew_percentile uses skew_history (NaN if too little history).
    """
    skew_history = list(skew_history)
    legs: dict[tuple, dict[str, list[OptionContract]]] = {}

    for c in contracts:
        if not (cfg.min_dte <= (c.expiry - as_of).days <= cfg.max_dte):
            continue
        if c.bid <= 0 or c.ask <= 0 or c.ask < c.bid:
            continue
        otm = (c.option_type == "CALL" and c.strike > c.spot) or (c.option_type == "PUT" and c.strike < c.spot)
        if not otm:
            continue
        if c.open_interest < cfg.min_open_interest or c.volume < cfg.min_volume:
            continue
        if c.spread_pct_of_mid > cfg.max_spread_pct_of_mid:
            continue
        h = hydrate_contract(c, as_of, cfg)
        if h is None or not _leg_ok(h, cfg):
            continue
        legs.setdefault((h.ticker, h.expiry), {"CALL": [], "PUT": []})[h.option_type].append(h)

    rows = []
    for (ticker, expiry), sides in legs.items():
        for call in sides["CALL"]:
            for put in sides["PUT"]:
                natural = call.ask - put.bid
                mid_net = call.mid - put.mid
                if natural > cfg.max_natural_net_debit or abs(mid_net) > cfg.max_mid_abs_diff:
                    continue
                skew = put.iv - call.iv
                rows.append({
                    "ticker": ticker,
                    "expiry": expiry,
                    "dte": (expiry - as_of).days,
                    "spot": call.spot,
                    "call_strike": call.strike,
                    "put_strike": put.strike,
                    "call_bid": call.bid, "call_ask": call.ask,
                    "put_bid": put.bid, "put_ask": put.ask,
                    "call_mid": round(call.mid, 4), "put_mid": round(put.mid, 4),
                    "natural_net_debit": round(natural, 4),
                    "mid_net_debit": round(mid_net, 4),
                    "call_delta": round(call.delta, 3), "put_delta": round(put.delta, 3),
                    "call_iv": round(call.iv, 4), "put_iv": round(put.iv, 4),
                    "skew": round(skew, 4),
                    "skew_percentile": _skew_percentile(ticker, skew, skew_history, cfg),
                    "call_oi": call.open_interest, "put_oi": put.open_interest,
                    "call_volume": call.volume, "put_volume": put.volume,
                })

    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        return df
    df["_abs_mid"] = df["mid_net_debit"].abs()
    return (
        df.sort_values(["_abs_mid", "natural_net_debit"]).drop(columns="_abs_mid").reset_index(drop=True)
    )
