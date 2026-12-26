"""Go through a library and give every book that needs it its chapters."""

from __future__ import annotations

import logging
import re
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

from chaptermaker import book, finder, write
from chaptermaker.audio import Unreadable
from chaptermaker.editions import Unreachable
from chaptermaker.finder import NotFound
from chaptermaker.services import Audiobookshelf, QBittorrent, Unavailable
from chaptermaker.speech import Listener
from chaptermaker.store import ALONE, DONE, FAILED, HAD, NONE, WAITING, Row, Store

log = logging.getLogger(__name__)

HOUR = 3600
RETRY = (HOUR, 6 * HOUR, 24 * HOUR)     # after a failure; then as rarely as a book without chapters
LOOK_AGAIN = 90 * 24 * HOUR             # new editions appear
FILE, M4B, SERVER = "file", "m4b", "audiobookshelf"
EXPECTED = (Unreachable, Unreadable, write.NotWritten, OSError, subprocess.SubprocessError)


def words(text: str) -> str:
    """Lower case, single spaces, no punctuation, and a space at both ends: easy to search for whole words."""
    return f" {' '.join(re.findall(r'[^\W_]+', text.casefold()))} "


@dataclass
class Worker:
    library: Path
    store: Store
    listener: Listener
    server: Audiobookshelf | None = None
    torrents: QBittorrent | None = None
    mode: str = FILE                    # where chapters go: the file, a new M4B, or only the server
    originals: Path | None = None       # keeps what an M4B replaced
    settle: float = 600                 # seconds a file must stay unchanged first
    skip: tuple[str, ...] = ()          # words() of what the user excluded

    def _excluded(self, *names: str) -> bool:
        return any(phrase in words(name) for name in names for phrase in self.skip)

    def pending(self) -> list[str]:
        """The books to look at now, newest first."""
        now, rows = time.time(), self.store.all()
        books = {path: details for path, details in book.books(self.library).items() if not self._excluded(path)}
        if books:                       # an empty library is more likely a missing mount
            self.store.forget([path for path, row in rows.items() if path not in books and row.status != ALONE])
        arrived = {path: max(details.st_mtime, details.st_ctime) for path, details in books.items()}
        due = [path for path, details in books.items()
               if now - arrived[path] > self.settle and self._due(rows.get(path), details, now)]
        return sorted(due, key=lambda path: -arrived[path])

    @staticmethod
    def _due(row: Row | None, details, now: float) -> bool:
        if row is None:
            return True
        if row.status == ALONE:
            return False
        if (row.size, row.modified) != (details.st_size, details.st_mtime_ns) or row.status == WAITING:
            return True
        if row.status == FAILED and row.attempts <= len(RETRY):
            return now - row.updated > RETRY[row.attempts - 1]
        return row.status in (FAILED, NONE) and (row.method != finder.METHOD or now - row.updated > LOOK_AGAIN)

    def run(self, path: str, again: bool = False) -> Row | None:
        """Look at one book, put its chapters where they belong and remember the result.

        With again, chapters that the book has already are replaced, if better ones are found.
        Raises Unavailable while Audiobookshelf or qBittorrent does not answer: nothing is wrong with the book then.
        """
        with self.store.turn():
            return self._run(path, again)

    def _run(self, path: str, again: bool) -> Row | None:
        started = time.monotonic()
        if not book.inside(self.library / path, self.library):
            return None
        loaded = self.torrents.progress(path) if self.torrents else None
        if loaded is not None and loaded < 1:
            return None                 # still downloading
        try:
            details = (self.library / path).stat()
        except FileNotFoundError:
            return None                 # just moved or deleted
        before = self.store.get(path)
        row = Row(path, details.st_size, details.st_mtime_ns, method=finder.METHOD)
        known = before is not None and (before.size, before.modified) == (row.size, row.modified)
        if known and before.status == DONE and not again:
            return before
        try:
            row = replace(before) if known and before.chapters and not again else self.find(row, again)
            if known and before.chapters:
                row.former = before.former
                if before.status == FAILED and not again:
                    row.note = "written on a later try"
            if row.chapters:
                row = self._put(row)
        except Unavailable:
            raise
        except Exception as error:      # one book must not stop the others
            if not isinstance(error, EXPECTED):
                log.exception("%s", path)
            attempts = before.attempts if known and before.status == FAILED else 0
            row = replace(row, status=FAILED, note=str(error) or type(error).__name__, attempts=attempts + 1)
        row.seconds, row.updated = row.seconds + time.monotonic() - started, time.time()
        self.store.save(row)
        if row.path != path:
            self.store.forget([path])
        log.info("%s: %s%s (%s)", row.path, row.status, f", {len(row.chapters)} chapters" if row.chapters else "", row.note)
        return row

    def find(self, row: Row, again: bool = False) -> Row:
        """The chapters of a book, or why it goes without."""
        path, excluded = self.library / row.path, replace(row, status=ALONE, note="excluded by CHAPTERMAKER_SKIP")
        if self._excluded(row.path):
            return excluded
        audio = book.probe(path)
        if audio is None:
            raise Unreadable("FFmpeg cannot read this file")
        shown = self.server.chapters(row.path) if self.server else 0
        had = f"{len(audio.chapters)} in the file" if len(audio.chapters) > 1 else f"{shown} in Audiobookshelf" if shown > 1 else ""
        if had and not again:
            return replace(row, status=HAD, note=had)
        in_file = self.mode == M4B or self.mode == FILE and path.suffix.lower() in write.HOLD_CHAPTERS
        if not in_file and not self.server:
            return replace(row, status=NONE, note=f"{path.suffix} files cannot hold chapters")
        this = book.identify(path, self.library, audio.tags)
        if self._excluded(this.title, *this.authors):
            return excluded
        found = finder.find(path, this, audio.length, self.listener)
        if isinstance(found, NotFound):
            return replace(row, status=HAD, note=f"{had}; {found.reason}") if had else replace(row, status=NONE, note=found.reason)
        todo = [name for name, wanted in (("file", in_file), ("server", self.server)) if wanted]
        return replace(row, note=found.how, chapters=found.chapters, former=audio.chapters, length=audio.length, todo=" ".join(todo))

    def _put(self, row: Row) -> Row:
        """Put the chapters where they are still missing, as far as file and server are ready for them."""
        path, todo = self.library / row.path, row.todo.split()
        if "file" in todo and self._free(row.path):
            details = path.lstat()
            if not book.inside(path, self.library) or (details.st_size, details.st_mtime_ns) != (row.size, row.modified):
                raise write.NotWritten("the book changed while finding chapters")
            if self.mode == M4B and path.suffix.lower() not in write.MP4_FILES:
                originals = self.originals / Path(row.path).parent if self.originals else None
                path = write.convert(path, row.chapters, book.probe(path), originals)
            else:
                write.write(path, row.chapters, row.length)
            details = path.stat()
            row = replace(row, path=str(path.relative_to(self.library)), size=details.st_size, modified=details.st_mtime_ns,
                          length=book.probe(path).length)       # a wrong length in the old file is right in the copy
            todo.remove("file")
        if "server" in todo:
            try:
                if self.server is None or self.server.show(row.path, row.chapters, row.length):
                    todo.remove("server")
            except Unavailable as error:
                log.warning("%s: %s", row.path, error)
        return replace(row, status=WAITING if todo else DONE, todo=" ".join(todo))

    def _free(self, path: str) -> bool:
        """False while a torrent shares the file."""
        try:
            return self.torrents is None or self.torrents.progress(path) is None
        except Unavailable as error:
            log.warning("%s: %s", path, error)
            return False

    def undo(self, path: str) -> None:
        """Give the book back the chapters it had before, or none, and leave it alone from now on."""
        with self.store.turn():
            row = self.store.get(path)
            if not row or not row.chapters:
                raise write.NotWritten("chaptermaker has not added chapters to this book")
            file = self.library / path
            audio = book.probe(file)
            if audio and audio.chapters != row.former and file.suffix.lower() in write.HOLD_CHAPTERS:
                write.write(file, row.former, row.length)
            if self.server:
                self.server.show(path, row.former, row.length)
            self.store.save(replace(row, status=ALONE, note="taken out again", chapters=[], former=[], todo="", updated=time.time()))
