# chaptermaker

Gives audiobooks without chapters their chapters.

An audiobook in one file without chapters is a single track of ten hours. There is
nothing to skip to, the sleep timer cannot stop at the end of a chapter, and a lost
place is hard to find again. Chaptermaker watches your library, works out where the
chapters begin, and writes them into the file. It runs by itself on your own
computer and needs no account and no key.

![The same book in Audiobookshelf before and after](docs/before-after.png)

## How it finds the chapters

1. **It measures the pauses.** A chapter begins after a pause, and usually after one
   of the longest in the book.
2. **It looks for a published list.** Audible's catalogue and LibriVox say when each
   chapter of an edition begins. Chaptermaker lays these times over the pauses. If
   they fit to the second, it is the same recording, and the book gets the published
   chapters with their titles. Missing credits, cuts and a different end do no harm.
3. **It listens.** For other recordings a small speech model hears what is said after
   the longest pauses: "Chapter twelve", "Part two", "Epilogue". That is enough to
   place the list of an edition with another narrator, or to make chapters from the
   spoken numbers alone.
4. **It leaves the rest alone.** One long chapter is better than wrong ones. A
   narrator who pauses every few seconds offers something for the chapters of any
   book, so a list has to fit far better than chance would explain.

## How well it works

Measured on 223 books of a private library, each one file without chapters:

| Length | Books | Got chapters |
|---|---|---|
| over three hours | 159 | 147 |
| shorter | 64 | 10 |

- 128 of the 147 long books matched the list of the same recording, 5 the list of
  another recording, and 14 got their chapters from the spoken numbers.
- The twelve long books that went without are nine radio plays, an abridged thriller,
  a lecture, and a novel whose narrator reads no chapter numbers. Most of the short
  ones are single stories.
- Where it could check a published list by listening, the narrator says a heading at
  90% of 1,384 marks. The others are mostly credits, dedications and scenes.
- *The Wonderful Wizard of Oz* in the picture has 14 published recordings with
  chapters. Only the right one fits.

## What happens to your files

- The chapters go into the file: MP3, M4B, M4A, Opus, Ogg Vorbis and FLAC. The sound
  is copied, not converted. A file is read by what it holds, so MP3 sound under an M4B
  name and an Opus file with an ID3 tag in front work too.
- All work happens on a copy beside the book. It replaces the book only after the
  checksum of its sound is the same and its chapters have been read back.
- With [Audiobookshelf](https://www.audiobookshelf.org) connected, the chapters
  appear there at once. It can also be the only place that gets them.
- With qBittorrent connected, a file that a torrent still shares stays unchanged
  until the torrent is gone. Audiobookshelf shows the chapters in the meantime.
- `chaptermaker undo` takes the chapters out again and leaves the book alone from
  then on.

## Start

```yaml
services:
  chaptermaker:
    image: ghcr.io/st0rm-bless3d/chaptermaker:latest
    container_name: chaptermaker
    restart: unless-stopped
    user: "1000:1000"                 # the owner of your audiobooks
    environment:
      TZ: America/New_York
      # Leave these out if you do not use Audiobookshelf.
      AUDIOBOOKSHELF_URL: http://audiobookshelf
      AUDIOBOOKSHELF_TOKEN: your-api-key
    volumes:
      - /path/to/audiobooks:/audiobooks
      - ./chaptermaker:/state         # must exist and belong to the same user
```

Try it on one book first. This only shows the chapters:

```console
$ docker compose run --rm chaptermaker book "Author/Title" --dry-run
```

Then start it with `docker compose up -d`. It goes through the whole library, the
newest books first, and looks for new ones every 15 minutes.

## Commands

Run them with `docker exec chaptermaker chaptermaker …`.

| Command | |
|---|---|
| `list` | What happened to every book, and why. `--status "no chapters found"` shows one group. |
| `book <path>` | Look at one book now, whatever happened to it before. `--dry-run` changes nothing. `--replace` also works on a book that has chapters. |
| `undo <path>` | Take the added chapters out again. Replaced ones come back. |
| `scan` | Go through the library once and stop. |
| `watch` | What the container does by itself. |

## Settings

| Variable | Default | |
|---|---|---|
| `AUDIOBOOKSHELF_URL`, `AUDIOBOOKSHELF_TOKEN` | | Its address and an API key of an administrator |
| `QBITTORRENT_URL`, `QBITTORRENT_USER`, `QBITTORRENT_PASSWORD` | | Needed only if your torrents share files directly from the library |
| `CHAPTERMAKER_WRITE` | `file` | `file` writes into the audio file. `audiobookshelf` leaves files unchanged. `m4b` converts every other format to M4B, for players that only read chapters there. |
| `CHAPTERMAKER_ORIGINALS` | | With `m4b`: a folder that keeps the replaced files. Without it they are deleted. |
| `CHAPTERMAKER_SKIP` | | Books to leave alone: words or phrases, separated by `;`. A book is skipped when its path, title or author contains one. |
| `CHAPTERMAKER_THREADS` | 4, or fewer cores | How much of the processor listening may use |
| `CHAPTERMAKER_EVERY` | `15` | Minutes between two looks at the library |
| `CHAPTERMAKER_WAIT` | `10` | Minutes a new file must stay unchanged first |
| `CHAPTERMAKER_METRICS` | | A file for the text collector of Prometheus' node exporter |
| `CHAPTERMAKER_LOG` | `INFO` | `DEBUG` also shows why a list did not fit |

The audiobooks are expected in `/audiobooks` and chaptermaker's own data in `/state`.

## Limits

- It handles books that are **one audio file**. Players already treat a folder with
  a file per chapter as chapters.
- It understands spoken headings in English only. Published lists also work for
  German, French, Italian, Spanish and Japanese books.
- Radio plays and books whose narrator does not read the headings get chapters only
  from a published list.
- A few published lists are coarse, such as four parts of an hour each. They are
  used as they are.

## What leaves your network

The title and the author of a book go to Audible's catalogue and to LibriVox, and
Audible's edition number goes to [Audnexus](https://audnex.us), which mirrors the
chapter lists. Nothing else does. The speech model runs on your processor.

## Requirements

A ten-hour book takes one and a half to three minutes on four threads of a 2015 server
processor. Most of that is FFmpeg reading the file. It needs up to 600 MB of memory
while it works. The image is 380 MB and runs on 64-bit Intel, AMD and
ARM processors. No graphics card is used.

## Without Docker

Install FFmpeg and `pip install -r requirements.txt`, set `CHAPTERMAKER_LIBRARY` and
`CHAPTERMAKER_STATE` to your folders, and run `python -m chaptermaker scan`. To let it
listen, unpack the
[speech model](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2)
and set `CHAPTERMAKER_MODEL` to its folder.

The tests make their own audio: `python -m pytest`.

## Built with

- [Audnexus](https://github.com/laxamentumtech/audnexus) and
  [LibriVox](https://librivox.org) for published chapters
- [Parakeet TDT-CTC 110M](https://huggingface.co/nvidia/parakeet-tdt_ctc-110m) by
  NVIDIA, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
  converted for [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (Apache 2.0)
- [FFmpeg](https://ffmpeg.org) 7.1.6 (LGPL 2.1 or later), built from the
  [published source](https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz)
- [Mutagen](https://github.com/quodlibet/mutagen) (GPL 2.0 or later) and
  [NumPy](https://numpy.org) (BSD)

## License

[MIT](LICENSE). The parts above keep their own licenses.
