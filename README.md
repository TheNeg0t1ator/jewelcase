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
