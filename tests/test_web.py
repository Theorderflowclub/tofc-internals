"""Acceptance 5 and 6: colour scale endpoints and the licence guard in a real browser."""
import json
import shutil
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def node(js: str) -> str:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    out = subprocess.run(["node", "-e", js], cwd=WEB, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def test_colour_scale_endpoints():
    got = json.loads(node("const I=require('./internals.js');console.log(JSON.stringify([I.colorFor(0),I.colorFor(50),I.colorFor(100),I.colorFor(null),I.colors]))"))
    c0, c50, c100, cnull, colors = got
    assert c0 == colors["red"] == "#EF4444"
    assert c50 == colors["yellow"] == "#FACC15"
    assert c100 == "#8DE61E"
    assert cnull is None


def test_front_end_calendar_matches_python():
    from datetime import date
    from tofc_internals import calendar as cal
    days = [d.isoformat() for d in cal.sessions(date(2025, 1, 1), date(2027, 12, 31))]
    js = ("const I=require('./internals.js');const out=[];let d=new Date(Date.UTC(2025,0,1));"
          "while(d<=new Date(Date.UTC(2027,11,31))){const s=d.toISOString().slice(0,10);if(I.isSession(s))out.push(s);"
          "d=new Date(d.getTime()+864e5)}console.log(JSON.stringify(out))")
    assert json.loads(node(js)) == days


def test_stale_rule():
    js = ("const I=require('./internals.js');const now=new Date('2026-12-03T15:00:00Z');"
          "console.log(JSON.stringify([I.isStale('2026-12-02',now),I.isStale('2026-12-01',now),I.isStale('2026-11-30',now)]))")
    assert json.loads(node(js)) == [False, True, True]  # prev session on Thu 3 Dec is Wed 2 Dec


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    pw = pytest.importorskip("playwright.sync_api")
    site = tmp_path_factory.mktemp("site")
    for f in ("index.html", "internals.css", "internals.js"):
        shutil.copy(WEB / f, site / f)
    sample = json.loads((WEB / "sample" / "internals_latest.json").read_text())
    assert sample["meta"]["license_tier"] == "dev"
    (site / "dev.json").write_text(json.dumps(sample))
    disp = json.loads(json.dumps(sample))
    disp["meta"]["license_tier"] = "display"
    (site / "display.json").write_text(json.dumps(disp))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
    httpd.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", pw
    httpd.shutdown()


def _page(pw, url):
    p = pw.sync_playwright().start()
    b = p.chromium.launch()
    page = b.new_page(viewport={"width": 1366, "height": 900})
    page.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    page.goto(url)
    page.wait_for_timeout(500)
    return p, b, page


def test_dev_file_refused_without_flag(server):
    base, pw = server
    p, b, page = _page(pw, f"{base}/index.html?src=dev.json")
    assert "in preview and not enabled for members yet" in page.inner_text("body")
    assert page.locator("[data-ti-scroll] svg").count() == 0
    b.close(); p.stop()


def test_dev_flag_previews_derived_charts_without_raw_dollars(server):
    base, pw = server
    p, b, page = _page(pw, f"{base}/index.html?src=dev.json&internals_dev=1")
    assert page.locator("[data-ti-scroll] svg rect").count() > 500
    assert page.locator("[data-ti-map] svg").count() == 1
    box = page.locator("[data-ti-scroll] svg").bounding_box()
    page.mouse.move(box["x"] + box["width"] - 10, box["y"] + 97)
    tip = page.locator(".ti-tip").inner_text()
    assert "Nasdaq-100" in tip and "%" in tip and "(ET)" in tip and "$" not in tip
    page.mouse.move(box["x"] + box["width"] - 10, box["y"] + 30)
    assert "$" not in page.locator(".ti-tip").inner_text()
    # toggles update without reload
    page.click("[data-ti-range='3M']"); page.click("[data-ti-sma='50']")
    assert page.locator("[data-ti-sma='50']").get_attribute("aria-pressed") == "true"
    assert "$" not in page.inner_text("body")
    b.close(); p.stop()


def test_display_licence_renders_without_flag(server):
    base, pw = server
    p, b, page = _page(pw, f"{base}/index.html?src=display.json")
    assert page.locator("[data-ti-map] svg").count() == 1
    b.close(); p.stop()


def test_missing_file_shows_empty_state(server):
    base, pw = server
    p, b, page = _page(pw, f"{base}/index.html?src=nope.json")
    assert "not in yet" in page.inner_text("body")
    b.close(); p.stop()


def test_copy_rules():
    text = "".join((WEB / f).read_text() for f in ("internals.js", "internals.css", "index.html", "dashboard-snippet.html"))
    for banned in ("Flow Compass", "Flowseeker", "RRG", "JdK"):
        assert banned not in text
    assert "orange" not in text.lower()
    assert "not an official Relative Rotation Graph" in text
