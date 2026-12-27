"""Stock leaders map: one year of daily performance per stock (Nasdaq-100 and S&P 500), for the dashboard.

Runs after the daily Internals job and reads the same price cache, so it needs no extra price requests.
Only performance is published (first close of the window = 10000), never a price. Values are stored as
the first value followed by day-to-day steps, which keeps the file small.

Splits: the cache keeps each close as it was adjusted on the day it was fetched, so a later split shows as
a jump. Every jump that looks like a split is checked against the vendor's split list. Confirmed: the older
closes are adjusted. Not confirmed: it was a real move and stays. Could not check: the stock is left out.
Reused tickers: BNY and SPCX belonged to other securities before 2026. A very large jump on the day of a ticker
change or listing (or one no large company can make) means the older closes are another security: they are cut.

    python -m tofc_internals.leaders            # write output/leaders_latest.json and publish it
    python -m tofc_internals.leaders --no-publish
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from . import calendar as cal
from .constituents import BENCHMARKS, NDX_LABEL, SECTORS, _latest_snapshot, load_universes, normalize_ticker
from .job import Config, months_back, write_atomic
from .providers.cache import BarCache

log = logging.getLogger("tofc_leaders")

JUMP_UP, JUMP_DOWN = 1.40, 0.72      # a daily move beyond this is checked
MIN_TAPE = 0.90
CHECK_UP, CHECK_DOWN = 1.8, 0.55    # moves beyond this are also checked for a reused ticker
SURE_UP, SURE_DOWN = 4.0, 0.2       # and beyond this they are always another security


def jumps(s: pd.Series) -> list[tuple[date, float]]:
    """(day, close / previous close) of every move that is large enough to be a split."""
    s = s.dropna()
    r = s / s.shift(1)
    return [(d, float(v)) for d, v in r.items() if np.isfinite(v) and (v >= JUMP_UP or v <= JUMP_DOWN)]


def vendor_splits(ticker: str, since: date, key: str, http=requests) -> list[tuple[date, float]] | None:
    """[(execution date, factor for older closes)] or None when the vendor cannot be asked."""
    for attempt in range(4):
        try:
            r = http.get("https://api.massive.com/v3/reference/splits",
                         params={"ticker": ticker, "execution_date.gte": since.isoformat(), "limit": 50, "apiKey": key}, timeout=30)
        except requests.RequestException:
            return None
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code != 200:
            log.warning("split list for %s: HTTP %s", ticker, r.status_code)
            return None
        return [(date.fromisoformat(x["execution_date"]), float(x["split_from"]) / float(x["split_to"]))
                for x in r.json().get("results") or [] if x.get("split_to")]
    return None


def ticker_starts(ticker: str, key: str, http=requests) -> list[date]:
    """Days this ticker began to mean this company: listing date and ticker changes. Empty when unknown."""
    days = []
    for url, get in ((f"https://api.massive.com/v3/reference/tickers/{ticker}", lambda j: [j.get("results", {}).get("list_date")]),
                     (f"https://api.massive.com/vX/reference/tickers/{ticker}/events",
                      lambda j: [e.get("date") for e in j.get("results", {}).get("events") or [] if e.get("type") == "ticker_change"])):
        for attempt in range(4):
            try:
                r = http.get(url, params={"apiKey": key}, timeout=30)
            except requests.RequestException:
                break
            if r.status_code == 429:
                time.sleep(15 * (attempt + 1))
                continue
            if r.status_code == 200:
                days += [date.fromisoformat(d) for d in get(r.json()) if d]
            break
    return days


def fix_splits(closes: pd.DataFrame, ask, starts=lambda t: []) -> tuple[pd.DataFrame, list[str], list[str]]:
    """Adjusts confirmed splits and cuts closes of an earlier owner of the ticker.
    ask(ticker) -> list or None. Returns (closes, adjusted, dropped)."""
    out, adjusted, dropped = closes.copy(), [], []
    for t in closes.columns:
        J = jumps(closes[t])
        if not J:
            continue
        L = ask(t)
        if L is None:
            dropped.append(t)
            continue
        for d, ratio in J:
            # the jump sits on the first close fetched after the split, normally the execution date itself
            hit = next((f for ex, f in L if abs((d - ex).days) <= 5 and 0.75 <= ratio / f <= 1.33), None)
            if hit:
                out.loc[out.index < d, t] *= hit
                adjusted.append(t)
            elif ratio >= SURE_UP or ratio <= SURE_DOWN or (
                    (ratio >= CHECK_UP or ratio <= CHECK_DOWN) and any(abs((d - s).days) <= 5 for s in starts(t))):
                out.loc[out.index < d, t] = np.nan
                log.info("%s: closes before %s belong to an earlier owner of the ticker, cut", t, d)
    return out, sorted(set(adjusted)), sorted(set(dropped))


def pack(s: pd.Series) -> list[int] | None:
    """10000 = first close; first value, then steps. Gaps (halts) keep the last value."""
    s = s.ffill()
    if s.isna().any() or len(s) < 2 or not s.iloc[0] > 0:
        return None
    v = [int(round(x)) for x in 10000 * s / s.iloc[0]]
    return [v[0]] + [b - a for a, b in zip(v, v[1:])]


def build(closes: pd.DataFrame, ndx: list[str], sectors: dict[str, list[str]], names: dict[str, str], as_of: date) -> dict:
    labels = [s[0] for s in SECTORS]
    sec = {t: i for i, lab in enumerate(labels) for t in sectors.get(lab, [])}
    spx = sorted(sec)
    stocks = {}
    for t in sorted(set(ndx) | set(spx)):
        if t not in closes.columns:
            continue
        s = closes[t]
        first = s.first_valid_index()
        if first is None or pd.isna(s.iloc[-1]):
            continue
        k = int(closes.index.get_loc(first))           # listed during the year: starts later
        v = pack(s.iloc[k:])
        if v is None:
            continue
        stocks[t] = {"n": names.get(t, t), "s": sec.get(t, -1), **({"k": k} if k else {}), "v": v}
    return {"schema": 1, "kind": "tofc-leaders", "as_of": as_of.isoformat(), "generated_epoch": int(time.time()),
            "sessions": [d.isoformat() for d in closes.index], "sectors": labels,
            "groups": {"ndx": [t for t in ndx if t in stocks], "spx": [t for t in spx if t in stocks]},
            "bench": {b: pack(closes[b]) for b in BENCHMARKS}, "stocks": stocks,
            "units": "10000 = first close of the window, then steps", "note": "Daily closes, split-adjusted, dividends not included. Current index members."}


def check(doc: dict) -> None:
    n = len(doc["sessions"])
    if n < 200 or any(not v or len(v) != n for v in doc["bench"].values()):
        raise ValueError("incomplete window")
    if len(doc["groups"]["ndx"]) < 90 or len(doc["groups"]["spx"]) < 450:
        raise ValueError(f"too few stocks: {len(doc['groups']['ndx'])} / {len(doc['groups']['spx'])}")
    for t, s in doc["stocks"].items():
        if len(s["v"]) + s.get("k", 0) != n:
            raise ValueError(f"{t}: wrong length")
    if "close" in json.dumps({k: v for k, v in doc.items() if k not in ("note", "units")}):
        raise ValueError("raw price field in the file")


def run(cfg: Config, key: str | None) -> dict:
    now = cal.now_et()
    U = load_universes(cfg.constituents_dir, now.date())
    names: dict[str, str] = {}
    for prefix in ("ndx", "sp500"):
        snap = _latest_snapshot(cfg.constituents_dir, prefix)
        if snap is not None and "name" in snap[0].columns:
            names.update({normalize_ticker(t): str(n) for t, n in zip(snap[0]["ticker"], snap[0]["name"])})
    tickers = sorted(set(U.all_tickers()) | set(BENCHMARKS))
    end = cal.latest_closed_session(now)
    raw = BarCache(cfg.cache_dir / "bars.sqlite").load(cfg.provider, tickers, months_back(end, 12) - timedelta(days=4), end)
    raw = raw.reindex(index=[d for d in cal.sessions(months_back(end, 12), end)], columns=tickers).astype("float64")
    full = [d for d in raw.index if raw.loc[d].notna().mean() >= MIN_TAPE and raw.loc[d, BENCHMARKS].notna().all()]
    if not full:
        raise ValueError("no complete session in the price cache")
    as_of = full[-1]
    raw = raw.loc[[d for d in raw.index if full[0] <= d <= as_of]]
    since = raw.index[0]
    fixed, adj, drop = fix_splits(raw, lambda t: vendor_splits(t, since, key) if key else None,
                                  lambda t: ticker_starts(t, key) if key else [])
    log.info("splits adjusted: %s | left out, could not check: %s", ",".join(adj) or "none", ",".join(drop) or "none")
    return build(fixed.drop(columns=[t for t in drop if t not in BENCHMARKS]), U.members[NDX_LABEL],
                 {lab: U.members[lab] for lab, _, _ in SECTORS}, names, as_of)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC stock leaders export")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    cfg = Config.from_env()
    doc = run(cfg, os.environ.get("MASSIVE_API_KEY"))
    check(doc)
    p = cfg.output_dir / "leaders_latest.json"
    write_atomic(p, json.dumps(doc, separators=(",", ":"), allow_nan=False))
    log.info("as_of=%s ndx=%d spx=%d sessions=%d size=%dkB", doc["as_of"], len(doc["groups"]["ndx"]),
             len(doc["groups"]["spx"]), len(doc["sessions"]), p.stat().st_size // 1024)
    if a.no_publish:
        return 0
    if cfg.license_tier != "display":
        log.info("LICENSE_TIER is %s: not published", cfg.license_tier)
        return 0
    if not (cfg.supabase_url and cfg.supabase_key):
        log.error("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set")
        return 1
    from .publish import _upload
    _upload(cfg, p, "leaders_latest.json", 300)
    log.info("published leaders_latest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
