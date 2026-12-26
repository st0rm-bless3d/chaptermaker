import json

import pytest
from conftest import save, speech

from chaptermaker import book


def touch(library, *names):
    for name in names:
        (library / name).parent.mkdir(parents=True, exist_ok=True)
        (library / name).touch()


def test_only_books_in_one_file_are_found(tmp_path):
    touch(tmp_path, "Loose.mp3", "Author/Title/book.m4b", "Author/Title/cover.jpg", "Author/Series/Book 2/two.OPUS",
          "Parts/Title/01.mp3", "Parts/Title/02.mp3",                       # several files
          "Discs/Title/CD 1/a.mp3", "Discs/Title/Disc 02/b.mp3",            # one file per disc
          "Nested/Title/book.mp3", "Nested/Title/Extras/interview.mp3",     # one book for a media server
          "Ignored/Title/.ignore", "Ignored/Title/book.mp3", ".trash/old.mp3", "Author/Other/.chaptermaker.mp3")
    (tmp_path / "Link").mkdir()
    (tmp_path / "Link/book.mp3").symlink_to(tmp_path / "Loose.mp3")
    assert sorted(book.books(tmp_path)) == ["Author/Series/Book 2/two.OPUS", "Author/Title/book.m4b", "Loose.mp3"]


@pytest.mark.parametrize("path, title, authors", [
    ("Holly Black/Folk of the Air/Vol. 1 - 2018 - The Cruel Prince (Unabridged)/book.mp3", "The Cruel Prince", ["Holly Black"]),
    ("Holly Black/The Cruel Prince/book.mp3", "The Cruel Prince", ["Holly Black"]),
    ("Holly Black - 2018 - The Cruel Prince {64k}/book.mp3", "The Cruel Prince", ["Holly Black"]),
    ("The Cruel Prince/book.mp3", "The Cruel Prince", []),
    ("Holly Black - The Cruel Prince.mp3", "The Cruel Prince", ["Holly Black"]),
    ("1984/book.mp3", "1984", []),
])
def test_names_say_which_book_it_is(tmp_path, path, title, authors):
    found = book.identify(tmp_path / path, tmp_path, {})
    assert (found.title, found.authors) == (title, authors)


def test_descriptions_beat_tags_and_tags_beat_names(tmp_path):
    path = tmp_path / "Somebody/Something/book.mp3"
    touch(tmp_path, "Somebody/Something/book.mp3")
    tags = {"album": "Tag Title", "album_artist": "Tag Author", "asin": "b012345678"}
    assert book.identify(path, tmp_path, tags) == book.Book("Tag Title", ["Tag Author"], "B012345678")
    (path.parent / "book.opf").write_text(
        '<package xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Opf Title</dc:title><dc:creator>Opf Author</dc:creator>'
        "<dc:language>de</dc:language></package>")
    assert book.identify(path, tmp_path, tags) == book.Book("Opf Title", ["Opf Author"], None, "german")
    (path.parent / "metadata.json").write_text(json.dumps({"title": "Server Title", "authors": ["Server Author"], "language": "eng"}))
    assert book.identify(path, tmp_path, tags) == book.Book("Server Title", ["Server Author"], None, "english")


def test_sidecars_must_be_regular_files_in_the_book_folder(tmp_path):
    folder = tmp_path / "book"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.write_text('{"title":"Unrelated title"}')
    (folder / "metadata.json").symlink_to(outside)
    picture = tmp_path / "image"
    picture.write_bytes(b"\xff\xd8\xff")
    (folder / "cover.jpg").symlink_to(picture)
    assert book.identify(folder / "sound.mp3", tmp_path, {}).title == "book"
    assert book.cover(folder) is None


def test_a_playlist_is_not_an_audio_file(tmp_path):
    save(tmp_path / "sound.mp3", speech(4))
    playlist = tmp_path / "playlist.mp3"
    playlist.write_text("ffconcat version 1.0\nfile sound.mp3\nduration 4\n")
    assert book.probe(playlist) is None
