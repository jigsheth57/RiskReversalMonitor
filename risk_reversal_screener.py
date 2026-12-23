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
    quoted_iv: Optional[float] = None  # market-quoted IV from the data vendor (fraction), if available
    iv_source: str = ""  # set by hydrate_contract: "quoted" (supplied iv used) or "calculated" (solved from mid)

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
    max_strike_distance_pct: float = 0.15  # each leg's strike within this fraction of spot (0.15 = 15%)
    min_abs_delta: float = 0.10  # each leg's |delta| must be in [min, max]
    max_abs_delta: float = 0.45
    min_skew_history: int = 20  # rows needed before a skew percentile is reported
    # Skew-overcharge rule: net_skew_edge = put skew premium - call skew premium (per share),
    # where skew premium = market mid - Black-Scholes price at the expiry's flat ATM IV.
    min_put_skew_premium: float = 0.0  # sold put must be overpriced vs flat ATM IV by more than this
    min_net_skew_edge: float = 0.0  # put premium minus call premium must exceed this
    # Where the flat ATM IV comes from. It is never a fixed number: it is re-derived from live
    # market data for every ticker and expiry on every scan.
    #   "auto"       : vendor-quoted ATM IV when available, else calculated from ATM mid prices
    #   "quoted"     : vendor-quoted only (expiries without it are skipped)
    #   "calculated" : always back out of ATM mid prices with Black-Scholes
    atm_iv_source: str = "auto"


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
    """Return the contract with iv and delta filled in. A supplied iv (the vendor's quoted IV) is
    used when present and positive; otherwise IV is solved from the mid price with Black-Scholes.
    iv_source records which. Returns None if IV cannot be determined."""
    t = (c.expiry - as_of).days / 365.0
    if t <= 0:
        return None
    if c.iv and c.iv > 0:
        iv, source = c.iv, "quoted"
    else:
        iv = implied_vol(c.option_type, c.mid, c.spot, c.strike, t, cfg.risk_free_rate, c.dividend_yield)
        source = "calculated"
    if iv is None:
        return None
    delta = bs_delta(c.option_type, c.spot, c.strike, t, cfg.risk_free_rate, c.dividend_yield, iv)
    return replace(c, iv=iv, delta=delta, iv_source=source)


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


def atm_iv_for_expiry(
    group: list[OptionContract], as_of: date, cfg: ScreenerConfig
) -> tuple[Optional[float], str]:
    """
    Flat at-the-money IV for one expiry, as (iv, source). Uses the strike nearest spot and
    averages the call and put there. Source is "quoted" (vendor's market-quoted IV) or
    "calculated" (Black-Scholes solved from the ATM mid prices); see cfg.atm_iv_source.
    """
    if not group:
        return None, "none"
    spot = group[0].spot
    nearest = min(group, key=lambda c: abs(c.strike - spot)).strike
    atm = [c for c in group if c.strike == nearest]

    if cfg.atm_iv_source in ("auto", "quoted"):
        q = [c.quoted_iv for c in atm if c.quoted_iv and c.quoted_iv > 0]
        if q:
            return sum(q) / len(q), "quoted"
        if cfg.atm_iv_source == "quoted":
            return None, "none"

    ivs = []
    for c in atm:
        h = hydrate_contract(replace(c, iv=None), as_of, cfg)  # always solve from mid
        if h is not None:
            ivs.append(h.iv)
    return (sum(ivs) / len(ivs), "calculated") if ivs else (None, "none")


def skew_premium(c: OptionContract, atm_iv: float, as_of: date, cfg: ScreenerConfig) -> tuple[float, float]:
    """(flat-vol price, skew premium) where premium = market mid - BS price at flat ATM IV."""
    t = (c.expiry - as_of).days / 365.0
    flat = bs_price(c.option_type, c.spot, c.strike, t, cfg.risk_free_rate, c.dividend_yield, atm_iv)
    return flat, c.mid - flat


COLUMNS = [
    "ticker", "expiry", "dte", "spot",
    "call_strike", "put_strike",
    "call_bid", "call_ask", "put_bid", "put_ask",
    "call_mid", "put_mid",
    "natural_net_debit", "mid_net_debit",
    "call_delta", "put_delta", "call_iv", "put_iv", "call_iv_source", "put_iv_source",
    "atm_iv", "atm_iv_source", "call_flat_price", "put_flat_price", "call_skew_premium", "put_skew_premium", "net_skew_edge",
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
      2. Call leg is OTM (strike > spot); put leg is OTM (strike < spot); each strike is within
         max_strike_distance_pct of spot.
      3. Each leg: open interest >= min_open_interest, volume >= min_volume,
         (ask-bid)/mid <= max_spread_pct_of_mid, |delta| in [min_abs_delta, max_abs_delta]
         (delta from Black-Scholes using the vendor-quoted IV when available, else IV solved from the mid price).
      4. Natural net debit (buy call at ask, sell put at bid) <= max_natural_net_debit.
      5. |call mid - put mid| <= max_mid_abs_diff  ("net even" at mid prices).
      6. Skew overcharge: the expiry's flat ATM IV (strike nearest spot, call/put IV averaged;
         market-quoted if available, else calculated; refreshed every scan, never hardcoded) is
         plugged into Black-Scholes for each leg; skew premium = market mid - that flat-vol price.
         Require put skew premium > min_put_skew_premium and
         net_skew_edge = put premium - call premium > min_net_skew_edge.
    Output is sorted by net_skew_edge (largest first), then |mid net debit|.
    Skew = put IV - call IV; skew_percentile uses skew_history (NaN if too little history).
    """
    skew_history = list(skew_history)
    legs: dict[tuple, dict[str, list[OptionContract]]] = {}
    quoted: dict[tuple, list[OptionContract]] = {}  # all valid quotes, used for the ATM IV baseline

    for c in contracts:
        if not (cfg.min_dte <= (c.expiry - as_of).days <= cfg.max_dte):
            continue
        if c.bid <= 0 or c.ask <= 0 or c.ask < c.bid:
            continue
        quoted.setdefault((c.ticker, c.expiry), []).append(c)
        otm = (c.option_type == "CALL" and c.strike > c.spot) or (c.option_type == "PUT" and c.strike < c.spot)
        if not otm:
            continue
        if abs(c.strike - c.spot) / c.spot > cfg.max_strike_distance_pct:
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
        atm_iv, atm_src = atm_iv_for_expiry(quoted[(ticker, expiry)], as_of, cfg)
        if atm_iv is None:
            continue
        for call in sides["CALL"]:
            for put in sides["PUT"]:
                natural = call.ask - put.bid
                mid_net = call.mid - put.mid
                if natural > cfg.max_natural_net_debit or abs(mid_net) > cfg.max_mid_abs_diff:
                    continue
                call_flat, call_prem = skew_premium(call, atm_iv, as_of, cfg)
                put_flat, put_prem = skew_premium(put, atm_iv, as_of, cfg)
                net_edge = put_prem - call_prem
                if put_prem <= cfg.min_put_skew_premium or net_edge <= cfg.min_net_skew_edge:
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
                    "call_iv_source": call.iv_source, "put_iv_source": put.iv_source,
                    "atm_iv": round(atm_iv, 4),
                    "atm_iv_source": atm_src,
                    "call_flat_price": round(call_flat, 4), "put_flat_price": round(put_flat, 4),
                    "call_skew_premium": round(call_prem, 4), "put_skew_premium": round(put_prem, 4),
                    "net_skew_edge": round(net_edge, 4),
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
        df.sort_values(["net_skew_edge", "_abs_mid"], ascending=[False, True])
        .drop(columns="_abs_mid")
        .reset_index(drop=True)
    )
