#!/usr/bin/env python3
"""A small window with a progress bar for a running burn: burn_progress.py LOG TITLE

It only reads cdrecord's log, so closing it does not stop the burn.
"""
import re
import sys
import time
import tkinter as tk
from tkinter import ttk

DONE = "BURN EXIT "  # burn_mcp.py appends this and the exit code when cdrecord ends


def progress(log):
    """-> (percent written, what is happening, finished)."""
    end = re.search(DONE + r"(-?\d+)", log)
    if end:
        ok = end[1] == "0"
        return (100 if ok else None), "Done. You can take the disc out." if ok else "The burn FAILED.", True
    total = re.search(r"Total size:\s+(\d+) MB", log)
    written = re.findall(r"Track (\d+):\s+(\d+) of\s+(\d+) MB written", log)
    if "Fixating..." in log:
        return 100, "Closing the disc...", False
    if not (total and written):
        return 0, "Blanking the disc..." if "Blanking" in log and "Starting to write" not in log else "Preparing...", False
    sizes = {int(track): (int(now), int(size)) for track, now, size in written}
    track, (now, _) = max(sizes.items())
    done = now + sum(size for n, (_, size) in sizes.items() if n < track)
    return min(100, 100 * done / max(1, int(total[1]))), "Writing track %d" % track, False


CLOSING_SECONDS = 25  # fixating, after the last track


def clock(seconds):
    return "%d:%02d" % divmod(int(seconds), 60)


def time_left(first, now, percent):
    """Seconds still to go, from the speed since the first (time, percent) seen; None if too early."""
    if first is None or percent - first[1] < 1 or now - first[0] < 3:
        return None
    return (100 - percent) * (now - first[0]) / (percent - first[1]) + CLOSING_SECONDS


def main(path, title):
    window = tk.Tk()
    window.title("Burning disc")
    window.resizable(False, False)
    window.attributes("-topmost", True)
    tk.Label(window, text=title, font=("Segoe UI", 11, "bold")).pack(padx=20, pady=(16, 6))
    bar = ttk.Progressbar(window, length=380, maximum=100)
    bar.pack(padx=20)
    status = tk.Label(window, text="Preparing...", font=("Segoe UI", 10))
    status.pack(padx=20, pady=(6, 0))
    times = tk.Label(window, font=("Segoe UI", 10))
    times.pack(padx=20, pady=(2, 16))
    began = time.monotonic()
    first = closing = None  # (time, percent) when writing was first seen; when closing began

    def update():
        nonlocal first, closing
        try:
            with open(path, "rb") as f:
                percent, text, finished = progress(f.read().decode("utf-8", "replace"))
        except OSError:  # the next burn removed the log
            return
        if percent is not None:
            bar["value"] = percent
            if not finished:
                text = "%s  (%d%%)" % (text, percent)
        status["text"] = text
        now = time.monotonic()
        left = None
        if not finished and percent == 100:
            closing = closing or now
            left = max(0, CLOSING_SECONDS - (now - closing))
        elif not finished and percent:
            first = first or (now, percent)
            left = time_left(first, now, percent)
        passed = "Time passed %s" % clock(now - began)
        if finished:
            times["text"] = passed
        else:
            times["text"] = "%s   |   Time left %s" % (passed, "estimating..." if left is None else "about " + clock(left))
        if not finished:
            window.after(500, update)

    update()
    window.mainloop()


if __name__ == "__main__":
    main(*sys.argv[1:3])
