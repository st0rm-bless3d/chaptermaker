import numpy as np
import pytest
from conftest import RATE, save, silence, speech

from chaptermaker import align, editions, finder, headings
from chaptermaker.align import Heard, Placed
from chaptermaker.audio import Pause
from chaptermaker.book import Book, probe
from chaptermaker.editions import Edition
from chaptermaker.finder import Found, NotFound

LENGTHS = [270, 380, 320, 290, 340, 260, 390, 300]          # seconds per chapter, 42 minutes together


def recording(folder, opening=()):
    """Eight chapters after `opening`. The narrator reads every number, and there are many shorter pauses."""
    parts, starts = list(opening), []
    at = sum(len(part) for part in opening) / RATE
    for number, length in enumerate(LENGTHS, 1):
        starts.append(at)
        rest = length - 2.5
        parts += [speech(20, number)]
        rest -= 20
        while rest > 60:
            parts += [silence(0.9), speech(49.1)]
            rest -= 50
        parts += [speech(rest), silence(2.5)]
        at += length
    return save(folder / "book.wav", np.concatenate(parts)), starts


@pytest.fixture(scope="module")
def spoken(tmp_path_factory):
    return recording(tmp_path_factory.mktemp("book"))


@pytest.fixture(scope="module")
def after_credits(tmp_path_factory):
    return recording(tmp_path_factory.mktemp("credits"), [speech(12), silence(5)])


@pytest.fixture(scope="module")
def after_introduction(tmp_path_factory):
    return recording(tmp_path_factory.mktemp("introduction"), [speech(10), silence(3), speech(60, 30), silence(2.5)])


def hears(ears, change):
    said = ears.text
    ears.text = lambda samples: change(said(samples))


def slower_edition(starts):
    """Another narrator reads the same book more slowly, and the list begins with the credits."""
    chapters = [(starts[0] * 1.12 + start * 1.12 + (index % 3) * 4, f"Chapter {index + 1}") for index, start in enumerate(np.subtract(starts, starts[0]))]
    return Edition("audible", "B000000002", "A Book", (sum(LENGTHS) + starts[0]) * 1.12, [(0.0, "Opening Credits"), *chapters])


def find(monkeypatch, path, ears, *found, book=Book("A Book", ["Somebody"])):
    monkeypatch.setattr(editions, "find", lambda *_: list(found))
    return finder.find(path, book, probe(path).length, ears)


def starts_match(found, starts, limit=1.0):
    return len(found.chapters) == len(starts) and all(abs(time - start) < limit for (time, _), start in zip(found.chapters, starts))


def test_the_same_recording_gets_the_published_chapters(monkeypatch, spoken, ears):
    path, starts = spoken
    # The published recording has credits of twelve seconds that this file lacks.
    titles = ["The Road", "Home", "Winter", "The Letter", "Snow", "Fire", "The Return", "Spring"]
    edition = Edition("audible", "B000000001", "A Book", sum(LENGTHS) + 12, [(start + 12 if start else 0.0, title) for start, title in zip(starts, titles)])
    found = find(monkeypatch, path, ears, edition)
    assert isinstance(found, Found) and starts_match(found, starts)
    assert [title for _, title in found.chapters] == titles


def test_the_same_length_lowers_the_limit(monkeypatch, spoken, ears):
    path, starts = spoken
    ears.text = lambda samples: "and then they went home"
    monkeypatch.setattr(align, "evidence", lambda *_: finder.SURE - 0.5)
    same, longer = (Edition("audible", "B000000001", "A Book", sum(LENGTHS) + extra, [(start, "Title") for start in starts]) for extra in (0, 60))
    assert "fitting pause" in find(monkeypatch, path, ears, same).how
    assert isinstance(find(monkeypatch, path, ears, longer), NotFound)


def test_credits_that_were_cut_off_do_not_count(monkeypatch, spoken, ears):
    path, starts = spoken
    published = [(0.0, "From the Author"), (starts[2], "The First Half"), (starts[5], "The Second Half"), (sum(LENGTHS) + 2.0, "End Credits")]
    found = find(monkeypatch, path, ears, Edition("audible", "B000000001", "A Book", sum(LENGTHS) + 20, published))
    assert starts_match(found, [0.0, starts[2], starts[5]])


def test_plain_titles_get_the_numbers_that_are_read(monkeypatch, spoken, ears):
    path, starts = spoken
    # Many published lists count the credits as chapter one.
    edition = Edition("audible", "B000000001", "A Book", sum(LENGTHS), [(start, f"Chapter {number + 3}") for number, start in enumerate(starts)])
    found = find(monkeypatch, path, ears, edition)
    assert [title for _, title in found.chapters][1:] == [f"Chapter {number}" for number in range(2, 9)]


def test_a_list_that_counts_like_the_narrator_knows_what_was_not_understood():
    titles = ["Opening Credits", "Chapter One", "Chapter Two", "Chapter Three", "Chapter Four", "Chapter Five", "End Credits"]
    texts = ["", "it was late", "Chapter two", "Chapter three", "Chapter four", "he woke up", "Thank you for listening"]
    placed = [Placed(100.0 * index, title, index) for index, title in enumerate(titles)]
    heard = {index: Heard(text, headings.read(text)) for index, text in enumerate(texts)}
    assert [item.title for item in finder.rename(placed, heard, "")] == [
        "Opening Credits", "Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4", "Chapter 5", "End Credits"]


def test_another_narrator_needs_the_spoken_headings(monkeypatch, spoken, ears):
    path, starts = spoken
    slower = [start * 1.12 + (index % 3) * 4 for index, start in enumerate(starts)]
    edition = Edition("audible", "B000000002", "A Book", sum(LENGTHS) * 1.12, [(start, f"Chapter {number}") for number, start in enumerate(slower, 1)])
    found = find(monkeypatch, path, ears, edition)
    assert "another recording" in found.how and starts_match(found, starts)
    ears.available = False
    assert isinstance(find(monkeypatch, path, ears, edition), NotFound)


def test_another_narrator_may_say_only_the_number(monkeypatch, after_credits, ears):
    path, starts = after_credits
    hears(ears, lambda text: text.replace("Chapter ", ""))
    found = find(monkeypatch, path, ears, slower_edition(starts))
    assert "another recording" in found.how and starts_match(found, [0.0, *starts])
    assert [title for _, title in found.chapters][:2] == ["Opening Credits", "Chapter 1"]


def test_a_first_chapter_that_is_not_found_is_not_called_credits(monkeypatch, after_credits, ears):
    path, starts = after_credits
    hears(ears, lambda text: "and then they went home" if text.startswith("Chapter 1.") else text)
    found = find(monkeypatch, path, ears, slower_edition(starts))
    assert "another recording" in found.how and starts_match(found, [0.0, *starts[1:]])
    assert [title for _, title in found.chapters][:2] == ["Chapter 1", "Chapter 2"]


def test_a_first_chapter_that_follows_an_introduction_is_named_with_it(monkeypatch, after_introduction, ears):
    path, starts = after_introduction
    hears(ears, lambda text: text.replace("Chapter 30", "Introduction") if "Chapter 30." in text
          else "and then they went home" if text.startswith("Chapter 1.") else text)
    found = find(monkeypatch, path, ears)
    assert starts_match(found, [0.0, *starts[1:]])
    assert [title for _, title in found.chapters][:2] == ["Introduction and Chapter 1", "Chapter 2"]


def test_spoken_numbers_are_enough(monkeypatch, spoken, ears):
    path, starts = spoken
    found = find(monkeypatch, path, ears)
    assert starts_match(found, starts) and found.chapters[4][1] == "Chapter 5"


def count(*said, shorter=()):
    """The numbers found when this is said after pauses of three seconds, or of one second for those in `shorter`."""
    pauses, heard = [], {}
    for at, text in enumerate(said):
        heard[len(pauses)] = Heard(text, headings.read(text))
        pauses.append(Pause(600.0 * at + (9 if at in shorter else 7), 600.0 * at + 10))
        pauses += [Pause(600.0 * at + second, 600.0 * at + second + 1) for second in (100, 250, 400)]
    align.settle(heard)
    numbers, complete = align.chain(pauses, heard)
    return [numbers.get(index) for index in heard], complete


def test_the_first_chapter_can_begin_with_the_file():
    complete = [count(*(f"Chapter {number}" for number in range(first, 12)))[1] for first in (1, 2, 4)]
    assert complete[0] == complete[1] == 1 and complete[2] < 0.8


def test_the_count_begins_again_in_the_next_part():
    assert count("One", "Two", "Three", "Four", "One", "Two", "Three") == ([1, 2, 3, 4, 1, 2, 3], 1)


def test_a_list_inside_a_chapter_is_not_a_new_part():
    assert count("Chapter one", "Chapter two", "Chapter three", "One, breathe", "Two, distraction", "Three, think", "Chapter four")[0] == [
        1, 2, 3, None, None, None, 4]
    assert count("One", "One by one they left", "Two", "Three", "Three men came in", "Four", shorter=(1, 4))[0] == [1, None, 2, 3, None, 4]


def test_numbers_above_one_hundred():
    hundred = [f"Chapter {number}" for number in range(1, 109)]
    assert count(*hundred, "Chapter one O nine", "Chapter one ten", "Chapter one eleven")[0][-4:] == [108, 109, 110, 111]
    assert count("Chapter one. Twenty-five. That's the number", "Chapter two", "Chapter three")[0] == [1, 2, 3]


def test_a_number_that_was_misheard():
    assert count("Chapter seven", "Chapter eight", "Chapter nine", "Chapter four", "Chapter eleven")[0] == [7, 8, 9, 10, 11]
    assert count("One", "Two", "Three", "For when he came", "Five", "Six")[0] == [1, 2, 3, 4, 5, 6]


def test_a_narrator_who_pauses_often_does_not_fit_every_book():
    random, hours = np.random.default_rng(3), 10 * 3600.0
    ends = np.sort(random.uniform(0, hours, 5000))                      # a pause every seven seconds
    pauses = [Pause(end - length, end) for end, length in zip(ends.tolist(), random.uniform(0.7, 3.0, 5000).tolist())]
    starts = [0.0, *sorted(random.uniform(300, hours, 40).tolist())]
    pauses = sorted([*pauses, *(Pause(start - 3.2, start) for start in starts[1:])], key=lambda pause: pause.end)

    def evidence(times, extra=0.0):
        edition = Edition("audible", "B000000001", "A Book", hours + extra * len(times), [(time + extra * index, "Title") for index, time in enumerate(times)])
        edition, chosen = align.fit_same(edition, hours, pauses)
        assert len(chosen) - chosen.count(None) > 30                    # every edition finds its pauses ...
        return align.evidence(edition, pauses, chosen, hours)
    assert evidence(starts) > finder.SURE + 1                           # ... but only the right one finds good ones
    assert evidence(starts, extra=2) > finder.SURE + 1                  # also when the spoken chapter numbers were cut out
    assert all(evidence([0.0, *sorted(random.uniform(300, hours, 40).tolist())]) < finder.SURE - 1 for _ in range(5))


def test_a_different_book_with_a_similar_length_is_refused(monkeypatch, spoken, ears):
    path, _ = spoken
    ears.text = lambda samples: "and then they went home"
    other = [0, 220, 700, 910, 1290, 1520, 2050, 2200]
    edition = Edition("audible", "B000000003", "Another Book", sum(LENGTHS) * 1.02, [(float(start), "Title") for start in other])
    found = find(monkeypatch, path, ears, edition)
    assert isinstance(found, NotFound), found


def test_headings_are_only_understood_in_english(monkeypatch, spoken, ears):
    path, _ = spoken
    assert "English" in find(monkeypatch, path, ears, book=Book("Ein Buch", ["Jemand"], language="german")).reason
