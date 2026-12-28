"""TOFC dealer net delta through the day, for the Dealer hedge page (NQ and ES).

Question: suppose every dealer was hedged to zero at the first reading and then did nothing. How far from zero is he now,
and why? Same free 15-minute-delayed Cboe chains as the gamma map (index + ETF options up to 45 days), no extra download.

  * dealers own the calls and sold the puts (the usual public convention, an assumption: nobody outside sees their book);
  * net delta = sum of side x open interest x 100 x Black-Scholes delta, written in futures contracts (NQ $20, ES $50 a point);
  * every step from one reading to the next is split in the order price, volatility, time, by revaluing the same contracts,
    so the three parts add up exactly to the change;
  * volatility per strike is that of the out-of-the-money side; strikes without a usable quote take the value between neighbours.
Open interest changes once a day, so trades of the day itself are NOT in here. An estimate, never a signal.

File gmap/hedge/<NQ|ES>_<date>.json, one snapshot per reading:
  t moment the prices belong to, s index, f future, a / z = all expiries / today's expiry only:
     c [price, volatility, time] contracts since the first reading (cumulative), g per futures point, v per volatility point,
     h per hour, m the change after a move of -3% .. +3% (25 steps)
  iv [at the money 1 week, same strike 1 week, at the money 30 days, same strike 30 days] in percent
"""
from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from . import calendar as cal
from .today import R

log = logging.getLogger("tofc_netdelta")
FUT = {"NQ": dict(mult=20.0, q=0.007, am="NDX"), "ES": dict(mult=50.0, q=0.012, am="SPX")}
MOVES = np.linspace(-3, 3, 25)
YEAR = 365.0 * 86400
PREV: dict = {}            # (future, day) -> the last reading's contracts, to revalue them


def _cdf(x):
    """Normal distribution, vectorised (Abramowitz and Stegun 26.2.17, error under 1e-7)."""
    a = np.abs(x)
    k = 1 / (1 + 0.2316419 * a)
    p = np.exp(-a * a / 2) / math.sqrt(2 * math.pi) * k * (0.319381530 + k * (-0.356563782 + k * (1.781477937 + k * (-1.821255978 + k * 1.330274429))))
    return np.where(x >= 0, 1 - p, p)


def delta(S, K, T, sig, call, q):
    d1 = (np.log(S / K) + (R - q + sig * sig / 2) * T) / (sig * np.sqrt(T))
    return np.exp(-q * T) * (_cdf(d1) - np.where(call, 0.0, 1.0))


def book(doc: dict, am_root: str, at: datetime, max_days: int = 45) -> dict | None:
    """The living contracts of one chain file with a clean volatility each."""
    from .gmap import SYM
    from .chains import close_time, seam
    d = doc.get("data") or doc
    S = float(d.get("current_price") or d.get("close") or 0)
    if S <= 0:
        return None
    ex: dict = {}
    for o in d.get("options") or []:
        m = SYM.match(str(o.get("option", "")).replace(" ", ""))
        if not m:
            continue
        root, ymd, cp, kk = m.groups()
        am = bool(am_root) and root == am_root
        ex.setdefault((ymd, am), []).append((int(kk) / 1000.0, cp == "C", float(o.get("iv") or 0), float(o.get("bid") or 0), float(o.get("ask") or 0), float(o.get("open_interest") or 0)))
    keys, K, C, V, N, T, Z, atm = [], [], [], [], [], [], [], {}
    good = total = 0
    for (ymd, am), rows in sorted(ex.items()):
        e = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:]))
        end = datetime.combine(e, time(9, 30) if am else close_time(e), cal.NY)
        t = (end - at).total_seconds() / YEAR
        if t <= 60 / YEAR or (e - at.date()).days > max_days:
            continue
        two = [{k: v for k, c, v, b, a, _ in rows if c == w and 0.02 < v < 3 and b > 0 and a >= b} for w in (False, True)]
        fix = seam(two[0], two[1], S, t)
        iv = {k: fix(k, v, w) for w in (False, True) for k, v in two[w].items() if w == (k >= S)}
        held = [r for r in rows if r[5] > 0]
        total += len(held)
        if len(iv) < 5:
            continue
        good += len(held)
        xs = np.array(sorted(iv))
        ys = np.array([iv[k] for k in xs])
        if not am:
            atm[e] = (xs, ys, t)
        for k, c, _, _, _, n in held:
            keys.append((ymd, am, c, k))
            K.append(k); C.append(c); N.append(n); T.append(t); Z.append(e == at.date())
        V.extend(np.interp([r[0] for r in held], xs, ys))
    if not keys or good < 0.6 * total:
        return None
    return dict(S=S, at=at, keys=keys, K=np.array(K), C=np.array(C), V=np.array(V), N=np.array(N), T=np.array(T), Z=np.array(Z), atm=atm)


def _contracts(b: dict, unit: float, q: float, S=None, V=None, T=None):
    """Net delta per contract line, in futures. unit = futures per one share-equivalent of this chain."""
    side = np.where(b["C"], 1.0, -1.0)
    return side * b["N"] * 100 * unit * delta(b["S"] if S is None else S, b["K"], b["T"] if T is None else T, b["V"] if V is None else V, b["C"], q)


def _greeks(b, unit, q, per_point):
    """For this chain: futures per futures point, per volatility point, per hour, and the curve after a move. All and today's expiry."""
    d0 = _contracts(b, unit, q)
    up, dn = _contracts(b, unit, q, S=b["S"] * 1.0005), _contracts(b, unit, q, S=b["S"] * 0.9995)
    g = (up - dn) / (b["S"] * 0.001) * per_point
    v = _contracts(b, unit, q, V=b["V"] + 0.005) - _contracts(b, unit, q, V=np.maximum(b["V"] - 0.005, 0.01))
    h = np.minimum(1.0 / 8760, b["T"] * 0.5)
    c = (_contracts(b, unit, q, T=b["T"] - h) - d0) / (h * 8760)
    curve = [_contracts(b, unit, q, S=b["S"] * (1 + m / 100)) - d0 for m in MOVES]
    return [[float(x[w].sum()) for x in [g, v, c] + curve] for w in (np.ones(len(d0), bool), b["Z"])]


def _step(p: dict, b: dict, unit: float, q: float):
    """Change between two readings of the same contracts: price, volatility, time. All and today's expiry."""
    at = {k: i for i, k in enumerate(p["keys"])}
    both = [(at[k], j) for j, k in enumerate(b["keys"]) if k in at]
    if len(both) < 0.8 * len(b["keys"]):
        return None
    i, j = np.array(both).T
    o = {k: b[k][j] for k in ("K", "C", "N", "Z")}
    w = [_contracts(o, unit, q, S=s, V=v, T=t) for s, v, t in (
        (p["S"], p["V"][i], p["T"][i]), (b["S"], p["V"][i], p["T"][i]), (b["S"], b["V"][j], p["T"][i]), (b["S"], b["V"][j], b["T"][j]))]
    return np.array([[float((w[n + 1] - w[n])[z].sum()) for n in range(3)] for z in (np.ones(len(i), bool), o["Z"])])


def vol_points(b: dict, base: dict) -> list:
    out = []
    for e, k0 in ((base.get("e1"), base["k"]), (base.get("e30"), base["k"])):
        r = b["atm"].get(date.fromisoformat(e)) if e else None
        out += [round(float(np.interp(k, r[0], r[1])) * 100, 2) for k in (b["S"], k0)] if r else [None, None]
    return out


def snapshot(fam: str, docs: tuple, at: datetime, ratio: float, day: dict) -> dict | None:
    """docs = (index chain file, ETF chain file or None). Adds one reading to `day` and returns it."""
    U = FUT[fam]
    ix = book(docs[0], U["am"], at)
    if not ix:
        return None
    parts = [("i", ix, 1 / U["mult"], U["q"])]            # 1 index delta = $1 a point; a future is $mult a point
    etf = book(docs[1], "", at) if docs[1] else None
    if etf:
        parts.append(("e", etf, etf["S"] / ix["S"] / U["mult"], U["q"]))
    if not day["snaps"]:
        exps = sorted(ix["atm"])
        far = [e for e in exps if (e - at.date()).days >= 5]
        day["base"] = {"k": round(ix["S"], 2), "e1": min(far).isoformat() if far else None,
                       "e30": min(far, key=lambda e: abs((e - at.date()).days - 30)).isoformat() if far else None}
    tot = np.zeros((2, 3 + len(MOVES)))
    for _, b, unit, q in parts:
        tot += np.array(_greeks(b, unit, q, 1 / ratio * (b["S"] / ix["S"])))
    last = day["snaps"][-1] if day["snaps"] else None
    cum = np.zeros((2, 3))
    if last:
        cum = np.array([last["a"]["c"], last["z"]["c"]], float)
        prev = PREV.get((fam, day["date"])) or {}
        steps = [_step(prev[n], b, unit, q) if n in prev else None for n, b, unit, q in parts]
        if prev.get("t") == last["t"] and all(s is not None for s in steps):
            cum = cum + sum(steps)
        else:                                             # a new run took over: the sums of both readings, averaged
            dF, hrs = ix["S"] * ratio - last["f"], (at - datetime.fromisoformat(last["t"])).total_seconds() / 3600
            v = vol_points(ix, day["base"])
            dv = v[3] - last["iv"][3] if v[3] is not None and last["iv"][3] is not None else 0.0
            for n, key in enumerate("az"):
                o = last[key]
                cum[n] += [(o["g"] + tot[n][0]) / 2 * dF, (o["v"] + tot[n][1]) / 2 * dv, o["h"] * hrs]
    def pack(n):
        r = tot[n]
        return {"c": [round(x, 1) for x in cum[n]], "g": round(r[0], 3), "v": round(r[1], 1), "h": round(r[2], 1), "m": [int(round(x)) for x in r[3:]]}
    snap = {"t": at.isoformat(timespec="seconds"), "s": round(ix["S"], 2), "f": round(ix["S"] * ratio, 2), "a": pack(0), "z": pack(1), "iv": vol_points(ix, day["base"])}
    PREV[(fam, day["date"])] = {"t": snap["t"], **{n: b for n, b, _, _ in parts}}
    return snap


def record(fam: str, docs: tuple, target: date, at: datetime, ratio: float, asof: str, out: Path, publish: bool, load, upload) -> dict:
    fn = f"hedge/{fam}_{target.isoformat()}.json"
    day = load(fn) or {}
    if day.get("schema") != 1:
        day = {"schema": 1, "kind": "tofc-dealer-net-delta", "sym": fam, "date": target.isoformat(), "units": "futures contracts",
               "source": "Cboe delayed option chains (15 min), open interest of the evening before", "snaps": []}
    last = day["snaps"][-1]["t"] if day["snaps"] else ""
    if day.get("asof") != asof and last < at.isoformat(timespec="seconds"):
        s = snapshot(fam, docs, at, ratio, day)
        if s:
            day["snaps"].append(s)
            day["asof"] = asof
    if not day["snaps"]:
        return day
    day["updated"] = cal.now_et().isoformat(timespec="seconds")
    p = out / fn
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(day, separators=(",", ":")))
    q = out / "hedge" / f"{fam}_latest.json"
    q.write_text(p.read_text())
    if publish:
        upload(p, f"gmap/{fn}", 300)
        upload(q, f"gmap/hedge/{fam}_latest.json", 60)
    return day
