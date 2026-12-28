"""TOFC Daily Game Plan: today's options positioning for NQ, fully automated.

Runs every weekday at 06:30 ET (GitHub Actions). It reads the free delayed Cboe option
chains for NDX (incl. NDXP 0DTE) and QQQ, models dealer gamma, converts everything to NQ
points and publishes `today_latest.json` (+ a dated copy) to the public Supabase bucket.
The dashboard builds the day itself (status, windows, reasons) from its own status data
and only takes the levels from this file, so nothing has to be pasted by hand any more.

Model (the usual public "GEX" convention; context, not a signal):
  * dealer gamma: long calls, short puts -> call gamma +, put gamma -, in $ per 1% move
    (gamma x OI x 100 x S^2 x 0.01), options expiring within 45 days.
  * gamma flip: the NDX level where the summed gamma profile crosses zero (Black-Scholes
    gamma recomputed at each level with each option's own Cboe implied volatility).
  * walls: the strike with the most call gamma (call wall) and the most put gamma (put wall).
  * magnet: the 0DTE strike within 3% of price with the most open-interest notional (calls + puts).
QQQ strikes are mapped to NDX with the NDX/QQQ close ratio, NDX to NQ with the NQ/NDX ratio
(Yahoo daily closes of the prior session; a cost-of-carry estimate if Yahoo is unreachable).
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
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import requests

from . import calendar as cal

log = logging.getLogger("tofc_today")

CBOE = "https://cdn.cboe.com/api/global/delayed_quotes/options/{}.json"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=1d&range=10d"
UA = {"User-Agent": "Mozilla/5.0 (TOFC daily game plan; +https://theorderflowclub.com)"}
# Cboe's CDN refuses requests that do not look like the Cboe website's own page loads
CBOE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.cboe.com", "Referer": "https://www.cboe.com/",
}
SYM = re.compile(r"^(NDXP|NDX|QQQ)(\d{6})([CP])(\d{8})$")
MAX_DAYS = 45
MAGNET_BAND = 0.03     # magnet candidates: 0DTE strikes within 3% of price
BUCKET = 50.0          # NQ points: magnet / walls / flip are rounded to this
R = 0.04               # risk-free rate for the Black-Scholes gamma (small effect on gamma)
RUN_FROM = time(6, 25)  # ET: earliest time a run publishes (Cboe open interest is in by then)


# ------------------------------------------------------------------ data

@dataclass
class Chain:
    root: str            # "NDX" (NDX + NDXP) or "QQQ"
    spot: float          # underlying price in the file (pre-market = prior close)
    close: float | None  # prior close if given
    asof: str            # Cboe timestamp
    expiry: np.ndarray   # dates as datetime64[D]
    pm: np.ndarray       # bool: PM-settled (NDXP, QQQ) vs AM-settled (NDX)
    is_call: np.ndarray
    strike: np.ndarray
    oi: np.ndarray
    iv: np.ndarray


def _get(url: str, timeout: int = 60, headers: dict | None = None) -> dict:
    r = requests.get(url, headers=headers or UA, timeout=timeout)
    r.raise_for_status()
    return r.json()


def parse_chain(doc: dict, root: str) -> Chain:
    d = doc.get("data") or doc
    rows = d.get("options") or []
    exp, pm, call, k, oi, iv = [], [], [], [], [], []
    for o in rows:
        m = SYM.match(str(o.get("option", "")).replace(" ", ""))
        if not m:
            continue
        n = float(o.get("open_interest") or 0)
        if n <= 0:
            continue
        r_, ymd, cp, kk = m.groups()
        exp.append(f"20{ymd[:2]}-{ymd[2:4]}-{ymd[4:]}")
        pm.append(r_ != "NDX")
        call.append(cp == "C")
        k.append(int(kk) / 1000.0)
        oi.append(n)
        v = float(o.get("iv") or 0)
        iv.append(v if v > 0.01 else np.nan)
    spot = float(d.get("current_price") or d.get("close") or 0)
    close = d.get("prev_day_close") or d.get("close")
    a = np.array(iv, dtype=float)
    if np.isnan(a).all():
        a[:] = 0.2
    else:
        a[np.isnan(a)] = np.nanmedian(a)
    return Chain(root, spot, float(close) if close else None, str(doc.get("timestamp") or d.get("last_trade_time") or ""),
                 np.array(exp, dtype="datetime64[D]"), np.array(pm, dtype=bool), np.array(call, dtype=bool),
                 np.array(k, dtype=float), np.array(oi, dtype=float), a)


def yahoo_prev_close(symbol: str, before: date) -> tuple[float | None, float | None]:
    """(close of the last session before `before`, latest price) from Yahoo's chart API."""
    try:
        j = _get(YAHOO.format(symbol), 30)["chart"]["result"][0]
        ts = j.get("timestamp") or []
        closes = j["indicators"]["quote"][0]["close"]
        prev = None
        for t, c in zip(ts, closes):
            if c is None:
                continue
            if datetime.fromtimestamp(t, cal.NY).date() < before:
                prev = float(c)
        last = j.get("meta", {}).get("regularMarketPrice")
        return prev, float(last) if last else None
    except Exception as e:  # network or format change: fall back to the carry estimate
        log.warning("Yahoo %s unavailable: %s", symbol, e)
        return None, None


# ------------------------------------------------------------------ calendar

def third_friday(y: int, m: int) -> date:
    d = date(y, m, 15)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def nq_contract(d: date) -> tuple[str, date]:
    """Front NQ contract on `d` (rolls 8 days before the quarterly expiry) and its expiry."""
    codes = {3: "H", 6: "M", 9: "U", 12: "Z"}
    y = d.year
    for m in (3, 6, 9, 12, 15):
        yy, mm = (y + 1, 3) if m == 15 else (y, m)
        ex = third_friday(yy, mm)
        if d <= ex - timedelta(days=8):
            return f"NQ{codes[mm]}{str(yy)[-2:]}", ex
    raise ValueError(d)


RATIO_TOLERANCE = 0.006


def close_ratio(fut: float | None, index: float | None, target: date, label: str = "closes", dividend: float = 0.007):
    """Futures / index from two closes, checked against the cost of carry.

    The futures close at 17:00 ET, the index at 16:00. A late move, or a contract change in the free data, can put the
    two more than 1% apart: on 23 Dec 2026 that moved every NQ level by about 375 points. A ratio that is too far
    from the carry is not used."""
    _, ex = nq_contract(target)
    carry = math.exp((R - dividend) * max((ex - target).days, 0) / 365.0)
    if fut and index and abs(fut / index - carry) <= RATIO_TOLERANCE:
        return fut / index, label
    return carry, "cost of carry estimate"


# ------------------------------------------------------------------ model

def _norm_pdf(x):
    return np.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def years_to_expiry(now: datetime, exp: np.ndarray, pm: np.ndarray) -> np.ndarray:
    base = np.datetime64(now.astimezone(cal.NY).replace(tzinfo=None), "m")
    close = exp.astype("datetime64[m]") + np.where(pm, 16 * 60, 9 * 60 + 30).astype("timedelta64[m]")
    mins = (close - base).astype(float)
    return np.maximum(mins, 30.0) / (365.0 * 24 * 60)


def bs_gamma(S, K, T, sig):
    st = sig * np.sqrt(T)
    d1 = (np.log(S / K) + (R + 0.5 * sig * sig) * T) / st
    return _norm_pdf(d1) / (S * st)


def rnd(x: float | None, step: float = BUCKET) -> int | None:
    return None if x is None or not np.isfinite(x) else int(round(x / step) * step)


def model(ndx: Chain, qqq: Chain | None, target: date, now: datetime, k_q: float | None) -> dict:
    """All levels in NDX points (converted to NQ by the caller)."""
    tgt = np.datetime64(target, "D")
    lim = tgt + np.timedelta64(MAX_DAYS, "D")
    parts = []
    for ch, scale in ((ndx, 1.0), (qqq, k_q)):
        if ch is None or not scale:
            continue
        live = ch.expiry >= tgt
        parts.append(dict(ch=ch, scale=scale, live=live, near=live & (ch.expiry <= lim)))

    S0 = ndx.spot
    # ---- gamma exposure per strike at today's spot ($ per 1% move), NDX-equivalent strikes
    strikes, gex_c, gex_p, prof_terms = [], [], [], []
    for p in parts:
        ch, sc, m = p["ch"], p["scale"], p["near"]
        S = S0 / sc                                   # underlying price of this chain
        T = years_to_expiry(now, ch.expiry[m], ch.pm[m])
        g = bs_gamma(S, ch.strike[m], T, ch.iv[m])
        dollars = g * ch.oi[m] * 100 * S * S * 0.01
        sign = np.where(ch.is_call[m], 1.0, -1.0)
        strikes.append(ch.strike[m] * sc)
        gex_c.append(np.where(ch.is_call[m], dollars, 0.0))
        gex_p.append(np.where(ch.is_call[m], 0.0, dollars))
        prof_terms.append((ch.strike[m], T, ch.iv[m], ch.oi[m] * sign, sc))
    K = np.concatenate(strikes)
    GC, GP = np.concatenate(gex_c), np.concatenate(gex_p)
    net_spot = float(GC.sum() - GP.sum())

    def by_bucket(vals):
        b = np.round(K / (BUCKET / 1.0)) * BUCKET
        u, inv = np.unique(b, return_inverse=True)
        return u, np.bincount(inv, weights=vals)

    u, cw = by_bucket(GC)
    call_wall = float(u[np.argmax(cw)]) if cw.size and cw.max() > 0 else None
    u, pw = by_bucket(GP)
    put_wall = float(u[np.argmax(pw)]) if pw.size and pw.max() > 0 else None

    # ---- gamma profile and the flip (zero crossing closest to spot)
    grid = np.linspace(S0 * 0.9, S0 * 1.1, 241)
    prof = np.zeros_like(grid)
    for (k, T, iv, w, sc) in prof_terms:
        for i, X in enumerate(grid):
            S = X / sc
            prof[i] += float((bs_gamma(S, k, T, iv) * w * 100 * S * S * 0.01).sum())
    flip = None
    sgn = np.sign(prof)
    cross = np.where(sgn[:-1] * sgn[1:] < 0)[0]
    if cross.size:
        cands = []
        for i in cross:
            x0, x1, y0, y1 = grid[i], grid[i + 1], prof[i], prof[i + 1]
            cands.append(x0 - y0 * (x1 - x0) / (y1 - y0))
        flip = float(min(cands, key=lambda x: abs(x - S0)))

    # ---- 0DTE magnet and what expires today (notional = OI x 100 x underlying price)
    mag_k, mag_c, mag_p, exp_today, total = [], [], [], 0.0, 0.0
    for p in parts:
        ch, sc, live = p["ch"], p["scale"], p["live"]
        S = S0 / sc
        notional = ch.oi * 100 * S
        total += float(notional[live].sum())
        z = live & (ch.expiry == tgt)
        exp_today += float(notional[z].sum())
        z = z & (np.abs(ch.strike * sc / S0 - 1) <= MAGNET_BAND)   # a magnet only pulls near price
        mag_k.append(ch.strike[z] * sc)
        mag_c.append(np.where(ch.is_call[z], notional[z], 0.0))
        mag_p.append(np.where(ch.is_call[z], 0.0, notional[z]))
    MK = np.concatenate(mag_k) if mag_k else np.array([])
    magnet = magnet_usd = side = None
    if MK.size:
        b = np.round(MK / BUCKET) * BUCKET
        u, inv = np.unique(b, return_inverse=True)
        c = np.bincount(inv, weights=np.concatenate(mag_c))
        pp = np.bincount(inv, weights=np.concatenate(mag_p))
        i = int(np.argmax(c + pp))
        magnet, magnet_usd = float(u[i]), float(c[i] + pp[i])
        side = "calls" if c[i] >= pp[i] else "puts"

    return dict(spot=S0, net_gex=net_spot, regime="positive" if net_spot >= 0 else "negative",
                flip=flip, call_wall=call_wall, put_wall=put_wall, magnet=magnet, magnet_usd=magnet_usd,
                magnet_side=side, expiring_usd=exp_today, expiring_pct=(100 * exp_today / total) if total else None)


# ------------------------------------------------------------------ output

def usd(x: float | None) -> str:
    if not x:
        return "$0"
    return f"${x / 1e9:.1f}bn" if x >= 1e9 else f"${x / 1e6:.0f}mn"


def build(target: date, now: datetime, m: dict, ratio: float, nq_ref: float, contract: str, ratio_src: str,
          oi_asof: date, cboe_asof: str) -> dict:
    q = lambda v: rnd(v * ratio) if v is not None else None
    magnet, flip, cw, pw = q(m["magnet"]), q(m["flip"]), q(m["call_wall"]), q(m["put_wall"])
    ref = int(round(nq_ref))
    tf = third_friday(target.year, target.month)
    monthly = target == tf
    quarterly = monthly and target.month in (3, 6, 9, 12)
    lv = {
        "nq_contract": contract, "nq_ref": ref, "ratio": round(ratio, 5), "ratio_source": ratio_src,
        "magnet_nq": magnet, "magnet_dist_pts": (magnet - ref) if magnet else None,
        "magnet_usd": round(m["magnet_usd"] or 0, 2), "magnet_usd_fmt": usd(m["magnet_usd"]),
        "magnet_side": m["magnet_side"], "regime": m["regime"], "flip_nq": flip,
        "call_wall_nq": cw, "put_wall_nq": pw, "monthly_opex": monthly, "quarterly": quarterly,
        "expiring_usd_fmt": usd(m["expiring_usd"]),
        "expiring_pct": round(m["expiring_pct"], 1) if m["expiring_pct"] is not None else None,
        "oi_asof": oi_asof.isoformat(), "cboe_timestamp": cboe_asof, "built_at": now.isoformat(timespec="seconds"),
        "demo": False,
    }
    lines = []
    if magnet:
        d = magnet - ref
        lines.append(f"Biggest 0DTE strike: NQ ~{magnet:,}, {abs(d):,} pts {'above' if d >= 0 else 'below'} NQ. "
                     f"{lv['magnet_usd_fmt']} of open interest, mostly {m['magnet_side']}.")
    if flip:
        d = flip - ref
        lines.append(f"Net dealer gamma: {m['regime']}. Flip ~{flip:,}, {abs(d):,} pts {'above' if d >= 0 else 'below'} price.")
    else:
        lines.append(f"Net dealer gamma: {m['regime']}. No flip within 10% of price.")
    if cw and pw:
        lines.append(f"Walls: call ~{cw:,} often caps rallies, put ~{pw:,} often holds dips.")
    lines.append("Negative gamma: hedging chases price, so breaks of the walls can extend." if m["regime"] == "negative"
                 else "Positive gamma: hedging leans against moves, so ranges and mean reversion are more likely.")
    if monthly:
        lines.append(f"{'Quarterly' if quarterly else 'Monthly'} OpEx: {lv['expiring_usd_fmt']} expires today "
                     f"({lv['expiring_pct']}% of all NDX + QQQ open interest).")
    return {
        "schema": 1, "kind": "tofc-today-levels", "date": target.isoformat(), "example": False,
        "generated_at": now.isoformat(timespec="minutes"),
        "positioning": {
            "event": "Monthly OpEx" if monthly else "No event premium",
            "lines": lines,
            "takeaway": "Magnet and walls are context. The open confirms the regime before we trust them.",
            "footer": [f"CBOE OPEN INTEREST AS OF {oi_asof.strftime('%a %b %-d').upper()} CLOSE",
                       f"NQ/NDX {ratio:.4f} ({contract}). MODELLED, NOT A SIGNAL."],
            "levels": lv,
        },
    }


def quote_day(cboe_ts: str, fallback: date) -> date:
    """The session the Cboe file belongs to. Cboe refreshes open interest early each session morning
    (it then reflects the previous close); a file stamped at night or on a weekend still belongs to the
    last session before it."""
    try:
        ts = datetime.strptime(cboe_ts[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return fallback
    d = ts.date()
    if cal.is_session(d) and ts.time() >= time(5, 0):
        return d
    d -= timedelta(days=1)
    while not cal.is_session(d):
        d -= timedelta(days=1)
    return d


def merge_history(prev: dict | None, new: dict, keep: int = 10) -> list[dict]:
    hist = [h for h in (prev or {}).get("history", []) if h.get("date") != new["date"]]
    if prev and prev.get("date") and prev.get("date") != new["date"] and not prev.get("example"):
        L = (prev.get("positioning") or {}).get("levels") or {}
        hist.append({"date": prev["date"], "levels": {k: L.get(k) for k in ("magnet_nq", "flip_nq", "call_wall_nq", "put_wall_nq", "regime", "nq_ref")}})
    hist.sort(key=lambda h: h["date"])
    return hist[-keep:]


# ------------------------------------------------------------------ main

def seconds_to_start(now: datetime) -> float:
    """How long an early scheduled run waits for RUN_FROM (0 = go on now, also when there is no session)."""
    now = now.astimezone(cal.NY)
    if not cal.is_session(now.date()) or now.time() >= RUN_FROM:
        return 0.0
    return min((datetime.combine(now.date(), RUN_FROM, tzinfo=cal.NY) - now).total_seconds(), 5.5 * 3600)


def run(now: datetime | None = None, force: bool = False, out_dir: Path = Path("output"),
        published: Path | None = None) -> dict | None:
    now = (now or cal.now_et()).astimezone(cal.NY)
    target = now.date()
    if not cal.is_session(target) and not force:
        log.info("%s is not a NYSE session: nothing to publish", target)
        return None
    if now.time() < RUN_FROM and not force:
        log.info("before %s ET: Cboe open interest may not be in yet", RUN_FROM)
        return None
    prev_sess = cal.previous_session(target)

    ndx = parse_chain(_get(CBOE.format("_NDX"), 90, CBOE_HEADERS), "NDX")
    try:
        qqq = parse_chain(_get(CBOE.format("QQQ"), 90, CBOE_HEADERS), "QQQ")
    except Exception as e:
        log.warning("QQQ chain unavailable, NDX only: %s", e)
        qqq = None
    if not ndx.spot or ndx.oi.size < 100:
        raise RuntimeError("NDX chain looks empty")

    qd = quote_day(ndx.asof, target)
    if qd < target and not force:
        raise RuntimeError(f"Cboe file is still from {qd} ({ndx.asof}); not publishing it as {target}. A later run retries.")
    oi_asof = cal.previous_session(qd)
    contract, _ = nq_contract(target)
    nq_prev, nq_last = yahoo_prev_close("NQ=F", target)
    ndx_prev, _ = yahoo_prev_close("^NDX", target)
    q_prev, _ = yahoo_prev_close("QQQ", target)
    ratio, src = close_ratio(nq_prev, ndx_prev, target, f"NQ/NDX closes {prev_sess}")
    k_q = None
    if qqq is not None:
        nd = ndx_prev or ndx.close or ndx.spot
        qq = q_prev or qqq.close or qqq.spot
        k_q = nd / qq if nd and qq else None
    m = model(ndx, qqq, target, now, k_q)
    nq_ref = nq_last or (ndx.spot * ratio)
    doc = build(target, now, m, ratio, nq_ref, contract, src, oi_asof, ndx.asof)

    prev = None
    if published and published.exists():
        try:
            prev = json.loads(published.read_text())
        except Exception:
            prev = None
    if prev and not force and prev.get("date") == doc["date"] and \
            ((prev.get("positioning") or {}).get("levels") or {}).get("cboe_timestamp") == ndx.asof:
        log.info("today_latest.json for %s already published from this Cboe file (%s): nothing to do", target, ndx.asof)
        return None
    doc["history"] = merge_history(prev, doc)

    out_dir.mkdir(parents=True, exist_ok=True)
    latest = out_dir / "today_latest.json"
    dated = out_dir / f"today_{target.isoformat()}.json"
    for p in (latest, dated):
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    log.info("built %s: magnet %s, flip %s, walls %s / %s (%s gamma)", target, doc["positioning"]["levels"]["magnet_nq"],
             doc["positioning"]["levels"]["flip_nq"], doc["positioning"]["levels"]["call_wall_nq"],
             doc["positioning"]["levels"]["put_wall_nq"], m["regime"])
    return doc


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC daily game plan levels")
    ap.add_argument("--force", action="store_true", help="build even outside a session / before 06:25 ET")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--wait", action="store_true", help="started before 06:25 ET on a session: wait for it")
    a = ap.parse_args(argv)
    if a.wait and not a.force:
        s = seconds_to_start(cal.now_et())
        if s:
            log.info("early start: waiting %d minutes for %s ET", s // 60, RUN_FROM)
            _time.sleep(s)
    out = Path(os.environ.get("TODAY_OUTPUT_DIR") or "output")
    doc = run(force=a.force, out_dir=out, published=out / "today_published.json")
    if doc is None:
        return 0
    if a.no_publish:
        return 0
    from .publish import _upload
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        log.error("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set")
        return 1

    class C:  # minimal config for publish._upload
        supabase_url, supabase_key, supabase_bucket = url, key, os.environ.get("SUPABASE_BUCKET") or "internals"
    _upload(C, out / f"today_{doc['date']}.json", f"today_{doc['date']}.json", 86400)
    _upload(C, out / "today_latest.json", "today_latest.json", 120)
    log.info("published today_latest.json for %s", doc["date"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
