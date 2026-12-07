from tofc_internals import tv

Y = "UCEAZeUIeJs0IjQiqTCdVSIg"
LIVE = ('<link rel="canonical" href="https://www.youtube.com/watch?v=KQp-e_XQnDE">'
        '<meta name="title" content="Yahoo Finance 24/7 Stream: Daily &amp; more"> "channelId":"%s" "isLiveNow":true "playableInEmbed":true' % Y)


def test_parse_live_ok():
    r = tv.parse_live(LIVE, Y)
    assert r == {"video": "KQp-e_XQnDE", "title": "Yahoo Finance 24/7 Stream: Daily & more", "live": True, "embeddable": True}


def test_parse_live_other_channel_rejected():
    assert tv.parse_live(LIVE.replace(Y, "UCxxxxxxxxxxxxxxxxxxxxxx"), Y) is None


def test_parse_live_not_live_rejected():
    assert tv.parse_live(LIVE.replace('"isLiveNow":true', '"isLiveNow":false'), Y) is None


def test_parse_live_no_canonical_rejected():
    # a consent or bot page that only lists other videos
    assert tv.parse_live('"videoId":"ev2FcqpKbyk" "channelId":"%s" "isLiveNow":true' % Y, Y) is None


def test_build_keeps_recent_verified_only(monkeypatch):
    def boom(url):
        raise OSError("blocked")
    monkeypatch.setattr(tv, "fetch", boom)
    now = int(tv.time.time())
    prev = {"channels": [{"id": "yahoo", "video": "KQp-e_XQnDE", "verified": True, "checked_at": now - 600},
                         {"id": "bloomberg", "video": "oMuwg4SxBSY"}]}  # unverified: ignored
    doc = tv.build(prev)
    y = [c for c in doc["channels"] if c["id"] == "yahoo"][0]
    b = [c for c in doc["channels"] if c["id"] == "bloomberg"][0]
    assert y["video"] == "KQp-e_XQnDE" and y["stale"] and y["verified"]
    assert "video" not in b


def test_build_drops_old_verified(monkeypatch):
    monkeypatch.setattr(tv, "fetch", lambda url: "<html></html>")
    prev = {"channels": [{"id": "yahoo", "video": "KQp-e_XQnDE", "verified": True, "checked_at": 1}]}
    y = [c for c in tv.build(prev)["channels"] if c["id"] == "yahoo"][0]
    assert "video" not in y


def test_resolve_two_pages(monkeypatch):
    pages = {"https://www.youtube.com/channel/%s/live" % Y: '<link rel="canonical" href="https://www.youtube.com/watch?v=KQp-e_XQnDE">',
             "https://www.youtube.com/watch?v=KQp-e_XQnDE": LIVE}
    monkeypatch.setattr(tv, "fetch", lambda url: pages[url])
    assert tv.resolve(Y)["video"] == "KQp-e_XQnDE"
