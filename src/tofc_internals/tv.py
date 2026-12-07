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
from html import unescape as html_unescape
from pathlib import Path

log = logging.getLogger("tofc.tv")

CHANNELS = [
    {"id": "bloomberg", "name": "Bloomberg", "channel": "UCIALMKvObZNtJ6AmdCLP7Lg"},
    {"id": "yahoo", "name": "Yahoo Finance", "channel": "UCEAZeUIeJs0IjQiqTCdVSIg"},
    {"id": "schwab", "name": "Schwab Network", "channel": "UCqoSrYgusd8ZddtMoWhjHYA"},
    {"id": "cnbc", "name": "CNBC", "channel": "UCvJJ_dzjViJCoLf5uKUTwoA"},
]
CANON = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"')
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    # skips the EU cookie consent page
    "Cookie": "CONSENT=YES+cb; SOCS=CAI",
}


def parse_live(html: str, channel: str) -> dict | None:
    """Return {"video", "title", "live", "embeddable"} from a /channel/<id>/live page, or None.

    Strict on purpose: the page must name the live video as its canonical watch URL, the video must
    belong to `channel`, and it must be live now. Anything else (a consent page, a bot check, a
    "no stream right now" page that lists other videos) returns None.
    """
    m = CANON.search(html)
    if not m:
        return None
    vid = m.group(1)
    if f'"channelId":"{channel}"' not in html and f'"externalChannelId":"{channel}"' not in html:
        return None
    if '"isLiveNow":true' not in html:
        return None
    t = re.search(r'<meta name="title" content="([^"]*)"', html)
    title = html_unescape(t.group(1) if t else "").strip()
    embed = '"playableInEmbed":false' not in html
    return {"video": vid, "title": title[:140], "live": True, "embeddable": embed}


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def resolve(channel: str) -> dict | None:
    """/channel/<id>/live names the current stream as its canonical URL; the watch page of that
    video then has to confirm the owner channel and that it is live now."""
    m = CANON.search(fetch(f"https://www.youtube.com/channel/{channel}/live"))
    if not m:
        return None
    info = parse_live(fetch(f"https://www.youtube.com/watch?v={m.group(1)}"), channel)
    return info if info and info["video"] == m.group(1) else None


def build(previous: dict | None = None) -> dict:
    """Verified ids only. A channel that cannot be verified this run keeps the last verified id
    for up to 12 hours (marked stale); after that it is left empty and the dashboard uses its built-in id."""
    now = time.time()
    prev = {c["id"]: c for c in (previous or {}).get("channels", []) if c.get("verified")}
    out = []
    for ch in CHANNELS:
        item = dict(ch)
        try:
            info = resolve(ch["channel"])
        except Exception as e:  # network or YouTube change
            log.warning("%s: %s", ch["id"], e)
            info = None
        if info and info["embeddable"]:
            item.update(info, verified=True, checked_at=int(now))
        elif ch["id"] in prev and now - prev[ch["id"]].get("checked_at", 0) < 12 * 3600:
            p = prev[ch["id"]]
            item.update(video=p["video"], title=p.get("title", ""), live=p.get("live", True),
                        verified=True, checked_at=p["checked_at"], stale=True)
        out.append(item)
        log.info("%s -> %s%s", ch["id"], item.get("video") or "not verified", " (stale)" if item.get("stale") else "")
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
    # always publish: a file without verified ids makes the dashboard fall back to its built-in ids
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
