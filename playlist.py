"""Custom playlists: parse "Title - Artist" lines, match single songs on Deezer,
and make a cover collage for the front of the case."""
import io
import math
import os
import re
import unicodedata
from difflib import SequenceMatcher

from PIL import Image, ImageDraw, ImageFont

import jewelcase as jc

CD_MINUTES = 80
_SEP = re.compile(r"\s+[\u2013\u2014-]\s+")
_UNWANTED = ("live", "remix", "karaoke", "tribute", "instrumental", "made famous", "cover",
             "acapella", "a cappella", "re recorded", "demo", "sped up", "slowed", "mix", "8d")


def parse_lines(text):
    """-> [(title, artist)] from lines like 'Kiss - Prince' (artist may be missing)."""
    songs = []
    for line in text.splitlines():
        line = re.sub(r"^\s*\d{1,3}[.)]\s+", "", line).strip()
        if not line:
            continue
        parts = _SEP.split(line)
        if len(parts) > 1:
            songs.append((" - ".join(parts[:-1]).strip(), parts[-1].strip()))
        else:
            songs.append((line, ""))
    return songs


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"['`]", "", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def main_artist(artist):
    return re.split(r"\s+(?:ft\.?|feat\.?|featuring)\s+|\s*,\s*", artist, flags=re.I)[0]


def clean_title(title):
    """Drop '(Remastered 2011)', '- Single Version', '(feat. X)' and the like."""
    noise = r"(?:remaster(?:ed)?|version|mono|stereo|edit|feat\.?|from|soundtrack)"
    title = re.sub(r"\s*[\(\[][^\)\]]*\b%s(?!\w)[^\)\]]*[\)\]]" % noise, "", title, flags=re.I)
    title = re.sub(r"\s+-\s+[^-]*\b(?:remaster(?:ed)?|version|mono|edit)\b.*$", "", title, flags=re.I)
    return title.strip()


def _bare(s):
    return norm(re.sub(r"[\(\[].*?[\)\]]", "", clean_title(s))) or norm(s)


def _score(item, title, artist):
    ts = SequenceMatcher(None, _bare(item.get("title", "")), _bare(title)).ratio()
    have, want = norm(item["artist"]["name"]), norm(main_artist(artist))
    if not want:
        ar = 1.0
    elif want == have:
        ar = 1.0
    elif have and (have in want or want in have):
        ar = 0.9
    else:
        ar = SequenceMatcher(None, have, want).ratio()
    extra = " %s %s " % (norm(item.get("title", "")), norm((item.get("album") or {}).get("title", "")))
    asked = " %s " % norm(title)
    penalty = 0.25 if any(" %s " % w in extra and " %s " % w not in asked for w in _UNWANTED) else 0.0
    score = ts * 0.5 + ar * 0.5 - penalty + min(item.get("rank", 0), 10 ** 6) / 10 ** 6 * 0.05
    return score, ts >= 0.75 and ar >= 0.75 and not penalty


def match_song(title, artist, limit=6):
    """Return up to `limit` candidate songs, best first (empty list if nothing found)."""
    queries = []
    if artist:
        queries.append('artist:"%s" track:"%s"' % (main_artist(artist), title))
    queries.append(("%s %s" % (title, main_artist(artist))).strip())
    items = {}
    for q in queries:
        data = jc.dz_json("search/track", q=q, limit=20)
        if data and data.get("error"):
            raise OSError("Deezer: %s" % data["error"].get("message", "error"))
        for it in (data or {}).get("data", []):
            items[it["id"]] = it
    ranked = sorted(((_score(it, title, artist), it) for it in items.values()), key=lambda p: -p[0][0])
    out, seen = [], set()
    for (score, sure), it in ranked:
        album = it.get("album") or {}
        key = (norm(it.get("title", "")), norm(it["artist"]["name"]), it.get("duration"))
        if key in seen or score < 0.45:
            continue
        seen.add(key)
        out.append({
            "id": it["id"],
            "title": clean_title(it.get("title", "")), "full_title": it.get("title", ""),
            "artist": it["artist"]["name"], "seconds": it.get("duration") or 0,
            "album": album.get("title", ""), "cover": album.get("cover_xl") or album.get("cover_big"),
            "sure": sure,
        })
        if len(out) >= limit:
            break
    return out


def display_artist(typed, matched):
    """Keep what was typed ('Beyonce ft. Jay-Z') when it is the same main artist."""
    a, b = norm(main_artist(typed)), norm(matched)
    return typed if a and (a in b or b in a) else matched


def collage(cover_urls, title=""):
    """Square mosaic (1x1 ... 4x4) of the songs' album covers, with the name on a band."""
    urls = list(dict.fromkeys(u for u in cover_urls if u))
    images = []
    for url in urls[:16]:
        try:
            data = jc.http_get(url, tries=2)
            if data:
                images.append(Image.open(io.BytesIO(data)).convert("RGB"))
        except Exception:
            pass
    return mosaic(images, title)


def mosaic(images, title=""):
    """The collage itself, from already loaded images; None if there are none."""
    if not images:
        return None
    n = int(math.sqrt(len(images)))
    size = 1440
    cell = size // n
    canvas = Image.new("RGB", (cell * n, cell * n))
    for i, img in enumerate(images[: n * n]):
        canvas.paste(img.resize((cell, cell), Image.LANCZOS), ((i % n) * cell, (i // n) * cell))
    return add_title(canvas, title) if title else canvas


def add_title(img, title):
    img = img.convert("RGBA")
    w, h = img.size
    path = next((p for p in ("C:/Windows/Fonts/arialbd.ttf",
                             "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf") if os.path.exists(p)), None)
    size = int(h * 0.075)
    font = ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
    while path and size > 16 and font.getlength(title) > w * 0.9:
        size -= 4
        font = ImageFont.truetype(path, size)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    band = int(h * 0.16)
    top = (h - band) // 2
    d.rectangle((0, top, w, top + band), fill=(10, 10, 14, 215))
    d.text((w / 2, h / 2), title, font=font, fill=(255, 255, 255, 255), anchor="mm")
    return Image.alpha_composite(img, layer).convert("RGB")
