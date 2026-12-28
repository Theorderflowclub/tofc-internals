"""TOFC Gamma Map: dealer exposure by strike, recorded through the session, for NQ and ES.

Every few minutes during the NYSE session this reads the free 15-minute-delayed Cboe option chains
  NQ  <- NDX (incl. NDXP) + QQQ        ES  <- SPX (incl. SPXW) + SPY
models dealer gamma (GEX) and vanna (VEX) per strike, converts the strikes to futures points and
appends one snapshot to the day's file. The day's 5-minute futures bars (Yahoo) go in the same file,
so the dashboard can draw the heatmap behind the candles and replay the day without look-ahead:
each snapshot carries the time it was fetched (`t`), which is the earliest time anyone could have seen it.

Model (the usual public "GEX" convention; context, not a signal):
  * dealers long calls, short puts: call exposure +, put exposure -;
  * GEX = gamma x OI x 100 x S  ($ of hedging per 1-point move of the underlying, the Heatseeker-style unit);  VEX = vanna x OI x 100 x S x 1 vol point;
  * Black-Scholes with each option's own Cboe implied volatility;
  * three expiry groups: 0DTE, this week (<= 7 days), all (<= 45 days).
Values are stored in $ thousands (rounded), strikes in futures points on a fixed step.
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
from .today import CBOE, CBOE_HEADERS, UA, _get, yahoo_prev_close, nq_contract, close_ratio, _norm_pdf, R

log = logging.getLogger("tofc_gmap")

SYM = re.compile(r"^(SPXW|SPX|SPY|NDXP|NDX|QQQ|IWM)(\d{6})([CP])(\d{8})$")
YAHOO_BARS = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=5m&range=2d&includePrePost=true"
FAMILIES = {
    # key: (index chain file, index roots, ETF chain file, futures, index ticker, step in futures points, AM-settled root)
    "NQ": dict(index="_NDX", etf="QQQ", fut="NQ=F", idx="^NDX", step=25.0, am="NDX", band=0.035),
    "ES": dict(index="_SPX", etf="SPY", fut="ES=F", idx="^GSPC", step=5.0, am="SPX", band=0.035),
}
GROUPS = (("d0", 0), ("wk", 7), ("all", 45))
SESSION_FROM, SESSION_TO = time(9, 31), time(16, 16)


@dataclass
class Chain:
    spot: float
    asof: str
    expiry: np.ndarray
    pm: np.ndarray
    is_call: np.ndarray
    strike: np.ndarray
    oi: np.ndarray
    iv: np.ndarray


def parse(doc: dict, am_root: str) -> Chain:
    d = doc.get("data") or doc
    exp, pm, call, k, oi, iv = [], [], [], [], [], []
    for o in d.get("options") or []:
        m = SYM.match(str(o.get("option", "")).replace(" ", ""))
        if not m:
            continue
        n = float(o.get("open_interest") or 0)
        if n <= 0:
            continue
        root, ymd, cp, kk = m.groups()
        exp.append(f"20{ymd[:2]}-{ymd[2:4]}-{ymd[4:]}")
        pm.append(root != am_root)
        call.append(cp == "C")
        k.append(int(kk) / 1000.0)
        oi.append(n)
        v = float(o.get("iv") or 0)
        iv.append(v if v > 0.01 else np.nan)
    a = np.array(iv, dtype=float)
    if a.size:
        a[np.isnan(a)] = np.nanmedian(a) if not np.isnan(a).all() else 0.2
    spot = float(d.get("current_price") or d.get("close") or 0)
    return Chain(spot, str(doc.get("timestamp") or ""), np.array(exp, dtype="datetime64[D]"), np.array(pm, dtype=bool),
                 np.array(call, dtype=bool), np.array(k, dtype=float), np.array(oi, dtype=float), a)


def _years(now: datetime, exp: np.ndarray, pm: np.ndarray) -> np.ndarray:
    base = np.datetime64(now.astimezone(cal.NY).replace(tzinfo=None), "m")
    close = exp.astype("datetime64[m]") + np.where(pm, 16 * 60, 9 * 60 + 30).astype("timedelta64[m]")
    return np.maximum((close - base).astype(float), 15.0) / (365.0 * 24 * 60)


def greeks(S, K, T, sig):
    st = sig * np.sqrt(T)
    d1 = (np.log(S / K) + (R + 0.5 * sig * sig) * T) / st
    d2 = d1 - st
    pdf = _norm_pdf(d1)
    gamma = pdf / (S * st)
    vanna = -pdf * d2 / sig          # d delta / d vol (per 1.00 of vol)
    return gamma, vanna


def exposures(parts, target: date, now: datetime, ratio: float, ref: float, step: float, band: float):
    """parts: [(chain, scale_to_index)]. Returns grid bottom, number of rows and the per-group arrays ($K)."""
    lo = math.floor(ref * (1 - band) / step) * step
    hi = math.ceil(ref * (1 + band) / step) * step
    n = int(round((hi - lo) / step)) + 1
    out = {g: {"gex": np.zeros(n), "vex": np.zeros(n)} for g, _ in GROUPS}
    calls = np.zeros(n)
    puts = np.zeros(n)
    tgt = np.datetime64(target, "D")
    prof_terms = []
    for ch, sc in parts:
        if ch is None or not sc:
            continue
        S = ch.spot
        live = ch.expiry >= tgt
        if not live.any():
            continue
        days = (ch.expiry - tgt).astype(int)
        fut = ch.strike * sc * ratio
        row = np.round((fut - lo) / step).astype(int)
        inside = live & (row >= 0) & (row < n) & (days <= 45)
        T = _years(now, ch.expiry, ch.pm)
        g, va = greeks(S, ch.strike, T, ch.iv)
        sign = np.where(ch.is_call, 1.0, -1.0)
        gex = g * ch.oi * 100 * S * sign / 1000.0 / (sc * ratio)   # $ per 1-point move of the board's own price (futures or ticker)
        vex = va * ch.oi * 100 * S * 0.01 * sign / 1000.0
        for gname, lim in GROUPS:
            m = inside & (days <= lim)
            np.add.at(out[gname]["gex"], row[m], gex[m])
            np.add.at(out[gname]["vex"], row[m], vex[m])
        m = inside
        np.add.at(calls, row[m & ch.is_call], gex[m & ch.is_call])
        np.add.at(puts, row[m & ~ch.is_call], -gex[m & ~ch.is_call])
        near = live & (days <= 45)
        prof_terms.append((ch.strike[near], T[near], ch.iv[near], ch.oi[near] * sign[near], sc, S))
    return lo, n, out, calls, puts, prof_terms


BOARD_MAX_EXP = 12          # columns kept per ticker (nearest expirations first)
BOARD_BAND = 0.06           # rows: strikes within +-6% of price
NATIVE = {"SPX": ("_SPX", "SPX", 5.0), "NDX": ("_NDX", "NDX", 10.0), "SPY": ("SPY", "", 1.0), "QQQ": ("QQQ", "", 1.0), "IWM": ("IWM", "", 1.0)}


def board(parts, target: date, now: datetime, ratio: float, ref: float, step: float) -> dict | None:
    """Strike x expiration board ($K): rows = strikes on `step` within +-6% of `ref`, columns = nearest expirations.
    parts: [(chain, scale)]; strikes are mapped with strike * scale * ratio (1, 1 for a ticker's own strikes)."""
    tgt = np.datetime64(target, "D")
    exps = sorted({e for ch, sc in parts if ch is not None and sc for e in ch.expiry[ch.expiry >= tgt].tolist()})[:BOARD_MAX_EXP]
    if not exps:
        return None
    lo = math.floor(ref * (1 - BOARD_BAND) / step) * step
    n = int(round((math.ceil(ref * (1 + BOARD_BAND) / step) * step - lo) / step)) + 1
    G = np.zeros((n, len(exps)))
    Vx = np.zeros((n, len(exps)))
    has = np.zeros(n, dtype=bool)
    col = {np.datetime64(e, "D"): j for j, e in enumerate(exps)}
    for ch, sc in parts:
        if ch is None or not sc:
            continue
        S = ch.spot
        T = _years(now, ch.expiry, ch.pm)
        g, va = greeks(S, ch.strike, T, ch.iv)
        sign = np.where(ch.is_call, 1.0, -1.0)
        gex = g * ch.oi * 100 * S * sign / 1000.0 / (sc * ratio)   # $ per 1-point move of the board's own price (futures or ticker)
        vex = va * ch.oi * 100 * S * 0.01 * sign / 1000.0
        row = np.round((ch.strike * sc * ratio - lo) / step).astype(int)
        cj = np.array([col.get(e, -1) for e in ch.expiry], dtype=int)
        m = (row >= 0) & (row < n) & (cj >= 0)
        np.add.at(G, (row[m], cj[m]), gex[m])
        np.add.at(Vx, (row[m], cj[m]), vex[m])
        has[row[m]] = True
    keep = np.where(has)[0]
    return {"t": now.strftime("%H:%M"), "spot": round(ref, 2), "exp": [str(e) for e in exps],
            "k": [round(lo + i * step, 2) for i in keep],
            "g": [[int(round(x)) for x in G[i]] for i in keep],
            "v": [[int(round(x)) for x in Vx[i]] for i in keep]}


def wall(vals: np.ndarray, lo: float, step: float, ref: float, above: bool):
    """Call wall: the strongest call strike at or above price; put wall: the strongest put strike at or below."""
    px = lo + np.arange(vals.size) * step
    m = (px >= ref - step / 2) if above else (px <= ref + step / 2)
    if not m.any() or vals[m].max() <= 0:
        return None
    i = np.where(m)[0][int(np.argmax(vals[m]))]
    return float(lo + i * step)


def flip_level(prof_terms, ref_index: float, ratio: float):
    if not prof_terms:
        return None
    grid = np.linspace(ref_index * 0.94, ref_index * 1.06, 121)
    prof = np.zeros_like(grid)
    for (k, T, iv, w, sc, S0) in prof_terms:
        for i, X in enumerate(grid):
            S = X / sc
            g, _ = greeks(S, k, T, iv)
            prof[i] += float((g * w * 100 * S * S * 0.01).sum())
    sgn = np.sign(prof)
    cross = np.where(sgn[:-1] * sgn[1:] < 0)[0]
    if not cross.size:
        return None
    c = [grid[i] - prof[i] * (grid[i + 1] - grid[i]) / (prof[i + 1] - prof[i]) for i in cross]
    return float(min(c, key=lambda x: abs(x - ref_index))) * ratio


def yahoo_bars(symbol: str, target: date) -> list[list]:
    """5-minute bars of the target session (from 18:00 ET the evening before), [t, o, h, l, c, v];
    t = minutes after midnight ET of the target date (negative = the evening before)."""
    try:
        j = _get(YAHOO_BARS.format(symbol), 30)["chart"]["result"][0]
    except Exception as e:
        log.warning("Yahoo bars %s unavailable: %s", symbol, e)
        return []
    ts = j.get("timestamp") or []
    q = j["indicators"]["quote"][0]
    mid = datetime.combine(target, time(0), tzinfo=cal.NY)
    out = []
    for i, t in enumerate(ts):
        o, h, l, c, v = (q[k][i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        m = int((datetime.fromtimestamp(t, cal.NY) - mid).total_seconds() // 60)
        if -360 <= m <= 17 * 60:
            out.append([m, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v or 0)])
    return out


def snapshot(fam: str, target: date, now: datetime, ratios: dict, chains: dict | None = None,
             bars: list | None = None, seen: list | None = None) -> dict | None:
    F = FAMILIES[fam]
    try:
        doc = _get(CBOE.format(F["index"]), 120, CBOE_HEADERS)
        ix = parse(doc, F["am"])
    except Exception as e:
        log.warning("%s index chain unavailable: %s", fam, e)
        return None
    try:
        etf_doc = _get(CBOE.format(F["etf"]), 120, CBOE_HEADERS)
        etf = parse(etf_doc, "")
    except Exception as e:
        log.warning("%s ETF chain unavailable: %s", fam, e)
        etf = etf_doc = None
    if not ix.spot or ix.oi.size < 100:
        log.warning("%s index chain looks empty", fam)
        return None
    if chains is not None:
        chains[F["index"].lstrip("_")] = ix
        chains[F["etf"]] = etf
    ratio, k_etf = ratios[fam]
    live = live_ratio(bars or [], now, ix.spot)
    if seen is not None and live:
        seen.append(live)
    if live or seen:
        ratio = float(np.median(seen or [live]))       # the middle of today's readings, so the levels do not jitter
    if etf is not None and etf.spot and ix.spot:
        k_etf = ix.spot / etf.spot           # same delayed moment for both chains
    ref = ix.spot * ratio
    if chains is not None:
        from .chains import compact, close_time
        end = datetime.combine(target, close_time(target), cal.NY) - timedelta(minutes=1)
        at = min(now - timedelta(minutes=CBOE_DELAY), end)      # the moment these prices belong to
        try:
            if at.time() >= time(9, 31):
                chains["_net_" + fam] = ((doc, etf_doc), at, ratio, ix.asof)
                chains["_chain_" + F["index"].lstrip("_")] = compact(doc, F["index"].lstrip("_"), at, ratio)
        except Exception as e:  # the option panels are an extra: never stop the gamma map for them
            log.warning("%s option chain snapshot failed: %s", fam, e)
        try:
            chains["_board_" + fam] = board([(ix, 1.0), (etf, k_etf)], target, now, ratio, ref, F["step"])
        except Exception as e:
            log.warning("%s board failed: %s", fam, e)
    lo, n, ex, calls, puts, terms = exposures([(ix, 1.0), (etf, k_etf)], target, now, ratio, ref, F["step"], F["band"])
    a = ex["all"]["gex"]
    king = int(np.argmax(np.abs(a))) if n else None
    snap = {
        "t": now.strftime("%H:%M"), "asof": ix.asof, "spot": round(ix.spot, 2), "ref": round(ref, 2), "ratio": round(ratio, 5), "lo": lo, "n": n,
        "g": {gname: [int(round(x)) for x in ex[gname]["gex"]] for gname, _ in GROUPS},
        "v": {gname: [int(round(x)) for x in ex[gname]["vex"]] for gname, _ in GROUPS},
        "king": (lo + king * F["step"]) if king is not None else None,
        "cw": wall(calls, lo, F["step"], ref, above=True),
        "pw": wall(puts, lo, F["step"], ref, above=False),
        "net": int(round(float(a.sum()))),
    }
    try:
        f = flip_level(terms, ix.spot, ratio)
        snap["flip"] = round(f / F["step"]) * F["step"] if f else None
    except Exception as e:
        log.warning("%s flip failed: %s", fam, e)
        snap["flip"] = None
    return snap


def prior_ratios(target: date) -> dict:
    out = {}
    for fam, F in FAMILIES.items():
        fp, _ = yahoo_prev_close(F["fut"], target)
        ip, _ = yahoo_prev_close(F["idx"], target)
        out[fam] = (close_ratio(fp, ip, target, dividend=0.007 if fam == "NQ" else 0.012)[0], None)
    return out


CBOE_DELAY = 15          # minutes; the 5-minute bar that closed at that moment gives the futures price that belongs to the index price


def live_ratio(bars: list[list], now: datetime, spot: float) -> float | None:
    """Futures / index at the same moment, or None when that bar is missing or the result makes no sense."""
    t = (now.hour * 60 + now.minute - CBOE_DELAY) // 5 * 5 - 5
    c = next((b[4] for b in bars if b[0] == t), None)
    if not c or not spot or t < 9 * 60 + 30:
        return None
    r = c / spot
    return r if 0.99 <= r <= 1.03 else None


def load_day(url: str | None, name: str, out: Path) -> dict | None:
    p = out / name
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    if not url:
        return None
    try:
        r = requests.get(f"{url.rstrip('/')}/storage/v1/object/public/internals/gmap/{name}", headers=UA, timeout=30)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def upload(path: Path, name: str, cache: int) -> None:
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        return
    from .publish import _upload

    class C:
        supabase_url, supabase_key, supabase_bucket = url, key, os.environ.get("SUPABASE_BUCKET") or "internals"
    _upload(C, path, name, cache)


SEEN: dict = {}            # (family, day) -> live ratios of this run


def tick(target: date, now: datetime, ratios: dict, out: Path, publish: bool) -> int:
    url = os.environ.get("SUPABASE_URL")
    done = 0
    chains: dict = {}
    for fam, F in FAMILIES.items():
        name = f"{fam}_{target.isoformat()}.json"
        day = load_day(url if publish else None, name, out)
        if day and day.get("schema") != 2:          # older unit ($ per 1% move): start the day again
            day = None
        day = day or {
            "schema": 2, "kind": "tofc-gamma-map", "sym": fam, "date": target.isoformat(), "step": F["step"],
            "ratio": round(ratios[fam][0], 5), "groups": [g for g, _ in GROUPS], "units": "$K per 1-point move",
            "source": "Cboe delayed option chains (15 min), Yahoo 5-minute futures bars", "snaps": [], "bars": []}
        bars = yahoo_bars(F["fut"], target)
        s = snapshot(fam, target, now, ratios, chains, bars, SEEN.setdefault((fam, target), []))
        if s:
            day["ratio"] = s["ratio"]
            if day["snaps"] and day["snaps"][-1].get("asof") == s["asof"]:
                log.info("%s: Cboe file unchanged (%s), bars only", fam, s["asof"])
            else:
                day["snaps"].append(s)
                done += 1
        if bars:
            day["bars"] = bars
        day["updated"] = now.isoformat(timespec="seconds")
        out.mkdir(parents=True, exist_ok=True)
        p = out / name
        p.write_text(json.dumps(day, separators=(",", ":")))
        (out / f"{fam}_latest.json").write_text(p.read_text())
        if publish:
            upload(p, f"gmap/{name}", 300)
            upload(out / f"{fam}_latest.json", f"gmap/{fam}_latest.json", 60)
        log.info("%s %s: %d snapshots, %d bars", fam, now.strftime("%H:%M"), len(day["snaps"]), len(day["bars"]))
    boards(target, now, chains, out, publish, url)
    from .chains import record
    for name in ("NDX", "SPX"):
        snap = chains.get("_chain_" + name)
        if snap:
            try:
                record(name, snap, target, out, publish, lambda f: load_day(url if publish else None, f, out), upload)
            except Exception as e:
                log.warning("%s option chain file failed: %s", name, e)
    from . import flow, netdelta
    for fam in FAMILIES:
        got = chains.get("_net_" + fam)
        if got:
            try:
                netdelta.record(fam, got[0], target, got[1], got[2], got[3], out, publish, lambda f: load_day(url if publish else None, f, out), upload)
                flow.record_sides(fam, target, got[1], got[2], out, publish, lambda f: load_day(url if publish else None, f, out), upload)
                flow.record(fam, got[0], target, got[1], got[2], got[3], out, publish, lambda f: load_day(url if publish else None, f, out), upload)
            except Exception as e:      # the Dealer hedge and Options heatmap pages are extras as well
                log.warning("%s net delta or flow failed: %s", fam, e)
    if publish:
        idx = load_index(url, out)
        if target.isoformat() not in idx["dates"]:
            idx["dates"].append(target.isoformat())
            idx["dates"] = sorted(idx["dates"])[-400:]
        p = out / "index.json"
        p.write_text(json.dumps(idx))
        upload(p, "gmap/index.json", 60)
    return done


def boards(target: date, now: datetime, chains: dict, out: Path, publish: bool, url: str | None) -> None:
    """Strike x expiration boards for NQ, ES (futures points) and SPX, NDX, SPY, QQQ, IWM (their own strikes)."""
    try:
        chains["IWM"] = parse(_get(CBOE.format("IWM"), 120, CBOE_HEADERS), "")
    except Exception as e:
        log.warning("IWM chain unavailable: %s", e)
    made = {}
    for fam in FAMILIES:
        if chains.get("_board_" + fam):
            made[fam] = chains["_board_" + fam]
    for t, (_, am, step) in NATIVE.items():
        ch = chains.get(t)
        if ch is None or not ch.spot:
            continue
        if am:                                     # index chains were parsed with their own AM root already
            pass
        try:
            b = board([(ch, 1.0)], target, now, 1.0, ch.spot, step)
        except Exception as e:
            log.warning("%s board failed: %s", t, e)
            b = None
        if b:
            made[t] = b
    for t, b in made.items():
        name = f"{t}_{target.isoformat()}.json"
        p = out / "board" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        day = None
        if p.exists():
            try:
                day = json.loads(p.read_text())
            except Exception:
                day = None
        if day is None and publish and url:
            try:
                r = requests.get(f"{url.rstrip('/')}/storage/v1/object/public/internals/gmap/board/{name}", headers=UA, timeout=30)
                day = r.json() if r.status_code == 200 else None
            except Exception:
                day = None
        if day and day.get("schema") != 2:
            day = None
        day = day or {"schema": 2, "kind": "tofc-gamma-board", "sym": t, "date": target.isoformat(), "units": "$K",
                      "native": t in NATIVE, "snaps": []}
        day["snaps"].append(b)
        day["updated"] = now.isoformat(timespec="seconds")
        p.write_text(json.dumps(day, separators=(",", ":")))
        latest = out / "board" / f"{t}_latest.json"
        latest.write_text(json.dumps({**{k: v for k, v in day.items() if k != "snaps"}, "snaps": day["snaps"][-1:]}, separators=(",", ":")))
        if publish:
            upload(p, f"gmap/board/{name}", 300)
            upload(latest, f"gmap/board/{t}_latest.json", 60)
    log.info("boards: %s", ", ".join(f"{t} {len(b['k'])}x{len(b['exp'])}" for t, b in made.items()))


def load_index(url: str | None, out: Path) -> dict:
    p = out / "index.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    if url:
        try:
            r = requests.get(f"{url.rstrip('/')}/storage/v1/object/public/internals/gmap/index.json", headers=UA, timeout=30)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
    return {"kind": "tofc-gamma-map-index", "dates": []}


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC Gamma Map recorder")
    ap.add_argument("--loop", action="store_true", help="keep recording until the session ends or --max-minutes")
    ap.add_argument("--every", type=int, default=300, help="seconds between snapshots")
    ap.add_argument("--max-minutes", type=int, default=340)
    ap.add_argument("--force", action="store_true", help="one snapshot now, even outside the session")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    out = Path(os.environ.get("GMAP_OUTPUT_DIR") or "output/gmap")
    start = _time.time()
    now = cal.now_et()
    target = now.date()
    if not cal.is_session(target) and not a.force:
        log.info("%s is not a NYSE session", target)
        return 0
    ratios = prior_ratios(target)
    log.info("ratios %s", {k: round(v[0], 5) for k, v in ratios.items()})
    while True:
        now = cal.now_et()
        inside = SESSION_FROM <= now.time() <= SESSION_TO
        if inside or a.force:
            try:
                tick(target, now, ratios, out, not a.no_publish)
            except Exception as e:  # one bad fetch must not end the day's recording
                log.exception("snapshot failed: %s", e)
        if not a.loop or a.force:
            break
        if now.time() > SESSION_TO or (_time.time() - start) / 60 > a.max_minutes:
            break
        wait = a.every - (_time.time() % a.every) + 5      # align to the clock (…:00, …:05 +5 s)
        if not inside and now.time() < SESSION_FROM:
            wait = max(30, (datetime.combine(target, SESSION_FROM, tzinfo=cal.NY) - now).total_seconds())
            wait = min(wait, 900)
        _time.sleep(wait)
    return 0


if __name__ == "__main__":
    sys.exit(main())
