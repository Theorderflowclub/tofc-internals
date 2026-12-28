"""TOFC dark flow: shares traded away from the exchanges, per day (SPY, QQQ and the big 7).

Source: FINRA's free Daily Short Sale Volume Files (consolidated), published every evening. `TotalVolume` is everything reported to
FINRA's trade reporting facilities in regular hours: dark pools, and also brokers who fill private investors themselves.
`ShortVolume` is the part sold short, which is mostly market makers at work and says little about an opinion.
The share uses the whole day's volume from Yahoo. Per day, not per minute: the live version is a paid feed. No prices are stored.

    python -m tofc_internals.dark [--no-publish]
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

import requests

from . import calendar as cal
from .today import UA, _get

log = logging.getLogger("tofc_dark")
FILE = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{}.txt"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=1d&range=2y"
SYMS = ("QQQ", "SPY", "NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA")
KEEP = 250


def parse(text: str) -> dict:
    """symbol -> (short, total) shares. Columns: Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market."""
    out = {}
    for line in text.splitlines():
        c = line.split("|")
        if len(c) >= 6 and c[1] in SYMS:
            out[c[1]] = (float(c[2]), float(c[4]))
    return out


def day_file(d: date, http=requests) -> dict | None:
    for k in range(3):
        try:
            r = http.get(FILE.format(d.strftime("%Y%m%d")), headers=UA, timeout=40)
        except requests.RequestException as e:
            log.warning("FINRA %s: %s", d, e)
            time.sleep(3 * (k + 1))
            continue
        if r.status_code == 200:
            return parse(r.text) or None
        log.warning("FINRA %s: HTTP %s", d, r.status_code)
        if r.status_code in (403, 404):
            return None
        time.sleep(3 * (k + 1))
    return None


def tape(sym: str) -> dict:
    """day -> (close, volume)."""
    j = _get(CHART.format(sym), 30)["chart"]["result"][0]
    q = j["indicators"]["quote"][0]
    from datetime import datetime
    return {datetime.fromtimestamp(t, cal.NY).date().isoformat(): (q["close"][i], q["volume"][i]) for i, t in enumerate(j["timestamp"]) if q["close"][i] and q["volume"][i]}


def build(old: dict | None, today: date, fetch=day_file, prices=tape) -> dict | None:
    have = {d: {s: old["raw"][s][i] for s in SYMS} for i, d in enumerate(old["days"])} if old and old.get("schema") == 1 else {}
    want, d = [], today
    while len(want) < KEEP:
        if cal.is_session(d):
            want.append(d)
        d -= timedelta(days=1)
    for d in want:
        if d.isoformat() not in have:
            x = fetch(d)
            if x and all(s in x for s in SYMS):
                have[d.isoformat()] = {s: [round(x[s][0] / 1000), round(x[s][1] / 1000)] for s in SYMS}
    days = sorted(have)[-KEEP:]
    T = {s: prices(s) for s in SYMS}
    days = [d for d in days if all(d in T[s] for s in SYMS)]
    if len(days) < 2:
        return None
    return {"schema": 1, "kind": "tofc-dark-flow", "days": days, "updated": cal.now_et().isoformat(timespec="seconds"),
            "units": "thousand shares: [sold short, total] away from the exchanges; vol = whole market; perf = close, first day 10000",
            "source": "FINRA daily short sale volume files; Yahoo daily volume", "raw": {s: [have[d][s] for d in days] for s in SYMS},
            "vol": {s: [round(T[s][d][1] / 1000) for d in days] for s in SYMS}, "perf": {s: [round(10000 * T[s][d][0] / T[s][days[0]][0]) for d in days] for s in SYMS}}


def main(argv=None) -> int:
    from . import gmap
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC dark flow, per day")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    out, now = Path("output/gmap"), cal.now_et()
    old = gmap.load_day(os.environ.get("SUPABASE_URL"), "dark_latest.json", out)
    doc = build(old, now.date() if now.hour >= 18 else now.date() - timedelta(days=1))
    if not doc:
        log.error("no usable days")
        return 1
    p = out / "dark_latest.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, separators=(",", ":")))
    if not a.no_publish:
        gmap.upload(p, "gmap/dark_latest.json", 300)
    log.info("dark flow: %d days, %s to %s, QQQ %s of %s", len(doc["days"]), doc["days"][0], doc["days"][-1], doc["raw"]["QQQ"][-1], doc["vol"]["QQQ"][-1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
