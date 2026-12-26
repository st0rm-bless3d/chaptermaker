import pytest

from chaptermaker import editions
from chaptermaker.book import Book
from chaptermaker.editions import Unreachable, same_author, same_title, title_variants


@pytest.mark.parametrize("title, authors, wanted", [
    ("Christopher Ruocchio - Empire of Silence", ["Christopher Ruocchio"], "Empire of Silence"),
    ("Demon in White: Sun Eater, Book 3", [], "Demon in White"),
    ("The Happiness Trap.mp3", [], "The Happiness Trap"),
    ("Awake by Jen Hatmaker", [], "Awake"),
    ("Friday (Unabridged) [64k]", [], "Friday"),
])
def test_library_titles_become_search_terms(title, authors, wanted):
    assert wanted in title_variants(title, authors)


def test_titles_and_authors_are_compared_loosely():
    assert same_title("The Locked Door (Unabridged)", ["Freida McFadden"], "The Locked Door: A Novel")
    assert not same_title("Gone", ["Michael Grant"], "Hunger")
    assert same_author(["J. R. R. Tolkien"], ["J.R.R. Tolkien", "Christopher Tolkien"])
    assert not same_author(["Stephen King"], ["Joe Hill"])


def service(monkeypatch, products, chapters):
    def get(url, **query):
        if url.startswith("https://api.audible."):
            shop = url.split("/")[2].removeprefix("api.audible.")
            return {"products": [item for item in products if "title" in query and item.get("shop", "com") == shop]}
        if url.startswith("https://api.audnex.us/"):
            return chapters.get(url.split("/")[4])
        return None
    monkeypatch.setattr(editions, "_get", get)


def product(asin, title, minutes, author="Holly Black", **more):
    return {"asin": asin, "title": title, "runtime_length_min": minutes, "authors": [{"name": author}], "language": "english"} | more


def test_the_edition_with_the_closest_length_comes_first(monkeypatch):
    times = {"runtimeLengthMs": 3_600_000, "chapters": [{"startOffsetMs": 0, "title": "One"}, {"startOffsetMs": 1_800_000, "title": ""}]}
    service(monkeypatch, [
        product("LONGER", "The Prisoner's Throne", 75),
        product("RIGHT", "The Prisoner's Throne", 60),
        product("GERMAN", "The Prisoner's Throne", 60, language="german"),
        product("SHORTENED", "The Prisoner's Throne", 45, format_type="abridged"),
        product("SOMEBODY", "The Prisoner's Throne", 60, author="John Smith"),
    ], {"RIGHT": times, "LONGER": times | {"runtimeLengthMs": 4_500_000}, "GERMAN": times, "SOMEBODY": times, "SHORTENED": times})
    found = editions.find(Book("The Prisoner's Throne", ["Holly Black"]), 3590)
    assert [edition.id for edition in found] == ["RIGHT", "LONGER"]
    assert found[0].chapters == [(0.0, "One"), (1800.0, "Chapter 2")]


def test_the_rest_of_a_series_is_not_the_same_book(monkeypatch):
    times = {"runtimeLengthMs": 3_600_000, "chapters": [{"startOffsetMs": 0, "title": "One"}, {"startOffsetMs": 1_800_000, "title": "Two"}]}
    service(monkeypatch, [
        product("SECOND", "Catching Fire", 60, subtitle="The Hunger Games, Book 2"),
        product("FIRST", "The Hunger Games", 64, subtitle="Special Edition"),
        product("THIRD", "Mockingjay", 70, subtitle="The Hunger Games, Book 3"),
    ], {"FIRST": times, "SECOND": times, "THIRD": times})
    found = {edition.id: edition.likeness for edition in editions.find(Book("The Hunger Games", ["Holly Black"]), 3600)}
    assert found["FIRST"] == 1 and found["SECOND"] < 0.5 and "THIRD" not in found


def test_british_recordings_and_other_languages_have_their_own_shop(monkeypatch):
    times = {"runtimeLengthMs": 3_600_000, "chapters": [{"startOffsetMs": 0, "title": "One"}, {"startOffsetMs": 1_800_000, "title": "Two"}]}
    service(monkeypatch, [
        product("AMERICAN", "The Prisoner's Throne", 75),
        product("BRITISH", "The Prisoner's Throne", 60, shop="co.uk"),
        product("GERMAN", "Der Thron", 60, shop="de", language="german"),
    ], {"AMERICAN": times | {"runtimeLengthMs": 4_500_000}, "BRITISH": times, "GERMAN": times})
    assert [edition.id for edition in editions.find(Book("The Prisoner's Throne", ["Holly Black"]), 3600)] == ["BRITISH", "AMERICAN"]
    assert [edition.id for edition in editions.find(Book("Der Thron", ["Holly Black"], language="german"), 3600)] == ["GERMAN"]


def test_sections_of_a_public_domain_recording_add_up(monkeypatch):
    book = {"id": 7, "title": "Dracula", "sections": [{"title": "Jonathan Harker's Journal", "playtime": "1500"}, {"title": "", "playtime": "2100"}]}
    monkeypatch.setattr(editions, "_get", lambda url, **query: {"books": [book]} if url == editions.LIBRIVOX else None)
    found, = editions.find(Book("Dracula", ["Bram Stoker"]), 3590)
    assert (found.source, found.length, found.chapters) == ("librivox", 3600, [(0.0, "Jonathan Harker's Journal"), (1500.0, "Section 2")])


def test_no_answer_is_not_the_same_as_no_edition(monkeypatch):
    def get(url, **query):
        raise Unreachable("no network")
    monkeypatch.setattr(editions, "_get", get)
    with pytest.raises(Unreachable):
        editions.find(Book("Dracula", ["Bram Stoker"]), 3600)


def test_an_invalid_chapter_list_does_not_reach_the_writer(monkeypatch):
    times = {"runtimeLengthMs": 3_600_000, "chapters": [
        {"startOffsetMs": 0}, {"startOffsetMs": 1_800_000}, {"startOffsetMs": -1}]}
    service(monkeypatch, [product("TEST", "Synthetic Rain", 60)], {"TEST": times})
    with pytest.raises(Unreachable):
        editions.find(Book("Synthetic Rain"), 3600)
