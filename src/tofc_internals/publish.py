"""Publish the artifact to Supabase Storage (preferred) or a static folder.

The service-role key is a Railway variable only. It is never logged and never
belongs in the dashboard; the dashboard reads the public object URL.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import requests


class PublishError(RuntimeError):
    pass


def public_url(supabase_url: str, bucket: str, name: str = "internals_latest.json") -> str:
    return f"{supabase_url.rstrip('/')}/storage/v1/object/public/{bucket}/{name}"


def _upload(cfg, path: Path, name: str, cache_seconds: int) -> None:
    url = f"{cfg.supabase_url.rstrip('/')}/storage/v1/object/{cfg.supabase_bucket}/{name}"
    headers = {"apikey": cfg.supabase_key, "Content-Type": "application/json", "x-upsert": "true",
               "cache-control": f"max-age={cache_seconds}"}
    if not cfg.supabase_key.startswith("sb_"):
        # legacy service_role JWT; the newer sb_secret_ keys go in the apikey header only
        headers["Authorization"] = f"Bearer {cfg.supabase_key}"
    r = requests.post(url, headers=headers, data=path.read_bytes(), timeout=60)
    if r.status_code >= 300:
        raise PublishError(f"Supabase upload of {name} returned HTTP {r.status_code}")


def publish(cfg, latest: Path, dated: Path) -> str:
    if cfg.supabase_url and cfg.supabase_key:
        _upload(cfg, dated, dated.name, 86400)
        _upload(cfg, latest, latest.name, 300)
        return public_url(cfg.supabase_url, cfg.supabase_bucket)
    if cfg.publish_dir:
        cfg.publish_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dated, cfg.publish_dir / dated.name)
        shutil.copy2(latest, cfg.publish_dir / latest.name)
        return str(cfg.publish_dir / latest.name)
    raise PublishError("no publish target: set SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY, or PUBLISH_DIR")
