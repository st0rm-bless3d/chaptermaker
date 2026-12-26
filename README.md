# chaptermaker

Adds chapters to audiobooks that have none.

![Before and after in Audiobookshelf](docs/before-after.png)

- Matches the pauses in the file with published chapter lists from Audible and LibriVox
- Otherwise listens for spoken headings ("Chapter twelve") with a small local speech model
- Adds nothing when it is not sure
- Writes into MP3, M4B, M4A, Opus, Ogg Vorbis and FLAC without re-encoding
- Works on a copy and checks the sound before it replaces the file
- Updates Audiobookshelf at once
- Leaves files alone while qBittorrent still seeds them

On 223 single-file books: 147 of 159 books over three hours got chapters, and 10 of 64 shorter ones.

## Changes in 2.0.4

- `list` reads the state database without loading audio libraries or mounting the books.
- Chaptermaker writes audio and metrics in private temporary folders. It checks and flushes the audio before replacing the book. It leaves books with multiple audio tracks alone.
- M4B conversion keeps the source until the new file and any requested backup are on disk. It refuses an existing destination. After an interruption, both files may remain.
- Scans and single-book commands skip symbolic links. FFmpeg reads local audio files and refuses playlists.
- Use direct service URLs. Chaptermaker refuses redirects and replies over 64 MiB. It waits for a valid torrent list before editing files.

## Install

```yaml
services:
  chaptermaker:
    image: ghcr.io/st0rm-bless3d/chaptermaker:latest
    container_name: chaptermaker
    restart: unless-stopped
    user: "1000:1000"
    environment:
      TZ: America/New_York
      AUDIOBOOKSHELF_URL: http://audiobookshelf    # optional
      AUDIOBOOKSHELF_TOKEN: your-api-key
    volumes:
      - /path/to/audiobooks:/audiobooks
      - ./chaptermaker:/state     # must exist and belong to the user above
```

Try one book without changing it:

```console
$ docker compose run --rm chaptermaker book "Author/Title" --dry-run
```

`docker compose up -d` does the whole library and then checks for new books every 15 minutes.

## Commands

`docker exec chaptermaker chaptermaker …`

| Command | |
|---|---|
| `list` | Result for every book; `--status "no chapters found"` filters |
| `book <path>` | Do one book now; `--dry-run`, `--replace` |
| `undo <path>` | Remove the added chapters |
| `scan` | One pass through the library |

## Settings

| Variable | Default | |
|---|---|---|
| `AUDIOBOOKSHELF_URL`, `AUDIOBOOKSHELF_TOKEN` | | Administrator's API key |
| `QBITTORRENT_URL`, `QBITTORRENT_USER`, `QBITTORRENT_PASSWORD` | | If torrents seed from the library |
| `CHAPTERMAKER_WRITE` | `file` | `audiobookshelf`: do not touch files. `m4b`: convert to M4B |
| `CHAPTERMAKER_ORIGINALS` | | With `m4b`: folder for the replaced files, otherwise they are deleted |
| `CHAPTERMAKER_SKIP` | | Words in path, title or author to skip, separated by `;` |
| `CHAPTERMAKER_THREADS` | 4 | |
| `CHAPTERMAKER_EVERY` | `15` | Minutes between scans |
| `CHAPTERMAKER_WAIT` | `10` | Minutes a new file must stay unchanged |
| `CHAPTERMAKER_METRICS` | | File for Prometheus' node exporter |
| `CHAPTERMAKER_LOG` | `INFO` | |

## Limits

- Single-file books with one audio track. M4B conversion needs a filesystem that supports hard links.
- Spoken headings in English only; published lists also for German, French, Italian, Spanish and Japanese

About two minutes per ten-hour book on four older cores, 600 MB of memory, no graphics card.

## Privacy

Title and author go to Audible's catalogue, [LibriVox](https://librivox.org) and [Audnexus](https://audnex.us). Audio stays on your machine.

## Development

Pull requests and branch builds have read-only access. Only version tags can publish images and releases.

FFmpeg and Python: `pip install -r requirements.txt`, `python -m pytest`. Without Docker set `CHAPTERMAKER_LIBRARY`, `CHAPTERMAKER_STATE` and `CHAPTERMAKER_MODEL` (the unpacked [speech model](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2)), then `python -m chaptermaker scan`.

## License

[MIT](LICENSE). Uses [Parakeet TDT-CTC 110M](https://huggingface.co/nvidia/parakeet-tdt_ctc-110m) by NVIDIA ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), converted for [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), Apache-2.0), [FFmpeg](https://ffmpeg.org) 7.1.6 (LGPL-2.1-or-later, [source](https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz)), [Mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later) and [NumPy](https://numpy.org) (BSD).
