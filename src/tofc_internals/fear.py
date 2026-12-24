"""TOFC Fear Meter: daily fear / greed scores for the market, the Nasdaq-100 (NQ) and 12 sectors.

Rebuilt (8 Dec 2026) from the published Fear Meter format so the dashboard no longer depends on a
script run by hand. It scores the LAST COMPLETED NYSE session ("close-based; never during the session")
and publishes `fear_latest.json` (+ a dated copy) to the public Supabase bucket. The dashboard loads it.

0 = extreme fear, 100 = extreme greed. Every gauge is a weighted mean of components (weights in RULES);
a component that is missing or stale is dropped and the rest re-weighted. Under 70% live weight a gauge
shows "No data" (fail closed). The file is valid until 19:30 ET on the session after the scored one.

Inputs (all free, delayed):
  * ETF daily bars (SPY, QQQ, 12 sector ETFs): Yahoo chart API.
  * Stock closes for breadth (S&P 500 by GICS sector, Nasdaq-100, semiconductors): the Internals job's
    price cache (Massive grouped daily), same universes as Internals.
  * VIX, VXN, VVIX, VIX9D, VIX3M, SKEW history: Cboe delayed_quotes/charts/historical.
  * IV30 per ETF: Cboe delayed_quotes/quotes. Put/call volume and 25-delta skew: Cboe option chains.
  * Evidence table: VXN history vs QQQ next-day range over the last 10 years.
Context, not a signal.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from . import calendar as cal

log = logging.getLogger("tofc_fear")

CBOE_HIST = "https://cdn.cboe.com/api/global/delayed_quotes/charts/historical/_{}.json"
CBOE_QUOTE = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/{}.json"
CBOE_CHAIN = "https://cdn.cboe.com/api/global/delayed_quotes/options/{}.json"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=1d&range={}"
CBOE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.cboe.com", "Referer": "https://www.cboe.com/",
}
YAHOO_HEADERS = {"User-Agent": CBOE_HEADERS["User-Agent"], "Accept": "application/json"}

LOOKBACK = 252
VRP_K = 1.387
MIN_COVERAGE = 70

# (id, name, ETF, nq_focus, S&P GICS sector label in Internals or special universe)
SECTORS = [
    ("tech", "Technology", "XLK", True, "Technology"),
    ("semis", "Semiconductors", "SMH", True, "semis"),
    ("comm", "Communication Services", "XLC", True, "Comm. Services"),
    ("disc", "Consumer Discretionary", "XLY", True, "Cons. Discretionary"),
    ("fin", "Financials", "XLF", False, "Financials"),
    ("ind", "Industrials", "XLI", False, "Industrials"),
    ("health", "Health Care", "XLV", False, "Health Care"),
    ("energy", "Energy", "XLE", False, "Energy"),
    ("util", "Utilities", "XLU", False, "Utilities"),
    ("stap", "Consumer Staples", "XLP", False, "Cons. Staples"),
    ("re", "Real Estate", "XLRE", False, "Real Estate"),
    ("mat", "Materials", "XLB", False, "Materials"),
]
ORDER = ["market", "nasdaq100"] + [s[0] for s in SECTORS]
# semiconductor stocks in the S&P 500 / Nasdaq-100 (SMH itself also holds foreign ADRs such as TSM)
SEMIS = ["NVDA", "AVGO", "AMD", "QCOM", "TXN", "INTC", "MU", "AMAT", "LRCX", "KLAC", "ADI", "MCHP", "NXPI",
         "ON", "MPWR", "TER", "SWKS", "QRVO", "FSLR", "ENPH", "MRVL", "ASML", "ARM", "GFS", "SMCI", "Q"]
OFFENSIVE, DEFENSIVE = ["XLK", "SMH", "XLC", "XLY"], ["XLU", "XLP", "XLV"]

RULES = {
    "min_coverage_pct": MIN_COVERAGE,
    "bar_freshness": "last bar must equal the last completed NYSE session",
    "option_freshness": "Cboe quote/chain timestamp must equal the last completed session (or the morning after "
                        "it), else that input is dropped",
    "weights": {
        "sector": {"iv": 25, "rv": 15, "dd": 15, "trend": 15, "breadth": 25, "opt": 5},
        "market": {"vix": 25, "term": 15, "vvix": 10, "skew": 5, "trend": 15, "breadth": 20, "risk": 10},
        "nasdaq100": {"vxn": 30, "dd": 15, "trend": 15, "rv": 10, "breadth": 25, "opt": 5},
        "nq_blend": {"nasdaq100": 0.3, "tech": 0.2, "semis": 0.15, "comm": 0.1, "disc": 0.1, "market": 0.15},
    },
    "labels": [{"lt": 20, "name": "Extreme fear"}, {"lt": 40, "name": "Fear"}, {"lt": 60, "name": "Neutral"},
               {"lt": 80, "name": "Greed"}, {"lt": 100, "name": "Extreme greed"}],
    "vrp_scale_k": VRP_K,
    "lookback_days": LOOKBACK,
    "option_history_days_stored": 0,
}
NAMES = {
    "vix": "VIX level", "vxn": "VXN (Nasdaq-100 vol index)", "vvix": "VVIX (vol of VIX)", "skew": "Cboe SKEW index",
    "term": "VIX term structure", "trend": "Trend vs 20d / 50d average", "breadth": "Breadth",
    "risk": "Risk appetite (offense vs defense)", "dd": "Drawdown from 1-year high", "rv": "Realized vol (20d)",
    "iv": "Implied vol (IV30)", "opt": "Options positioning",
}
HOW = {
    "vix": "100 minus percentile of VIX vs past 252 closes",
    "vxn": "100 minus percentile of VXN vs past 252 closes",
    "vvix": "100 minus percentile of VVIX vs past 252 closes",
    "skew": "100 minus percentile of SKEW vs past 252 closes; small weight, weak evidence",
    "term": "100 minus percentile of mean(VIX9D/VIX, VIX/VIX3M); above 1 = backwardation = stress",
    "trend": "mean percentile of distance above the 20d and 50d average vs its past year",
    "breadth": "mean of % above 20d avg, % above 50d avg and 50 + 50 x (20d highs - 20d lows)",
    "risk": "percentile of the 20d return spread vs its past year (defensives winning = fear)",
    "dd": "percentile of today's drawdown vs its own past year (at the high = 100)",
    "rv": "100 minus percentile of 20d realized vol vs its own past year",
    "iv": f"100 minus percentile of Cboe IV30 vs past-year 30d realized vol x {VRP_K:.2f} (variance-risk-premium scale)",
    "opt": "100 minus mean percentile of put/call volume and relative put skew",
}


# ------------------------------------------------------------------ math

def pct_rank(history, value) -> float | None:
    """Percentile (0-100) of `value` within `history` (ties count half)."""
    h = np.asarray([x for x in history if x is not None and np.isfinite(x)], dtype=float)
    if value is None or not np.isfinite(value) or len(h) < 20:
        return None
    return float(((h < value).sum() + 0.5 * (h == value).sum()) / len(h) * 100.0)


def pct_incl(s: pd.Series, n: int = LOOKBACK) -> float | None:
    """Percentile of the last value within the last n values INCLUDING itself (at the high = 100)."""
    w = s.dropna().iloc[-n:]
    if len(w) < 20:
        return None
    return float((w <= w.iloc[-1]).mean() * 100.0)


def last_window(s: pd.Series, n: int = LOOKBACK) -> pd.Series:
    s = s.dropna()
    return s.iloc[-(n + 1):-1] if len(s) > n else s.iloc[:-1]


def label_for(score) -> str | None:
    if score is None:
        return None
    for r in RULES["labels"]:
        if score < r["lt"]:
            return r["name"]
    return "Extreme greed"


def r1(x, nd=1):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def rv_series(close: pd.Series, n: int) -> pd.Series:
    lr = np.log(close).diff()
    return lr.rolling(n).std() * math.sqrt(252) * 100


def comp(key, weight, score, value, unit="", note="", status=None) -> dict:
    st = status or ("live" if score is not None else "missing")
    return {"key": key, "name": NAMES[key], "weight": weight, "score": r1(score), "value": value, "unit": unit,
            "how": HOW[key], "status": st, "note": note}


def combine(components: list[dict]) -> tuple[float | None, int]:
    live = [c for c in components if c["status"] == "live" and c["score"] is not None]
    total = sum(c["weight"] for c in components)
    w = sum(c["weight"] for c in live)
    coverage = int(round(100 * w / total)) if total else 0
    if not live or coverage < MIN_COVERAGE:
        return None, coverage
    return sum(c["score"] * c["weight"] for c in live) / w, coverage


def confidence(coverage: int, score) -> str:
    if score is None:
        return "none"
    return "full" if coverage >= 100 else "reduced"


# ------------------------------------------------------------------ data

class Fetcher:
    def __init__(self):
        self.s = requests.Session()
        self.stats: dict[str, list[int]] = {}

    def _count(self, key, ok):
        st = self.stats.setdefault(key, [0, 0])
        st[0 if ok else 1] += 1

    def json(self, url, headers, key, tries=3):
        for i in range(tries):
            try:
                r = self.s.get(url, headers=headers, timeout=45)
                if r.status_code == 429 and i < tries - 1:
                    _time.sleep(2 + 3 * i)
                    continue
                r.raise_for_status()
                self._count(key, True)
                return r.json()
            except Exception as e:
                if i == tries - 1:
                    log.warning("%s: %s", url.split("?")[0], type(e).__name__)
                    self._count(key, False)
                    return None
                _time.sleep(1 + i)
        return None

    def yahoo_bars(self, sym: str, rng: str = "2y") -> pd.DataFrame | None:
        d = self.json(YAHOO.format(sym, rng), YAHOO_HEADERS, "yahoo")
        try:
            res = d["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            idx = [datetime.fromtimestamp(t, cal.NY).date() for t in res["timestamp"]]
            df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"]},
                              index=pd.Index(idx, name="date"), dtype=float)
            return df[~df.index.duplicated(keep="last")].dropna(subset=["close"])
        except Exception:
            return None

    def cboe_hist(self, sym: str) -> pd.Series | None:
        d = self.json(CBOE_HIST.format(sym), CBOE_HEADERS, "cboe_hist")
        try:
            rows = d["data"]
            s = pd.Series({date.fromisoformat(r["date"][:10]): float(r["close"]) for r in rows if r.get("close")})
            return s.sort_index()
        except Exception:
            return None

    def cboe_quote(self, sym: str) -> dict | None:
        d = self.json(CBOE_QUOTE.format(sym), CBOE_HEADERS, "cboe_quote")
        return (d or {}).get("data") if d else None

    def cboe_chain(self, sym: str) -> dict | None:
        return self.json(CBOE_CHAIN.format(sym), CBOE_HEADERS, "cboe_chain")


def stamp_day(ts) -> date | None:
    if not ts:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(ts))
    return date.fromisoformat(m.group(1)) if m else None


def fill_last_bar(df: pd.DataFrame, q: dict | None, asof: date) -> pd.DataFrame:
    """Add the just-closed session from a quote. Only when the quote is of that session, has a full bar, and the
    session follows directly on the last bar: a longer gap is missing data, not a late bar."""
    q = q or {}
    if not len(df) or cal_next(df.index[-1]) != asof or stamp_day(q.get("last_trade_time")) != asof:
        return df
    px = q.get("close") or q.get("current_price")
    row = {"open": q.get("open"), "high": q.get("high"), "low": q.get("low"), "close": px, "adj": px, "adjclose": px, "volume": q.get("volume")}
    if any(c not in row or not row[c] for c in df.columns):
        return df
    return pd.concat([df, pd.DataFrame([{c: float(row[c]) for c in df.columns}], index=[asof])])


def fresh_for(day: date | None, asof: date) -> bool:
    """Cboe end-of-day files carry the session date, or the morning after it before the open."""
    if day is None:
        return False
    return day == asof or (day > asof and day <= cal_next(asof))


def cal_next(d: date) -> date:
    got = cal.sessions(d + timedelta(days=1), d + timedelta(days=14))
    return got[0]


OPT = re.compile(r"^([A-Z]+)(\d{6})([CP])(\d{8})$")


def chain_stats(doc: dict, asof: date) -> dict:
    """put/call volume ratio and 25-delta put-call IV skew (nearest expiry 14-60 days out)."""
    d = (doc or {}).get("data") or {}
    day = stamp_day((doc or {}).get("timestamp") or d.get("last_trade_time"))
    out = {"day": day, "pc": None, "skew": None}
    rows = d.get("options") or []
    pv = cv = 0.0
    by_exp: dict[date, list] = {}
    for r in rows:
        m = OPT.match(str(r.get("option", "")))
        if not m:
            continue
        vol = float(r.get("volume") or 0)
        if m.group(3) == "P":
            pv += vol
        else:
            cv += vol
        try:
            exp = datetime.strptime(m.group(2), "%y%m%d").date()
        except ValueError:
            continue
        by_exp.setdefault(exp, []).append((m.group(3), r.get("delta"), r.get("iv")))
    if cv > 0 and pv + cv >= 500:
        out["pc"] = pv / cv
    exps = sorted(e for e in by_exp if 14 <= (e - asof).days <= 60)
    for e in exps:
        def near(kind, target):
            best = None
            for k, dl, iv in by_exp[e]:
                if k != kind or dl is None or not iv:
                    continue
                gap = abs(float(dl) - target)
                if gap < 0.08 and (best is None or gap < best[0]):
                    best = (gap, float(iv))
            return best[1] if best else None
        p, c = near("P", -0.25), near("C", 0.25)
        if p and c:
            out["skew"] = (p - c) * 100.0
            break
    return out


# ------------------------------------------------------------------ gauges

def series_scores(close: pd.Series) -> dict:
    """Trend, drawdown and realized-vol component scores for one price series (scored on its last bar)."""
    close = close.dropna()
    out: dict = {"ctx": {}}
    if len(close) < 80:
        return out
    c = close.iloc[-1]
    d20 = close / close.rolling(20).mean() - 1
    d50 = close / close.rolling(50).mean() - 1
    p20, p50 = pct_incl(d20), pct_incl(d50)
    if p20 is not None and p50 is not None:
        out["trend"] = ((p20 + p50) / 2, f"{d20.iloc[-1] * 100:+.1f}% / {d50.iloc[-1] * 100:+.1f}%".replace("+", ""))
    dd = close / close.rolling(LOOKBACK, min_periods=60).max() - 1
    pdd = pct_incl(dd)
    if pdd is not None:
        out["dd"] = (pdd, f"{dd.iloc[-1] * 100:.1f}%")
    rv = rv_series(close, 20)
    prv = pct_rank(last_window(rv), rv.iloc[-1])
    if prv is not None:
        out["rv"] = (100 - prv, r1(rv.iloc[-1]))
    ret = lambda n: (c / close.iloc[-1 - n] - 1) * 100 if len(close) > n else None
    out["ctx"] = {"close": r1(c, 2), "ret1": r1(ret(1), 2), "ret5": r1(ret(5), 2), "ret20": r1(ret(20), 2),
                  "dd": r1(dd.iloc[-1] * 100)}
    out["rv20"] = r1(rv.iloc[-1])
    out["rv30_hist"] = (rv_series(close, 30) * VRP_K).dropna()
    return out


def breadth(closes: pd.DataFrame | None, members: list[str], asof: date):
    if closes is None or not members:
        return None, "", ""
    cols = [m for m in members if m in closes.columns]
    if not cols:
        return None, "", f"0 of {len(members)} stocks"
    px = closes[cols].loc[:asof]
    if len(px) < 55 or px.index[-1] != asof:
        return None, "", "stock prices not current"
    last = px.iloc[-1]
    ok = last.notna()
    n = int(ok.sum())
    if n < 0.8 * len(members):
        return None, "", f"{n} of {len(members)} stocks"
    a20 = (last > px.rolling(20, min_periods=18).mean().iloc[-1])[ok].mean() * 100
    a50 = (last > px.rolling(50, min_periods=45).mean().iloc[-1])[ok].mean() * 100
    win = px.iloc[-20:]
    hi = (last >= win.max())[ok].mean()
    lo = (last <= win.min())[ok].mean()
    score = (a20 + a50 + (50 + 50 * (hi - lo))) / 3
    val = f"{a20:.0f}% > 20d, {a50:.0f}% > 50d, highs-lows {(hi - lo) * 100:+.0f}%"
    return score, val, f"{n} of {len(members)} stocks"


def opt_peer_scores(stats: dict[str, dict]) -> dict[str, tuple]:
    """Peers-today percentile of put/call and skew (high = fear) -> score = 100 - mean."""
    pcs = {k: v["pc"] for k, v in stats.items() if v.get("pc") is not None}
    sks = {k: v["skew"] for k, v in stats.items() if v.get("skew") is not None}
    out = {}
    for k, v in stats.items():
        parts, notes = [], []
        if v.get("pc") is not None and len(pcs) >= 5:
            parts.append(pct_rank_peers(list(pcs.values()), v["pc"]))
        else:
            notes.append("put/call unavailable")
        if v.get("skew") is not None and len(sks) >= 5:
            parts.append(pct_rank_peers(list(sks.values()), v["skew"]))
        else:
            notes.append("skew unavailable")
        if parts:
            val = f"put/call {v['pc']:.2f}" if v.get("pc") is not None else f"skew {v['skew']:.1f}"
            out[k] = (100 - sum(parts) / len(parts), val, "; ".join(["peers today (provisional)"] + notes))
        else:
            out[k] = (None, "", "; ".join(notes))
    return out


def pct_rank_peers(values, v) -> float:
    h = np.asarray(values, dtype=float)
    return float(((h < v).sum() + 0.5 * ((h == v).sum() - 1)) / max(len(h) - 1, 1) * 100.0)


def vol_index_score(s: pd.Series | None, asof: date):
    if s is None or s.empty:
        return None, None, None
    s = s.loc[:asof]
    if s.empty or s.index[-1] != asof:
        return None, None, "not current"
    return 100 - pct_rank(last_window(s), s.iloc[-1]), r1(s.iloc[-1], 2), None


def gauge(gid, name, etf, components, ctx, nq_focus=None) -> dict:
    score, cov = combine(components)
    g = {"id": gid, "name": name, "etf": etf}
    if nq_focus is not None:
        g["nq_focus"] = nq_focus
    g.update({"score": r1(score), "label": label_for(score), "coverage": cov,
              "confidence": confidence(cov, score), "components": components, "context": ctx})
    return g


# ------------------------------------------------------------------ evidence

def evidence(vxn: pd.Series | None, qqq: pd.DataFrame | None, asof: date) -> dict | None:
    if vxn is None or qqq is None or len(qqq) < 600:
        return None
    df = qqq.loc[:asof].copy()
    df["vxn"] = vxn.reindex(df.index)
    df = df.dropna(subset=["vxn", "close", "high", "low"])
    if len(df) < 600:
        return None
    v = df["vxn"]
    pct = v.rolling(LOOKBACK + 1).apply(lambda w: ((w[:-1] < w[-1]).sum() + 0.5 * (w[:-1] == w[-1]).sum()) / (len(w) - 1) * 100, raw=True)
    c = df["close"]
    nd_range = ((df["high"] - df["low"]) / c.shift(1) * 100).shift(-1)
    nd_ret = (c.shift(-1) / c - 1) * 100
    f5 = (c.shift(-5) / c - 1) * 100
    f20 = (c.shift(-20) / c - 1) * 100
    t = pd.DataFrame({"pct": pct, "range": nd_range, "ret": nd_ret, "f5": f5, "f20": f20, "chg1": v.pct_change() * 100}).dropna(subset=["pct"])
    def summ(sub):
        return {"next_day_range_pct": r1(sub["range"].mean(), 3), "next_day_abs_ret_pct": r1(sub["ret"].abs().mean(), 3),
                "next_day_ret_pct": r1(sub["ret"].mean(), 3), "fwd5_ret_pct": r1(sub["f5"].mean(), 3),
                "fwd20_ret_pct": r1(sub["f20"].mean(), 3)}
    buckets = []
    for lab, lo, hi in [("Extreme fear (VXN pct >= 90)", 90, 101), ("Fear (70-90)", 70, 90), ("Neutral (30-70)", 30, 70),
                        ("Greed (10-30)", 10, 30), ("Extreme greed (< 10)", 0, 10)]:
        sub = t[(t["pct"] >= lo) & (t["pct"] < hi)]
        b = {"label": lab, "lo": lo, "hi": hi, "n": int(len(sub))}
        b.update(summ(sub))
        b["fwd5_up_pct"] = r1((sub["f5"].dropna() > 0).mean() * 100)
        b["fwd20_up_pct"] = r1((sub["f20"].dropna() > 0).mean() * 100)
        buckets.append(b)
    spike = t[t["chg1"] >= 10]
    sp = {"n": int(len(spike)), "next_day_range_pct": r1(spike["range"].mean(), 3),
          "fwd5_ret_pct": r1(spike["f5"].mean(), 3), "fwd20_ret_pct": r1(spike["f20"].mean(), 3)}
    overall = summ(t)
    overall.pop("next_day_ret_pct", None)
    overall = {"next_day_range_pct": overall["next_day_range_pct"], "next_day_abs_ret_pct": overall["next_day_abs_ret_pct"],
               "next_day_ret_pct": r1(t["ret"].mean(), 3), "fwd5_ret_pct": overall["fwd5_ret_pct"], "fwd20_ret_pct": overall["fwd20_ret_pct"]}
    return {"asof": asof.isoformat(), "first": t.index[0].isoformat(), "n_days": int(len(t)),
            "qqq_source": "Yahoo daily bars (QQQ)", "vxn_source": "Cboe delayed_quotes charts/historical/_VXN.json",
            "overall": overall, "buckets": buckets, "vxn_spike_10pct": sp,
            "caveats": ["QQQ is a proxy for NQ (same index, no overnight futures session).",
                        "Forward-return buckets overlap (5d/20d); counts overstate independent observations.",
                        "Range/volatility clustering is the robust result; direction after fear is weak and period-dependent."]}


def bucket_for(ev: dict | None, pct: float | None) -> dict | None:
    if not ev or pct is None:
        return None
    for b in ev["buckets"]:
        if b["lo"] <= pct < b["hi"]:
            return b
    return None


# ------------------------------------------------------------------ build

def build(asof: date, now: datetime, etf: dict[str, pd.DataFrame], vol: dict[str, pd.Series | None],
          quotes: dict[str, dict | None], chains: dict[str, dict], stocks: pd.DataFrame | None,
          members: dict[str, list[str]], qqq10: pd.DataFrame | None, fetch_stats: dict | None = None) -> dict:
    notes: list[str] = []
    W = RULES["weights"]
    closes = {k: v["close"].loc[:asof] for k, v in etf.items() if v is not None and not v.empty}
    stale_etf = [k for k, s in closes.items() if s.index[-1] != asof]
    for k in stale_etf:
        notes.append(f"{k}: last bar {s_last(closes[k])} is not the scored session; dropped")
        closes.pop(k)
    ss = {k: series_scores(s) for k, s in closes.items()}

    # options: peers-today put/call + skew, freshness-checked
    cstats = {}
    for k, doc in chains.items():
        st = chain_stats(doc, asof) if doc else {"day": None, "pc": None, "skew": None}
        if not fresh_for(st["day"], asof):
            if doc:
                notes.append(f"{k}: Cboe option chain stale ({st['day']}); put/call and skew dropped")
            st = {"day": st["day"], "pc": None, "skew": None}
        cstats[k] = st
    opt = opt_peer_scores(cstats)

    def trend_dd_rv(sym, wset):
        s = ss.get(sym) or {}
        res = []
        for key in ("trend", "dd", "rv"):
            if key in wset:
                if key in s:
                    sc, val = s[key]
                    res.append(comp(key, wset[key], sc, val, "% ann." if key == "rv" else ""))
                else:
                    res.append(comp(key, wset[key], None, "", "% ann." if key == "rv" else "", "price history unavailable"))
        return res

    gauges: dict[str, dict] = {}

    # --- market (SPY)
    wm = W["market"]
    cm = []
    sc, v, why = vol_index_score(vol.get("VIX"), asof)
    cm.append(comp("vix", wm["vix"], sc, v if v is not None else "", note=why or ""))
    bsc, bval, bnote = breadth(stocks, members.get("sp500", []), asof)
    cm.append(comp("breadth", wm["breadth"], bsc, bval, note=bnote))
    term_sc, term_val = None, ""
    v9, vx, v3 = vol.get("VIX9D"), vol.get("VIX"), vol.get("VIX3M")
    if v9 is not None and vx is not None and v3 is not None:
        t = pd.concat([v9 / vx, vx / v3], axis=1).mean(axis=1).dropna().loc[:asof]
        if len(t) and t.index[-1] == asof:
            term_sc = 100 - pct_rank(last_window(t), t.iloc[-1])
            term_val = f"VIX9D/VIX {(v9 / vx).loc[asof]:.2f}, VIX/VIX3M {(vx / v3).loc[asof]:.2f}"
    cm.append(comp("term", wm["term"], term_sc, term_val))
    cm += [c for c in trend_dd_rv("SPY", {"trend": wm["trend"]})]
    sc, v, why = vol_index_score(vol.get("VVIX"), asof)
    cm.append(comp("vvix", wm["vvix"], sc, v if v is not None else "", note=why or ""))
    risk_sc, risk_val, spread_now = None, "", None
    if all(k in closes for k in OFFENSIVE + DEFENSIVE):
        r20 = lambda k: closes[k] / closes[k].shift(20) - 1
        sp = (sum(r20(k) for k in OFFENSIVE) / len(OFFENSIVE) - sum(r20(k) for k in DEFENSIVE) / len(DEFENSIVE)).dropna()
        if len(sp) > 60:
            spread_now = sp.iloc[-1] * 100
            risk_sc = pct_rank(last_window(sp), sp.iloc[-1])
            risk_val = f"{spread_now:+.1f}% (tech/semis/comm/disc minus util/staples/health, 20d)".replace("+", "")
    cm.append(comp("risk", wm["risk"], risk_sc, risk_val))
    sc, v, why = vol_index_score(vol.get("SKEW"), asof)
    cm.append(comp("skew", wm["skew"], sc, v if v is not None else "", note=why or ""))
    cm.sort(key=lambda c: -c["weight"])
    ctx = dict((ss.get("SPY") or {}).get("ctx") or {})
    if vx is not None and asof in vx.index:
        ctx["vix"] = r1(vx.loc[asof], 2)
    gauges["market"] = gauge("market", "Overall market (S&P 500)", "SPY", cm, ctx)

    # --- Nasdaq-100 (QQQ)
    wn = W["nasdaq100"]
    cn = []
    vxn = vol.get("VXN")
    sc, v, why = vol_index_score(vxn, asof)
    cn.append(comp("vxn", wn["vxn"], sc, v if v is not None else "", note=why or ""))
    bsc, bval, bnote = breadth(stocks, members.get("ndx", []), asof)
    cn.append(comp("breadth", wn["breadth"], bsc, bval, note=bnote))
    cn += trend_dd_rv("QQQ", {k: wn[k] for k in ("dd", "trend", "rv")})
    o = opt.get("QQQ", (None, "", "put/call unavailable"))
    cn.append(comp("opt", wn["opt"], o[0], o[1], note=o[2]))
    cn.sort(key=lambda c: -c["weight"])
    ctx = dict((ss.get("QQQ") or {}).get("ctx") or {})
    vxn_pct = None
    if vxn is not None and asof in vxn.index:
        vs = vxn.loc[:asof]
        vxn_pct = pct_rank(last_window(vs), vs.iloc[-1])
        ctx.update({"vxn": r1(vs.iloc[-1], 2), "vxn_pct": r1(vxn_pct),
                    "vxn_chg1": r1((vs.iloc[-1] / vs.iloc[-2] - 1) * 100) if len(vs) > 1 else None})
    gauges["nasdaq100"] = gauge("nasdaq100", "Nasdaq-100 (QQQ / NQ proxy)", "QQQ", cn, ctx)

    # --- sectors
    wsct = W["sector"]
    spy20 = (ss.get("SPY") or {}).get("ctx", {}).get("ret20")
    for gid, name, sym, focus, uni in SECTORS:
        cs = []
        s = ss.get(sym) or {}
        q = quotes.get(sym) or {}
        iv30 = q.get("iv30")
        qday = stamp_day(q.get("last_trade_time") or q.get("timestamp"))
        iv_sc, iv_note = None, "proxy percentile; switches to own IV history later"
        if iv30 and s.get("rv30_hist") is not None and len(s["rv30_hist"]) > 60:
            if fresh_for(qday, asof):
                iv_sc = 100 - pct_rank(s["rv30_hist"].iloc[-LOOKBACK:], float(iv30))
            else:
                notes.append(f"{sym}: Cboe IV30 quote stale ({qday}); IV dropped")
                iv_note = "Cboe quote not current"
        cs.append(comp("iv", wsct["iv"], iv_sc, r1(float(iv30)) if iv30 else "", "% ann.", iv_note))
        bsc, bval, bnote = breadth(stocks, members.get(uni, []), asof)
        cs.append(comp("breadth", wsct["breadth"], bsc, bval, note=bnote))
        cs += trend_dd_rv(sym, {k: wsct[k] for k in ("rv", "dd", "trend")})
        o = opt.get(sym, (None, "", "put/call unavailable"))
        cs.append(comp("opt", wsct["opt"], o[0], o[1], note=o[2]))
        cs.sort(key=lambda c: -c["weight"])
        ctx = dict(s.get("ctx") or {})
        if ctx.get("ret20") is not None and spy20 is not None:
            ctx["rs20_vs_spy"] = r1(ctx["ret20"] - spy20, 2)
        ctx["iv30"] = r1(float(iv30), 3) if iv30 else None
        ctx["rv20"] = s.get("rv20")
        gauges[gid] = gauge(gid, name, sym, cs, ctx, nq_focus=focus)

    # --- NQ blend
    blend, wsum, acc = [], 0.0, 0.0
    for gid, w in W["nq_blend"].items():
        g = gauges[gid]
        blend.append({"id": gid, "name": g["name"], "weight": w, "score": g["score"]})
        if g["score"] is not None:
            wsum += w
            acc += g["score"] * w
    cov = int(round(100 * wsum / sum(W["nq_blend"].values())))
    nq_score = acc / wsum if wsum and cov >= MIN_COVERAGE else None
    nq = {"score": r1(nq_score), "label": label_for(nq_score), "coverage": cov, "confidence": confidence(cov, nq_score), "blend": blend}

    ev = evidence(vxn, qqq10, asof)
    meaning = what_it_means(nq, gauges, ev, vxn_pct, spread_now)

    nxt = cal_next(asof)
    valid_until = datetime.combine(nxt, time(19, 30), cal.NY)
    live_gauges = sum(1 for g in gauges.values() if g["score"] is not None)
    status = "ok" if nq_score is not None and live_gauges >= 10 else ("partial" if nq_score is not None else "no_data")
    srcs = fetch_stats or {}
    def src(name, url, used, key):
        f = srcs.get(key, [0, 0])
        return {"name": name, "url": url, "used_for": used, "fetched": f[0], "failed": f[1]}
    return {
        "generated_at_et": now.astimezone(cal.NY).strftime("%Y-%m-%d %H:%M ET"),
        "generated_epoch": int(now.timestamp()),
        "valid_until_epoch": int(valid_until.timestamp()),
        "valid_until_et": f"{valid_until.strftime('%a %b')} {valid_until.day} 19:30 ET",
        "as_of_session": asof.isoformat(),
        "as_of_label": f"close of {asof.strftime('%a %b')} {asof.day} (ET)",
        "scale": "0 = extreme fear, 100 = extreme greed",
        "data_status": status,
        "data_notes": notes,
        "is_example_data": False,
        "nq": nq,
        "what_it_means": meaning,
        "gauges": gauges,
        "order": ORDER,
        "evidence": ev,
        "sources": [
            src("Yahoo daily bars", "query1.finance.yahoo.com/v8/finance/chart", "ETF price history (SPY, QQQ, sector ETFs)", "yahoo"),
            {"name": "Internals price cache (Massive grouped daily)", "url": "tofc-internals data/cache",
             "used_for": "stock closes for breadth", "fetched": int(stocks.shape[1]) if stocks is not None else 0, "failed": 0},
            src("Cboe volatility index history", "cdn.cboe.com/api/global/delayed_quotes/charts/historical/",
                "VIX, VXN, VVIX, VIX9D, VIX3M, SKEW", "cboe_hist"),
            src("Cboe delayed quotes (IV30)", "cdn.cboe.com/api/global/delayed_quotes/quotes/", "IV30 per ETF", "cboe_quote"),
            src("Cboe delayed option chains", "cdn.cboe.com/api/global/delayed_quotes/options/",
                "put/call volume and 25-delta put-call IV skew per ETF", "cboe_chain"),
        ],
        "update_schedule_et": ["Overnight and 07:00 pre-market (scores the prior close; Cboe refreshes its end-of-day files overnight)",
                               "Runs automatically every weekday (GitHub Actions, with the Internals job)",
                               "Never during the session: scores are close-based"],
        "rules": RULES,
    }


def s_last(s: pd.Series) -> str:
    return s.index[-1].isoformat() if len(s) else "none"


def what_it_means(nq, gauges, ev, vxn_pct, spread) -> list[str]:
    out = []
    if nq["score"] is None:
        return ["Too few live inputs today: the NQ blend shows no reading rather than a guess.",
                "This is context for sizing and expectations. It does not change the TOFC trading-day rules or the daily alert."]
    out.append(f"NQ blend reads {nq['score']:.0f} ({(nq['label'] or '').lower()}).")
    n = gauges["nasdaq100"]["context"]
    b = bucket_for(ev, vxn_pct)
    if b and n.get("vxn") is not None and ev:
        out.append(f"VXN is {n['vxn']:.1f}, higher than {vxn_pct:.0f}% of the past year. In the last "
                   f"{max(1, round((ev['n_days'] + LOOKBACK) / 252))} years, days with VXN in that zone were followed by a QQQ next-day range of "
                   f"{b['next_day_range_pct']:.1f}% on average, against {ev['overall']['next_day_range_pct']:.1f}% for all days "
                   f"(n={b['n']}). Expect the size of the day, not its direction, to follow the fear reading.")
    focus = [gauges[g] for g in ("tech", "semis", "comm", "disc") if gauges[g]["score"] is not None]
    if len(focus) >= 2:
        lo = min(focus, key=lambda g: g["score"])
        hi = max(focus, key=lambda g: g["score"])
        out.append(f"Among NQ drivers, {lo['name']} is the most fearful ({lo['score']:.0f}) and {hi['name']} the calmest ({hi['score']:.0f}).")
    if spread is not None:
        if spread > 2:
            rot = "offensive sectors are leading defensives"
        elif spread < -2:
            rot = "defensive sectors are leading, a risk-off rotation"
        else:
            rot = "offensive and defensive sectors are in balance"
        out.append(f"Rotation: {rot} (offensive vs defensive 20d spread {spread:.1f}%).")
    out.append("This is context for sizing and expectations. It does not change the TOFC trading-day rules or the daily alert.")
    return out


# ------------------------------------------------------------------ run

def stock_universes(constituents_dir: Path, today: date) -> dict[str, list[str]]:
    from .constituents import load_universes, NDX_LABEL
    u = load_universes(constituents_dir, today)
    m = {k: v for k, v in u.members.items()}
    sp = sorted({t for k, v in m.items() if k != NDX_LABEL for t in v})
    allt = set(sp) | set(m.get(NDX_LABEL, []))
    out = {"sp500": sp, "ndx": m.get(NDX_LABEL, []), "semis": [t for t in SEMIS if t in allt]}
    out.update({k: v for k, v in m.items() if k != NDX_LABEL})
    return out


def stock_closes(tickers: list[str], start: date, end: date, cache_dir: Path) -> pd.DataFrame | None:
    try:
        from .providers import provider_from_env
        from .providers.cache import BarCache, CachedProvider
        p = CachedProvider(provider_from_env(), BarCache(cache_dir / "bars.sqlite"))
        df = p.daily_closes(tickers, start, end)
        df.index = [d if isinstance(d, date) else pd.Timestamp(d).date() for d in df.index]
        return df.sort_index()
    except Exception as e:
        log.warning("stock closes unavailable (%s: %s); breadth dropped", type(e).__name__, e)
        return None


def run(now: datetime | None = None, out_dir: Path = Path("output"), cache_dir: Path = Path("data/cache"),
        constituents_dir: Path = Path("data/constituents"), skip_stocks: bool = False,
        asof: date | None = None) -> tuple[dict, Path]:
    t0 = _time.time()
    now = (now or datetime.now(cal.NY)).astimezone(cal.NY)
    asof = asof or cal.latest_closed_session(now, close_buffer_min=20)
    log.info("scoring the close of %s", asof)
    f = Fetcher()
    etf_syms = ["SPY", "QQQ"] + [s[2] for s in SECTORS]
    with ThreadPoolExecutor(6) as ex:
        bars = dict(zip(etf_syms, ex.map(lambda s: f.yahoo_bars(s, "2y"), etf_syms)))
        vol = dict(zip(["VIX", "VXN", "VVIX", "VIX9D", "VIX3M", "SKEW"],
                       ex.map(f.cboe_hist, ["VIX", "VXN", "VVIX", "VIX9D", "VIX3M", "SKEW"])))
        qsyms = [s[2] for s in SECTORS]
        quotes = dict(zip(qsyms, ex.map(f.cboe_quote, qsyms)))
        csyms = ["QQQ"] + qsyms
        chains = dict(zip(csyms, ex.map(f.cboe_chain, csyms)))
    # Cboe updates some index history files (VIX, SKEW) later than others: fill the scored session
    # from the index's own delayed quote when its history is one session behind.
    for k, v in list(vol.items()):
        if v is not None and len(v) and v.index[-1] < asof:
            q = f.cboe_quote("_" + k) or {}
            qd = stamp_day(q.get("last_trade_time"))
            px = q.get("close") or q.get("current_price")
            if qd == asof and px:
                vol[k] = pd.concat([v, pd.Series({asof: float(px)})])
                log.info("vol %s: %s close %.2f taken from the Cboe quote", k, asof, float(px))
    # Yahoo often has no daily bar yet for the session that just closed: take that one bar from Cboe's delayed quote.
    for k, v in list(bars.items()):
        if v is not None and len(v) and v.index[-1] < asof:
            bars[k] = fill_last_bar(v, quotes.get(k) or f.cboe_quote(k), asof)
            if bars[k].index[-1] == asof:
                log.info("bars %s: %s taken from the Cboe quote", k, asof)
    for k, v in vol.items():
        log.info("vol %-6s last=%s n=%s", k, (v.index[-1] if v is not None and len(v) else None), (len(v) if v is not None else 0))
    for k, v in bars.items():
        log.info("bars %-5s last=%s", k, (v.index[-1] if v is not None and len(v) else None))
    qqq10 = f.yahoo_bars("QQQ", "10y")
    members, stocks = {}, None
    if not skip_stocks:
        try:
            members = stock_universes(constituents_dir, now.date())
            tick = sorted({t for v in members.values() for t in v})
            stocks = stock_closes(tick, asof - timedelta(days=140), asof, cache_dir)
        except Exception as e:
            log.warning("universes unavailable (%s); breadth dropped", e)
    doc = build(asof, now, {k: v for k, v in bars.items() if v is not None}, vol, quotes,
                {k: v for k, v in chains.items()}, stocks, members, qqq10, f.stats)
    doc["runtime_s"] = round(_time.time() - t0, 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "fear_latest.json"
    p.write_text(json.dumps(doc, separators=(",", ":"), allow_nan=False))
    (out_dir / f"fear_{asof.isoformat()}.json").write_text(p.read_text())
    return doc, p


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC Fear Meter")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--skip-stocks", action="store_true", help="no breadth (no price cache available)")
    ap.add_argument("--asof", help="re-score an earlier session (YYYY-MM-DD), for checks; never published")
    ap.add_argument("--compare", help="reference JSON to compare component scores with")
    a = ap.parse_args(argv)
    if a.asof:
        a.no_publish = True
    doc, p = run(out_dir=Path(os.environ.get("FEAR_OUTPUT_DIR") or "output"),
                 cache_dir=Path(os.environ.get("INTERNALS_CACHE_DIR") or "data/cache"),
                 constituents_dir=Path(os.environ.get("INTERNALS_CONSTITUENTS_DIR") or "data/constituents"),
                 skip_stocks=a.skip_stocks, asof=date.fromisoformat(a.asof) if a.asof else None)
    if a.compare and Path(a.compare).exists():
        ref = json.loads(Path(a.compare).read_text())
        for gid in ORDER:
            rc = {c["key"]: c["score"] for c in ref["gauges"][gid]["components"]}
            mc = {c["key"]: c["score"] for c in doc["gauges"][gid]["components"]}
            log.info("CMP %-10s gauge ref=%s mine=%s | %s", gid, ref["gauges"][gid]["score"], doc["gauges"][gid]["score"],
                     " ".join(f"{k}:{rc.get(k)}/{mc.get(k)}" for k in rc))
        log.info("CMP NQ ref=%s mine=%s", ref["nq"]["score"], doc["nq"]["score"])
    nq = doc["nq"]
    log.info("as_of=%s status=%s NQ=%s (%s) coverage=%s notes=%d", doc["as_of_session"], doc["data_status"],
             nq["score"], nq["label"], nq["coverage"], len(doc["data_notes"]))
    for gid in ORDER:
        g = doc["gauges"][gid]
        log.info("  %-10s %-5s score=%s cov=%s  %s", gid, g["etf"], g["score"], g["coverage"],
                 " ".join(f"{c['key']}={c['score']}" for c in g["components"]))
    if doc["nq"]["score"] is None:
        log.error("NQ blend has no score; not publishing (the dashboard keeps showing 'No data')")
        return 1
    if a.no_publish:
        return 0
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        log.error("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set")
        return 1
    from .publish import _upload

    class C:
        supabase_url, supabase_key, supabase_bucket = url, key, os.environ.get("SUPABASE_BUCKET") or "internals"
    dated = p.parent / f"fear_{doc['as_of_session']}.json"
    _upload(C, dated, dated.name, 86400)
    _upload(C, p, "fear_latest.json", 300)
    log.info("published fear_latest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
