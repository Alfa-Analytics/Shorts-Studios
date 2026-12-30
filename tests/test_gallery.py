"""The read-only shorts gallery for the tailnet (OWNER 2026-12-04): the three Desktop folders, streamed with ranges,
nothing outside those folders reachable, nothing writable."""

from __future__ import annotations

import json
import socket
from pathlib import Path
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pipeline import approvals, gallery
from pipeline.config import Config


STATE: dict = {}


@pytest.fixture()
def site(tmp_path, monkeypatch):
    desk, root, cache = tmp_path / "Desktop", tmp_path / "root", tmp_path / "cache"
    for sec in gallery.SECTIONS.values():
        (desk / sec[0]).mkdir(parents=True)
    (desk / "Educational Shorts" / "What is RAG - s01 (pjabc123456).mp4").write_bytes(bytes(range(256)) * 4)
    (desk / "LinkedIn Project Shorts" / "A CRM that updates itself - s01 (pjdef654321).mp4").write_bytes(b"x" * 100)
    (desk / "Finalized Shorts" / "Old short - explainer cards.mp4").write_bytes(b"y" * 10)
    (desk / "secret.mp4").write_bytes(b"no")
    run = root / "runs_app" / "pjabc123456"
    run.mkdir(parents=True)
    (run / "scripts.json").write_text(json.dumps({"scripts": [{"short_id": "s01", "caption": "RAG in one minute.", "hashtags": ["AI", "#RAG"]}]}))
    li = root / "runs_app" / "pjdef654321" / "out"
    li.mkdir(parents=True)
    (li / "s01.linkedin.txt").write_text("We built a CRM pipeline.", encoding="utf-8")
    monkeypatch.setattr(gallery, "_probe", lambda f, c: {"duration": 61.5, "width": 1080, "height": 1920})
    STATE["queued"] = []
    monkeypatch.setattr(gallery, "preview_later", lambda f, c=None: STATE["queued"].append(f.name))  # no real ffmpeg in tests
    STATE["desk"], STATE["cache"] = desk, cache
    calls = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), gallery.make_handler(desk, root, cache, cfg_fn=Config, after=lambda c, i, v: calls.append((i, v))))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    STATE["calls"] = calls
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def post(url: str, body: dict, ctype: str = "application/json", headers: dict | None = None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": ctype, **(headers or {})})
    try:
        r = urllib.request.urlopen(req, timeout=5)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw.startswith(b"{") else {})


def get(url: str, headers: dict | None = None):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5)


def test_the_gallery_lists_the_three_folders_with_their_post_texts(site):
    assert b"<b>Alfa Studio </b>" in get(site + "/?embed=1").read()
    d = json.loads(get(site + "/api/videos").read())
    secs = {s["id"]: s for s in d["sections"]}
    assert list(secs) == ["educational", "linkedin", "finalized", "selfexplained"] and secs["linkedin"]["frame"] == "4:5"
    edu = secs["educational"]["videos"][0]
    assert edu["title"] == "What is RAG" and edu["run"] == "pjabc123456" and edu["duration"] == 61.5
    assert edu["text"] == "RAG in one minute.\n\n#AI #RAG"
    assert secs["linkedin"]["videos"][0]["text"] == "We built a CRM pipeline."
    assert secs["finalized"]["videos"][0]["text"] == "" and secs["finalized"]["videos"][0]["version"] == "explainer cards"


def test_videos_stream_with_ranges_and_nothing_else_is_reachable(site):
    name = urllib.parse.quote("What is RAG - s01 (pjabc123456).mp4")
    r = get(f"{site}/video/educational/{name}", {"Range": "bytes=10-19"})
    assert r.status == 206 and r.headers["Content-Range"] == "bytes 10-19/1024" and r.read() == bytes(range(10, 20))
    assert len(get(f"{site}/video/educational/{name}").read()) == 1024
    assert "attachment" in get(f"{site}/download/educational/{name}").headers["Content-Disposition"]
    for bad in ("/video/educational/..%2Fsecret.mp4", "/video/nope/x.mp4", "/video/finalized/secret.mp4", "/api/status", "/runs_app/x"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(site + bad)
        assert e.value.code == 404
    assert post(site + "/api/videos", {})[0] == 405  # read only, except the review actions


def test_the_supervisor_approves_on_the_site_and_only_approved_videos_go_to_the_calendar(site):
    d = json.loads(get(site + "/api/videos").read())
    edu = d["sections"][0]["videos"][0]
    assert edu["review"]["status"] == "waiting" and edu["id"] == approvals.item_id("educational", edu["name"])
    li = d["sections"][1]["videos"][0]
    assert li["review"]["status"] == "waiting"  # LinkedIn shorts are reviewed too
    # a comment is needed unless approving; plain form posts (a page elsewhere) are refused; unknown videos too
    assert post(site + "/api/review", {"id": edu["id"], "verdict": "rejected"})[0] == 400
    assert post(site + "/api/review", {"id": edu["id"], "verdict": "approved"}, ctype="text/plain")[0] == 415
    assert post(site + "/api/review", {"id": "nope", "verdict": "approved"})[0] == 404
    assert post(site + "/api/review/calendar", {"id": edu["id"]})[0] == 400  # not approved yet: never into the calendar
    assert STATE["calls"] == []
    code, out = post(site + "/api/review", {"id": edu["id"], "verdict": "approved"}, headers={"Tailscale-User-Name": "Raza"})
    assert code == 200 and out["status"] == "approved" and out["calendar"]["state"] == "adding"
    assert STATE["calls"] == [(edu["id"], "approved")] and out["reviews"][-1]["by"] == "Raza"
    after = json.loads(get(site + "/api/videos").read())["sections"][0]["videos"][0]["review"]
    assert after["status"] == "approved"
    # the other two stay out of the calendar until approved
    code, out = post(site + "/api/review", {"id": li["id"], "verdict": "changes", "comment": "shorter intro", "by": "Sam"})
    assert code == 200 and out["status"] == "changes" and STATE["calls"] == [(edu["id"], "approved")] and out["reviews"][-1]["by"] == "Sam"


def test_postiz_menu_script_has_the_videos_item_everywhere_and_studio_items_only_on_this_pc(site, monkeypatch):
    """OWNER 2026-12-04: Postiz's left menu > Videos (this gallery, embedded) works on every tailnet device; Content,
    Timeline and the Agent picker need Shorts Studio on 127.0.0.1:8765, so only this PC gets them."""
    monkeypatch.setattr(gallery, "_own_ips", lambda: {"127.0.0.1", "::1", "100.1.2.3"})
    here = get(site + "/postiz-nav.js").read()  # straight to the gallery from this PC
    assert here.startswith(b"window.__ssLocal = true;") and b'key: "videos"' in here and b"/?embed=1" in here
    me = get(site + "/postiz-nav.js", {"X-Forwarded-For": "100.1.2.3", "Tailscale-User-Name": "Owner"}).read()
    assert me.startswith(b"window.__ssLocal = true;")  # this PC through tailscale serve
    other = get(site + "/postiz-nav.js", {"X-Forwarded-For": "100.9.9.9", "Tailscale-User-Name": "Supervisor"}).read()
    assert not other.startswith(b"window.__ssLocal") and b'key: "videos"' in other
    assert not get(site + "/postiz-nav.js", {"Tailscale-User-Name": "Someone"}).read().startswith(b"window.__ssLocal")
    assert not get(site + "/postiz-nav.js", {"Tailscale-Funnel-Request": "?1"}).read().startswith(b"window.__ssLocal")  # the public
    assert b'class="embed"' not in get(site + "/?embed=1").read()  # the page itself switches on ?embed=1


def test_the_gallery_is_no_site_of_its_own_any_more_it_forwards_to_postiz_videos(site, monkeypatch):
    """OWNER 2026-12-04: "remove the ui ... we have shifted it in the content calendar": / forwards to Postiz > Videos
    (an old #v= link keeps its video); only ?embed=1 (what Postiz shows) is the review page."""
    monkeypatch.setattr(gallery, "_web", lambda cfg_fn: "https://cal.example:4443")
    page = get(site + "/").read()
    assert b"<b>Alfa Studio </b>" not in page and b'"https://cal.example:4443/launches#videos"' in page and b'"#v="' in page
    assert b"<b>Alfa Studio </b>" in get(site + "/?embed=1").read()
    assert json.loads(get(site + "/api/videos").read())["postiz"] == "https://cal.example:4443"


def test_the_player_has_a_three_dot_menu_that_opens_the_video_editor(site):
    """OWNER 2026-12-05: "there should be a 3 dotted icon to edit the videos in the video when we first click the card"."""
    page = get(site + "/?embed=1").read().decode("utf-8")
    assert 'id="vmore"' in page and 'class="vwrap"' in page
    menu = page.split('id="vmenu"', 1)[1].split("</div>", 1)[0]
    assert 'data-a="edbtn"' in menu and "Edit video" in menu
    for target in ("edbtn", "dl", "cplink", "cptxt"):  # every menu item clicks a real button
        assert f'data-a="{target}"' in menu and f'id="{target}"' in page


def test_old_4443_links_are_forwarded_to_the_same_page_on_the_new_address(site, monkeypatch):
    """OWNER 2026-12-07: "https://alfa.tail3294ae.ts.net:4443/media#videos ... i cant access the url"."""
    import http.client

    monkeypatch.setattr(gallery, "_web", lambda cfg_fn: "https://cal.example")
    u = urllib.parse.urlparse(site)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    c.request("GET", "/old-calendar/media?x=1")
    r = c.getresponse()
    assert r.status == 302 and r.getheader("Location") == "https://cal.example/media?x=1"
    c.request("GET", "/old-calendar/")
    r2 = c.getresponse()
    r.read(), r2.read()
    assert r2.getheader("Location") == "https://cal.example/"


def test_the_player_streams_a_light_copy_and_download_stays_the_original(site):
    """OWNER 2026-12-07 ("the videos load very slowly"): the public tunnel carries ~0.2-0.5 MB/s, so watching uses a
    540 px copy (made in the background); until it exists, and for Download, the original is sent."""
    import gzip as gz

    name = "What is RAG - s01 (pjabc123456).mp4"
    q = urllib.parse.quote(name)
    vids = {v["name"]: v for s in json.loads(get(site + "/api/videos").read())["sections"] for v in s["videos"]}
    assert vids[name]["web"] is False and name in STATE["queued"]  # not made yet: queued, the page plays the original
    light = gallery.preview_file(STATE["desk"] / "Educational Shorts" / name, STATE["cache"])
    light.parent.mkdir(parents=True)
    light.write_bytes(b"LIGHT COPY")
    r = get(site + "/api/videos", {"Accept-Encoding": "gzip"})
    assert r.headers["Content-Encoding"] == "gzip"
    vids = {v["name"]: v for s in json.loads(gz.decompress(r.read()))["sections"] for v in s["videos"]}
    assert vids[name]["web"] is True
    assert get(f"{site}/video/educational/{q}?m=1&w=1").read() == b"LIGHT COPY"
    assert get(f"{site}/video/educational/{q}?m=1").read() == bytes(range(256)) * 4  # no ?w=1: the original
    assert get(f"{site}/download/educational/{q}?w=1").read() == bytes(range(256)) * 4  # Download: always the original
    page = get(site + "/?embed=1").read().decode()
    assert 'loading="lazy"' in page and '"&w=1"' in page


def test_a_light_copy_is_540_px_wide_and_starts_playing_at_once(tmp_path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"VIDEO")
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        Path(cmd[-1]).write_bytes(b"x" * 2000)

    out = gallery.make_preview(src, tmp_path / "cache", run=run)
    assert out == gallery.preview_file(src, tmp_path / "cache") and out.read_bytes() == b"x" * 2000
    cmd = " ".join(seen[0])
    assert "min(540,iw)" in cmd and "+faststart" in cmd and "-maxrate 1200k" in cmd
    assert gallery.make_preview(src, tmp_path / "cache", run=lambda *a, **k: pytest.fail("made twice")) == out


@pytest.fixture()
def studio_up(monkeypatch):
    """A stand-in for Shorts Studio on 127.0.0.1:<port>: records what reaches it."""
    from http.server import BaseHTTPRequestHandler

    seen: list = []

    class Up(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, body: bytes, ctype: str = "application/json", code: int = 200, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append(("GET", self.path, dict(self.headers)))
            if self.path.startswith("/?"):
                self._reply(b'<script>api("/api/status"); v.src = "/video?f=" + n; fetch(`/api/project/upload?p=${p}`);'
                            b' x = \'/api/looks\'; y = "/favicon.ico"; z = "https://example.com/api/x";</script>', "text/html; charset=utf-8")
            elif self.path.startswith("/video"):
                self._reply(b"part", "video/mp4", 206, {"Content-Range": "bytes 0-3/100", "Accept-Ranges": "bytes"})
            else:
                self._reply(b'{"ok": true}')

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append(("POST", self.path, dict(self.headers), self.rfile.read(n)))
            self._reply(b'{"ok": true}')

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Up)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(gallery, "STUDIO_ADDR", ("127.0.0.1", srv.server_address[1]))
    yield seen
    srv.shutdown()


def test_make_videos_today_and_the_rest_are_public_again(site, studio_up):
    """OWNER 2026-12-16 ("make sure this is accessed by everyone ... and everything"): a public (Funnel) request reaches
    Make videos, Today, Timeline, Content and Reddit, and the page knows it is not the owner's PC."""
    funnel = {"Tailscale-Funnel-Request": "?1"}
    host = site.split("//")[1]
    page = get(site + "/studio/?embed=today", funnel).read()
    assert b"window.__ssPublic = true" in page
    for p in ("/studio/api/status", "/studio/api/today", "/studio/api/review/items", "/studio/api/content?platform=x"):
        assert get(site + p, funnel).status == 200, p
    assert post(site + "/studio/api/timeline/posted", {"id": "x", "platform": "instagram", "posted": True},
                headers={"Origin": f"https://{host}", **funnel})[0] == 200
    # Today's one-click posting (the owner's own sign-ins) never, from anywhere
    for p in ("/api/today/youtube", "/api/today/youtube/connect", "/api/today/facebook", "/api/today/reddit", "/api/today/x"):
        assert post(site + "/studio" + p, {"id": "x"}, headers={"Origin": f"https://{host}", **funnel})[0] == 403, p


def test_make_videos_is_on_the_tailnet_through_an_allowlist(site, studio_up):
    """Inside the tailnet (no Funnel header) Shorts Studio's Make videos is still passed through under /studio/, its own
    links point there, and only its tabs' routes reach the app server."""
    funnel = {}
    host = site.split("//")[1]
    with pytest.raises(urllib.error.HTTPError) as e:  # the bare page always opens in its embedded (Make videos) form
        urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {"redirect_request": lambda *a: None})) \
            .open(site + "/studio/")
    assert e.value.code == 302 and e.value.headers["Location"] == "/studio/?embed=studio"
    page = get(site + "/studio/?embed=studio", funnel).read()
    assert b'api("/studio/api/status")' in page and b'"/studio/video?f="' in page and b"`/studio/api/project/upload?p=" in page
    assert b"'/studio/api/looks'" in page and b'"/studio/favicon.ico"' in page and b'"https://example.com/api/x"' in page
    assert json.loads(get(site + "/studio/api/status", funnel).read()) == {"ok": True}
    r = get(site + "/studio/video?f=a.mp4", {"Range": "bytes=0-3", **funnel})
    assert r.status == 206 and r.headers["Content-Range"] == "bytes 0-3/100" and r.read() == b"part"
    assert studio_up[-1][2]["Range"] == "bytes=0-3"
    # a POST from the page itself: forwarded as Shorts Studio's own page (so its local-only checks pass)
    code, out = post(site + "/studio/api/final/keep", {"name": "x.mp4"}, headers={"Origin": f"https://{host}", **funnel})
    assert code == 200 and out == {"ok": True}
    method, path, hdrs, body = studio_up[-1]
    up = "127.0.0.1:%d" % gallery.STUDIO_ADDR[1]
    assert (method, path, hdrs["Host"], hdrs["Origin"], json.loads(body)) == ("POST", "/api/final/keep", up, "http://" + up, {"name": "x.mp4"})
    assert post(site + "/studio/api/news/make", {"index": 0}, headers={"Origin": "http://" + host})[0] == 200
    assert post(site + "/studio/api/edit/save", {}, headers={"Origin": "http://" + host})[0] == 200
    n = len(studio_up)
    # another website's page, or no Origin at all: refused before Shorts Studio sees it
    assert post(site + "/studio/api/generate", {"url": "x"}, headers={"Origin": "https://evil.example"})[0] == 403
    assert post(site + "/studio/api/generate", {"url": "x"})[0] == 403
    # what really posts (Today's one-click buttons), the calendar's inbound API, the Agent's gate, the review verdict
    # (Videos has its own) and the calendar switches: never (OWNER 2026-12-16: Today / Timeline / Content are passed)
    for p in ("/api/today/publish", "/api/today/youtube", "/api/today/facebook", "/api/today/x", "/calendar/v1/posts",
              "/qwen-gate/v1/chat/completions", "/api/review/verdict", "/api/calendar/send", "/api/calendar/compose",
              "/api/calendar/auto", "/api/calendar/agent", "/api/edit/../today/publish", "/api/edit/%2e%2e/today"):
        assert post(site + "/studio" + p, {}, headers={"Origin": "http://" + host})[0] == 403, p
    for p in ("/calendar/v1", "/review", "/api/calendar", "/api/customers", "/agent-picker", "/postiz-nav.js", "/qwen-gate/v1/models"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(site + "/studio" + p, funnel)
        assert e.value.code == 403, p
    assert len(studio_up) == n


def test_make_videos_says_so_when_shorts_studio_is_off(site, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(gallery, "STUDIO_ADDR", ("127.0.0.1", port))
    with pytest.raises(urllib.error.HTTPError) as e:
        get(site + "/studio/api/status")
    assert e.value.code == 503 and b"not running" in e.value.read()


def test_every_menu_item_is_on_every_device(site):
    """OWNER 2026-12-16: Make videos, Timeline, Today, Content and Reddit open for everyone (through /studio/)."""
    js = get(site + "/postiz-nav.js", {"Tailscale-Funnel-Request": "?1"}).read().decode()
    for key in ("studio", "timeline", "today", "content", "reddit"):
        nxt = js[js.index(f'key: "{key}"'):]
        assert "everywhere: true" in nxt[:nxt.index("icon:")], key
    assert 'GALLERY + "/studio/?embed="' in js


def test_a_panel_opened_before_the_servers_are_up_loads_itself_later(site):
    """OWNER 2026-12-30 (the link after a reboot): every panel checks the gallery's icon and reloads once it answers."""
    js = get(site + "/postiz-nav.js").read().decode()
    assert "function heal(w)" in js and js.count("heal(w);") == 2  # the menu items' panels + Analytics
    assert 'GALLERY + "/favicon.ico?up="' in js
    assert (Path(gallery.__file__).parents[1] / "assets" / "app" / "shorts_studio.ico").exists()  # what the check loads


def test_the_owner_marks_a_video_posted_by_hand_and_its_tile_shows_the_platforms(site):
    """OWNER 2026-12-11: a "Mark posted" button per platform in the video window; the tile's corner shows them."""
    edu = json.loads(get(site + "/api/videos").read())["sections"][0]["videos"][0]
    assert not any(p.get("posted") for p in edu["review"]["platforms"])
    for plat in ("linkedin", "x"):
        code, out = post(site + "/api/posted", {"id": edu["id"], "platform": plat, "posted": True})
        assert code == 200
    marks = {p["id"]: p["posted"] for p in out["platforms"] if p.get("posted")}
    assert set(marks) == {"linkedin", "x"} and marks["x"]["how"] == "by hand"
    # the page's list of videos carries it (the tile badges read it), and an undo takes it off again
    edu = json.loads(get(site + "/api/videos").read())["sections"][0]["videos"][0]
    assert {p["id"] for p in edu["review"]["platforms"] if p.get("posted")} == {"linkedin", "x"}
    code, out = post(site + "/api/posted", {"id": edu["id"], "platform": "x", "posted": False})
    assert code == 200 and {p["id"] for p in out["platforms"] if p.get("posted")} == {"linkedin"}
    # an unknown platform or video, or a plain form post from another page, is refused
    assert post(site + "/api/posted", {"id": edu["id"], "platform": "myspace", "posted": True})[0] == 400
    assert post(site + "/api/posted", {"id": "nope", "platform": "x", "posted": True})[0] == 404
    assert post(site + "/api/posted", {"id": edu["id"], "platform": "x", "posted": True}, ctype="text/plain")[0] == 415
    page = get(site + "/?embed=1").read().decode()
    assert "Mark posted" in page and "/api/posted" in page and "function badges" in page


def test_post_buttons_in_the_video_window_work_on_this_pc_only(site, monkeypatch):
    """OWNER 2026-12-17: "an option for posting in the platforms" when a video is opened in Videos: the same one-click
    posting as Today, from this PC only (it uses the owner's sign-ins); the public link and other devices are refused."""
    from pipeline import publish

    calls = []
    monkeypatch.setattr(publish, "post_x", lambda cfg, iid, **k: calls.append(("x", iid)) or {"url": "https://x.com/i/1"})
    monkeypatch.setattr(publish, "post_reddit", lambda cfg, iid, sub, **k: calls.append(("reddit", iid, sub)) or {"url": ""})
    edu = json.loads(get(site + "/api/videos").read())["sections"][0]["videos"][0]
    assert json.loads(get(site + "/api/videos").read())["can_post"] is True  # the test client is 127.0.0.1 = this PC
    assert post(site + "/api/post", {"id": edu["id"], "platform": "x"})[0] == 200
    assert post(site + "/api/post", {"id": edu["id"], "platform": "reddit", "subreddit": "dataengineering"})[0] == 200
    assert calls == [("x", edu["id"]), ("reddit", edu["id"], "dataengineering")]
    # LinkedIn / Instagram are posted by hand; unknown videos and non-JSON posts are refused
    assert post(site + "/api/post", {"id": edu["id"], "platform": "linkedin"})[0] == 400
    assert post(site + "/api/post", {"id": "nope", "platform": "x"})[0] == 404
    assert post(site + "/api/post", {"id": edu["id"], "platform": "x"}, ctype="text/plain")[0] == 415
    # the public link (Funnel) and another tailnet device never post, and are not offered the buttons
    for hdr in ({"Tailscale-Funnel-Request": "?1"}, {"X-Forwarded-For": "100.64.0.99"}):
        assert post(site + "/api/post", {"id": edu["id"], "platform": "x"}, headers=hdr)[0] == 403
        assert json.loads(get(site + "/api/videos", hdr).read())["can_post"] is False
    assert len(calls) == 2
    page = get(site + "/?embed=1").read().decode()
    assert "data-post" in page and "/api/post" in page and "can_post" in page
