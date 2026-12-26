import os
import time

import pytest
from conftest import save, speech

from chaptermaker import book, finder, write
from chaptermaker.book import probe
from chaptermaker.finder import Found, NotFound
from chaptermaker.services import Unavailable
from chaptermaker.store import ALONE, DONE, FAILED, HAD, NONE, WAITING, Store
from chaptermaker.worker import HOUR, LOOK_AGAIN, M4B, SERVER, Worker, words

CHAPTERS = [(0.0, "One"), (15.0, "Two")]


class Shelf:
    def __init__(self):
        self.shown, self.had, self.listed, self.down = {}, 0, True, False

    def chapters(self, path):
        return self.had

    def show(self, path, chapters, length):
        if self.down:
            raise Unavailable("the server is down")
        if self.listed:
            self.shown[path] = chapters
        return self.listed


class Torrents:
    loaded, down = None, False

    def progress(self, path):
        if self.down:
            raise Unavailable("the client is down")
        return self.loaded


@pytest.fixture
def library(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    save(tmp_path / "books/Author/Title/book.mp3", speech(30), "-b:a", "32k")
    monkeypatch.setattr(finder, "find", lambda *_: Found(CHAPTERS, "a test"))
    return tmp_path / "books"


@pytest.fixture
def worker(library, tmp_path):
    return Worker(library, Store(tmp_path / "state/chaptermaker.db"), None, settle=0)


BOOK = "Author/Title/book.mp3"


def later(monkeypatch, seconds):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + seconds)


def test_a_book_gets_chapters_once(worker, library):
    assert worker.pending() == [BOOK]
    assert worker.run(BOOK).status == DONE
    assert probe(library / BOOK).chapters == CHAPTERS and worker.pending() == []
    assert worker.store.get(BOOK).chapters == CHAPTERS


def test_a_book_with_chapters_is_left_alone(worker, library):
    write.write(library / BOOK, [(0.0, "Mine"), (9.0, "Also mine")], 30)
    before = (library / BOOK).read_bytes()
    assert worker.run(BOOK).status == HAD and (library / BOOK).read_bytes() == before and worker.pending() == []


def test_chapters_are_replaced_on_request_and_come_back(worker, library, monkeypatch):
    mine = [(0.0, "Mine"), (9.0, "Also mine")]
    write.write(library / BOOK, mine, 30)
    worker.server = Shelf()
    assert worker.run(BOOK, again=True).status == DONE and probe(library / BOOK).chapters == CHAPTERS
    assert worker.run(BOOK, again=True).former == mine
    worker.undo(BOOK)
    assert probe(library / BOOK).chapters == mine and worker.server.shown == {BOOK: mine} and worker.pending() == []
    monkeypatch.setattr(finder, "find", lambda *_: NotFound("nothing fits"))
    row = worker.run(BOOK, again=True)
    assert (row.status, row.note) == (HAD, "2 in the file; nothing fits") and probe(library / BOOK).chapters == mine


def test_a_database_of_an_older_version_is_kept(worker):
    worker.run(BOOK)
    with worker.store._open() as database:
        database.execute("ALTER TABLE books DROP COLUMN former")
    row = Store(worker.store.file).get(BOOK)
    assert (row.status, row.chapters, row.former) == (DONE, CHAPTERS, [])


def test_chapters_that_only_the_server_knows_count_too(worker):
    worker.server = Shelf()
    worker.server.had = 12
    assert worker.run(BOOK).note == "12 in Audiobookshelf" and not worker.server.shown


def test_new_files_must_settle_first(worker):
    worker.settle = 600
    assert worker.pending() == []


def test_a_book_without_chapters_is_tried_again_much_later(worker, monkeypatch):
    monkeypatch.setattr(finder, "find", lambda *_: NotFound("nothing fits"))
    assert worker.run(BOOK).status == NONE and worker.pending() == []
    monkeypatch.setattr(finder, "METHOD", finder.METHOD + 1)
    assert worker.pending() == [BOOK]
    worker.run(BOOK)
    later(monkeypatch, LOOK_AGAIN + 60)
    assert worker.pending() == [BOOK]


def test_failures_wait_longer_every_time_and_keep_the_chapters(worker, monkeypatch, library):
    monkeypatch.setattr(write, "write", lambda *_: (_ for _ in ()).throw(write.NotWritten("the disk is full")))
    row = worker.run(BOOK)
    assert (row.status, row.note, row.attempts, row.chapters) == (FAILED, "the disk is full", 1, CHAPTERS) and worker.pending() == []
    monkeypatch.setattr(finder, "find", lambda *_: pytest.fail("the chapters are known"))
    later(monkeypatch, HOUR + 60)
    assert worker.pending() == [BOOK] and worker.run(BOOK).attempts == 2 and worker.pending() == []
    later(monkeypatch, 6 * HOUR + 60)
    monkeypatch.undo()


def test_a_bug_in_one_book_does_not_stop_the_others(worker, monkeypatch):
    monkeypatch.setattr(finder, "find", lambda *_: [][1])
    assert worker.run(BOOK).status == FAILED


def test_a_shared_file_changes_only_after_its_torrent_is_gone(worker, library, monkeypatch):
    worker.server, worker.torrents = Shelf(), Torrents()
    worker.torrents.loaded = 0.4
    assert worker.run(BOOK) is None and worker.store.get(BOOK) is None      # still downloading
    worker.torrents.loaded = 1
    assert worker.run(BOOK).todo == "file" and worker.server.shown == {BOOK: CHAPTERS}
    assert probe(library / BOOK).chapters == [] and worker.pending() == [BOOK]
    worker.torrents.loaded = None
    monkeypatch.setattr(finder, "find", lambda *_: pytest.fail("the chapters are known"))
    assert worker.run(BOOK).status == DONE and probe(library / BOOK).chapters == CHAPTERS


def test_found_chapters_are_kept_when_the_torrent_client_stops_answering(worker, monkeypatch):
    worker.torrents = Torrents()

    def find(*_):
        worker.torrents.down = True
        return Found(CHAPTERS, "a test")
    monkeypatch.setattr(finder, "find", find)
    row = worker.run(BOOK)
    assert (row.status, row.todo, row.chapters) == (WAITING, "file", CHAPTERS)
    with pytest.raises(Unavailable):
        worker.run(BOOK)
    assert worker.store.get(BOOK).attempts == 0


def test_a_server_that_does_not_answer_gets_the_chapters_later(worker, library):
    worker.server = Shelf()
    worker.server.down = True
    row = worker.run(BOOK)
    assert (row.status, row.todo) == (WAITING, "server") and probe(library / BOOK).chapters == CHAPTERS
    worker.server.down = worker.server.listed = False
    assert worker.run(BOOK).status == WAITING
    worker.server.listed = True
    assert worker.run(BOOK).status == DONE and worker.server.shown == {BOOK: CHAPTERS}


def test_only_the_server(worker, library):
    before = (library / BOOK).read_bytes()
    worker.server, worker.mode = Shelf(), SERVER
    assert worker.run(BOOK).status == DONE
    assert worker.server.shown == {BOOK: CHAPTERS} and (library / BOOK).read_bytes() == before


def test_formats_that_cannot_hold_chapters(worker, library, tmp_path):
    (library / BOOK).unlink()
    save(library / "Author/Title/book.wav", speech(30))
    row = worker.run("Author/Title/book.wav")
    assert (row.status, row.note) == (NONE, ".wav files cannot hold chapters")
    worker.mode, worker.originals = M4B, tmp_path / "originals"
    row = worker.run("Author/Title/book.wav")
    assert (row.path, row.status) == ("Author/Title/book.m4b", DONE) and (tmp_path / "originals/Author/Title/book.wav").is_file()
    assert list(worker.store.all()) == ["Author/Title/book.m4b"] and worker.pending() == []


def test_excluded_books_are_left_alone(worker, library, monkeypatch):
    monkeypatch.setattr(finder, "find", lambda *_: pytest.fail("this book is excluded"))
    worker.skip = words("author / TITLE"),
    monkeypatch.setattr(book, "probe", lambda _: pytest.fail("not even read"))
    assert worker.pending() == [] and worker.run(BOOK).status == ALONE
    monkeypatch.undo()
    worker.skip = words("Some_Body's"),
    monkeypatch.setattr(finder, "find", lambda *_: pytest.fail("this author is excluded"))
    (library / "Author/Title/metadata.json").write_text('{"title": "A Book", "authors": ["Some Body’s Ghostwriter"]}')
    assert worker.pending() == [] and worker.run(BOOK).status == ALONE


def test_undo_is_final(worker, library):
    worker.server = Shelf()
    worker.run(BOOK)
    worker.undo(BOOK)
    assert probe(library / BOOK).chapters == [] and worker.server.shown == {BOOK: []}
    assert worker.store.get(BOOK).status == ALONE and worker.pending() == []
    with pytest.raises(write.NotWritten):
        worker.undo(BOOK)


def test_books_that_are_gone_are_forgotten_but_not_with_an_empty_mount(worker, library):
    worker.run(BOOK)
    os.rename(library / "Author", library.parent / "elsewhere")
    worker.pending()
    assert worker.store.get(BOOK)
    save(library / "New/Title/book.mp3", speech(30), "-b:a", "32k")
    assert worker.pending() == ["New/Title/book.mp3"] and worker.store.get(BOOK) is None


def test_a_link_substituted_after_discovery_is_skipped(worker, library):
    path, = worker.pending()
    elsewhere = library.rename(library.with_name("old"))
    library.mkdir()
    (library / "Author").symlink_to(elsewhere / "Author")
    assert worker.run(path) is None
    assert probe(elsewhere / path).chapters == []
