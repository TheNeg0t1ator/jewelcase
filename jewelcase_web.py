#!/usr/bin/env python3
"""Jewelcase in the browser: a tiny web server (standard library only) around jewelcase.py.

    python3 jewelcase_web.py          this computer only
    python3 jewelcase_web.py --lan    also phones and tablets on the same network

Printing goes through the browser, so it uses the operating system's print dialog.
"""
import argparse
import base64
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import urllib.parse
import webbrowser
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import jewelcase as jc
import playlist as pl

try:
    import pymupdf
except Exception:
    try:
        import fitz as pymupdf
    except Exception:
        pymupdf = None

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web.html")
MAX_BODY = 25 * 1024 * 1024  # room for an own cover image, base64 encoded
MAX_SONGS = 100
RELEASE_ID = re.compile(r"(dz:\d+|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})")


class Store(OrderedDict):
    """Small thread-safe memory of the most recent things."""

    def __init__(self, size):
        super().__init__()
        self.size, self.lock = size, threading.Lock()

    def put(self, key, value):
        with self.lock:
            self[key] = value
            self.move_to_end(key)
            while len(self) > self.size:
                self.popitem(last=False)
        return key


albums = Store(20)
playlists = Store(20)
pdfs = Store(30)
render_lock = threading.Lock()  # reportlab font setup and MuPDF are not thread-safe


class Bad(Exception):
    """A request we can answer with a readable message."""


def search(query):
    out = []
    for r in jc.search_releases(query)[:18]:
        media = r.get("media") or []
        tracks = sum(m.get("track-count", 0) for m in media)
        fmt = "+".join(sorted({m.get("format") or "?" for m in media})) or "?"
        meta = [(r.get("date") or "")[:4], fmt, "%d tracks" % tracks]
        out.append({
            "id": r["id"], "title": r.get("title", "?"), "artist": jc.artist_credit(r),
            "meta": " · ".join(x for x in meta if x),
            "thumb": r.get("thumb_url") or "https://coverartarchive.org/release/%s/front-250" % r["id"],
        })
    return out


def album_page(rid):
    if not RELEASE_ID.fullmatch(rid):
        raise Bad("Unknown album.")
    with albums.lock:
        page = albums.get(rid)
    if page:
        return page
    rel = jc.load_release(rid)
    if not rel:
        raise Bad("Could not load that album.")
    page = {
        "title": rel.get("title", ""), "artist": jc.artist_credit(rel), "year": (rel.get("date") or "")[:4],
        "discs": jc.parse_tracks(rel), "subtitle": None, "cover": jc.fetch_cover(rel),
    }
    if page["cover"] is not None:  # a failed download should be retried next time
        albums.put(rid, page)
    return page


def match(text):
    queries = pl.parse_lines(text)[:MAX_SONGS]
    if not queries:
        raise Bad("Paste some songs first, one per line.")

    def one(query):
        try:
            return {"query": query, "found": pl.match_song(*query)}, None
        except Exception as e:
            return {"query": query, "found": []}, str(e)

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, queries))
    songs = [song for song, _ in results]
    key = playlists.put(secrets.token_urlsafe(9), {"songs": songs, "collages": {}})
    return {
        "playlist": key,
        "error": next((error for _, error in results if error), None),
        "songs": [{
            "query": " - ".join(x for x in s["query"] if x),
            "found": [{k: c[k] for k in ("full_title", "artist", "album", "seconds", "sure")} for c in s["found"]],
        } for s in songs],
    }


def playlist_page(req):
    with playlists.lock:
        entry = playlists.get(req.get("playlist"))
    if not entry:
        raise Bad("This playlist has expired. Press 'Match songs' again.")
    name = str(req.get("name") or "").strip() or "My Playlist"
    picks = req.get("picks") or []
    tracks, covers, total = [], [], 0
    for i, song in enumerate(entry["songs"]):
        title, artist = song["query"]
        ms = None
        if song["found"]:
            pick = picks[i] if i < len(picks) else 0
            c = song["found"][pick if pick in range(len(song["found"])) else 0]
            title, artist = c["title"], pl.display_artist(artist, c["artist"])
            ms = c["seconds"] * 1000 or None
            total += c["seconds"]
            covers.append(c["cover"])
        tracks.append((str(i + 1), title + ("  \u2013  " + artist if artist else ""), ms))

    cover = None
    if not req.get("cover"):
        key = tuple(covers)
        cover = entry["collages"].get(key)
        if cover is None:
            cover = entry["collages"][key] = pl.collage(covers)
        if cover is not None:
            cover = pl.add_title(cover, name)
    sub = "%d songs  |  %d:%02d" % (len(tracks), total // 60, total % 60)
    return {"title": name, "artist": "", "year": "", "discs": [(None, tracks)], "subtitle": sub, "cover": cover,
            "tooLong": total > pl.CD_MINUTES * 60}


def own_cover(data_url):
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1])
        return Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise Bad("Could not read that image. Use a JPG or PNG.")


def parse_color(value):
    if not value:
        return None
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise Bad("Bad colour.")
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def build(req):
    page = playlist_page(req) if req.get("playlist") else album_page(str(req.get("id", "")))
    cover = own_cover(req["cover"]) if req.get("cover") else page["cover"]
    color = parse_color(req.get("color"))
    png = None
    with render_lock:
        buf = io.BytesIO()
        jc.build_pdf(buf, cover, page["artist"], page["title"], page["year"], page["discs"],
                     show_len=bool(req.get("times", True)), back_color=color, subtitle=page["subtitle"])
        pdf = buf.getvalue()
        if pymupdf:
            doc = pymupdf.open(stream=pdf, filetype="pdf")
            png = doc[0].get_pixmap(dpi=110).tobytes("png")
            doc.close()

    if color:
        rgb = color
    elif cover is not None:
        rgb = tuple(int(c * 255) for c in jc.pick_back_colors(cover)[0])
    else:
        rgb = (255, 255, 255)
    name = jc.safe_name(" - ".join(x for x in (page["artist"], page["title"]) if x)) or "insert"
    key = pdfs.put(secrets.token_urlsafe(9), pdf)
    return {
        "title": page["title"],
        "subtitle": page["subtitle"] or "%s · %s · %d tracks" % (
            page["artist"], page["year"] or "n/a", sum(len(t) for _, t in page["discs"])),
        "pdf": "/pdf/%s/%s.pdf" % (key, urllib.parse.quote(name, safe="")),
        "preview": "data:image/png;base64," + base64.b64encode(png).decode() if png else None,
        "color": "#%02x%02x%02x" % rgb,
        "missingCover": cover is None,
        "warning": "Too long for an %d-minute audio CD." % pl.CD_MINUTES if page.get("tooLong") else None,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body, kind="application/json", headers=()):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        """Only answer to addresses and local names, so other websites cannot reach us by DNS tricks."""
        host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname or ""
        if host == "localhost" or host.endswith(".local") or host == socket.gethostname().lower():
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def answer(self, fn):
        try:
            self.send(200, fn())
        except Bad as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            self.send(500, {"error": str(e) or type(e).__name__})

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, {"error": "Forbidden"})
        url = urllib.parse.urlsplit(self.path)
        args = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/":
            with open(PAGE, "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if url.path == "/api/search":
            return self.answer(lambda: search(args.get("q", "").strip()) if args.get("q", "").strip() else [])
        if url.path.startswith("/pdf/"):
            with pdfs.lock:
                pdf = pdfs.get(url.path.split("/")[2])
            if pdf:
                return self.send(200, pdf, "application/pdf", [("Content-Disposition", "inline")])
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        # Requiring JSON means a foreign web page cannot post here without a CORS preflight.
        if not self.host_ok() or self.headers.get_content_type() != "application/json":
            return self.send(403, {"error": "Forbidden"})
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.send(413, {"error": "That file is too large."})
        body = self.rfile.read(length)

        def run():
            req = json.loads(body)
            if self.path == "/api/match":
                return match(str(req.get("text", "")))
            if self.path == "/api/build":
                return build(req)
            raise Bad("Not found")

        self.answer(run)


def lan_address():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # sends nothing; just picks the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description="Jewelcase web app.")
    ap.add_argument("--lan", action="store_true", help="allow other devices on your network")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    a = ap.parse_args()

    server = ThreadingHTTPServer(("0.0.0.0" if a.lan else "127.0.0.1", a.port), Handler)
    local = "http://localhost:%d" % a.port
    print("Jewelcase is running at " + local)
    if a.lan:
        ip = lan_address()
        if ip:
            print("On other devices: http://%s:%d" % (ip, a.port))
        print("Anyone on this network can use it while it runs.")
    print("Press Ctrl+C to stop.")
    if not a.no_browser:
        webbrowser.open(local)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
