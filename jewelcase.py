#!/usr/bin/env python3
"""
jewelcase.py - make printable CD jewel case inserts (A4 PDF) from an album name.

Looks the album up on MusicBrainz, downloads the cover from the Cover Art
Archive, and lays out on one A4 page:
  * front booklet cover   120 x 120 mm
  * back tray card        150 x 118 mm (138 mm centre + 2 x 6 mm spines)
with crop marks. Print at 100% / "actual size", cut, fold and insert.

Usage:
    python jewelcase.py "Radiohead - OK Computer"
    python jewelcase.py                      (asks for the album)
    python jewelcase.py "OK Computer" --first --out my.pdf
    python jewelcase.py "Artist - Album" --cover mycover.jpg
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

UA = "JewelcaseInsertMaker/1.0 ( personal-use )"

# ---- jewel case geometry (mm) -------------------------------------------
FRONT_W, FRONT_H = 120.0, 120.0
BACK_W, BACK_H = 150.0, 118.0
SPINE_W = 6.0


# ---- web helpers ----------------------------------------------------------
status_hook = None  # optional callable(str); the GUI uses it to show retries
_last_call = {}
_lock = threading.Lock()


def http_get(url, accept=None, tries=6):
    """GET with User-Agent, per-host politeness (MusicBrainz: 1 req/s) and retries."""
    host = urllib.parse.urlparse(url).netloc
    gap = 1.1 if "musicbrainz" in host else 0.15
    for attempt in range(tries):
        with _lock:  # serialise per call so threads respect the rate limit
            wait = gap - (time.time() - _last_call.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            _last_call[host] = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        if accept:
            req.add_header("Accept", accept)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 502, 503) and attempt < tries - 1:
                # MusicBrainz answers 503 when it sheds load / rate-limits: back off.
                delay = min(30, 5 * (attempt + 1))
                msg = "MusicBrainz busy (HTTP %d), retry %d/%d in %ds ..." % (e.code, attempt + 1, tries - 1, delay)
                print("  " + msg, file=sys.stderr)
                if status_hook:
                    status_hook(msg)
                time.sleep(delay)
                continue
            raise
        except urllib.error.URLError:
            if attempt < tries - 1:
                time.sleep(2)
                continue
            raise
    return None


CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
CACHE_TTL = 24 * 3600


def mb_json(path, **params):
    """MusicBrainz JSON GET with a small on-disk cache (saves rate-limit budget)."""
    params["fmt"] = "json"
    url = "https://musicbrainz.org/ws/2/" + path + "?" + urllib.parse.urlencode(params)
    key = os.path.join(CACHE_DIR, hashlib.sha1(url.encode()).hexdigest() + ".json")
    try:
        if time.time() - os.path.getmtime(key) < CACHE_TTL:
            with open(key, "rb") as f:
                return json.loads(f.read())
    except OSError:
        pass
    data = http_get(url, accept="application/json")
    if not data:
        return None
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(key, "wb") as f:
            f.write(data)
    except OSError:
        pass
    return json.loads(data)


def dz_json(path, **params):
    url = "https://api.deezer.com/" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    key = os.path.join(CACHE_DIR, hashlib.sha1(url.encode()).hexdigest() + ".json")
    try:
        if time.time() - os.path.getmtime(key) < CACHE_TTL:
            with open(key, "rb") as f:
                return json.loads(f.read())
    except OSError:
        pass
    data = http_get(url, accept="application/json")
    if not data:
        return None
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        if b'"error"' not in data[:20]:  # don't cache rate-limit errors
            with open(key, "wb") as f:
                f.write(data)
    except OSError:
        pass
    return json.loads(data)


def search_deezer(query):
    """Fast primary search (Deezer public API, no key). Results use MB-like dicts."""
    tries = []
    if " - " in query:
        artist, album = [x.strip() for x in query.split(" - ", 1)]
        tries.append('artist:"%s" album:"%s"' % (artist, album))
        tries.append("%s %s" % (artist, album))
    else:
        tries.append(query)
    for q in tries:
        data = dz_json("search/album", q=q, limit=15)
        items = (data or {}).get("data") or []
        if items:
            return [
                {
                    "id": "dz:%s" % it["id"],
                    "title": it.get("title", "?"),
                    "artist-credit": [{"name": (it.get("artist") or {}).get("name", "?"), "joinphrase": ""}],
                    "media": [{"format": "Digital", "track-count": it.get("nb_tracks", 0)}],
                    "thumb_url": it.get("cover_medium"),
                    "cover_url": it.get("cover_xl") or it.get("cover_big"),
                }
                for it in items
            ]
    return []


def search_releases(query):
    """Deezer first (fast); MusicBrainz as a fallback."""
    try:
        res = search_deezer(query)
        if res:
            return res
    except Exception as e:
        print("  Deezer search failed (%s), trying MusicBrainz" % e, file=sys.stderr)
    return search_musicbrainz(query)


def search_musicbrainz(query):
    """Return a list of release dicts from MusicBrainz, best matches first."""
    queries = []
    if " - " in query:
        artist, album = [s.strip() for s in query.split(" - ", 1)]
        queries.append('artist:"%s" AND release:"%s"' % (artist, album))
    queries.append(query)

    seen, results = set(), []
    for q in queries:
        data = mb_json("release", query=q, limit=25)
        for r in (data or {}).get("releases", []):
            if r["id"] not in seen:
                seen.add(r["id"])
                results.append(r)
        if len(results) >= 3:  # good enough, don't spend more rate-limit budget
            break

    # Keep best textual score first, then prefer official CDs with a date.
    def key(r):
        media = r.get("media") or []
        is_cd = any("CD" in (m.get("format") or "") for m in media)
        official = r.get("status") == "Official"
        return (-int(r.get("score", 0)), not official, not is_cd, r.get("date") or "9999")

    results.sort(key=key)
    return results


def artist_credit(obj):
    return "".join(
        c.get("name", "") + c.get("joinphrase", "") for c in obj.get("artist-credit", [])
    ) or "Unknown Artist"


def describe(r):
    media = r.get("media") or []
    fmt = "+".join(sorted({m.get("format") or "?" for m in media})) or "?"
    tracks = sum(m.get("track-count", 0) for m in media)
    return "%s - %s  [%s, %s, %s tracks%s]" % (
        artist_credit(r),
        r.get("title", "?"),
        (r.get("date") or "????")[:10],
        fmt,
        tracks,
        ", " + r["country"] if r.get("country") else "",
    )


def load_deezer_release(rid):
    a = dz_json("album/" + rid)
    if not a or a.get("error"):
        return None
    discs = {}
    for t in (a.get("tracks") or {}).get("data", []):
        discs.setdefault(t.get("disk_number") or 1, []).append(t)
    media = []
    for pos in sorted(discs):
        tracks = [
            {"number": str(t.get("track_position") or i + 1), "title": t.get("title", ""),
             "length": (t.get("duration") or 0) * 1000 or None}
            for i, t in enumerate(sorted(discs[pos], key=lambda t: t.get("track_position") or 0))
        ]
        media.append({"position": pos, "format": "Digital", "track-count": len(tracks), "tracks": tracks})
    return {
        "id": "dz:" + rid,
        "title": a.get("title", "?"),
        "date": a.get("release_date") or "",
        "artist-credit": [{"name": (a.get("artist") or {}).get("name", "?"), "joinphrase": ""}],
        "media": media,
        "cover_url": a.get("cover_xl") or a.get("cover_big"),
    }


def load_release(rid):
    if str(rid).startswith("dz:"):
        return load_deezer_release(rid[3:])
    return mb_json("release/" + rid, inc="recordings+artist-credits+release-groups")


def fetch_cover(release):
    """Try release front cover, then release-group front cover."""
    if release.get("cover_url"):
        try:
            data = http_get(release["cover_url"])
            if data:
                return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:
            pass
        return None
    rgid = (release.get("release-group") or {}).get("id")
    urls = ["https://coverartarchive.org/release/%s/front-1200" % release["id"]]
    if rgid:
        urls.append("https://coverartarchive.org/release-group/%s/front-1200" % rgid)
    for u in urls:
        try:
            data = http_get(u)
        except Exception:
            data = None
        if data:
            return Image.open(io.BytesIO(data)).convert("RGB")
    return None


def parse_tracks(release):
    """-> list of (disc_title or None, [(number, title, ms_or_None), ...])"""
    discs = []
    media = release.get("media", [])
    for m in media:
        title = m.get("title") or ""
        label = None
        if len(media) > 1:
            label = "Disc %s" % m.get("position", len(discs) + 1)
            if title:
                label += " - " + title
        tracks = []
        for t in m.get("tracks", []):
            tracks.append((t.get("number") or str(t.get("position")), t.get("title", ""), t.get("length")))
        discs.append((label, tracks))
    return discs


# ---- drawing helpers -----------------------------------------------------
def setup_fonts():
    """Prefer a Unicode TTF (Windows Arial); fall back to Helvetica."""
    cands = [
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ]
    for reg, bold in cands:
        if os.path.exists(reg) and os.path.exists(bold):
            pdfmetrics.registerFont(TTFont("Body", reg))
            pdfmetrics.registerFont(TTFont("Body-Bold", bold))
            return "Body", "Body-Bold"
    return "Helvetica", "Helvetica-Bold"


def trim_border(img, tol=22, max_frac=0.08):
    """Cut off a uniform frame (e.g. a white or black border) around the cover.

    Looks at the four corners; if they share one colour, peels rows/columns off
    each side while they are still (almost) that colour, at most max_frac per side.
    """
    N = 160
    small = img.resize((N, N), Image.BILINEAR)
    px = small.load()
    corners = [px[0, 0], px[N - 1, 0], px[0, N - 1], px[N - 1, N - 1]]

    def close(a, b, t=tol):
        return max(abs(a[i] - b[i]) for i in range(3)) <= t

    ref = corners[0]
    if not all(close(c, ref) for c in corners):
        return img
    limit = int(N * max_frac)

    def uniform(cells):
        return all(close(px[x, y], ref) for x, y in cells)

    top = 0
    while top < limit and uniform([(x, top) for x in range(N)]):
        top += 1
    bottom = 0
    while bottom < limit and uniform([(x, N - 1 - bottom) for x in range(N)]):
        bottom += 1
    left = 0
    while left < limit and uniform([(left, y) for y in range(N)]):
        left += 1
    right = 0
    while right < limit and uniform([(N - 1 - right, y) for y in range(N)]):
        right += 1
    if max(top, bottom, left, right) < 2:
        return img
    w, h = img.size
    box = (
        int((left + 1) * w / N), int((top + 1) * h / N),
        int(w - (right + 1) * w / N), int(h - (bottom + 1) * h / N),
    )
    return img.crop(box) if box[2] > box[0] + 10 and box[3] > box[1] + 10 else img


def dominant_color(img, merge_dist=48):
    """Colour covering the largest area: quantise, merge similar shades, take the biggest."""
    small = img.resize((96, 96), Image.BILINEAR).quantize(colors=10, method=Image.MEDIANCUT)
    pal = small.getpalette()
    groups = []  # [weight, r, g, b] (running weighted mean)
    for count, idx in sorted(small.getcolors(), reverse=True):
        rgb = pal[idx * 3: idx * 3 + 3]
        for g in groups:
            if sum((g[i + 1] - rgb[i]) ** 2 for i in range(3)) ** 0.5 <= merge_dist:
                tot = g[0] + count
                for i in range(3):
                    g[i + 1] = (g[i + 1] * g[0] + rgb[i] * count) / tot
                g[0] = tot
                break
        else:
            groups.append([count, *rgb])
    best = max(groups, key=lambda g: g[0])
    return tuple(int(round(v)) for v in best[1:])


def _lum(rgb):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def pick_back_colors(img, override=None):
    """Back colour = dominant colour of the cover's artwork (ignoring a plain frame).

    Text is white or near-black, whichever contrasts better. `override` is an
    (r, g, b) tuple in 0-255 to force a colour.
    """
    rgb = tuple(override) if override else dominant_color(trim_border(img))
    lb = _lum(rgb)
    white_c = 1.05 / (lb + 0.05)
    dark = (20, 20, 20)
    dark_c = (lb + 0.05) / (_lum(dark) + 0.05)
    fg = (1, 1, 1) if white_c >= dark_c else tuple(v / 255 for v in dark)
    return tuple(c / 255 for c in rgb), fg


def fmt_len(ms):
    if not ms:
        return ""
    s = round(ms / 1000)
    return "%d:%02d" % (s // 60, s % 60)


def crop_marks(c, x, y, w, h, gap=1.5 * mm, ln=4 * mm):
    c.saveState()
    c.setLineWidth(0.25)
    c.setStrokeColorRGB(0, 0, 0)
    for cx in (x, x + w):
        for cy in (y, y + h):
            dx = -1 if cx == x else 1
            dy = -1 if cy == y else 1
            c.line(cx + dx * gap, cy, cx + dx * (gap + ln), cy)
            c.line(cx, cy + dy * gap, cx, cy + dy * (gap + ln))
    c.restoreState()


def fit_tracklist(discs, width, height, font, show_len):
    """Find the biggest font size (and 1 or 2 columns) where everything fits.

    Returns (cols, size, col_lines) where col_lines is a list (per column) of
    entries: ('head', text) | ('track', num, [wrapped lines], length_str).
    """
    for cols in (1, 2):
        col_w = (width - (cols - 1) * 5 * mm) / cols
        size = 11.0
        while size >= 5.0:
            lead = size * 1.25
            num_w = pdfmetrics.stringWidth("00.", font, size) + 1.5 * mm
            len_w = pdfmetrics.stringWidth("00:00", font, size) + 1.5 * mm if show_len else 0
            entries = []
            for label, tracks in discs:
                if label:
                    entries.append(("head", label))
                for num, title, ms in tracks:
                    lines = simpleSplit(title, font, size, col_w - num_w - len_w) or [""]
                    entries.append(("track", num, lines, fmt_len(ms) if show_len else ""))

            # distribute entries over columns, balancing height
            def h_of(e):
                return (len(e[2]) if e[0] == "track" else 1.4) * lead

            total = sum(h_of(e) for e in entries)
            target = total / cols
            col_lines, cur, cur_h = [], [], 0.0
            for e in entries:
                if cols == 2 and len(col_lines) == 0 and cur and cur_h + h_of(e) / 2 > target:
                    col_lines.append(cur)
                    cur, cur_h = [], 0.0
                cur.append(e)
                cur_h += h_of(e)
            col_lines.append(cur)
            while len(col_lines) < cols:
                col_lines.append([])
            if max(sum(h_of(e) for e in col) for col in col_lines) <= height:
                return cols, size, col_lines, col_w, num_w, len_w
            size -= 0.25
    # Fallback: smallest size, single column, may overflow (very long albums)
    return None


def draw_front(c, x, y, cover):
    if cover is not None:
        # centre-crop to square, fill the whole 120x120 area
        w, h = cover.size
        s = min(w, h)
        sq = cover.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
        c.drawImage(ImageReader(sq), x, y, FRONT_W * mm, FRONT_H * mm)
    else:
        c.setFillGray(0.85)
        c.rect(x, y, FRONT_W * mm, FRONT_H * mm, stroke=0, fill=1)


def draw_back(c, x, y, cover, artist, title, year, discs, fonts, show_len, back_color=None, subtitle=None):
    reg, bold = fonts
    W, H, S = BACK_W * mm, BACK_H * mm, SPINE_W * mm
    bg, fg = pick_back_colors(cover, back_color) if (cover or back_color) else ((1, 1, 1), (0, 0, 0))

    c.setFillColorRGB(*bg)
    c.rect(x, y, W, H, stroke=0, fill=1)

    # fold lines (very light, inside the card)
    # Fold lines: dashed line in the text colour inside the card (visible on
    # the card colour) plus black tick marks outside the card on white paper.
    c.saveState()
    c.setStrokeColorRGB(*fg)
    c.setStrokeAlpha(0.9)
    c.setLineWidth(0.6)
    c.setDash(2.5, 2)
    for fx_ in (x + S, x + W - S):
        c.line(fx_, y, fx_, y + H)
    c.restoreState()
    c.saveState()
    c.setStrokeColorRGB(0, 0, 0)
    c.setLineWidth(0.4)
    for fx_ in (x + S, x + W - S):
        c.line(fx_, y - 1.5 * mm, fx_, y - 5 * mm)
        c.line(fx_, y + H + 1.5 * mm, fx_, y + H + 5 * mm)
    c.restoreState()

    # spines: "Artist - Title" rotated, reading top-to-bottom on the left spine
    spine_text = "%s  -  %s" % (artist, title) if artist else title
    size = 8.0
    max_len = H - 8 * mm
    while pdfmetrics.stringWidth(spine_text, bold, size) > max_len and size > 4:
        size -= 0.25
    c.saveState()
    c.setFillColorRGB(*fg)
    c.setFont(bold, size)
    # left spine
    c.translate(x + S / 2 - size * 0.36, y + H - 4 * mm)
    c.rotate(-90)
    c.drawString(0, 0, spine_text)
    c.restoreState()
    c.saveState()
    c.setFillColorRGB(*fg)
    c.setFont(bold, size)
    # right spine
    c.translate(x + W - S / 2 + size * 0.36, y + 4 * mm)
    c.rotate(90)
    c.drawString(0, 0, spine_text)
    c.restoreState()

    # centre panel
    pad = 5 * mm
    px, pw = x + S + pad, W - 2 * S - 2 * pad
    top = y + H - 6 * mm

    c.setFillColorRGB(*fg)
    # header
    t_size = 14.0
    while pdfmetrics.stringWidth(title, bold, t_size) > pw and t_size > 8:
        t_size -= 0.5
    t_lines = simpleSplit(title, bold, t_size, pw)[:2]
    cy = top - t_size * 0.8
    c.setFont(bold, t_size)
    for ln in t_lines:
        c.drawString(px, cy, ln)
        cy -= t_size * 1.15
    sub = subtitle if subtitle is not None else artist + ("  |  " + year if year else "")
    s_size = 9.0
    while pdfmetrics.stringWidth(sub, reg, s_size) > pw and s_size > 6:
        s_size -= 0.5
    c.setFont(reg, s_size)
    c.drawString(px, cy - s_size * 0.2, sub)
    cy -= s_size * 1.2 + 2.5 * mm

    c.setStrokeColorRGB(*fg)
    c.setLineWidth(0.4)
    c.line(px, cy, px + pw, cy)
    cy -= 2.5 * mm

    bottom = y + 5 * mm
    avail_h = cy - bottom
    fit = fit_tracklist(discs, pw, avail_h, reg, show_len)
    if fit is None:
        print("  warning: tracklist is very long, shrinking to minimum size", file=sys.stderr)
        # force something that fits with tiny font
        fit = fit_tracklist(discs, pw, avail_h * 10, reg, show_len)
    cols, size, col_lines, col_w, num_w, len_w = fit
    lead = size * 1.25
    for ci, col in enumerate(col_lines):
        cx = px + ci * (col_w + 5 * mm)
        ty = cy - size
        for e in col:
            if e[0] == "head":
                ty -= lead * 0.2
                c.setFont(bold, size)
                c.drawString(cx, ty, e[1])
                ty -= lead * 1.2
            else:
                _, num, lines, ln_str = e
                c.setFont(reg, size)
                c.drawRightString(cx + num_w - 1.5 * mm, ty, re.sub(r"\D*$", "", str(num)) + ".")
                for li, text in enumerate(lines):
                    c.drawString(cx + num_w, ty, text)
                    if li == 0 and ln_str:
                        c.drawRightString(cx + col_w, ty, ln_str)
                    ty -= lead


def build_pdf(path, cover, artist, title, year, discs, show_len=True, back_color=None, subtitle=None):
    fonts = setup_fonts()
    page_w, page_h = A4
    c = canvas.Canvas(path, pagesize=A4)
    c.setTitle("%s - %s (jewel case insert)" % (artist, title))
    c.setViewerPreference("PrintScaling", "None")  # print dialogs then default to 100%, not "fit"

    gap = 12 * mm
    block_h = FRONT_H * mm + gap + BACK_H * mm
    y_top = page_h - (page_h - block_h) / 2  # vertically centred block

    fx = (page_w - FRONT_W * mm) / 2
    fy = y_top - FRONT_H * mm
    bx = (page_w - BACK_W * mm) / 2
    by = fy - gap - BACK_H * mm

    draw_front(c, fx, fy, cover)
    crop_marks(c, fx, fy, FRONT_W * mm, FRONT_H * mm)
    draw_back(c, bx, by, cover, artist, title, year, discs, fonts, show_len, back_color, subtitle)
    crop_marks(c, bx, by, BACK_W * mm, BACK_H * mm)

    c.setFont(fonts[0], 6)
    c.setFillGray(0.5)
    c.drawCentredString(page_w / 2, 8 * mm, "Print at 100% / actual size on A4. Cut on the crop marks. Front 120x120 mm, back 150x118 mm.")
    c.showPage()
    c.save()


def safe_name(s):
    return re.sub(r'[<>:"/\\|?*]', "_", s).strip()


def main():
    ap = argparse.ArgumentParser(description="Make A4 CD jewel case inserts from an album name.")
    ap.add_argument("album", nargs="*", help='e.g. "Radiohead - OK Computer"')
    ap.add_argument("--first", action="store_true", help="use the best match without asking")
    ap.add_argument("--out", help="output PDF path (default: ./output/<Artist - Album>.pdf)")
    ap.add_argument("--cover", help="use this local image instead of downloading cover art")
    ap.add_argument("--color", help="force back colour, e.g. #1a3a8c")
    ap.add_argument("--no-times", action="store_true", help="don't print track lengths")
    a = ap.parse_args()

    query = " ".join(a.album).strip() or input("Album (e.g. 'Artist - Album'): ").strip()
    if not query:
        sys.exit("No album given.")

    print("Searching MusicBrainz for: %s" % query)
    results = search_releases(query)
    if not results:
        sys.exit("No matches found. Try 'Artist - Album' with the exact spelling.")

    if a.first or len(results) == 1:
        pick = results[0]
        print("Using: " + describe(pick))
    else:
        shown = results[:10]
        for i, r in enumerate(shown, 1):
            print("  %2d) %s" % (i, describe(r)))
        raw = input("Pick a number [1]: ").strip()
        idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(shown) else 0
        pick = shown[idx]

    print("Loading tracklist ...")
    rel = load_release(pick["id"])
    if not rel:
        sys.exit("Could not load release details.")
    artist, title = artist_credit(rel), rel.get("title", "Unknown")
    year = (rel.get("date") or "")[:4]
    discs = parse_tracks(rel)
    n = sum(len(t) for _, t in discs)
    print("  %s - %s (%s): %d tracks" % (artist, title, year or "n/a", n))

    if a.cover:
        cover = Image.open(a.cover).convert("RGB")
    else:
        print("Downloading cover art ...")
        cover = fetch_cover(rel)
        if cover is None:
            print("  no cover art found online; use --cover file.jpg to supply one.")

    out = a.out
    if not out:
        os.makedirs("output", exist_ok=True)
        out = os.path.join("output", safe_name("%s - %s" % (artist, title)) + ".pdf")
    build_pdf(out, cover, artist, title, year, discs, show_len=not a.no_times,
              back_color=tuple(int(a.color.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4)) if a.color else None)
    print("Saved " + os.path.abspath(out))


if __name__ == "__main__":
    main()
