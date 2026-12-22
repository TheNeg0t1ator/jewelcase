#!/usr/bin/env python3
"""Jewelcase - dark, modern desktop UI (CustomTkinter) for jewelcase.py."""
import ctypes
import io
import os
import queue
import subprocess
import sys
import tempfile
import threading
from tkinter import colorchooser, filedialog, messagebox

import customtkinter as ctk
from PIL import Image

import jewelcase as jc
from playlist_view import PlaylistView

try:
    import pymupdf
except Exception:
    try:
        import fitz as pymupdf
    except Exception:
        pymupdf = None

# ---- look ----------------------------------------------------------------
BG, PANEL, PANEL2 = "#0d0e12", "#171920", "#20232d"
ACCENT, ACCENT_H = "#7c5cff", "#6a49f0"
TEXT, MUTED = "#eceef4", "#8a90a2"
CARD_W, COVER, GAP = 140, 120, 5
PREVIEW_W, PREVIEW_H = 340, 481  # A4 ratio

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")


def rounded(img, radius=10):
    """RGBA copy with rounded corners (drawn on the image itself, not a widget background)."""
    from PIL import ImageDraw
    img = img.convert("RGBA")
    k = 4  # supersample the mask for smooth edges
    mask = Image.new("L", (img.width * k, img.height * k), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * k, fill=255)
    img.putalpha(mask.resize(img.size, Image.LANCZOS))
    return img


def cimg(pil, size):
    return ctk.CTkImage(light_image=pil, dark_image=pil, size=size)


class App(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        self.title("Jewelcase")
        self.geometry("1280x900")
        self.minsize(1100, 860)
        self.q = queue.Queue()
        self.cards = {}  # id -> dict(frame, label)
        self.order = []
        self.cols = 0
        self.thumbs = {}
        self.blank = cimg(rounded(Image.new("RGB", (COVER, COVER), PANEL2)), (COVER, COVER))
        self.mode = "Albums"
        self.album_page = None
        self.overrides = {"Albums": None, "Playlist": None}
        self.no_img = cimg(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), (1, 1))
        self.back_color = None  # None = auto
        self.auto_rgb = (34, 34, 34)
        self.selected = None
        self.search_id = 0
        self.last_pdf = None
        self.page_img = None

        self._build()
        jc.status_hook = lambda m: self.post(lambda: self.set_status(m))
        self.after(100, self._poll)

    # ---- layout ------------------------------------------------------------
    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # top bar
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=24, pady=(20, 8))
        top.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(top, text="◉  Jewelcase", font=ctk.CTkFont("Segoe UI", 22, "bold"), text_color=TEXT).grid(row=0, column=0, padx=(0, 24))
        modes = ctk.CTkSegmentedButton(top, values=["Albums", "Playlist"], command=self.set_mode, height=46,
                                       corner_radius=23, fg_color=PANEL, unselected_color=PANEL,
                                       selected_color=ACCENT, selected_hover_color=ACCENT_H,
                                       font=ctk.CTkFont("Segoe UI", 13, "bold"))
        modes.set("Albums")
        modes.grid(row=0, column=1, padx=(0, 12))
        self.entry = ctk.CTkEntry(top, height=46, corner_radius=23, border_width=0, fg_color=PANEL,
                                  placeholder_text="Search an album   ·   Artist - Album",
                                  font=ctk.CTkFont("Segoe UI", 15), text_color=TEXT)
        self.entry.grid(row=0, column=2, sticky="ew")
        self.entry.bind("<Return>", lambda e: self.search())
        self.entry.bind("<Button-1>", lambda e: (self.focus_force(), self.entry.focus_set()), add="+")
        self.search_btn = ctk.CTkButton(top, text="Search", width=110, height=46, corner_radius=23, fg_color=ACCENT,
                      hover_color=ACCENT_H, font=ctk.CTkFont("Segoe UI", 14, "bold"),
                      command=self.search)
        self.search_btn.grid(row=0, column=3, padx=(10, 0))

        self.playlist = PlaylistView(self, self)
        self.playlist.grid(row=1, column=0, sticky="nsew", padx=(18, 6), pady=(4, 8))
        self.playlist.grid_remove()

        # results
        self.results = ctk.CTkScrollableFrame(self, fg_color="transparent", scrollbar_button_color=PANEL2,
                                              scrollbar_button_hover_color=ACCENT)
        self.results.grid(row=1, column=0, sticky="nsew", padx=(18, 6), pady=(4, 8))
        self.empty = ctk.CTkLabel(self.results, text="Search for an album to begin",
                                  font=ctk.CTkFont("Segoe UI", 16), text_color=MUTED)
        self.empty.grid(row=0, column=0, pady=120, padx=200)

        # right panel
        side = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=20, width=PREVIEW_W + 56)
        side.grid(row=1, column=1, sticky="ns", padx=(6, 24), pady=(4, 8))
        side.grid_propagate(False)
        self.h_title = ctk.CTkLabel(side, text="Nothing selected", anchor="w", justify="left",
                                    font=ctk.CTkFont("Segoe UI", 18, "bold"), text_color=TEXT, wraplength=PREVIEW_W)
        self.h_title.pack(fill="x", padx=28, pady=(20, 0))
        self.h_sub = ctk.CTkLabel(side, text="Pick a result on the left", anchor="w",
                                  font=ctk.CTkFont("Segoe UI", 13), text_color=MUTED)
        self.h_sub.pack(fill="x", padx=28, pady=(0, 10))

        pv = ctk.CTkFrame(side, fg_color="#0a0b0e", corner_radius=14, width=PREVIEW_W, height=PREVIEW_H)
        pv.pack(padx=28)
        pv.pack_propagate(False)
        self.preview = ctk.CTkLabel(pv, text="A4 preview", text_color=MUTED, fg_color="transparent")
        self.preview.pack(expand=True)

        row = ctk.CTkFrame(side, fg_color="transparent")
        row.pack(fill="x", padx=28, pady=(14, 0))
        ctk.CTkLabel(row, text="Back colour", text_color=MUTED, font=ctk.CTkFont("Segoe UI", 13)).pack(side="left")
        self.auto_btn = ctk.CTkButton(row, text="Auto", width=56, height=30, corner_radius=15, fg_color=PANEL2,
                                      hover_color="#2b2f3b", command=lambda: self.set_color(None))
        self.auto_btn.pack(side="right")
        self.swatch = ctk.CTkButton(row, text="Pick…", width=88, height=30, corner_radius=15, fg_color=PANEL2,
                                    hover_color="#2b2f3b", border_width=2, border_color=PANEL2,
                                    command=self.pick_color)
        self.swatch.pack(side="right", padx=8)

        row2 = ctk.CTkFrame(side, fg_color="transparent")
        row2.pack(fill="x", padx=28, pady=(10, 0))
        self.times = ctk.CTkSwitch(row2, text="Track lengths", progress_color=ACCENT, text_color=TEXT,
                                   command=self.rebuild_preview)
        self.times.select()
        self.times.pack(side="left")
        ctk.CTkButton(row2, text="Own cover…", width=110, height=30, corner_radius=15, fg_color=PANEL2,
                      hover_color="#2b2f3b", command=self.pick_cover).pack(side="right")

        row3 = ctk.CTkFrame(side, fg_color="transparent")
        row3.pack(fill="x", padx=28, pady=(16, 0))
        row3.grid_columnconfigure(0, weight=1)
        self.save_btn = ctk.CTkButton(row3, text="Save PDF", height=48, corner_radius=24, fg_color=ACCENT,
                                      hover_color=ACCENT_H, font=ctk.CTkFont("Segoe UI", 15, "bold"),
                                      command=self.save)
        self.save_btn.grid(row=0, column=0, sticky="ew")
        self.print_btn = ctk.CTkButton(row3, text="Print", width=84, height=48, corner_radius=24, fg_color=PANEL2,
                                       hover_color="#2b2f3b", font=ctk.CTkFont("Segoe UI", 14, "bold"),
                                       command=self.print_now)
        self.print_btn.grid(row=0, column=1, padx=(8, 0))
        self.open_btn = ctk.CTkButton(row3, text="Open", width=72, height=48, corner_radius=24, fg_color=PANEL2,
                                      hover_color="#2b2f3b", state="disabled", command=self.open_last)
        self.open_btn.grid(row=0, column=2, padx=(8, 0))

        self.status = ctk.CTkLabel(self, text="", anchor="w", text_color=MUTED, font=ctk.CTkFont("Segoe UI", 12))
        self.status.grid(row=2, column=0, columnspan=2, sticky="ew", padx=28, pady=(0, 12))

    # ---- plumbing ------------------------------------------------------------
    def set_status(self, msg):
        self.status.configure(text=msg)

    def run_bg(self, fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    def post(self, fn):
        self.q.put(fn)

    def _poll(self):
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        w = self.results.winfo_width()
        cols = max(2, (w - 8) // (CARD_W + 2 * GAP))
        if cols != self.cols and self.order:
            self._relayout(cols)
        self.after(80, self._poll)

    # ---- search --------------------------------------------------------------
    def search(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.search_id += 1
        for c in self.cards.values():
            c["frame"].destroy()
        self.cards.clear()
        self.order = []
        self.thumbs.clear()
        self.selected = None
        self.empty.configure(text="Searching…")
        self.empty.grid()
        self.set_status("Searching…")
        self.run_bg(self._search_bg, text, self.search_id)

    def _search_bg(self, text, sid):
        try:
            res = [r for r in jc.search_releases(text)[:18]]
        except Exception as e:
            self.post(lambda: self.set_status("Search failed: %s" % e))
            return
        if sid != self.search_id:
            return
        self.post(lambda: self._fill(res, sid))
        for r in res:
            if sid != self.search_id:
                return
            try:
                url = r.get("thumb_url") or "https://coverartarchive.org/release/%s/front-250" % r["id"]
                data = jc.http_get(url, tries=2)
                if data:
                    img = Image.open(io.BytesIO(data)).convert("RGB").resize((COVER, COVER), Image.LANCZOS)
                    self.post(lambda rid=r["id"], img=img: self._set_thumb(rid, img, sid))
            except Exception:
                pass

    def _fill(self, res, sid):
        if sid != self.search_id:
            return
        if not res:
            self.empty.configure(text="No matches. Try 'Artist - Album'.")
            self.set_status("No matches.")
            return
        self.empty.grid_remove()
        for i, r in enumerate(res):
            self._card(i, r)
            self.order.append(r["id"])
        self._relayout()
        self.set_status("%d matches. Click a cover to load it." % len(res))
        self.select(res[0]["id"])

    def _relayout(self, cols=None):
        w = self.results.winfo_width()
        self.cols = cols or max(2, (w - 8) // (CARD_W + 2 * GAP))
        for i, rid in enumerate(self.order):
            if rid in self.cards:
                self.cards[rid]["frame"].grid(row=i // self.cols, column=i % self.cols, padx=GAP, pady=GAP, sticky="nw")

    def _card(self, i, r):
        media = r.get("media") or []
        tracks = sum(m.get("track-count", 0) for m in media)
        fmt = "+".join(sorted({m.get("format") or "?" for m in media})) or "?"
        meta = " · ".join(x for x in [(r.get("date") or "")[:4], fmt, "%d tracks" % tracks] if x)
        f = ctk.CTkFrame(self.results, width=CARD_W, height=COVER + 84, corner_radius=14, fg_color=PANEL,
                         border_width=2, border_color=PANEL)
        f.pack_propagate(False)
        img = ctk.CTkLabel(f, text="", image=self.blank, width=COVER, height=COVER, fg_color="transparent")
        img.pack(pady=(8, 4))
        ctk.CTkLabel(f, text=r.get("title", "?"), font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=TEXT,
                     wraplength=COVER, justify="left", anchor="w", height=32).pack(fill="x", padx=10)
        ctk.CTkLabel(f, text=jc.artist_credit(r), font=ctk.CTkFont("Segoe UI", 11), text_color=MUTED,
                     anchor="w", wraplength=COVER, height=16).pack(fill="x", padx=10)
        ctk.CTkLabel(f, text=meta, font=ctk.CTkFont("Segoe UI", 10), text_color="#5f6578", anchor="w",
                     wraplength=COVER, height=14).pack(fill="x", padx=10)
        rid = r["id"]
        for w in [f, *f.winfo_children()]:
            w.bind("<Button-1>", lambda e, rid=rid: self.select(rid))
            w.bind("<Enter>", lambda e, rid=rid: self._hover(rid, True))
            w.bind("<Leave>", lambda e, rid=rid: self._hover(rid, False))
        self.cards[rid] = {"frame": f, "label": img}

    def _hover(self, rid, on):
        if rid in self.cards and rid != self.selected:
            self.cards[rid]["frame"].configure(border_color="#343848" if on else PANEL)

    def _set_thumb(self, rid, img, sid):
        if sid != self.search_id or rid not in self.cards:
            return
        ci = cimg(rounded(img), (COVER, COVER))
        self.thumbs[rid] = ci
        self.cards[rid]["label"].configure(image=ci)

    # ---- select / load -------------------------------------------------------
    def select(self, rid):
        if self.selected and self.selected in self.cards:
            self.cards[self.selected]["frame"].configure(border_color=PANEL)
        self.selected = rid
        self.cards[rid]["frame"].configure(border_color=ACCENT)
        self.set_status("Loading tracklist and cover…")
        self.overrides["Albums"] = None
        self.run_bg(self._load_bg, rid, self.search_id)

    def _load_bg(self, rid, sid):
        try:
            rel = jc.load_release(rid)
            cover = jc.fetch_cover(rel) if rel else None
        except Exception as e:
            self.post(lambda: self.set_status("Load failed: %s" % e))
            return
        if sid != self.search_id or not rel or rid != self.selected:
            return
        self.post(lambda: self._loaded(rel, cover))

    def _loaded(self, rel, cover):
        self.album_page = {
            "title": rel.get("title", ""), "artist": jc.artist_credit(rel), "year": (rel.get("date") or "")[:4],
            "discs": jc.parse_tracks(rel), "subtitle": None, "cover": cover,
        }
        msg = "Ready. Save the PDF and print at 100% on A4."
        if cover is None:
            msg = "No cover found online. Use 'Own cover\u2026' to add one."
        self.set_status(msg)
        self.rebuild_preview()

    # ---- colour / cover ------------------------------------------------------
    def pick_color(self):
        cur = "#%02x%02x%02x" % (self.back_color or self.auto_rgb)
        rgb, _ = colorchooser.askcolor(color=cur, title="Back colour")
        if rgb:
            self.set_color(tuple(int(v) for v in rgb))

    def set_color(self, rgb):
        self.back_color = rgb
        self.rebuild_preview()

    def pick_cover(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.jpg *.jpeg *.png *.bmp *.webp"), ("All", "*.*")])
        if not path:
            return
        try:
            self.overrides[self.mode] = Image.open(path).convert("RGB")
        except Exception as e:
            messagebox.showerror("Cover", str(e))
            return
        self.rebuild_preview()

    # ---- pdf / preview -------------------------------------------------------
    def current_page(self):
        """The thing on screen: the chosen album, or the playlist."""
        return self.album_page if self.mode == "Albums" else self.playlist.page()

    def _pdf_bytes(self, page=None):
        page = page or self.current_page()
        buf = io.BytesIO()
        jc.build_pdf(buf, self.overrides[self.mode] or page["cover"], page["artist"], page["title"], page["year"],
                     page["discs"], show_len=bool(self.times.get()), back_color=self.back_color,
                     subtitle=page["subtitle"])
        return buf.getvalue()

    def rebuild_preview(self):
        page = self.current_page()
        if not page:
            self.h_title.configure(text="Nothing selected")
            self.h_sub.configure(text="Pick a result on the left" if self.mode == "Albums" else "Match some songs")
            self.preview.configure(image=self.no_img, text="A4 preview")
            return
        cover = self.overrides[self.mode] or page["cover"]
        n = sum(len(t) for _, t in page["discs"])
        self.h_title.configure(text=page["title"])
        self.h_sub.configure(text=page["subtitle"] or "%s  \u00b7  %s  \u00b7  %d tracks" % (page["artist"], page["year"] or "n/a", n))
        self.auto_rgb = tuple(int(c * 255) for c in jc.pick_back_colors(cover)[0]) if cover else (34, 34, 34)
        eff = self.back_color or self.auto_rgb
        hexc = "#%02x%02x%02x" % eff
        self.swatch.configure(text=hexc.upper(), fg_color=hexc, border_color="#ffffff" if self.back_color else PANEL2,
                              text_color="#ffffff" if sum(eff) < 400 else "#111111", hover_color=hexc)
        try:
            img = cover
            if pymupdf:
                doc = pymupdf.open(stream=self._pdf_bytes(page), filetype="pdf")
                pix = doc[0].get_pixmap(dpi=150)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                doc.close()
            if img is not None:
                self.page_img = cimg(img, self._fit(img.size))
                self.preview.configure(image=self.page_img, text="")
        except Exception as e:
            self.set_status("Layout failed: %s" % e)

    @staticmethod
    def _fit(size):
        w, h = size
        s = min((PREVIEW_W - 8) / w, (PREVIEW_H - 8) / h)
        return (int(w * s), int(h * s))

    def set_mode(self, mode):
        self.mode = mode
        albums = mode == "Albums"
        for w in (self.entry, self.search_btn, self.results):
            w.grid() if albums else w.grid_remove()
        if albums:
            self.playlist.grid_remove()
        else:
            self.playlist.grid()
        self.rebuild_preview()

    def save(self):
        page = self.current_page()
        if not page:
            messagebox.showinfo("Save", "Pick an album or match a playlist first.")
            return
        name = jc.safe_name(" - ".join(x for x in (page["artist"], page["title"]) if x)) + ".pdf"
        outdir = os.path.abspath("output")
        path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=name,
                                            initialdir=outdir if os.path.isdir(outdir) else None,
                                            filetypes=[("PDF", "*.pdf")])
        if not path:
            return
        try:
            with open(path, "wb") as f:
                f.write(self._pdf_bytes())
        except Exception as e:
            messagebox.showerror("Save", str(e))
            return
        self.last_pdf = path
        self.open_btn.configure(state="normal")
        self.set_status("Saved " + path)

    def print_now(self):
        """Open the Windows print dialog (in a helper process, see printing.py)."""
        if not self.current_page():
            messagebox.showinfo("Print", "Pick an album or match a playlist first.")
            return
        try:
            fd, path = tempfile.mkstemp(suffix=".pdf", prefix="jewelcase_")
            with os.fdopen(fd, "wb") as f:
                f.write(self._pdf_bytes())
        except Exception as e:
            messagebox.showerror("Print", str(e))
            return
        self.print_btn.configure(state="disabled")
        hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
        self.run_bg(self._print_bg, path, hwnd)

    def _print_bg(self, path, hwnd):
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "printing.py")
        try:
            r = subprocess.run([sys.executable, helper, path, str(hwnd)], capture_output=True, text=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            ok, out = r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip()
        except Exception as e:
            ok, out = False, str(e)
        try:
            os.remove(path)
        except OSError:
            pass
        self.post(lambda: self._printed(ok, out))

    def _printed(self, ok, out):
        self.print_btn.configure(state="normal")
        self._restore_focus()
        if not ok:
            messagebox.showerror("Print", "Could not print: %s\nUse Save PDF and print it manually." % out)
        else:
            self.set_status("Sent to %s (A4, 100%% scale)." % out if out else "Printing cancelled.")

    def _restore_focus(self):
        """The print dialog lives in another process; Windows/Tk lose keyboard focus when it closes."""
        self.focus_force()
        (self.entry if self.mode == "Albums" else self.playlist.text).focus_set()

    def open_last(self):
        if self.last_pdf and os.path.exists(self.last_pdf):
            os.startfile(self.last_pdf)


if __name__ == "__main__":
    App().mainloop()
