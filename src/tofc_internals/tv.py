"""TOFC Trader TV: find each channel's current live video on YouTube and publish tv_latest.json.

The dashboard embeds the channels' own official YouTube live streams (youtube-nocookie player).
Some channels (Yahoo Finance) only play through a video id, and a 24/7 stream gets a new id when
it restarts. This job looks up the live id every run so the dashboard follows it.
No video is downloaded or re-hosted; the file only holds ids and titles.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("tofc.tv")

CHANNELS = [
    {"id": "bloomberg", "name": "Bloomberg", "channel": "UCIALMKvObZNtJ6AmdCLP7Lg"},
    {"id": "yahoo", "name": "Yahoo Finance", "channel": "UCEAZeUIeJs0IjQiqTCdVSIg"},
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    # skips the EU cookie consent page
    "Cookie": "CONSENT=YES+cb; SOCS=CAI",
}
VID = re.compile(r'"videoId":"([\w-]{11})"')


def parse_live(html: str) -> dict | None:
    """Return {"video", "title", "live"} from a /channel/<id>/live page, or None."""
    m = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', html)
    vid = m.group(1) if m else None
    if not vid:
        m = VID.search(html)
        vid = m.group(1) if m else None
    if not vid:
        return None
    t = re.search(r'<meta name="title" content="([^"]*)"', html) or re.search(r"<title>([^<]*)</title>", html)
    title = (t.group(1) if t else "").replace(" - YouTube", "").strip()
    live = '"isLiveNow":true' in html or '"isLive":true' in html or "\\u0026live=1" in html
    embed = '"playableInEmbed":false' not in html
    return {"video": vid, "title": title[:140], "live": live, "embeddable": embed}


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def build(previous: dict | None = None) -> dict:
    prev = {c["id"]: c for c in (previous or {}).get("channels", [])}
    out = []
    for ch in CHANNELS:
        item = dict(ch)
        try:
            info = parse_live(fetch(f"https://www.youtube.com/channel/{ch['channel']}/live"))
        except Exception as e:  # network or YouTube change: keep the last good id
            log.warning("%s: %s", ch["id"], e)
            info = None
        if info and info["embeddable"]:
            item.update(info)
        elif ch["id"] in prev and prev[ch["id"]].get("video"):
            item.update({k: prev[ch["id"]][k] for k in ("video", "title", "live") if k in prev[ch["id"]]})
            item["stale"] = True
        out.append(item)
        log.info("%s -> %s", ch["id"], item.get("video"))
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "channels": out}


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="TOFC Trader TV live ids")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args(argv)
    out = Path(os.environ.get("TV_OUTPUT_DIR") or "output")
    out.mkdir(parents=True, exist_ok=True)
    prev_p = out / "tv_published.json"
    prev = json.loads(prev_p.read_text()) if prev_p.exists() else None
    doc = build(prev)
    p = out / "tv_latest.json"
    p.write_text(json.dumps(doc, indent=1))
    if not any(c.get("video") for c in doc["channels"]):
        log.error("no channel resolved; not publishing")
        return 1
    if a.no_publish:
        return 0
    from .publish import _upload
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        log.error("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set")
        return 1

    class C:
        supabase_url, supabase_key, supabase_bucket = url, key, os.environ.get("SUPABASE_BUCKET") or "internals"
    _upload(C, p, "tv_latest.json", 300)
    log.info("published tv_latest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
