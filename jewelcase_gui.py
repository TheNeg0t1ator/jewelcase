#!/usr/bin/env python3
"""Jewelcase as a desktop app: the web interface in its own window.

Uses Edge or Chrome in app mode, so nothing extra needs installing. Without
either, it opens in your default browser and runs until you press Ctrl+C.
"""
import os
import shutil
import subprocess
import tempfile
import threading
import webbrowser
from http.server import ThreadingHTTPServer

import jewelcase_web as web


def find_browser():
    """Path of a browser that can show a page as an app window, or None."""
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome", "microsoft-edge"):
        path = shutil.which(name)
        if path:
            return path
    candidates = [os.path.join(os.environ.get(var, ""), rest)
                  for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")
                  for rest in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")]
    candidates += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    return next((p for p in candidates if os.path.isfile(p)), None)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)  # any free port
    url = "http://localhost:%d" % server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = find_browser()
    try:
        if browser:
            # A profile of its own keeps the browser process alive exactly as long as the window.
            with tempfile.TemporaryDirectory(prefix="jewelcase_", ignore_cleanup_errors=True) as profile:
                subprocess.run([browser, "--app=" + url, "--user-data-dir=" + profile, "--window-size=1280,900",
                                "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                                "--disable-sync"])
        else:
            print("Jewelcase is running at %s - press Ctrl+C to stop." % url)
            webbrowser.open(url)
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
