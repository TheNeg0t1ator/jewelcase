#!/usr/bin/env python3
"""Jewelcase as an MCP server (stdio), so Claude can make playlist jewel case inserts.

    claude mcp add jewelcase -- python /path/to/jewelcase_mcp.py

Track times come from your own audio files (exact), from a length you pass in,
or from Deezer. Nothing may be printed to stdout: the protocol uses it.
"""
import io
import os
import re
from concurrent.futures import ThreadPoolExecutor

import mutagen
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError  # its message reaches Claude
from mcp.server.mcpserver import Image as McpImage
from PIL import Image
from pydantic import BaseModel, Field
from reportlab.lib.units import mm

import jewelcase as jc
import playlist as pl

try:
    import pymupdf
except Exception:
    pymupdf = None

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
AUDIO = (".mp3", ".flac", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".aif", ".aiff", ".wma")
MAX_TRACKS = 99  # the audio CD limit
ID3_FRAMES = {"title": "TIT2", "artist": "TPE1", "tracknumber": "TRCK", "discnumber": "TPOS"}

server = MCPServer(
    "jewelcase",
    instructions=(
        "Makes printable CD jewel case inserts (A4 PDF) for playlists. For accurate track times, use "
        "create_cover_from_files whenever the user has the audio files that go on the CD. Otherwise call "
        "match_songs, check that each version and length is the one the user means, then call "
        "create_playlist_cover with the chosen deezer_id values. Tell the user about any warnings."
    ),
)


class Track(BaseModel):
    title: str
    artist: str = ""
    length: str = Field("", description="Exact length as m:ss, if known. Overrides the online length.")
    deezer_id: int | None = Field(None, description="Version chosen from match_songs results.")


def mmss(ms):
    return jc.fmt_len(ms) or "0:00"


def parse_length(text):
    m = re.fullmatch(r"\s*(\d{1,3}):([0-5]\d(?:\.\d+)?)\s*", text)
    if not m:
        raise ToolError("Bad length %r, use m:ss." % text)
    return round((int(m[1]) * 60 + float(m[2])) * 1000)


def check_count(items):
    if not 0 < len(items) <= MAX_TRACKS:
        raise ToolError("Need 1 to %d tracks, got %d." % (MAX_TRACKS, len(items)))


def deezer_track(track_id):
    data = jc.dz_json("track/%d" % track_id)
    if not data or data.get("error"):
        raise ToolError("Deezer has no track with id %d." % track_id)
    return data


def resolve(numbered):
    """One requested song -> (row, cover url, warning or None)."""
    number, t = numbered
    ms = parse_length(t.length) if t.length else None
    title, artist, art, source, warning = t.title, t.artist, None, "given", None
    try:
        if t.deezer_id is not None:
            d = deezer_track(t.deezer_id)
            art = (d.get("album") or {}).get("cover_xl")
            title = title or pl.clean_title(d.get("title", ""))
            artist = artist or d["artist"]["name"]
            if ms is None:
                ms, source = (d.get("duration") or 0) * 1000 or None, "deezer"
        else:
            found = pl.match_song(t.title, t.artist)
            if found:
                c = found[0]
                art = c["cover"]
                if ms is None:
                    title, artist = c["title"], pl.display_artist(t.artist, c["artist"])
                    ms, source = c["seconds"] * 1000 or None, "deezer"
                    if not c["sure"]:
                        warning = "Track %d: unsure match '%s' by %s, check it." % (number, c["full_title"], c["artist"])
    except OSError as e:
        warning = "Track %d: lookup failed (%s)." % (number, e)
    if ms is None:
        source, warning = "unknown", warning or "Track %d: no length found for '%s'." % (number, t.title)
    return {"title": title, "artist": artist, "ms": ms, "source": source}, art, warning


def read_file(path):
    """-> (row, embedded cover image or None) from one audio file."""
    try:
        audio = mutagen.File(path)
        easy = mutagen.File(path, easy=True)
    except Exception as e:
        raise ToolError("Could not read %s: %s" % (path, e))
    if audio is None or not getattr(audio.info, "length", 0):
        raise ToolError("Could not read the length of %s." % path)

    def tag(name):
        # WAV and AIFF carry plain ID3 frames, which mutagen's "easy" mode does not rename
        for tags, key in ((easy.tags, name), (audio.tags, ID3_FRAMES[name])):
            try:
                return str(tags[key][0]).strip()
            except (KeyError, IndexError, TypeError, ValueError):
                pass
        return ""

    stem = re.sub(r"^\s*\d{1,3}\s*[.)_-]\s*", "", os.path.splitext(os.path.basename(path))[0])
    title, artist = tag("title"), tag("artist")
    if not title:
        title, guess = (pl.parse_lines(stem) or [(stem, "")])[0]
        artist = artist or guess

    def number(name):
        m = re.match(r"\d+", tag(name))
        return int(m[0]) if m else None

    row = {"title": title, "artist": artist, "ms": round(audio.info.length * 1000), "source": "file",
           "disc": number("discnumber"), "number": number("tracknumber"), "path": path}
    return row, embedded_cover(audio)


def embedded_cover(audio):
    data = None
    try:
        if getattr(audio, "pictures", None):  # FLAC
            data = audio.pictures[0].data
        elif audio.tags is not None:
            if "covr" in audio.tags:  # MP4
                data = bytes(audio.tags["covr"][0])
            else:  # ID3
                data = next((v.data for k, v in audio.tags.items() if k.startswith("APIC")), None)
        return Image.open(io.BytesIO(data)).convert("RGB") if data else None
    except Exception:
        return None


def natural_key(name):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def list_audio(path):
    """-> (file paths in play order, whether that order is fixed by a playlist file)."""
    path = os.path.abspath(os.path.expanduser(path))
    if os.path.isdir(path):
        names = sorted((n for n in os.listdir(path) if n.lower().endswith(AUDIO)), key=natural_key)
        return [os.path.join(path, n) for n in names], False
    if path.lower().endswith((".m3u", ".m3u8")) and os.path.isfile(path):
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
        lines = [x.strip() for x in text.splitlines()]
        files = [os.path.normpath(os.path.join(os.path.dirname(path), x))
                 for x in lines if x and not x.startswith("#")]
        missing = [f for f in files if not os.path.isfile(f)]
        if missing:
            raise ToolError("Playlist entries not found: " + ", ".join(missing[:5]))
        return files, True
    raise ToolError("Give a folder of audio files or an .m3u/.m3u8 playlist: " + path)


def free_path(out, name):
    """Where to save: never overwrite an existing file."""
    if out:
        out = os.path.abspath(os.path.expanduser(out))
        if not out.lower().endswith(".pdf"):
            raise ToolError("The output path must end in .pdf")
    else:
        out = os.path.join(OUTPUT_DIR, (jc.safe_name(name) or "playlist") + ".pdf")
    stem, ext = os.path.splitext(out)
    n = 2
    while os.path.exists(out):
        out, n = "%s (%d)%s" % (stem, n, ext), n + 1
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return out


def render(name, rows, warnings, art, cover_image, out, color, show_times):
    """Draw the PDF and describe what ended up on it."""
    if cover_image:
        try:
            cover = Image.open(os.path.expanduser(cover_image)).convert("RGB")
        except OSError as e:
            raise ToolError("Could not read the cover image: %s" % e)
    else:
        cover = art()
        if cover is None:
            warnings.append("No album art found; the front is blank. Pass cover_image to set one.")
        else:
            cover = pl.add_title(cover, name)

    rgb = None
    if color:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ToolError("Colour must look like #1a3a8c.")
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))

    total = sum(r["ms"] or 0 for r in rows)
    unknown = sum(r["ms"] is None for r in rows)
    sub = "%d songs" % len(rows)
    if show_times and not unknown:  # a partial total would be wrong on paper
        sub += "  |  " + mmss(total)
    if total > pl.CD_MINUTES * 60000:
        warnings.append("%s is too long for an %d-minute audio CD." % (mmss(total), pl.CD_MINUTES))

    tracks = [(str(i), r["title"] + ("  \u2013  " + r["artist"] if r["artist"] else ""), r["ms"])
              for i, r in enumerate(rows, 1)]
    # the card is about 90 mm high below the header; warn when even tiny type cannot hold the list
    fonts = jc.setup_fonts()
    width = (jc.BACK_W - 2 * jc.SPINE_W - 10) * mm
    if jc.fit_tracklist([(None, tracks)], width, 90 * mm, fonts[0], show_times) is None:
        warnings.append("The tracklist is too long for the back card and may be cut off; check the preview.")

    path = free_path(out, name)
    jc.build_pdf(path, cover, "", name, "", [(None, tracks)], show_len=show_times, back_color=rgb, subtitle=sub)

    lines = ["Saved: " + path, "%s - %d songs, total %s%s" % (
        name, len(rows), mmss(total), " (%d unknown, not counted)" % unknown if unknown else "")]
    lines += ["%2d. %s - %s  [%s, %s]" % (i, r["title"], r["artist"] or "?", jc.fmt_len(r["ms"]) or "-:--",
                                         r["source"]) for i, r in enumerate(rows, 1)]
    lines += ["WARNING: " + w for w in warnings]
    result = ["\n".join(lines)]
    if pymupdf:
        with pymupdf.open(path) as doc:
            result.append(McpImage(data=doc[0].get_pixmap(dpi=80).tobytes("png"), format="png"))
    return result


@server.tool()
def match_songs(songs: list[str]) -> str:
    """Look songs up on Deezer. Each item is 'Title - Artist'. Lists the candidate versions with
    their length and deezer_id; '?' marks a doubtful match. Lengths are those of the Deezer
    release and can differ from the user's own files."""
    queries = [q for s in songs for q in pl.parse_lines(s)]
    check_count(queries)

    def one(query):
        try:
            return pl.match_song(*query), None
        except OSError as e:
            return [], str(e)

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, queries))
    lines = []
    for i, (query, (found, error)) in enumerate(zip(queries, results), 1):
        lines.append("%d. %s" % (i, " - ".join(x for x in query if x)))
        if not found:
            lines.append("     lookup failed: " + error if error else "     not found")
        for c in found:
            lines.append("   %s deezer_id=%s  %s  %s - %s  (%s)" % (
                " " if c["sure"] else "?", c["id"], jc.fmt_len(c["seconds"] * 1000) or "-:--",
                c["full_title"], c["artist"], c["album"]))
    return "\n".join(lines)


@server.tool()
def create_playlist_cover(name: str, tracks: list[Track], out: str = "", cover_image: str = "",
                          color: str = "", show_times: bool = True):
    """Make the insert PDF for a playlist given as songs, in play order. Times come from each
    track's length, else its deezer_id, else the best Deezer match. The front is a collage of
    album art unless cover_image (a local file) is given. color is the back colour, #rrggbb.
    out defaults to output/<name>.pdf; existing files are never overwritten."""
    check_count(tracks)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(resolve, enumerate(tracks, 1)))
    rows = [r for r, _, _ in results]
    warnings = [w for _, _, w in results if w]
    return render(name, rows, warnings, lambda: pl.collage([a for _, a, _ in results]),
                  cover_image, out, color, show_times)


@server.tool()
def create_cover_from_files(name: str, path: str, out: str = "", cover_image: str = "",
                            color: str = "", show_times: bool = True):
    """Make the insert PDF from the audio files that go on the CD, with their exact lengths.
    path is a folder (ordered by disc and track tags when every file has a track number,
    otherwise by file name) or an .m3u/.m3u8 playlist (its own order). The front is a collage
    of the files' embedded art unless cover_image is given; Deezer is used only for art when
    the files have none."""
    files, ordered = list_audio(path)
    check_count(files)
    read = [read_file(f) for f in files]
    warnings = []
    if not ordered:
        if all(r["number"] is not None for r, _ in read):
            keys = [(r["disc"] or 1, r["number"]) for r, _ in read]
            if len(set(keys)) == len(keys):
                read.sort(key=lambda p: (p[0]["disc"] or 1, p[0]["number"]))
            else:
                warnings.append("Track number tags repeat (songs from different albums?), so file name order was used.")
        else:
            warnings.append("Not every file has a track number tag, so file name order was used.")
    rows = [r for r, _ in read]

    def art():
        images, seen = [], set()
        for _, img in read:
            if img is None:
                continue
            key = img.resize((16, 16)).tobytes()  # one tile per distinct cover
            if key not in seen:
                seen.add(key)
                images.append(img)
        if images:
            return pl.mosaic(images[:16])

        def cover_url(row):
            try:
                found = pl.match_song(row["title"], row["artist"])
            except OSError:
                return None
            return found[0]["cover"] if found and found[0]["sure"] else None

        with ThreadPoolExecutor(4) as pool:
            return pl.collage(list(pool.map(cover_url, rows)))

    return render(name, rows, warnings, art, cover_image, out, color, show_times)


if __name__ == "__main__":
    server.run()
