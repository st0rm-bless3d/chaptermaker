"""The command line, and the loop that keeps a library up to date."""

from __future__ import annotations

import argparse
import logging
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from chaptermaker import VERSION, book
from chaptermaker.services import Audiobookshelf, QBittorrent, Unavailable
from chaptermaker.store import Row, Store

if TYPE_CHECKING:
    from chaptermaker.worker import Worker

log = logging.getLogger("chaptermaker")
PULSE = 60                      # seconds between two signs of life


def _store(env) -> Store:
    state = Path(env.get("CHAPTERMAKER_STATE", "/state"))
    if not state.is_dir():
        sys.exit(f"{state} does not exist. Mount the folder with chaptermaker's own data there.")
    if not os.access(state, os.W_OK):
        sys.exit(f"{state} is not writable for user {os.getuid()}.")
    return Store(state / "chaptermaker.db")


def _configure(env) -> Worker:
    from chaptermaker.speech import Listener
    from chaptermaker.worker import FILE, M4B, SERVER, Worker, words

    library = Path(env.get("CHAPTERMAKER_LIBRARY", "/audiobooks"))
    mode = env.get("CHAPTERMAKER_WRITE") or FILE
    if mode not in (FILE, M4B, SERVER):
        sys.exit(f"CHAPTERMAKER_WRITE is {mode!r}. It can be {FILE}, {M4B} or {SERVER}.")
    if not library.is_dir():
        sys.exit(f"{library} does not exist. Mount the folder with the audiobooks there.")
    url, token = env.get("AUDIOBOOKSHELF_URL"), env.get("AUDIOBOOKSHELF_TOKEN")
    if bool(url) != bool(token):
        sys.exit("Audiobookshelf needs both AUDIOBOOKSHELF_URL and AUDIOBOOKSHELF_TOKEN.")
    if mode == SERVER and not url:
        sys.exit(f"CHAPTERMAKER_WRITE={SERVER} needs AUDIOBOOKSHELF_URL and AUDIOBOOKSHELF_TOKEN.")
    torrents = env.get("QBITTORRENT_URL")
    originals = env.get("CHAPTERMAKER_ORIGINALS")
    return Worker(
        library, _store(env),
        Listener(Path(env.get("CHAPTERMAKER_MODEL", "/opt/model")), int(env.get("CHAPTERMAKER_THREADS") or min(4, os.cpu_count() or 1))),
        server=Audiobookshelf(url, token) if url else None,
        torrents=QBittorrent(torrents, env.get("QBITTORRENT_USER", ""), env.get("QBITTORRENT_PASSWORD", "")) if torrents else None,
        mode=mode, originals=Path(originals) if originals else None,
        settle=60 * float(env.get("CHAPTERMAKER_WAIT") or 10),
        skip=tuple(words(phrase) for phrase in env.get("CHAPTERMAKER_SKIP", "").split(";") if phrase.strip()))


def _metrics(counts: dict[str, int]) -> str:
    lines = ["# HELP chaptermaker_books Books that are one audio file, by what happened to them.",
             "# TYPE chaptermaker_books gauge"]
    lines += [f'chaptermaker_books{{status="{status}"}} {count}' for status, count in counts.items()]
    lines += ["# HELP chaptermaker_last_tick_timestamp_seconds The last sign of life.",
              "# TYPE chaptermaker_last_tick_timestamp_seconds gauge",
              f"chaptermaker_last_tick_timestamp_seconds {int(time.time())}"]
    return "\n".join(lines) + "\n"


def _pulse(store: Store, metrics: str | None) -> None:
    """Show that the program runs, also while one long book takes its time."""
    while True:
        try:
            (store.file.parent / "heartbeat").touch()
            if metrics:
                with TemporaryDirectory(dir=Path(metrics).parent) as folder:
                    new = Path(folder) / "metrics"
                    new.write_text(_metrics(store.counts()))
                    new.chmod(0o644)
                    new.replace(metrics)
        except Exception as error:
            log.warning("no sign of life written: %s", error)
        time.sleep(PULSE)


def _round(worker: Worker, seconds: float = math.inf) -> None:
    """Go through the books that are due, the newest first."""
    started = time.monotonic()
    try:
        for path in worker.pending():
            worker.run(path)
            if time.monotonic() - started > seconds:
                return                  # look for new books before the rest of the library
    except Unavailable as error:
        log.warning("%s. The books wait until it answers.", error)


def _watch(worker: Worker, every: float) -> None:
    while True:
        started = time.monotonic()
        _round(worker, every)
        time.sleep(max(0.0, every - (time.monotonic() - started)))


def _path(worker: Worker, text: str) -> str:
    """The audio file that somebody means with a folder or file name."""
    place = worker.library / text
    files = [place] if book.inside(place, worker.library) else []
    if files and place.is_dir():
        files = [item for item in place.iterdir() if item.suffix.lower() in book.AUDIO and not item.name.startswith(".")]
    if len(files) != 1 or files[0].is_symlink() or not files[0].is_file():
        sys.exit(f"{place} is not a book in one audio file.")
    return str(files[0].relative_to(worker.library))


def _show(row: Row) -> None:
    print(f"{row.path}\n  {row.status or 'found'}: {row.note}")
    for start, title in row.chapters:
        print(f"  {int(start) // 3600}:{int(start) // 60 % 60:02}:{int(start) % 60:02}  {title}")


def main() -> None:
    parser = argparse.ArgumentParser("chaptermaker", description="Gives audiobooks without chapters their chapters.")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", metavar="command", required=True)
    commands.add_parser("watch", help="look for new books again and again")
    commands.add_parser("scan", help="go through the library once")
    one = commands.add_parser("book", help="look at one book now, whatever happened to it before")
    one.add_argument("path", help="its folder or file")
    one.add_argument("--dry-run", action="store_true", help="only show the chapters")
    one.add_argument("--replace", action="store_true", help="also when it has chapters; they stay if no others are found")
    table = commands.add_parser("list", help="show what happened to every book")
    table.add_argument("--status", help='for example "done", "failed" or "no chapters found"')
    commands.add_parser("undo", help="take added chapters out again; replaced ones come back").add_argument("path", help="its folder or file")
    chosen = parser.parse_args()

    env, dry = os.environ, getattr(chosen, "dry_run", False)
    logging.basicConfig(level="DEBUG" if dry else env.get("CHAPTERMAKER_LOG", "INFO").upper(), stream=sys.stderr,
                        format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    # Unfinished copies are removed when the program is stopped.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if chosen.command == "list":
        for row in _store(env).all().values():
            if chosen.status in (None, row.status):
                print(f"{row.status:18} {len(row.chapters) or '':>4}  {row.path}  ({row.note})")
        return
    from chaptermaker.write import NotWritten

    worker = _configure(env)
    try:
        if chosen.command == "undo":
            return worker.undo(_path(worker, chosen.path))
        os.nice(10)                     # playing and streaming come first
        if chosen.command == "book":
            path = _path(worker, chosen.path)
            row = worker.find(Row(path), chosen.replace) if dry else worker.run(path, chosen.replace)
            return _show(row or Row(path, note="not ready yet"))
    except (NotWritten, Unavailable) as error:
        sys.exit(str(error))
    if not worker.listener.available:
        log.warning("There is no speech model in %s, so only published chapter lists are used.", worker.listener.model)
    if chosen.command == "scan":
        return _round(worker)
    threading.Thread(target=_pulse, args=(worker.store, env.get("CHAPTERMAKER_METRICS")), daemon=True).start()
    log.info("chaptermaker %s watches %s", VERSION, worker.library)
    _watch(worker, 60 * float(env.get("CHAPTERMAKER_EVERY") or 15))


if __name__ == "__main__":
    main()
