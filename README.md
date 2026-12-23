# Jewelcase

Make printable CD jewel case inserts from an album name or your own playlist.
The result is a single A4 PDF with crop marks:

- front booklet cover, 120 x 120 mm
- back tray card with tracklist and spines, 150 x 118 mm

Albums are searched on Deezer, with MusicBrainz and the Cover Art Archive as a
fallback. No API key is needed, but you do need an internet connection.

## Install

Requires Python 3.

```
pip install -r requirements.txt
```

## Web app

A small server built on Python's standard library; no extra web framework.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python jewelcase_web.py
```

It opens http://localhost:8000. To use it from a phone or tablet on the same
network, run `.venv/bin/python jewelcase_web.py --lan` and open the address it prints.
There is no password, so only do that on a network you trust.

**Print** opens your system's print dialog. On phones and tablets it opens the
PDF instead; print it from the Share menu. Choose A4 and 100% / actual size.

## Desktop app

```
python jewelcase_gui.py
```

- **Albums:** search for `Artist - Album` and click a cover.
- **Playlist:** paste one `Title - Artist` per line and match the songs. The
  front cover becomes a collage of their album art.

You can change the back colour, hide track lengths, use your own cover image,
and save or print the PDF. The Print button uses the Windows print dialog; on
other systems, save the PDF and print it yourself.

## Command line

```
python jewelcase.py "Radiohead - OK Computer"
```

| Option | Effect |
| --- | --- |
| `--first` | use the best match without asking |
| `--out FILE` | output path (default `output/<Artist - Album>.pdf`) |
| `--cover FILE` | use a local image as the cover |
| `--color "#1a3a8c"` | force the back colour |
| `--no-times` | leave out track lengths |

## Printing

Print at **100% / actual size** on A4, cut on the crop marks, fold the spines
along the dashed lines and slip both pieces into the case.

## License

MIT, see [LICENSE](LICENSE). The libraries in `requirements.txt` keep their own
licenses; PyMuPDF (used for the preview) is AGPL-3.0 or commercial.
