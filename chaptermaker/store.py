"""What is known about every book, in one SQLite file."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from pathlib import Path

HAD = "had chapters"
DONE = "done"
WAITING = "waiting"             # the chapters are known, but the file or the server is not ready for them
NONE = "no chapters found"
FAILED = "failed"
ALONE = "left alone"            # the user took the chapters out again, or excluded the book


@dataclass
class Row:
    path: str                   # the audio file, inside the library
    size: int = 0
    modified: int = 0
    status: str = ""
    note: str = ""              # how the chapters were found, or why not
    chapters: list[tuple[float, str]] = field(default_factory=list)
    former: list[tuple[float, str]] = field(default_factory=list)       # what the file had before
    length: float = 0.0
    todo: str = ""              # where the chapters still have to go: "file", "server" or both
    method: int = 0             # the way chapters were looked for, see finder.METHOD
    attempts: int = 0
    seconds: float = 0.0        # how long the work took
    updated: float = 0.0


NAMES = [item.name for item in fields(Row)]


class Store:
    def __init__(self, file: Path):
        self.file = file
        with self._open() as database:
            database.execute("PRAGMA journal_mode = WAL")
            database.execute(f"CREATE TABLE IF NOT EXISTS books ({', '.join(NAMES)}, PRIMARY KEY (path))")
            present = {row[1] for row in database.execute("PRAGMA table_info(books)")}
            for name in NAMES:          # a database of an older version
                if name not in present:
                    database.execute(f"ALTER TABLE books ADD COLUMN {name}")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        database = sqlite3.connect(self.file, timeout=60)
        try:
            with database:
                yield database
        finally:
            database.close()

    @contextmanager
    def turn(self) -> Iterator[None]:
        """One book at a time, also when somebody runs a command beside the loop."""
        with open(self.file.with_name("lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _rows(self, condition: str = "", *values) -> list[Row]:
        with self._open() as database:
            rows = database.execute(f"SELECT {', '.join(NAMES)} FROM books {condition}", values).fetchall()
        result = [Row(*row) for row in rows]
        for row in result:
            row.chapters, row.former = ([(start, title) for start, title in json.loads(text or "[]")] for text in (row.chapters, row.former))
        return result

    def all(self) -> dict[str, Row]:
        return {row.path: row for row in self._rows()}

    def get(self, path: str) -> Row | None:
        return next(iter(self._rows("WHERE path = ?", path)), None)

    def save(self, row: Row) -> None:
        values = [json.dumps(value) if isinstance(value := getattr(row, name), list) else value for name in NAMES]
        with self._open() as database:
            database.execute(f"INSERT OR REPLACE INTO books ({', '.join(NAMES)}) VALUES ({', '.join('?' * len(NAMES))})", values)

    def forget(self, paths: list[str]) -> None:
        with self._open() as database:
            database.executemany("DELETE FROM books WHERE path = ?", [(path,) for path in paths])

    def counts(self) -> dict[str, int]:
        with self._open() as database:
            found = dict(database.execute("SELECT status, count(*) FROM books GROUP BY status"))
        return {status: found.get(status, 0) for status in (HAD, DONE, WAITING, NONE, FAILED, ALONE)}
