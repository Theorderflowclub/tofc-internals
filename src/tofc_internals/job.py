"""Daily job: fetch closes, compute internals, validate, write and publish JSON.

Fails closed: an incomplete vendor session, a schema error or a coverage
collapse keeps the last good artifact and exits non-zero (Railway alerts).

    python -m tofc_internals.job --slot auto          # what the Railway cron runs
    python -m tofc_internals.job --fixtures --dry-run # CI / UI work, no network
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import calendar as cal
from .breadth import breadth_table, to_json_list
from .constituents import (BENCHMARKS, ROW_ORDER, SECTOR_ETFS, Universes, fixture_universes,
                           load_universes)
from .providers import provider_from_env
from .providers.cache import BarCache, CachedProvider
from .rotation import TRAIL, rotation_table
from .schema import ROTATION_NOTE, UNIVERSE_NOTE, SchemaError, validate

log = logging.getLogger("tofc_internals")

EXIT_OK, EXIT_INCOMPLETE, EXIT_INVALID, EXIT_PUBLISH, EXIT_CONFIG = 0, 2, 3, 4, 5
SMA_WINDOWS = (20, 50)
WARMUP_CALENDAR_DAYS = 130      # >= 50-session SMA and ~41-session rotation warmup
WINDOW_MONTHS = {"3M": 3, "6M": 6, "1Y": 12}
SLOTS = {  # ET wall-clock windows the cron may land in (UTC cron covers both DST offsets)
    "attempt": (dtime(18, 0), dtime(18, 30)),
    "guaranteed": (dtime(0, 30), dtime(1, 0)),
    "retry": (dtime(7, 0), dtime(7, 30)),
}
# --slot catchup (GitHub Actions, free data): run whenever the published file is behind the latest
# closed session; an incomplete session is quiet until this ET time, then it fails so GitHub emails you
CATCHUP_ALERT_AFTER = dtime(6, 0)
MIN_TAPE_COVERAGE = 0.90       # share of all names that must print on the as-of session


@dataclass
class Config:
    provider: str = "yfinance"
    license_tier: str = "dev"
    may_display_raw_prices: bool = False
    cache_dir: Path = Path("data/cache")
    constituents_dir: Path = Path("data/constituents")
    output_dir: Path = Path("output")
    supabase_url: str | None = None
    supabase_key: str | None = None
    supabase_bucket: str = "internals"
    publish_dir: Path | None = None
    env: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        e = dict(os.environ if env is None else env)
        tier = (e.get("LICENSE_TIER") or "dev").strip().lower()
        if tier not in ("dev", "internal", "display"):
            raise ValueError("LICENSE_TIER must be dev, internal or display")
        raw = (e.get("MAY_DISPLAY_RAW_PRICES") or "false").strip().lower() in ("1", "true", "yes")
        if raw and tier != "display":
            log.warning("MAY_DISPLAY_RAW_PRICES ignored: LICENSE_TIER is %s, not display", tier)
            raw = False
        return cls(
            provider=(e.get("PRICE_PROVIDER") or "yfinance").strip().lower(),
            license_tier=tier,
            may_display_raw_prices=raw,
            cache_dir=Path(e.get("INTERNALS_CACHE_DIR") or "data/cache"),
            constituents_dir=Path(e.get("INTERNALS_CONSTITUENTS_DIR") or "data/constituents"),
            output_dir=Path(e.get("INTERNALS_OUTPUT_DIR") or "output"),
            supabase_url=e.get("SUPABASE_URL") or None,
            supabase_key=e.get("SUPABASE_SERVICE_ROLE_KEY") or None,
            supabase_bucket=e.get("SUPABASE_BUCKET") or "internals",
            publish_dir=Path(e["PUBLISH_DIR"]) if e.get("PUBLISH_DIR") else None,
            env=e,
        )


# ---------------------------------------------------------------- helpers

def months_back(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + (d.month - 1) - months, 12)
    m += 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    raise ValueError(d)


def slot_for(now: datetime) -> str | None:
    t = now.astimezone(cal.NY).time()
    for name, (lo, hi) in SLOTS.items():
        if lo <= t < hi:
            return name
    return None


def _num(v) -> float | None:
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)


def read_artifact(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text())
        validate(doc)
        return doc
    except Exception:
        return None


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# ---------------------------------------------------------------- core

class IncompleteSession(RuntimeError):
    pass


def check_complete(closes: pd.DataFrame, universes: Universes, as_of: date) -> dict:
    if as_of not in closes.index:
        raise IncompleteSession(f"vendor has no rows for {as_of}")
    row = closes.loc[as_of]
    missing_bench = [t for t in SECTOR_ETFS + BENCHMARKS if pd.isna(row.get(t))]
    if missing_bench:
        raise IncompleteSession(f"missing ETF/benchmark closes on {as_of}: {missing_bench}")
    names = universes.all_tickers()
    printed = float(row.reindex(names).notna().mean())
    if printed < MIN_TAPE_COVERAGE:
        raise IncompleteSession(f"only {printed:.0%} of names printed on {as_of}")
    return {"tape_coverage": round(printed, 3)}


def build_document(closes: pd.DataFrame, universes: Universes, as_of: date, cfg: Config,
                   generated: datetime | None = None) -> dict:
    vis_start = months_back(as_of, 12)
    visible = [d for d in closes.index if vis_start < d <= as_of]
    iso = [d.isoformat() for d in visible]
    members = {label: universes.members[label] for label in ROW_ORDER}

    breadth: dict = {"size": {label: len(m) for label, m in members.items()}}
    for n in SMA_WINDOWS:
        table = breadth_table(closes, members, n)
        breadth[f"sma{n}"] = {k: to_json_list(v.pct.reindex(visible)) for k, v in table.items()}
        breadth[f"coverage{n}"] = {k: to_json_list(v.coverage.reindex(visible)) for k, v in table.items()}
        breadth[f"valid{n}"] = {k: [int(x) for x in v.valid.reindex(visible).fillna(0)] for k, v in table.items()}

    windows = {}
    for key, months in WINDOW_MONTHS.items():
        start_day = months_back(as_of, months)
        idx = next(i for i, d in enumerate(visible) if d > start_day)
        windows[key] = {"start": iso[idx], "start_index": idx}

    show_raw = cfg.may_display_raw_prices and cfg.license_tier == "display"
    benchmarks = {}
    for b in ("QQQ", "SPY"):
        s = closes[b].reindex(visible)
        rebased = {}
        for key, w in windows.items():
            base_s = s.iloc[w["start_index"]:].dropna()
            base = base_s.iloc[0] if len(base_s) else np.nan
            rb = (100.0 * s / base).round(2)
            rb.iloc[: w["start_index"]] = np.nan
            rebased[key] = rb
        pts = []
        for i, d in enumerate(iso):
            p = {"date": d, "rebased_3m": _num(rebased["3M"].iloc[i]), "rebased_6m": _num(rebased["6M"].iloc[i]),
                 "rebased_1y": _num(rebased["1Y"].iloc[i])}
            if show_raw:
                p["adj_close"] = _num(round(float(s.iloc[i]), 2)) if pd.notna(s.iloc[i]) else None
            pts.append(p)
        benchmarks[b] = pts

    def rot_json(bench: str) -> dict:
        out = {}
        for etf, frame in rotation_table(closes, SECTOR_ETFS, bench).items():
            f = frame.reindex(visible).round(3)
            out[etf] = [{"date": d, "strength": _num(f["strength"].iloc[i]), "momentum": _num(f["momentum"].iloc[i])}
                        for i, d in enumerate(iso)]
        return out

    generated = (generated or cal.now_et()).astimezone(cal.NY)
    return {
        "meta": {
            "product": "TOFC Internals",
            "schema_version": 1,
            "as_of_session": as_of.isoformat(),
            "as_of_et": generated.isoformat(timespec="seconds"),
            "timezone": "America/New_York",
            "calendar": "NYSE",
            "calendar_engine": cal.calendar_engine(),
            "sma_windows": list(SMA_WINDOWS),
            "rotation_method": "open_zscore_approx_v1",
            "rotation_benchmark": "SPY",
            "rotation_trail_sessions": TRAIL,
            "rotation_note": ROTATION_NOTE,
            "universe_note": UNIVERSE_NOTE,
            "price_source": cfg.provider,
            "license_tier": cfg.license_tier,
            "may_display_raw_prices": bool(show_raw),
            "universes": universes.meta(),
            "windows": windows,
        },
        "sessions": iso,
        "benchmarks": benchmarks,
        "breadth": breadth,
        "rotation": {"benchmark": "SPY", "series": rot_json("SPY"), "alt": {"QQQ": rot_json("QQQ")}},
        "net_premium": None,  # v2: net call minus net put premium by ticker (separate licence check)
    }


def summarize(doc: dict) -> dict:
    last = len(doc["sessions"]) - 1
    cov_min = {k: min((v[last] for v in doc["breadth"][f"coverage{k}"].values()), default=None) for k in (20, 50)}
    nulls = sum(v is None for k in ("sma20", "sma50") for arr in doc["breadth"][k].values() for v in arr)
    return {"session": doc["meta"]["as_of_session"], "provider": doc["meta"]["price_source"],
            "sp500": doc["meta"]["universes"]["sp500"]["count"], "ndx": doc["meta"]["universes"]["ndx"]["count"],
            "coverage_min_last": cov_min, "null_cells": nulls, "sessions": len(doc["sessions"])}


def run(cfg: Config, *, slot: str = "manual", as_of: date | None = None, now: datetime | None = None,
        dry_run: bool = False, fixtures: bool = False) -> int:
    t0 = time.monotonic()
    now = (now or cal.now_et()).astimezone(cal.NY)
    if slot == "auto":
        slot = slot_for(now) or ""
        if not slot:
            log.info("outside scheduled ET windows (%s ET); nothing to do", now.strftime("%H:%M"))
            return EXIT_OK
    if as_of:
        target = as_of
    elif slot == "catchup" and cfg.provider == "massive":
        # Massive's free plan serves a session only after midnight ET, so a catch-up run in the
        # evening aims at the session before (it would otherwise get a 403 and fail)
        target = cal.latest_closed_session(now - timedelta(hours=8))
    else:
        target = cal.latest_closed_session(now)
    if not cal.is_session(target):
        log.error("%s is not an NYSE session", target)
        return EXIT_CONFIG

    latest_path = cfg.output_dir / "internals_latest.json"
    existing = read_artifact(latest_path)
    if (slot in ("retry", "catchup") and existing and existing["meta"]["as_of_session"] >= target.isoformat()
            and existing["meta"].get("license_tier") == cfg.license_tier):
        log.info("%s slot: latest artifact already covers %s; skipping", slot, target)
        return EXIT_OK

    if fixtures or cfg.provider == "fixture":
        from .providers.fixture import FixtureProvider
        universes = fixture_universes(target)
        inner = FixtureProvider(as_of=target)
        cfg.provider = "fixture"
    else:
        universes = load_universes(cfg.constituents_dir, now.date())
        inner = provider_from_env(cfg.env)
    provider = CachedProvider(inner, BarCache(cfg.cache_dir / "bars.sqlite"))

    start = months_back(target, 12) - timedelta(days=WARMUP_CALENDAR_DAYS)
    tickers = universes.all_tickers() + SECTOR_ETFS + BENCHMARKS
    raw = provider.daily_closes(tickers, start, target)
    nyse = cal.sessions(start, target)
    closes = raw.reindex(index=nyse, columns=tickers)
    closes = closes.loc[: target]

    try:
        tape = check_complete(closes, universes, target)
    except IncompleteSession as exc:
        if slot == "attempt":
            log.info("18:00 attempt: %s; will try again at 00:30 ET", exc)
            return EXIT_OK
        if slot == "catchup" and now.time() < CATCHUP_ALERT_AFTER:
            log.info("catch-up: %s; the next scheduled run will try again", exc)
            return EXIT_OK
        log.error("incomplete session, keeping last good artifact: %s", exc)
        return EXIT_INCOMPLETE

    doc = build_document(closes, universes, target, cfg, generated=now)
    try:
        validate(doc)
    except SchemaError as exc:
        log.error("generated JSON failed validation, keeping last good artifact: %s", exc)
        return EXIT_INVALID
    s = summarize(doc)
    for label in ROW_ORDER:
        if doc["breadth"]["sma20"][label][-1] is None:
            log.error("coverage collapse for %s on %s, keeping last good artifact", label, target)
            return EXIT_INCOMPLETE

    text = json.dumps(doc, separators=(",", ":"), allow_nan=False)
    dated = cfg.output_dir / f"internals_{target.isoformat()}.json"
    write_atomic(dated, text)
    if existing and existing["meta"]["as_of_session"] > target.isoformat():
        log.info("latest artifact is newer (%s); not overwriting it", existing["meta"]["as_of_session"])
    else:
        write_atomic(latest_path, text)

    code = EXIT_OK
    if not dry_run:
        from .publish import PublishError, publish
        try:
            where = publish(cfg, latest_path, dated)
            log.info("published to %s", where)
        except PublishError as exc:
            log.error("publish failed: %s", exc)
            code = EXIT_PUBLISH
    log.info("session=%s provider=%s sp500=%d ndx=%d tape=%.3f coverage_min20=%.3f coverage_min50=%.3f "
             "null_cells=%d out=%s elapsed=%.1fs", s["session"], s["provider"], s["sp500"], s["ndx"],
             tape["tape_coverage"], s["coverage_min_last"][20], s["coverage_min_last"][50], s["null_cells"],
             latest_path, time.monotonic() - t0)
    return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="TOFC Internals daily job")
    ap.add_argument("--slot", default="manual", choices=["auto", "manual", "attempt", "guaranteed", "retry", "catchup"])
    ap.add_argument("--as-of", type=date.fromisoformat, help="session to compute (default: latest closed)")
    ap.add_argument("--dry-run", action="store_true", help="write local files only, do not publish")
    ap.add_argument("--fixtures", action="store_true", help="use synthetic fixture prices (no network)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = Config.from_env()
    except ValueError as exc:
        log.error("%s", exc)
        return EXIT_CONFIG
    return run(cfg, slot=a.slot, as_of=a.as_of, dry_run=a.dry_run, fixtures=a.fixtures)


if __name__ == "__main__":
    sys.exit(main())
