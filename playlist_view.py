"""The Playlist tab: paste songs, match them, pick alternatives."""
import customtkinter as ctk

import jewelcase as jc
import playlist as pl

PANEL, PANEL2 = "#171920", "#20232d"
ACCENT, ACCENT_H = "#7c5cff", "#6a49f0"
TEXT, MUTED, WARN = "#eceef4", "#8a90a2", "#f0b45a"


def mmss(seconds):
    return "%d:%02d" % (seconds // 60, seconds % 60) if seconds else "-:--"


class PlaylistView(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.songs = []  # {"query": (title, artist), "found": [candidates], "pick": int}
        self.collage = None
        self.run_id = 0
        self._name_job = None
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=6, pady=(2, 8))
        bar.grid_columnconfigure(0, weight=1)
        self.name = ctk.CTkEntry(bar, height=40, corner_radius=20, border_width=0, fg_color=PANEL,
                                 placeholder_text="Playlist name", font=ctk.CTkFont("Segoe UI", 15, "bold"),
                                 text_color=TEXT)
        self.name.grid(row=0, column=0, sticky="ew")
        self.name.bind("<KeyRelease>", self._name_changed)
        self.match_btn = ctk.CTkButton(bar, text="Match songs", width=140, height=40, corner_radius=20,
                                       fg_color=ACCENT, hover_color=ACCENT_H,
                                       font=ctk.CTkFont("Segoe UI", 14, "bold"), command=self.match)
        self.match_btn.grid(row=0, column=1, padx=(10, 0))

        ctk.CTkLabel(self, text="One song per line:  Title - Artist", text_color=MUTED, anchor="w",
                     font=ctk.CTkFont("Segoe UI", 12)).grid(row=1, column=0, sticky="ew", padx=12)
        self.text = ctk.CTkTextbox(self, height=190, corner_radius=14, fg_color=PANEL, text_color=TEXT,
                                   font=ctk.CTkFont("Segoe UI", 13), wrap="none")
        self.text.grid(row=2, column=0, sticky="ew", padx=6, pady=(2, 8))

        self.list = ctk.CTkScrollableFrame(self, fg_color="transparent", scrollbar_button_color=PANEL2,
                                           scrollbar_button_hover_color=ACCENT)
        self.list.grid(row=3, column=0, sticky="nsew")
        self.list.grid_columnconfigure(1, weight=1)

    # ---- matching ------------------------------------------------------------
    def match(self):
        queries = pl.parse_lines(self.text.get("1.0", "end"))
        if not queries:
            self.app.set_status("Paste some songs first, one per line.")
            return
        self.run_id += 1
        self.match_btn.configure(state="disabled")
        self.app.run_bg(self._match_bg, queries, self.run_id)

    def _match_bg(self, queries, run):
        songs, failed = [], None
        for i, (title, artist) in enumerate(queries, 1):
            self.app.post(lambda i=i: self.app.set_status("Matching song %d of %d..." % (i, len(queries))))
            try:
                found = pl.match_song(title, artist)
            except Exception as e:
                found, failed = [], str(e)
            songs.append({"query": (title, artist), "found": found, "pick": 0})
        self.app.post(lambda: self.app.set_status("Making the cover collage..."))
        art = self._make_collage(songs)
        self.app.post(lambda: self._done(songs, art, failed, run))

    @staticmethod
    def _make_collage(songs):
        return pl.collage([s["found"][s["pick"]]["cover"] for s in songs if s["found"]])

    def _done(self, songs, art, failed, run):
        if run != self.run_id:
            return
        self.songs, self.collage = songs, art
        self.match_btn.configure(state="normal")
        self._fill_list()
        missing = sum(not s["found"] for s in songs)
        unsure = sum(bool(s["found"]) and not s["found"][0]["sure"] for s in songs)
        msg = "Matched %d of %d songs, %s total." % (len(songs) - missing, len(songs), mmss(self.total()))
        if unsure:
            msg += "  %d to check (marked !)." % unsure
        if self.total() > pl.CD_MINUTES * 60:
            msg += "  Too long for an %d-minute audio CD." % pl.CD_MINUTES
        if failed:
            msg += "  Error: " + failed
        self.app.set_status(msg)
        self.app.rebuild_preview()

    def _fill_list(self):
        for w in self.list.winfo_children():
            w.destroy()
        for row, song in enumerate(self.songs):
            title, artist = song["query"]
            found = song["found"]
            mark = ctk.CTkLabel(self.list, width=40, anchor="e", font=ctk.CTkFont("Segoe UI", 12))
            mark.grid(row=row, column=0, padx=(0, 8), pady=2)
            length = ctk.CTkLabel(self.list, width=46, anchor="e", text_color=MUTED,
                                  font=ctk.CTkFont("Segoe UI", 12))
            length.grid(row=row, column=2, padx=8)
            if not found:
                mark.configure(text="! %d" % (row + 1), text_color=WARN)
                length.configure(text="-:--")
                ctk.CTkLabel(self.list, text="Not found: %s - %s" % (title, artist), text_color=WARN,
                             anchor="w").grid(row=row, column=1, sticky="ew", padx=12)
                continue
            labels = ["%s  -  %s   (%s, %s)" % (c["full_title"], c["artist"], c["album"][:32], mmss(c["seconds"]))
                      for c in found]
            labels = [lab if labels.index(lab) == i else "%s #%d" % (lab, i + 1) for i, lab in enumerate(labels)]

            def show(i, song=song, mark=mark, length=length, row=row):
                c = song["found"][i]
                ok = c["sure"] or i > 0  # a hand-picked alternative is no longer "to check"
                mark.configure(text=("%d" if ok else "! %d") % (row + 1), text_color=MUTED if ok else WARN)
                length.configure(text=mmss(c["seconds"]))

            def chosen(label, song=song, labels=labels, show=show):
                song["pick"] = labels.index(label)
                show(song["pick"])
                self._picked()

            menu = ctk.CTkOptionMenu(self.list, values=labels, command=chosen, height=30, corner_radius=10,
                                     fg_color=PANEL, button_color=PANEL2, button_hover_color=ACCENT,
                                     text_color=TEXT, dropdown_fg_color=PANEL2, dynamic_resizing=False, anchor="w")
            menu.set(labels[song["pick"]])
            menu.grid(row=row, column=1, sticky="ew")
            show(song["pick"])

    def _picked(self):
        self.app.rebuild_preview()  # new title/length straight away
        self.run_id += 1
        run = self.run_id

        def work():
            art = self._make_collage(self.songs)

            def apply():
                if run == self.run_id:
                    self.collage = art
                    self.app.rebuild_preview()

            self.app.post(apply)

        self.app.run_bg(work)

    def _name_changed(self, _event=None):
        if self._name_job:
            self.after_cancel(self._name_job)
        self._name_job = self.after(400, self.app.rebuild_preview)

    # ---- result --------------------------------------------------------------
    def total(self):
        return sum(s["found"][s["pick"]]["seconds"] for s in self.songs if s["found"])

    def page(self):
        """What goes on the jewel case, or None before anything is matched."""
        if not self.songs:
            return None
        name = self.name.get().strip() or "My Playlist"
        tracks = []
        for i, s in enumerate(self.songs, 1):
            title, artist = s["query"]
            ms = None
            if s["found"]:
                c = s["found"][s["pick"]]
                title, artist = c["title"], pl.display_artist(artist, c["artist"])
                ms = c["seconds"] * 1000 or None
            tracks.append((str(i), title + ("  \u2013  " + artist if artist else ""), ms))
        sub = "%d songs  |  %s" % (len(tracks), mmss(self.total()))
        cover = pl.add_title(self.collage, name) if self.collage else None
        return {"title": name, "artist": "", "year": "", "discs": [(None, tracks)], "subtitle": sub, "cover": cover}
