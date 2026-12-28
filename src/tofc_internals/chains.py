"""TOFC option chains for the FG Terminal: implied volatility and open interest per strike, NDX and SPX.

Same free 15-minute-delayed Cboe files as the gamma map, no extra download. One snapshot per tick goes in the day's file
(gmap/chain/<U>_<date>.json) and in <U>_latest.json, so the terminal can show the smile, volatility drift, skew and the
Greeks through the day, and replay a past day without look-ahead.

What is stored (derived values, no quotes): per expiry the strikes, one implied volatility per strike and the open interest
of the call and the put. The volatility is that of the out-of-the-money side: below the price the put, above it the call.
Contracts without a bid, or with a spread wider than half their price, are left out (a file without any bid, after hours, is used as it is). PM-settled series only (NDXP, SPXW).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import requests

from . import calendar as cal
from .today import CBOE, CBOE_HEADERS, UA, R, _get, nq_contract, quote_day

log = logging.getLogger("tofc_chains")
SYM = re.compile(r"^(SPXW|NDXP)(\d{6})([CP])(\d{8})$")
UNDER = {"NDX": dict(file="_NDX", fut="NQ", q=0.007), "SPX": dict(file="_SPX", fut="ES", q=0.012)}
STRIKES = 161            # at most this many strikes per expiry, evenly thinned
TERMS = (14, 30)         # days: besides the next five expiries, the ones closest to these


def close_time(d: date) -> time:
    return time(13, 0) if d in cal.nyse_half_days(d.year) else time(16, 0)


def _mills(x: float) -> float:
    """Normal tail / density, relative to its value at 0: how fast a wrong forward price fades out of the volatility per strike."""
    x = min(abs(x), 6.0)
    return math.erfc(x / math.sqrt(2)) * math.exp(x * x / 2)


def seam(puts: dict, calls: dict, S: float, T: float):
    """Cboe works out put and call volatility with its own forward price. When that is a little off, puts and calls do not meet at
    the price: the line jumps there (24 Dec 2026: 2.6 points for the next day). A strike the price moves through would then seem to
    change in volatility. The gap at the price is measured on strikes that have both, and each side moves half of it, fading out with
    the distance. Returns f(strike, iv, is_call) -> iv."""
    both = sorted((k for k in puts if k in calls), key=lambda k: abs(k - S))[:8]
    if len(both) < 3 or T <= 0:
        return lambda k, iv, c: iv
    d = sorted(puts[k] - calls[k] for k in both)
    gap = d[len(d) // 2] if len(d) % 2 else (d[len(d) // 2 - 1] + d[len(d) // 2]) / 2
    mid = sum(puts[k] + calls[k] for k in both) / (2 * len(both))
    if abs(gap) > 0.6 * mid:                      # not a forward problem: bad quotes
        return lambda k, iv, c: iv
    w = max(mid, 0.03) * math.sqrt(T)
    return lambda k, iv, c: max(0.02, iv + (gap if c else -gap) / 2 * _mills(math.log(k / S) / w))


def compact(doc: dict, name: str, at: datetime, ratio: float) -> dict | None:
    """One snapshot. `at` is the moment the prices belong to (New York time)."""
    d = doc.get("data") or doc
    S = float(d.get("current_price") or d.get("close") or 0)
    if S <= 0:
        return None
    book: dict = {}
    for o in d.get("options") or []:
        m = SYM.match(str(o.get("option", "")).replace(" ", ""))
        if not m:
            continue
        _, ymd, cp, kk = m.groups()
        iv, bid, ask = (float(o.get(k) or 0) for k in ("iv", "bid", "ask"))
        exp = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:]))
        r = book.setdefault(exp, {}).setdefault(int(kk) / 1000.0, {})
        r[cp] = (iv, bid, ask, int(float(o.get("open_interest") or 0)))
    quoted = any(v[1] > 0 for x in book.values() for r in x.values() for v in r.values())   # after hours Cboe can blank every bid
    live = [e for e in sorted(book) if datetime.combine(e, close_time(e), cal.NY) > at]
    want = set(live[:5])
    for n in TERMS:
        if live:
            want.add(min(live, key=lambda e: abs((e - at.date()).days - n)))
    out = []
    for e in sorted(want):
        ex = datetime.combine(e, close_time(e), cal.NY)
        T = (ex - at).total_seconds() / 31536000.0
        ok = lambda v: v and 0.02 < v[0] < 3 and v[1] > 0 and v[2] >= v[1]
        fix = seam({k: r["P"][0] for k, r in book[e].items() if ok(r.get("P"))}, {k: r["C"][0] for k, r in book[e].items() if ok(r.get("C"))}, S, T)
        rows = []
        for k, r in sorted(book[e].items()):
            iv, bid, ask, _ = r.get("P" if k < S else "C", (0, 0, 0, 0))
            if not (0.02 < iv < 3) or quoted and (bid <= 0 or ask < bid or (ask - bid) > 0.5 * (ask + bid) / 2):
                continue
            rows.append((k, fix(k, iv, k >= S), r.get("C", (0, 0, 0, 0))[3], r.get("P", (0, 0, 0, 0))[3]))
        if len(rows) < 7:
            continue
        atm = min(rows, key=lambda x: abs(x[0] - S))[1]
        band = min(0.12, max(0.012, 2.5 * atm * math.sqrt(T)))
        rows = [x for x in rows if abs(x[0] / S - 1) <= band]
        if len(rows) < 7:
            continue
        rows = thin(rows, S)
        out.append({"x": ex.isoformat(), "k": [int(x[0]) if x[0] == int(x[0]) else x[0] for x in rows],
                    "v": [round(x[1] * 1e4) for x in rows], "c": [x[2] for x in rows], "p": [x[3] for x in rows]})
    if not out:
        return None
    return {"t": at.isoformat(timespec="seconds"), "s": round(S, 2), "f": round(S * ratio, 2), "e": out}


def thin(rows: list, S: float) -> list:
    """Keep the strikes with the most open interest around the price: a bucket per step, the busiest strike of each."""
    if len(rows) <= STRIKES:
        return rows
    lo, hi = rows[0][0], rows[-1][0]
    step = (hi - lo) / (STRIKES - 3)
    best: dict = {}
    for x in rows:
        b = int((x[0] - lo) / step)
        if b not in best or x[2] + x[3] > best[b][2] + best[b][3]:
            best[b] = x
    near = sorted(rows, key=lambda x: abs(x[0] - S))[:2]      # always the two strikes at the price
    return sorted(set(best.values()) | set(near))


def record(name: str, snap: dict, target: date, out: Path, publish: bool, load, upload) -> dict:
    fn = f"chain/{name}_{target.isoformat()}.json"
    day = load(fn) or {}
    if day.get("schema") != 1:
        U = UNDER[name]
        day = {"schema": 1, "kind": "tofc-option-chain", "sym": name, "date": target.isoformat(), "future": U["fut"], "rate": R,
               "dividend": U["q"], "source": "Cboe delayed option chains (15 min): implied volatility and open interest", "snaps": []}
    if not day["snaps"] or day["snaps"][-1]["t"] < snap["t"]:
        day["snaps"].append(snap)
    elif day["snaps"][-1]["t"] == snap["t"]:       # the same moment again: the newest calculation counts
        day["snaps"][-1] = snap
    day["updated"] = cal.now_et().isoformat(timespec="seconds")
    p = out / fn
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(day, separators=(",", ":")))
    last = out / "chain" / f"{name}_latest.json"
    last.write_text(json.dumps({**day, "snaps": day["snaps"][-1:]}, separators=(",", ":")))
    if publish:
        upload(p, f"gmap/{fn}", 300)
        upload(last, f"gmap/chain/{name}_latest.json", 60)
    return day


def main(argv=None) -> int:
    """The last chain Cboe has, by hand (outside the session it belongs to the last session's close)."""
    from . import gmap
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC option chains, one snapshot now")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    out, now, url = Path("output/gmap"), cal.now_et(), os.environ.get("SUPABASE_URL")
    n = 0
    for name, U in UNDER.items():
        doc = _get(CBOE.format(U["file"]), 120, CBOE_HEADERS)
        qd = quote_day(str(doc.get("timestamp") or ""), now.date())
        end = datetime.combine(qd, close_time(qd), cal.NY)
        at = min(now - timedelta(minutes=gmap.CBOE_DELAY), end - timedelta(minutes=1))
        ratio = gmap.prior_ratios(qd)[U["fut"]][0]
        snap = compact(doc, name, at, ratio)
        if not snap:
            o = [x for x in (doc.get("data") or {}).get("options") or [] if SYM.match(str(x.get("option", "")).replace(" ", ""))]
            log.warning("%s: no usable quotes in the file of %s (price %s, %d contracts, %d with a bid, %d with a volatility)", name, doc.get("timestamp"),
                        (doc.get("data") or {}).get("current_price"), len(o), sum(float(x.get("bid") or 0) > 0 for x in o), sum(float(x.get("iv") or 0) > 0.02 for x in o))
            continue
        day = record(name, snap, qd, out, not a.no_publish, lambda f: gmap.load_day(url, f, out), gmap.upload)
        log.info("%s %s at %s: %d expiries, %d strikes, %d snapshots", name, qd, snap["t"], len(snap["e"]),
                 sum(len(e["k"]) for e in snap["e"]), len(day["snaps"]))
        n += 1
    return 0 if n else 1


if __name__ == "__main__":
    sys.exit(main())
