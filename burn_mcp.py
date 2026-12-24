#!/usr/bin/env python3
"""Disc burning as an MCP server (stdio), using the cdrtools that come with cdrtfe.

    claude mcp add disc-burner -- python /path/to/burn_mcp.py

cdrtfe itself is a window-only front end, so this drives its cdrecord and mkisofs
directly. Set CDRTFE_DIR if cdrtfe is not in ~/Tools/cdrtfe. Nothing may be
printed to stdout: the protocol uses it.
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

import av
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import burn_progress
import jewelcase_mcp as jm

CDRTFE_DIR = os.environ.get("CDRTFE_DIR") or os.path.join(os.path.expanduser("~"), "Tools", "cdrtfe")
CD_SECONDS = 80 * 60

server = MCPServer(
    "disc-burner",
    instructions=(
        "Burns real discs. Call disc_status first. A write-once disc cannot be rewritten, so check the "
        "track list with the user before burning unless they already told you to burn without asking. "
        "Never pass erase=True unless the user agreed to lose what is on the rewritable disc. "
        "burn_audio_cd and burn_data_disc only start the job: call burn_status until it has finished."
    ),
)

job = None  # the one running or last burn: {"proc", "log", "dir", "what"}


def tool(name):
    hits = sorted(glob.glob(os.path.join(CDRTFE_DIR, "**", "tools", "cdrtools", name + ".exe"), recursive=True))
    if not hits:
        raise ToolError("%s.exe not found under %s. Install cdrtfe or set CDRTFE_DIR." % (name, CDRTFE_DIR))
    return hits[-1]


def environment():
    """The cdrtools are Cygwin programs; cdrtfe keeps their DLL in tools/cygwin."""
    cygwin = os.path.join(os.path.dirname(os.path.dirname(tool("cdrecord"))), "cygwin")
    return dict(os.environ, PATH=cygwin + os.pathsep + os.environ.get("PATH", ""))


def run(args, timeout=120, cwd=None):
    done = subprocess.run(args, env=environment(), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace", timeout=timeout)
    return done.returncode, done.stdout + done.stderr


def find_drive():
    """-> (cdrecord device id, description) of the first optical drive."""
    _, out = run([tool("cdrecord"), "-scanbus"])
    for line in out.splitlines():
        m = re.match(r"\s*(\d+,\d+,\d+)\s+\d+\)\s+'.*(CD-ROM|WORM)", line)
        if m:
            return m[1], line.split(")", 1)[1].strip()
    raise ToolError("No disc burner found. Plug it in and try again. cdrecord said:\n" + out[-1500:])


def busy():
    return job is not None and job["proc"].poll() is None


def require_idle():
    if busy():
        raise ToolError("A burn is already running; wait for it with burn_status.")


@server.tool()
def disc_status() -> str:
    """Which burner is connected and what disc is in it (type, blank or not, capacity)."""
    require_idle()
    dev, name = find_drive()
    _, out = run([tool("cdrecord"), "dev=" + dev, "-minfo"])
    if "Cannot load media" in out:
        return "Drive %s: %s\nNo disc in the drive." % (dev, name)
    return "Drive %s: %s\n%s" % (dev, name, out[-3000:])


def start(what, folder, args):
    """Run cdrecord in the background, logging to a file in folder."""
    global job
    log = os.path.join(folder, "burn.log")
    with open(log, "wb") as f:
        proc = subprocess.Popen(args, env=environment(), cwd=folder, stdin=subprocess.DEVNULL,
                                stdout=f, stderr=subprocess.STDOUT)
    job = {"proc": proc, "log": log, "dir": folder, "what": what}

    def finished():  # tells the progress window how it ended
        code = proc.wait()
        with open(log, "ab") as f:
            f.write(("\n%s%d\n" % (burn_progress.DONE, code)).encode())

    threading.Thread(target=finished, daemon=True).start()
    # a window with a progress bar, without a console; it has no say over the burn
    python = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    subprocess.Popen([python if os.path.isfile(python) else sys.executable, burn_progress.__file__, log, what],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cdrecord_args(dev, speed, simulate, erase, eject):
    args = [tool("cdrecord"), "-v", "dev=" + dev, "gracetime=2", "driveropts=burnfree"]
    if speed:
        args.append("speed=%d" % speed)
    if simulate:
        args.append("-dummy")
    if erase:
        args.append("blank=fast")
    if eject:
        args.append("-eject")
    return args


def to_wav(source, target):
    """Decode any audio file to CD format (44.1 kHz, 16 bit, stereo). -> seconds"""
    frames = 0
    try:
        with av.open(source) as media, wave.open(target, "wb") as out:
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(44100)
            resampler = av.AudioResampler(format="s16", layout="stereo", rate=44100)

            def write(converted):
                nonlocal frames
                for part in converted:
                    out.writeframesraw(bytes(part.planes[0])[:part.samples * 4])
                    frames += part.samples

            for frame in media.decode(audio=0):
                write(resampler.resample(frame))
            write(resampler.resample(None))  # flush
    except (av.FFmpegError, OSError, IndexError) as e:
        raise ToolError("Could not decode %s: %s" % (source, e))
    return frames / 44100


def cd_text(value):
    """CD-Text is Latin-1, one quoted line."""
    value = " ".join(value.replace("\u2019", "'").split())  # cdrecord reads up to the last quote
    return value.encode("latin-1", "replace").decode("latin-1")[:80]


@server.tool()
def burn_audio_cd(path: str, title: str, speed: int = 16, simulate: bool = False,
                  erase: bool = False, eject: bool = True,
                  names_on_disc: list[str] | None = None) -> str:
    """Burn an audio CD with CD-Text that plays in any CD player. path is a folder of audio files
    or an .m3u/.m3u8 playlist, ordered exactly like create_cover_from_files, so the insert matches.
    simulate=True runs with the laser off and writes nothing (CD-R/RW only). erase=True first
    wipes a rewritable disc.
    names_on_disc replaces the CD-Text from the file tags: one 'Title - Artist' per track, in play order."""
    global job
    require_idle()
    files, ordered = jm.list_audio(path)
    jm.check_count(files)
    rows = [jm.read_file(f)[0] for f in files]
    if not ordered and all(r["number"] is not None for r in rows):
        key = lambda r: (r["disc"] or 1, r["number"])
        if len({key(r) for r in rows}) == len(rows):
            rows.sort(key=key)
    if names_on_disc:
        if len(names_on_disc) != len(rows):
            raise ToolError("names_on_disc has %d entries for %d tracks." % (len(names_on_disc), len(rows)))
        for r, text in zip(rows, names_on_disc):
            title_, _, artist = text.rpartition(" - ")
            r["title"], r["artist"] = (title_, artist) if title_ else (artist, "")
    if sum(r["ms"] for r in rows) > CD_SECONDS * 1000:
        raise ToolError("%s is too long for an 80-minute CD." % jm.mmss(sum(r["ms"] for r in rows)))
    dev, _ = find_drive()

    if job:
        shutil.rmtree(job["dir"], ignore_errors=True)
        job = None
    folder = tempfile.mkdtemp(prefix="burn-")
    names = []
    try:
        for i, r in enumerate(rows, 1):
            names.append("track%02d.wav" % i)
            to_wav(r["path"], os.path.join(folder, names[-1]))
            with open(os.path.join(folder, "track%02d.inf" % i), "w", encoding="latin-1") as f:
                f.write("Albumtitle=\t'%s'\nTracktitle=\t'%s'\nPerformer=\t'%s'\nTracknumber=\t%d\n"
                        % (cd_text(title), cd_text(r["title"]), cd_text(r["artist"]), i))
        args = cdrecord_args(dev, speed, simulate, erase, eject)
        start("audio CD '%s'%s" % (title, " (simulation)" if simulate else ""), folder,
              args + ["-dao", "-audio", "-pad", "-useinfo", "-text"] + names)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return "Started burning %d tracks:\n%s\nCall burn_status." % (
        len(rows), "\n".join("%2d. %s - %s" % (i, r["title"], r["artist"] or "?") for i, r in enumerate(rows, 1)))


@server.tool()
def burn_data_disc(paths: list[str], label: str, speed: int = 0, simulate: bool = False,
                   erase: bool = False, eject: bool = True) -> str:
    """Burn files and folders to a data CD/DVD/BD (Joliet + Rock Ridge), or burn one .iso image as is.
    Each given file or folder appears in the root of the disc under its own name."""
    global job
    require_idle()
    sources = [os.path.abspath(os.path.expanduser(p)) for p in paths]
    missing = [p for p in sources if not os.path.exists(p)]
    if not sources or missing:
        raise ToolError("Not found: %s" % (", ".join(missing) or "no paths given"))
    dev, _ = find_drive()

    if job:
        shutil.rmtree(job["dir"], ignore_errors=True)
        job = None
    folder = tempfile.mkdtemp(prefix="burn-")
    try:
        if len(sources) == 1 and sources[0].lower().endswith(".iso"):
            image = sources[0]
        else:
            image = os.path.join(folder, "disc.iso")
            make_iso(sources, label, image)
        start("data disc '%s'%s" % (label, " (simulation)" if simulate else ""), folder,
              cdrecord_args(dev, speed, simulate, erase, eject) + ["-dao", "-data", image])
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return "Started burning %.0f MB. Call burn_status." % (os.path.getsize(image) / 1e6)


def make_iso(sources, label, image):
    grafts = []
    for source in sources:
        name = os.path.basename(source.rstrip("\\/"))
        if os.path.isdir(source):
            name += "/"
        escape = lambda s: s.replace("\\", "/").replace("=", "\\=")
        grafts.append("%s=%s" % (escape(name), escape(source)))
    code, out = run([tool("mkisofs"), "-J", "-joliet-long", "-r", "-input-charset", "utf-8",
                     "-V", label[:32], "-o", image, "-graft-points"] + grafts, timeout=3600)
    if code:
        raise ToolError("Could not build the disc image:\n" + out[-1500:])


@server.tool()
def burn_status(wait_seconds: int = 30) -> str:
    """Progress of the current burn; waits up to wait_seconds for it to finish."""
    if job is None:
        return "No burn has been started."
    end = time.time() + min(max(wait_seconds, 0), 50)
    while busy() and time.time() < end:
        time.sleep(1)
    with open(job["log"], "rb") as f:
        lines = [x for x in re.split(r"[\r\n]+", f.read().decode("utf-8", "replace")) if x.strip()]
    tail = "\n".join(lines[-15:])
    code = job["proc"].poll()
    if code is None:
        state = "RUNNING (do not remove the disc)"
    else:
        state = "FINISHED OK" if code == 0 else "FAILED (exit %d)" % code
        for big in glob.glob(os.path.join(job["dir"], "*.wav")) + glob.glob(os.path.join(job["dir"], "*.iso")):
            os.remove(big)
    return "%s: %s\n%s" % (job["what"], state, tail)


if __name__ == "__main__":
    server.run()
