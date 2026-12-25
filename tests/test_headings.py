import pytest

from chaptermaker import headings


@pytest.mark.parametrize("text, kind, label", [
    ("Chapter twenty-one. The road", "chapter", "Chapter 21"),
    ("chapter one hundred and four", "chapter", "Chapter 104"),
    ("Chapter 7", "chapter", "Chapter 7"),
    ("Chapter for. He ran.", "chapter", "Chapter 4"),           # how recognizers write "four"
    ("Part two. Chapter seven. Home", "chapter", "Chapter 7"),
    ("Part Two, The Return", "part", "Part 2"),
    ("Book the first", None, None),
    ("Seven. The rain had stopped", "bare", "Chapter 7"),
    ("Epilogue. Ten years later", "named", "Epilogue"),
    ("Interlude three", "interlude", "Interlude 3"),
    ("The chapter of accidents was over", None, None),
    ("As we saw in chapter one, our minds have evolved", None, None),
    ("End of chapter one. Chapter two", "chapter", "Chapter 2"),
    ("Chapter one O three, Tom", "chapter", "Chapter 103"),
    ("One of the guards nodded", None, None),
    ("and then they went home", None, None),
    ("", None, None),
])
def test_reading_a_heading(text, kind, label):
    found = headings.read(text)
    assert (found and found.kind, found and found.label) == (kind, label)


def test_numbers_in_written_titles():
    assert [headings.title_number(title) for title in ("Chapter 12: Home", "12. Home", "012", "Home")] == [12, 12, 12, None]
    assert [headings.is_plain(title) for title in ("Chapter 12", "Track 003", "Chapter 12: Home", "")] == [True, True, False, True]
