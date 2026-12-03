"""Acceptance 4 and 7: schema, alignment, NYSE as-of, and a fixture dry-run of the job."""
import copy
import json
from datetime import date, datetime

import pytest

from tofc_internals import job
from tofc_internals.calendar import NY
from tofc_internals.providers.fixture import FixtureProvider
from tofc_internals.schema import SchemaError, validate

AS_OF = date(2026, 12, 2)
NOW = datetime(2026, 12, 3, 0, 40, tzinfo=NY)


def _cfg(tmp_path, **kw):
    cfg = job.Config(provider="fixture", cache_dir=tmp_path / "cache", constituents_dir=tmp_path / "const",
                     output_dir=tmp_path / "out")
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


@pytest.fixture(scope="module")
def doc(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("job")
    cfg = _cfg(tmp)
    assert job.run(cfg, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True) == job.EXIT_OK
    return json.loads((cfg.output_dir / "internals_latest.json").read_text())


def test_dry_run_writes_valid_latest_and_dated(doc, tmp_path):
    validate(doc)
    assert doc["meta"]["as_of_session"] == "2026-12-02"
    assert doc["net_premium"] is None
    assert doc["meta"]["rotation_note"] == "Open relative-strength approximation, not an official Relative Rotation Graph."


def test_arrays_are_aligned(doc):
    n = len(doc["sessions"])
    for key in ("sma20", "sma50", "coverage20", "coverage50"):
        assert all(len(v) == n for v in doc["breadth"][key].values())
    assert all(len(v) == n for v in doc["rotation"]["series"].values())
    assert len(doc["benchmarks"]["QQQ"]) == n


def test_breadth_values_one_decimal(doc):
    for arr in doc["breadth"]["sma20"].values():
        for v in arr:
            assert v is None or (0 <= v <= 100 and round(v, 1) == v)


def test_schema_rejects_bad_documents(doc):
    bad = copy.deepcopy(doc)
    bad["breadth"]["sma20"]["Technology"].pop()
    with pytest.raises(SchemaError):
        validate(bad)
    bad = copy.deepcopy(doc)
    bad["sessions"][-1] = "2026-11-26"                     # Thanksgiving, not a session
    bad["meta"]["as_of_session"] = "2026-11-26"
    with pytest.raises(SchemaError):
        validate(bad)
    bad = copy.deepcopy(doc)
    bad["benchmarks"]["QQQ"][0]["adj_close"] = 512.3       # raw price on a dev licence
    with pytest.raises(SchemaError):
        validate(bad)


def test_dev_licence_redacts_raw_prices(doc):
    assert doc["meta"]["license_tier"] == "dev" and doc["meta"]["may_display_raw_prices"] is False
    assert all("adj_close" not in p for p in doc["benchmarks"]["QQQ"])
    w = doc["meta"]["windows"]["6M"]
    assert doc["benchmarks"]["QQQ"][w["start_index"]]["rebased_6m"] == 100.0


def test_display_licence_keeps_raw_prices(tmp_path):
    cfg = _cfg(tmp_path, license_tier="display", may_display_raw_prices=True)
    assert job.run(cfg, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True) == job.EXIT_OK
    d = json.loads((cfg.output_dir / "internals_latest.json").read_text())
    assert d["meta"]["may_display_raw_prices"] is True
    assert d["benchmarks"]["QQQ"][-1]["adj_close"] > 0


def test_incomplete_session_keeps_last_good(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    assert job.run(cfg, as_of=date(2026, 12, 1), now=NOW, dry_run=True, fixtures=True) == job.EXIT_OK
    latest = cfg.output_dir / "internals_latest.json"
    before = latest.read_text()

    orig = FixtureProvider.daily_closes

    def no_last_day(self, tickers, start, end):
        df = orig(self, tickers, start, end)
        return df.iloc[:-1]

    monkeypatch.setattr(FixtureProvider, "daily_closes", no_last_day)
    cfg2 = _cfg(tmp_path, cache_dir=tmp_path / "cache2")
    assert job.run(cfg2, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True, slot="guaranteed") == job.EXIT_INCOMPLETE
    assert latest.read_text() == before
    assert job.run(cfg2, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True, slot="attempt") == job.EXIT_OK
    assert latest.read_text() == before


def test_older_run_never_overwrites_newer_latest(tmp_path):
    cfg = _cfg(tmp_path)
    job.run(cfg, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True)
    job.run(cfg, as_of=date(2026, 11, 30), now=NOW, dry_run=True, fixtures=True)
    d = json.loads((cfg.output_dir / "internals_latest.json").read_text())
    assert d["meta"]["as_of_session"] == "2026-12-02"
    assert (cfg.output_dir / "internals_2026-11-30.json").exists()


def test_retry_slot_skips_when_current(tmp_path):
    cfg = _cfg(tmp_path)
    job.run(cfg, as_of=AS_OF, now=NOW, dry_run=True, fixtures=True)
    assert job.run(cfg, slot="retry", now=datetime(2026, 12, 3, 7, 5, tzinfo=NY), dry_run=True, fixtures=True) == job.EXIT_OK


@pytest.mark.parametrize("hhmm,slot", [((18, 5), "attempt"), ((18, 40), None), ((0, 30), "guaranteed"),
                                       ((7, 0), "retry"), ((12, 0), None)])
def test_slot_windows(hhmm, slot):
    assert job.slot_for(datetime(2026, 12, 2, *hhmm, tzinfo=NY)) == slot


def test_utc_cron_hits_each_slot_once_in_both_dst_regimes():
    from zoneinfo import ZoneInfo
    utc = ZoneInfo("UTC")
    for day in (date(2026, 7, 15), date(2026, 12, 15)):
        hits = []
        for h in (4, 5, 11, 12, 22, 23):
            for m in (0, 30):
                s = job.slot_for(datetime(day.year, day.month, day.day, h, m, tzinfo=utc))
                if s:
                    hits.append(s)
        assert sorted(hits) == ["attempt", "guaranteed", "retry"], (day, hits)


def test_published_trails_within_limit(doc):
    import pandas as pd
    from tofc_internals.rotation import trail
    for arr in doc["rotation"]["series"].values():
        f = pd.DataFrame([[p["strength"], p["momentum"]] for p in arr], columns=["strength", "momentum"], dtype=float)
        for pos in range(0, len(f), 7):
            assert len(trail(f, pos)) <= 10
