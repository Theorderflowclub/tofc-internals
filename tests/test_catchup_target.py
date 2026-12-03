from datetime import date, datetime
from tofc_internals import calendar as cal
from tofc_internals import job


def test_catchup_massive_evening_targets_previous_session(monkeypatch, tmp_path):
    seen = {}
    cfg = job.Config.from_env({"PRICE_PROVIDER": "massive", "MASSIVE_API_KEY": "x", "OUTPUT_DIR": str(tmp_path)})
    def stop(*a, **k):
        raise SystemExit
    monkeypatch.setattr(job, "read_artifact", lambda p: {"meta": {"as_of_session": "2026-12-02", "license_tier": cfg.license_tier}})
    rc = job.run(cfg, slot="catchup", now=datetime(2026, 12, 3, 17, 17, tzinfo=cal.NY))
    assert rc == job.EXIT_OK   # Dec 2 already published -> skip, no 403 failure
