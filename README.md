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

## App

```
python jewelcase_gui.py
```

This opens Jewelcase in its own window, using Edge or Chrome. Without either, it
opens in your default browser; press Ctrl+C to stop it.

- **Albums:** search for `Artist - Album` and click a cover.
- **Playlist:** paste one `Title - Artist` per line and match the songs. The
  front cover becomes a collage of their album art.

You can change the back colour, hide track lengths, use your own cover image,
and print, open or save the PDF.

### On phones and other devices

```
python jewelcase_web.py --lan
```

Open the address it prints on a device on the same network. There is no
password, so only do that on a network you trust. Leave out `--lan` to serve
this computer only, at http://localhost:8000.

**Print** opens the print dialog. On phones and tablets it opens the PDF
instead; print it from the Share menu. Choose A4 and 100% / actual size.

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

## Claude (MCP server)

`jewelcase_mcp.py` lets Claude make playlist inserts for you. It needs Python 3.10
or newer and the packages in `requirements.txt`. Register it with Claude Code,
using the full path to the script:

```
claude mcp add --scope user jewelcase -- python /path/to/jewelcase/jewelcase_mcp.py
```

For the Claude desktop app's chat, add it to `claude_desktop_config.json`
(Settings > Developer > Edit Config) and restart the app:

```json
{
  "mcpServers": {
    "jewelcase": {"command": "python", "args": ["C:/path/to/jewelcase/jewelcase_mcp.py"]}
  }
}
```

If you installed the packages in a virtual environment, use that environment's
Python instead of `python`.

Then ask, for example, *"Make a CD cover called Road Trip from the files in
D:/Music/roadtrip"*.

| Tool | Track times come from |
| --- | --- |
| `create_cover_from_files` | your audio files (folder or `.m3u`), so they match the CD |
| `create_playlist_cover` | a length you give, else Deezer |
| `match_songs` | lists Deezer versions and lengths to choose from |

PDFs are saved in `output/` unless you name another path.

## Burning discs (MCP server)

`burn_mcp.py` lets Claude burn audio CDs (with CD-Text, in the same track order
as the insert) and data discs. It uses the `cdrecord` and `mkisofs` that come with
[cdrtfe](https://cdrtfe.sourceforge.io/): unpack its zip into `~/Tools/cdrtfe`,
or set `CDRTFE_DIR`.

```
claude mcp add --scope user disc-burner -- python /path/to/jewelcase/burn_mcp.py
```

A small window shows a progress bar while the disc is written.

Then ask, for example, *"Burn D:/Music/roadtrip to an audio CD and make its cover"*.

## Printing

Print at **100% / actual size** on A4, cut on the crop marks, fold the spines
along the dashed lines and slip both pieces into the case.

## License

MIT, see [LICENSE](LICENSE). The libraries in `requirements.txt` keep their own
licenses; PyMuPDF (used for the preview) is AGPL-3.0 or commercial.
