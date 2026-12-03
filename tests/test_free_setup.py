"""Free setup (GitHub Actions + Massive free): catch-up slot, 403 = not out yet, one request per session."""
import json
from datetime import date, datetime

import pandas as pd

from tofc_internals import job
from tofc_internals.calendar import NY
from tofc_internals.providers.cache import BarCache, CachedProvider
from tofc_internals.providers.fixture import FixtureProvider
from tofc_internals.providers.http import get_json

AS_OF = date(2026, 12, 2)


def _cfg(tmp_path, **kw):
    cfg = job.Config(provider="fixture", cache_dir=tmp_path / "cache", constituents_dir=tmp_path / "const",
                     output_dir=tmp_path / "out")
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def test_catchup_skips_when_published_file_is_current(tmp_path):
    cfg = _cfg(tmp_path)
    assert job.run(cfg, as_of=AS_OF, now=datetime(2026, 12, 3, 0, 40, tzinfo=NY), dry_run=True, fixtures=True) == 0
    before = (cfg.output_dir / "internals_latest.json").stat().st_mtime_ns
    assert job.run(cfg, slot="catchup", now=datetime(2026, 12, 3, 2, 40, tzinfo=NY), dry_run=True, fixtures=True) == 0
    assert (cfg.output_dir / "internals_latest.json").stat().st_mtime_ns == before


def test_catchup_incomplete_is_quiet_early_and_fails_late(tmp_path, monkeypatch):
    orig = FixtureProvider.daily_closes
    monkeypatch.setattr(FixtureProvider, "daily_closes", lambda self, t, s, e: orig(self, t, s, e).iloc[:-1])
    cfg = _cfg(tmp_path)
    early = job.run(cfg, slot="catchup", now=datetime(2026, 12, 3, 0, 40, tzinfo=NY), dry_run=True, fixtures=True)
    late = job.run(cfg, slot="catchup", now=datetime(2026, 12, 3, 6, 50, tzinfo=NY), dry_run=True, fixtures=True)
    assert early == job.EXIT_OK and late == job.EXIT_INCOMPLETE
    assert not (cfg.output_dir / "internals_latest.json").exists()


def test_github_cron_runs_after_midnight_new_york_in_both_seasons():
    from zoneinfo import ZoneInfo
    utc = ZoneInfo("UTC")
    for d in (date(2026, 1, 14), date(2026, 7, 15)):
        firsts = datetime(d.year, d.month, d.day, 5, 40, tzinfo=utc).astimezone(NY)
        lasts = datetime(d.year, d.month, d.day, 11, 50, tzinfo=utc).astimezone(NY)
        assert firsts.hour in (0, 1)                       # after midnight ET: Massive free data is out
        assert lasts.time() >= job.CATCHUP_ALERT_AFTER     # the last try is the one that alerts


class _Resp:
    def __init__(self, code): self.status_code = code
    def json(self): return {}
    def raise_for_status(self): raise AssertionError("should not raise")


class _Sess:
    def __init__(self, code): self.code = code
    def get(self, *a, **k): return _Resp(self.code)


def test_403_means_not_out_yet():
    assert get_json(_Sess(403), "https://api.massive.com/v2/aggs/grouped/locale/us/market/stocks/2026-12-03") is None


class _Grouped:
    name = "g"
    grouped = True

    def __init__(self):
        self.calls = []
        self.fx = FixtureProvider()

    def daily_closes(self, tickers, start, end):
        self.calls.append((len(tickers), start, end))
        return self.fx.daily_closes(tickers, start, end)


def test_grouped_vendor_never_refetches_history_for_a_new_ticker(tmp_path):
    inner = _Grouped()
    cp = CachedProvider(inner, BarCache(tmp_path / "b.sqlite"))
    cp.daily_closes(["TK01", "TK02"], date(2026, 6, 1), date(2026, 11, 30))
    cp.daily_closes(["TK01", "TK02", "TK03"], date(2026, 6, 1), date(2026, 12, 2))
    assert len(inner.calls) == 2
    n, start, end = inner.calls[1]
    assert n == 3 and start >= date(2026, 11, 27)        # tail only, not back to June


def test_grouped_vendor_ignores_old_dates_of_removed_tickers(tmp_path):
    inner = _Grouped()
    cp = CachedProvider(inner, BarCache(tmp_path / "b.sqlite"))
    cp.daily_closes(["OLD1", "TK01"], date(2026, 3, 2), date(2026, 3, 31))     # OLD1 last fetched in March
    cp.daily_closes(["TK01"], date(2026, 3, 2), date(2026, 11, 30))
    inner.calls.clear()
    cp.daily_closes(["TK01", "TK02"], date(2026, 6, 1), date(2026, 12, 2))
    assert len(inner.calls) == 1 and inner.calls[0][1] >= date(2026, 11, 27)


def test_massive_grouped_response_is_parsed(monkeypatch):
    from tofc_internals.providers.massive import MassiveProvider
    calls = []

    class R:
        def __init__(self, url, params):
            self.status_code = 403 if url.endswith("2026-12-02") else 200
            self.url, self.params = url, params
        def json(self):
            d = self.url.rsplit("/", 1)[1]
            return {"results": [{"T": "AAPL", "c": 100 + int(d[-2:])}, {"T": "BRK.B", "c": 500.5}, {"T": "ZZZZ", "c": 1}]}
        def raise_for_status(self): pass

    p = MassiveProvider("k", per_minute=0)
    monkeypatch.setattr(p._http, "get", lambda url, params=None, timeout=None: calls.append(url) or R(url, params))
    df = p.daily_closes(["AAPL", "BRK.B", "MSFT"], date(2026, 11, 27), date(2026, 12, 2))
    assert [d.isoformat() for d in df.index] == ["2026-11-27", "2026-11-30", "2026-12-01"]   # 12-02 not out yet (403)
    assert len(calls) == 4                                   # one request per session
    assert df.loc[date(2026, 11, 30), "AAPL"] == 130 and df.loc[date(2026, 12, 1), "BRK.B"] == 500.5
    assert df["MSFT"].isna().all() and "ZZZZ" not in df.columns


def test_publish_headers_for_both_supabase_key_kinds(tmp_path, monkeypatch):
    from tofc_internals import publish as pub
    sent = []
    monkeypatch.setattr(pub.requests, "post", lambda url, headers=None, data=None, timeout=None: sent.append((url, headers)) or type("R", (), {"status_code": 200})())
    f = tmp_path / "internals_latest.json"; f.write_text("{}")
    for key in ("sb_secret_abc", "eyJhbGciOi.legacy"):
        cfg = job.Config(supabase_url="https://x.supabase.co", supabase_key=key, supabase_bucket="internals")
        pub.publish(cfg, f, f)
    new, old = sent[0][1], sent[2][1]
    assert new["apikey"] == "sb_secret_abc" and "Authorization" not in new
    assert old["Authorization"] == "Bearer eyJhbGciOi.legacy"
    assert sent[1][0] == "https://x.supabase.co/storage/v1/object/internals/internals_latest.json"
