"""TOFC options heatmap data: what trades and where the exposure sits, through the day (NQ and ES).

Same free 15-minute-delayed Cboe chains as the gamma map (index + ETF), no extra download. Per reading:
  * per strike: the plus and the minus side of gamma, vanna, delta and charm apart, never netted (split file, see `sides`);
  * per strike: the contracts traded since the reading before;
  * premium traded since the reading before: extra volume x the middle of bid and ask, calls and puts;
  * the same premium with a side: near the ask counts as bought, near the bid as sold. The file only has the LAST trade of each
    contract, so all its volume of those minutes gets that one side. Trades that did not happen in the interval get no side.
    `known` is the share of premium with a side. A rough estimate, not a tape.
File gmap/flow/<NQ|ES>_<date>.json. Premium in thousands of dollars. No quotes are stored.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np

from . import calendar as cal, netdelta as nd

log = logging.getLogger("tofc_flow")
STEP = {"NQ": 25.0, "ES": 5.0}
BAND = 0.035
SPLIT = 0.022               # the split file is larger, so it keeps the strikes within 2.2% of the price
PREV: dict = {}            # (future, day) -> {contract: volume}


def trades(doc: dict, day: date) -> dict:
    """contract -> (volume, call?, strike, expires today?, mid, last, half spread, moment of the last trade)."""
    from .gmap import SYM
    out = {}
    for o in (doc.get("data") or doc).get("options") or []:
        n = float(o.get("volume") or 0)
        if n <= 0:
            continue
        name = str(o.get("option", "")).replace(" ", "")
        m = SYM.match(name)
        if not m:
            continue
        _, ymd, cp, kk = m.groups()
        bid, ask, last = (float(o.get(k) or 0) for k in ("bid", "ask", "last_trade_price"))
        mid = (bid + ask) / 2 if bid > 0 and ask >= bid else last
        out[name] = (n, cp == "C", int(kk) / 1000.0, ymd == f"{day:%y%m%d}", mid, last, (ask - bid) / 2 if bid > 0 and ask > bid else 0.0, str(o.get("last_trade_time") or ""))
    return out


def side(mid: float, last: float, half: float, when: str, since: str) -> float | None:
    """-1 sold at the bid .. +1 bought at the ask. None when the file cannot tell."""
    if half <= 0 or last <= 0 or not when or when[:16] < since[:16]:
        return None
    return max(-1.0, min(1.0, (last - mid) / half))


def rows(strikes, values, scale: float, lo: float, n: int, step: float) -> np.ndarray:
    out = np.zeros(n)
    r = np.round((np.asarray(strikes, float) * scale - lo) / step).astype(int)
    m = (r >= 0) & (r < n)
    np.add.at(out, r[m], np.asarray(values, float)[m])
    return out


def sides(fam: str, at: datetime, ratio: float, date_: str) -> dict | None:
    """Plus and minus per strike, in futures: g per 10 points, v per volatility point, d itself, c per hour; a all, z today's expiry.
    Gamma, vanna and charm: dealers own the calls and sold the puts. Delta: that of the open options, calls plus and puts minus."""
    books = nd.PREV.get((fam, date_)) or {}
    ix = books.get("i")
    if not ix or books.get("t") != at.isoformat(timespec="seconds"):
        return None
    U, step, ref = nd.FUT[fam], STEP[fam], ix["S"] * ratio
    lo = math.floor(ref * (1 - SPLIT) / step) * step
    n = int(round((math.ceil(ref * (1 + SPLIT) / step) * step - lo) / step)) + 1
    out = {k: np.zeros((2, 2, n)) for k in "gvdc"}
    for b in (ix, books.get("e")):
        if not b:
            continue
        k = ix["S"] / b["S"]
        unit, q = 1 / U["mult"] / k, U["q"]
        w0 = nd._contracts(b, unit, q)
        h = np.minimum(1.0 / 8760, b["T"] * 0.5)
        val = {"g": (nd._contracts(b, unit, q, S=b["S"] * 1.0005) - nd._contracts(b, unit, q, S=b["S"] * 0.9995)) / (ref * 0.001) * 10,
               "v": nd._contracts(b, unit, q, V=b["V"] + 0.005) - nd._contracts(b, unit, q, V=np.maximum(b["V"] - 0.005, 0.01)),
               "d": np.where(b["C"], 1.0, -1.0) * w0, "c": (nd._contracts(b, unit, q, T=b["T"] - h) - w0) / (h * 8760)}
        for key, x in val.items():
            for z, w in enumerate((np.ones(len(x), bool), b["Z"])):
                for s, m in enumerate((x > 0, x < 0)):
                    out[key][z][s] += rows(b["K"][w & m], x[w & m], k * ratio, lo, n, step)
    pack = lambda key, a: [round(float(x), 1) if key == "g" else int(round(x)) for x in a]
    return {"t": at.isoformat(timespec="seconds"), "f": round(ref, 2), "lo": lo, "n": n,
            **{key: {z: [pack(key, v[i][0]), pack(key, v[i][1])] for i, z in enumerate("az")} for key, v in out.items()}}


def snapshot(fam: str, docs: tuple, at: datetime, ratio: float, day: dict) -> dict | None:
    books = nd.PREV.get((fam, day["date"])) or {}
    ix = books.get("i")
    if not ix or books.get("t") != at.isoformat(timespec="seconds"):
        return None
    U, step = nd.FUT[fam], STEP[fam]
    ref = ix["S"] * ratio
    lo = math.floor(ref * (1 - BAND) / step) * step
    n = int(round((math.ceil(ref * (1 + BAND) / step) * step - lo) / step)) + 1
    last = day["snaps"][-1] if day["snaps"] else None
    since = last["t"] if last else ""
    before = PREV.get((fam, day["date"]))
    now: dict = {}
    vol = np.zeros((2, n))
    P = np.zeros((2, 7))                                    # premium calls, puts; net calls, puts; contracts calls, puts; premium with a side
    tot = np.zeros(4)                                       # contracts and premium value of the whole day so far, calls and puts
    for doc, b in zip(docs, (ix, books.get("e"))):
        if not doc or not b:
            continue
        k = ix["S"] / b["S"] * ratio
        for name, (v, call, K, z, mid, lastp, half, when) in trades(doc, at.date()).items():
            now[name] = v
            i = 0 if call else 1
            tot[i] += v
            tot[2 + i] += v * mid * 0.1
            if before is None:
                continue
            dv = v - before.get(name, 0.0)
            if dv <= 0:
                continue
            prem = dv * mid * 0.1                           # x 100 shares, in $ thousands
            s = side(mid, lastp, half, when, since)
            r = int(round((K * k - lo) / step))
            for g in ((0, 1) if z else (0,)):
                P[g][i] += prem
                P[g][4 + i] += dv
                if s is not None:
                    P[g][2 + i] += prem * s
                    P[g][6] += prem
                if 0 <= r < n:
                    vol[g][r] += dv
    if before is None and last:                             # a new run took over: contracts from the totals, at today's average price
        for i in (0, 1):
            dv = max(0.0, tot[i] - last["T"][i])
            P[0][4 + i] = dv
            P[0][i] = dv * (tot[2 + i] / tot[i] if tot[i] else 0)
    PREV[(fam, day["date"])] = now
    ints = lambda a: [int(round(x)) for x in a]
    return {"t": at.isoformat(timespec="seconds"), "f": round(ref, 2), "lo": lo, "n": n,
            "w": {"a": ints(vol[0]), "z": ints(vol[1])},
            "p": {"a": ints(P[0]), "z": ints(P[1])}, "T": ints(tot[:2]), **({"gap": 1} if before is None and last else {})}


def record_sides(fam: str, target: date, at: datetime, ratio: float, out: Path, publish: bool, load, upload) -> dict:
    fn = f"split/{fam}_{target.isoformat()}.json"
    day = load(fn) or {}
    if day.get("schema") != 1:
        day = {"schema": 1, "kind": "tofc-options-split", "sym": fam, "date": target.isoformat(), "step": STEP[fam],
               "source": "Cboe delayed option chains (15 min), open interest of the evening before", "snaps": []}
    if day["snaps"] and day["snaps"][-1]["t"] >= at.isoformat(timespec="seconds"):
        return day
    s = sides(fam, at, ratio, day["date"])
    if not s:
        return day
    day["snaps"].append(s)
    day["updated"] = cal.now_et().isoformat(timespec="seconds")
    p = out / fn
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(day, separators=(",", ":")))
    q = out / "split" / f"{fam}_latest.json"
    q.write_text(p.read_text())
    if publish:
        upload(p, f"gmap/{fn}", 300)
        upload(q, f"gmap/split/{fam}_latest.json", 60)
    return day


def record(fam: str, docs: tuple, target: date, at: datetime, ratio: float, asof: str, out: Path, publish: bool, load, upload) -> dict:
    fn = f"flow/{fam}_{target.isoformat()}.json"
    day = load(fn) or {}
    if day.get("schema") != 1:
        day = {"schema": 1, "kind": "tofc-options-flow", "sym": fam, "date": target.isoformat(), "step": STEP[fam],
               "source": "Cboe delayed option chains (15 min): volume, open interest and implied volatility", "snaps": []}
    if day.get("asof") == asof or day["snaps"] and day["snaps"][-1]["t"] >= at.isoformat(timespec="seconds"):
        return day
    s = snapshot(fam, docs, at, ratio, day)
    if not s:
        return day
    day["snaps"].append(s)
    day["asof"], day["updated"] = asof, cal.now_et().isoformat(timespec="seconds")
    p = out / fn
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(day, separators=(",", ":")))
    q = out / "flow" / f"{fam}_latest.json"
    q.write_text(p.read_text())
    if publish:
        upload(p, f"gmap/{fn}", 300)
        upload(q, f"gmap/flow/{fam}_latest.json", 60)
    return day
