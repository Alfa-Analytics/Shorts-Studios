"""YouTube uploads through the YouTube Data API v3 (OWNER 2026-12-09: posting is by hand EXCEPT YouTube, which the owner
set up an API client for: "Post on YouTube" in the Today tab, asked first).

Uploading needs OAuth (an API key alone can't upload): an OAuth client of type "Desktop app" from Google Cloud
(YouTube Data API v3 enabled), YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET in .env. "Connect YouTube" signs the owner in
once in their browser (redirect to REDIRECT on this PC, listed on the Google client); the refresh token
is kept in runs_app/youtube/token.json (gitignored, never printed). Standard library only (no Google client libraries).

Google's rule: videos uploaded by an UNVERIFIED API project are locked to private until the project passes Google's
audit, so upload() reports the privacy YouTube actually gave the video.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from pipeline import ROOT

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
CHANNEL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
# OWNER 2026-12-09: the Google client is a "Web application" client, which only accepts redirect addresses listed on
# it, so the sign-in always comes back to this ONE address (listed under "Authorized redirect URIs"; a "Desktop app"
# client accepts it too).
REDIRECT_PORT = 8790
REDIRECT = f"http://127.0.0.1:{REDIRECT_PORT}/"


class YouTubeError(Exception):
    """Something the owner can act on."""


def token_file(root: Path = ROOT) -> Path:
    return root / "runs_app" / "youtube" / "token.json"


def client() -> tuple[str, str]:
    from pipeline.config import load_dotenv

    load_dotenv()
    cid, sec = os.environ.get("YOUTUBE_CLIENT_ID", "").strip(), os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    if not cid or not sec:
        raise YouTubeError("add YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET (a Google Cloud OAuth client, type Desktop app) to .env")
    return cid, sec


def status(root: Path = ROOT) -> dict:
    try:
        client()
    except YouTubeError as e:
        return {"configured": False, "connected": False, "note": str(e)}
    f = token_file(root)
    if not f.is_file():
        return {"configured": True, "connected": False, "note": "press Connect YouTube and sign in once"}
    t = json.loads(f.read_text(encoding="utf-8"))
    return {"configured": True, "connected": True, "channel": t.get("channel", ""), "note": ""}


def _post(url: str, form: dict, opener=urllib.request.urlopen) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST")
    try:
        with opener(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise YouTubeError(f"Google refused: {e.read().decode('utf-8', 'replace')[:300]}") from e


def connect(root: Path = ROOT, *, timeout: float = 300, open_browser=webbrowser.open, opener=urllib.request.urlopen) -> dict:
    """Sign in once: Google's consent page in the browser, the answer comes back to a one-off server on this PC."""
    cid, sec = client()
    port, redirect = REDIRECT_PORT, REDIRECT
    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    got: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<h2>YouTube connected. You can close this tab.</h2>" if ok else "<h2>Not connected.</h2>").encode())

        def log_message(self, *a):
            pass

    try:
        srv = http.server.HTTPServer(("127.0.0.1", port), H)
    except OSError as e:
        raise YouTubeError(f"port {port} on this PC is busy (another YouTube sign-in still waiting?); try again in a minute") from e
    srv.timeout = 1
    url = AUTH + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES, "access_type": "offline",
        "prompt": "consent", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})  # fmt: skip
    open_browser(url)
    import time

    end = time.monotonic() + timeout
    while "code" not in got and "error" not in got and time.monotonic() < end:
        srv.handle_request()
    srv.server_close()
    if "code" not in got:
        raise YouTubeError("YouTube was not connected: " + got.get("error", "no answer within 5 minutes"))
    tok = _post(TOKEN, {"code": got["code"], "client_id": cid, "client_secret": sec, "redirect_uri": redirect,
                        "grant_type": "authorization_code", "code_verifier": verifier}, opener)  # fmt: skip
    if not tok.get("refresh_token"):
        raise YouTubeError("Google gave no refresh token; remove the app's access in your Google account and connect again")
    channel = ""
    try:
        req = urllib.request.Request(CHANNEL, headers={"Authorization": f"Bearer {tok['access_token']}"})
        with opener(req, timeout=30) as r:
            items = json.loads(r.read()).get("items") or []
            channel = items[0]["snippet"]["title"] if items else ""
    except (urllib.error.URLError, KeyError, ValueError):
        pass
    f = token_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"refresh_token": tok["refresh_token"], "channel": channel}), encoding="utf-8")
    return status(root)


def connect_later(root: Path = ROOT) -> None:
    threading.Thread(target=lambda: _quiet(connect, root), daemon=True).start()


def _quiet(fn, *a):
    try:
        fn(*a)
    except YouTubeError:
        pass


def disconnect(root: Path = ROOT) -> None:
    token_file(root).unlink(missing_ok=True)


def _access(root: Path, opener) -> str:
    cid, sec = client()
    f = token_file(root)
    if not f.is_file():
        raise YouTubeError("YouTube is not connected: press Connect YouTube")
    rt = json.loads(f.read_text(encoding="utf-8"))["refresh_token"]
    try:
        return _post(TOKEN, {"refresh_token": rt, "client_id": cid, "client_secret": sec, "grant_type": "refresh_token"}, opener)["access_token"]
    except YouTubeError as e:
        if "invalid_grant" in str(e):
            raise YouTubeError("YouTube's sign-in expired or was removed: press Connect YouTube again") from e
        raise


def upload(video: Path, title: str, description: str, *, tags: list[str] | None = None, privacy: str = "public",
           category: str = "28", root: Path = ROOT, opener=urllib.request.urlopen) -> dict:  # fmt: skip
    """Upload one short. Returns {id, url, privacy} (privacy as YouTube set it)."""
    if not title.strip():
        raise YouTubeError("the YouTube title is empty")
    token = _access(root, opener)
    meta = {"snippet": {"title": title[:100], "description": description[:5000], "tags": (tags or [])[:30], "categoryId": category},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}  # fmt: skip
    data = Path(video).read_bytes()
    req = urllib.request.Request(UPLOAD, data=json.dumps(meta).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(len(data))})  # fmt: skip
    try:
        with opener(req, timeout=60) as r:
            where = r.headers["Location"]
        put = urllib.request.Request(where, data=data, method="PUT", headers={"Content-Type": "video/mp4"})
        with opener(put, timeout=900) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if "quotaExceeded" in body or "uploadLimitExceeded" in body:
            raise YouTubeError("YouTube's daily upload limit is reached; try again tomorrow") from e
        raise YouTubeError(f"YouTube refused the upload: {body[:300]}") from e
    vid = out.get("id")
    if not vid:
        raise YouTubeError("YouTube gave no video id")
    return {"id": vid, "url": f"https://youtube.com/shorts/{vid}", "privacy": (out.get("status") or {}).get("privacyStatus", privacy)}
