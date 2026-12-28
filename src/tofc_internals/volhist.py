"""TOFC volatility history for the Options heatmap page: what options expected against what NQ and ES really did, day after day.

Yahoo keeps about 60 days of 5-minute bars, also for the volatility indexes Cboe works out from the option prices:
  NQ: ^VXN (Nasdaq-100, 30 days)     ES: ^VIX (S&P 500, 30 days) and ^VIX9D (9 days)
Every run adds the new days to the published file, so the history grows past those 60 days. Cash session only.
File gmap/vol_<NQ|ES>.json: days [{d date, f [closes of the 5-minute bars from 9:30], o open, v [30 days], w [9 days]}], null = no bar.

    python -m tofc_internals.volhist [--no-publish]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from . import calendar as cal
from .today import _get

log = logging.getLogger("tofc_volhist")
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=5m&range=60d&includePrePost=true"
SETS = {"NQ": ("NQ=F", "^VXN", None), "ES": ("ES=F", "^VIX", "^VIX9D")}
KEEP = 260


def bars(sym: str) -> dict:
    """date -> {slot: (open, close)}; slot 0 = 9:30-9:35 New York."""
    j = _get(URL.format(sym.replace("^", "%5E").replace("=", "%3D")), 60)["chart"]["result"][0]
    q, out = j["indicators"]["quote"][0], {}
    for i, t in enumerate(j.get("timestamp") or []):
        o, c = q["open"][i], q["close"][i]
        if o is None or c is None:
            continue
        w = datetime.fromtimestamp(t, cal.NY)
        k = (w.hour * 60 + w.minute - 570) // 5
        if 0 <= k < 78:
            out.setdefault(w.date(), {})[k] = (o, c)
    return out


def build(fam: str, old: dict | None, fetch=bars, now: datetime | None = None) -> dict | None:
    now = now or cal.now_et()
    fut, v30, v9 = SETS[fam]
    F, V = fetch(fut), fetch(v30)
    W = {}
    if v9:
        try:
            W = fetch(v9)
        except Exception as e:
            log.warning("%s unavailable: %s", v9, e)
    days = {d["d"]: d for d in (old or {}).get("days", [])} if (old or {}).get("schema") == 1 else {}
    for d, B in F.items():
        n = 42 if d in cal.nyse_half_days(d.year) else 78
        done = d < now.date() or now.hour >= 17
        if not cal.is_session(d) or not done or sum(k in B for k in range(n)) < n * 0.9:
            continue
        line = lambda S: [round(S[k][1], 2) if k in S else None for k in range(n)]
        days[d.isoformat()] = {"d": d.isoformat(), "o": round(B[min(B)][0], 2), "f": line(B), "v": line(V.get(d, {})), **({"w": line(W.get(d, {}))} if v9 else {})}
    if not days:
        return None
    return {"schema": 1, "kind": "tofc-vol-history", "sym": fam, "index": v30[1:], "updated": now.isoformat(timespec="seconds"),
            "source": "Yahoo 5-minute bars", "days": [days[k] for k in sorted(days)[-KEEP:]]}


def main(argv=None) -> int:
    from . import gmap
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC volatility history")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    out, bad = Path("output/gmap"), 0
    out.mkdir(parents=True, exist_ok=True)
    for fam in SETS:
        try:
            doc = build(fam, gmap.load_day(os.environ.get("SUPABASE_URL"), f"vol_{fam}.json", out))
        except Exception as e:
            log.error("%s: %s", fam, e)
            doc = None
        if not doc:
            bad += 1
            continue
        p = out / f"vol_{fam}.json"
        p.write_text(json.dumps(doc, separators=(",", ":")))
        if not a.no_publish:
            gmap.upload(p, f"gmap/vol_{fam}.json", 300)
        log.info("%s: %d days, %s to %s, %d with %s", fam, len(doc["days"]), doc["days"][0]["d"], doc["days"][-1]["d"], sum(any(d["v"]) for d in doc["days"]), doc["index"])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
