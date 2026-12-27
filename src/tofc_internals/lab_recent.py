"""Recent daily NQ and VXN bars for the Strategy Lab, Options and Dealer hedge pages.

The dashboard carries a long history (NQ=F and VXN, same sources as here). This small file adds the sessions
after it, so those pages move on every day without a new website build. Only finished sessions are written.

    python -m tofc_internals.lab_recent [--no-publish]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date, timedelta

import pandas as pd

from . import calendar as cal
from .job import Config, write_atomic

log = logging.getLogger("tofc_lab_recent")
KEEP = 70


def rows(nq: pd.DataFrame, vxn: pd.Series, last: date) -> dict:
    """[[day, open, high, low, close], ...] and [[day, close], ...] for NYSE sessions up to `last`."""
    first = last - timedelta(days=150)
    days = set(cal.sessions(first, last))
    out = []
    for d, r in nq.iterrows():
        if d not in days or r[["open", "high", "low", "close"]].isna().any():
            continue
        o, h, l, c = (round(float(r[k]) * 4) / 4 for k in ("open", "high", "low", "close"))
        if not 0 < l <= h:
            continue
        out.append([d.isoformat(), o, max(h, o, c), min(l, o, c), c])
    v = [[d.isoformat(), round(float(x), 2)] for d, x in vxn.items() if d in days and x > 0]
    return {"daily": out[-KEEP:], "vxn": v[-KEEP:]}


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="recent NQ and VXN daily bars")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    from .fear import Fetcher
    f = Fetcher()
    nq, vxn = f.yahoo_bars("NQ=F", "6mo"), f.cboe_hist("VXN")
    last = cal.latest_closed_session(cal.now_et())
    if nq is None or vxn is None:
        log.error("no data: nq=%s vxn=%s", nq is not None, vxn is not None)
        return 2
    doc = {"schema": 1, "kind": "tofc-lab-recent", "generated_epoch": int(time.time()), **rows(nq, vxn, last)}
    if len(doc["daily"]) < 40 or len(doc["vxn"]) < 40:
        log.error("too few rows: %d / %d", len(doc["daily"]), len(doc["vxn"]))
        return 2
    cfg = Config.from_env()
    p = cfg.output_dir / "lab_recent.json"
    write_atomic(p, json.dumps(doc, separators=(",", ":"), allow_nan=False))
    log.info("nq to %s, vxn to %s", doc["daily"][-1], doc["vxn"][-1])
    if a.no_publish:
        return 0
    if not (cfg.supabase_url and cfg.supabase_key):
        log.error("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set")
        return 1
    from .publish import _upload
    _upload(cfg, p, "lab_recent.json", 300)
    log.info("published lab_recent.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
