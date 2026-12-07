from tofc_internals import tv


def test_parse_live_canonical():
    html = ('<link rel="canonical" href="https://www.youtube.com/watch?v=KQp-e_XQnDE">'
            '<meta name="title" content="Yahoo Finance 24/7 Stream"> "isLiveNow":true "playableInEmbed":true')
    r = tv.parse_live(html)
    assert r == {"video": "KQp-e_XQnDE", "title": "Yahoo Finance 24/7 Stream", "live": True, "embeddable": True}


def test_parse_live_not_embeddable():
    r = tv.parse_live('"videoId":"QB5BNdBFujE" "playableInEmbed":false')
    assert r["video"] == "QB5BNdBFujE" and r["embeddable"] is False


def test_parse_live_none():
    assert tv.parse_live("<html>nothing</html>") is None


def test_build_keeps_previous_on_failure(monkeypatch):
    def boom(url):
        raise OSError("blocked")
    monkeypatch.setattr(tv, "fetch", boom)
    prev = {"channels": [{"id": "yahoo", "video": "KQp-e_XQnDE", "title": "Y", "live": True}]}
    doc = tv.build(prev)
    y = [c for c in doc["channels"] if c["id"] == "yahoo"][0]
    assert y["video"] == "KQp-e_XQnDE" and y["stale"] is True
    b = [c for c in doc["channels"] if c["id"] == "bloomberg"][0]
    assert "video" not in b
