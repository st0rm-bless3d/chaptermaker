"""Find published editions of a book and their chapter times.

Audnexus mirrors Audible's chapter lists but cannot search, so Audible's public
catalogue finds the edition numbers first. LibriVox publishes the length of every
section of its public-domain recordings, which adds up to the same thing.
"""

from __future__ import annotations

import difflib
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from itertools import pairwise

from chaptermaker import VERSION
from chaptermaker.book import Book
from chaptermaker.services import Unavailable, call

log = logging.getLogger(__name__)

AUDIBLE = "https://api.audible.{}/1.0/catalog/products"
AUDNEXUS = "https://api.audnex.us/books/{}/chapters"
DOMAINS = {"us": "com", "uk": "co.uk", "de": "de", "fr": "fr", "it": "it", "es": "es", "jp": "co.jp"}
# Many British recordings are only sold in Britain.
SHOPS = {"english": ("us", "uk"), "german": ("de",), "french": ("fr",), "italian": ("it",), "spanish": ("es", "us"), "japanese": ("jp",)}
LIBRIVOX = "https://librivox.org/api/feed/audiobooks"
SMALL_WORDS = {"a", "an", "the", "of", "and", "or", "to", "in", "on", "for", "by", "from", "with", "at"}
# Another narrator reads the same text at most this much slower or faster.
LENGTH_RATIO = (0.7, 1.43)
# A smaller difference means the same recording, give or take credits and pauses.
SAME_LENGTH = 0.03
MOST_EDITIONS = 5


class Unreachable(Exception):
    """A service did not answer. The book is tried again later."""


@dataclass
class Edition:
    source: str                          # audible or librivox
    id: str
    title: str
    length: float                        # seconds
    chapters: list[tuple[float, str]]    # start in seconds, title
    likeness: float = 1.0                # of its title and ours, from 0 to 1


def _get(url: str, **query):
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": f"chaptermaker/{VERSION}"})
    try:
        return call(request, 20)
    except Unavailable as error:
        if error.code in (400, 404):
            return None
        raise Unreachable(str(error)) from error


def _tokens(text: str) -> set[str]:
    text = re.sub(r"[’']", "", text.lower())
    return {word for word in re.findall(r"\w+", text) if word not in SMALL_WORDS}


def title_variants(title: str, authors: list[str]) -> list[str]:
    """Search terms for a title, from complete to short.

    Libraries hold titles such as "Christopher Ruocchio - Empire of Silence",
    "Demon in White: Sun Eater, Book 3" or "The Happiness Trap.mp3".
    """
    clean = re.sub(r"\.(mp3|m4b|m4a)$", "", title, flags=re.I)
    clean = re.sub(r"\s*[(\[{][^)\]}]*[)\]}]", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" -–:,") or title
    # "Awake by Jen Hatmaker": only a name of two or three capitalized words counts as an author.
    clean = re.sub(r"\s+by(\s+[A-Z][\w.'’-]*){2,3}$", "", clean) or clean
    variants = [clean]
    names = [_tokens(author) for author in authors]
    parts = [part for part in re.split(r"\s+[-–|]\s+|:\s+", clean) if part.strip()]
    parts = [part for part in parts if _tokens(part) and _tokens(part) not in names]
    variants += sorted(parts, key=lambda part: bool(re.search(r"\b(book|bk|vol|volume|series|part)\b", part, re.I)))
    variants += [re.sub(r"\s*,?\s*\b(book|bk|vol|volume|part|#)\.?\s*\d+.*$", "", text, flags=re.I) for text in list(variants)]
    variants += [re.sub(r"^.*\b\d{1,2}\s*[-–]\s*", "", text) for text in list(variants)]
    seen, result = set(), []
    for text in (" ".join(variant.split()).strip(" -–:,") for variant in variants):
        if text and text.lower() not in seen and not text.isdigit():
            seen.add(text.lower())
            result.append(text)
    return result


def same_title(ours: str, authors: list[str], theirs: str) -> bool:
    """True when one title contains the other, apart from author, series and numbers."""
    other = _tokens(theirs)
    for variant in title_variants(ours, authors):
        mine = _tokens(variant)
        if mine and other and (mine <= other or other <= mine) and len(mine & other) >= min(2, len(mine), len(other)):
            return True
    return False


def likeness(ours: str, authors: list[str], title: str, subtitle: str = "") -> float:
    """How much of two titles is the same, from 0 to 1.

    "The Hunger Games" is found in "Catching Fire: The Hunger Games, Book 2" too, but is not that book.
    """
    theirs = _tokens(title), _tokens(f"{title} {subtitle}")
    mine = [_tokens(variant) for variant in title_variants(ours, authors)]
    return max((len(one & other) / len(one | other) for one in mine for other in theirs if one | other), default=0.0)


def same_author(authors: list[str], theirs: list[str]) -> bool:
    """Compare last names; an unknown author fits everybody."""
    last = {name.split()[-1].lower() for name in theirs if name.split()}
    mine = {word for name in authors for word in _tokens(name)}
    return not last or not mine or bool(last & mine)


def _audnexus(asin: str, shop: str, title: str, like: float) -> Edition | None:
    data = _get(AUDNEXUS.format(urllib.parse.quote(asin)), region=shop)
    chapters = []
    for number, chapter in enumerate((data or {}).get("chapters") or [], 1):
        start = chapter.get("startOffsetMs")
        if isinstance(start, (int, float)):
            chapters.append((start / 1000, " ".join(str(chapter.get("title") or "").split()) or f"Chapter {number}"))
    if len(chapters) < 2:
        return None
    last = data["chapters"][-1]
    length = data.get("runtimeLengthMs") or last["startOffsetMs"] + last.get("lengthMs", 0)
    return Edition("audible", asin, title, length / 1000, chapters, like)


def _search_audible(shop: str, title: str | None, author: str | None) -> list[dict]:
    query = {"num_results": "50", "response_groups": "product_desc,product_attrs,contributors"}
    if title:
        query["title"] = title
    if author:
        query["author"] = author
    return (_get(AUDIBLE.format(DOMAINS[shop]), **query) or {}).get("products") or []


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _misspelled(ours: str, theirs: str) -> bool:
    """True for "LockEveryDoorA Novel 2" and "Lock Every Door", or a typing error."""
    mine, other = _letters(ours), _letters(theirs)
    if min(len(mine), len(other)) < 6:
        return mine == other
    return other in mine or mine in other or difflib.SequenceMatcher(None, mine, other).ratio() > 0.85


def audible(book: Book, length: float) -> list[Edition]:
    """Editions of this book, closest length first."""
    found: dict[str, tuple[float, str, str, float]] = {}
    author = book.authors[0] if book.authors else None
    shops = SHOPS.get(book.language, ("us",))

    def search(title: str | None, by: str | None, rate) -> bool:
        """Keep what `rate` gives a likeness. True when one of them has our length."""
        for product in _search_audible(shop, title, by):
            ratio = (product.get("runtime_length_min") or 0) * 60 / length
            name, subtitle = product.get("title") or "", product.get("subtitle") or ""
            names = [person["name"] for person in product.get("authors") or [] if person.get("name")]
            if (LENGTH_RATIO[0] < ratio < LENGTH_RATIO[1]
                    and (product.get("language") or "english").lower() == book.language
                    and (product.get("format_type") != "abridged" or abs(ratio - 1) < SAME_LENGTH)):
                like = rate(name, subtitle, names, abs(ratio - 1))
                if like is not None:
                    found.setdefault(product["asin"], (abs(ratio - 1), shop, name, like))
        return any(difference < SAME_LENGTH and like >= 0.5 for difference, _, _, like in found.values())

    def known(title, subtitle, names, _):
        if same_title(book.title, book.authors, f"{title} {subtitle}") and same_author(book.authors, names):
            return likeness(book.title, book.authors, title, subtitle)

    def swapped(title, subtitle, names, _):             # "Title - Author" folders
        if same_title(author, [], f"{title} {subtitle}") and same_author([book.title], names):
            return likeness(author, [], title, subtitle)

    def another_author(title, subtitle, _, difference):
        if difference < SAME_LENGTH / 4 and same_title(book.title, [], f"{title} {subtitle}"):
            return 0.0

    def misspelled(title, _, names, __):
        if same_author(book.authors, names) and _misspelled(book.title, title):
            return 0.5

    for shop in shops:
        if (any(search(variant, author, known) for variant in title_variants(book.title, book.authors)[:4])
                # The names in a library can be wrong.
                or author and (search(author, None, swapped)
                               or any(search(variant, None, another_author) for variant in title_variants(book.title, [])[:2])
                               or search(None, author, misspelled))):
            break
    if book.asin:
        found[book.asin] = *found.get(book.asin, (0.0, shops[0], book.title))[:3], 1.0
    best = max((like for *_, like in found.values()), default=0.0)
    wanted = [(difference, asin, shop, title, like) for asin, (difference, shop, title, like) in found.items()
              if like == best or difference < SAME_LENGTH]
    editions = [_audnexus(*edition) for _, *edition in sorted(wanted)[:MOST_EDITIONS]]
    return [edition for edition in editions if edition and LENGTH_RATIO[0] < edition.length / length < LENGTH_RATIO[1]]


def librivox(book: Book, length: float) -> list[Edition]:
    """Recordings of a public-domain book, whose sections add up to its chapters."""
    if not book.authors:
        return []
    # The service searches last names only and answers 404 when it knows none.
    name = book.authors[0].split()[-1]
    data = _get(LIBRIVOX, author=name, format="json", extended="1", limit="500")
    editions = []
    for item in (data or {}).get("books") or []:
        title = str(item.get("title") or "")
        if not same_title(book.title, book.authors, title):
            continue
        chapters, at = [], 0.0
        for number, section in enumerate(item.get("sections") or [], 1):
            chapters.append((at, " ".join(str(section.get("title") or "").split()) or f"Section {number}"))
            at += float(section.get("playtime") or 0)
        if len(chapters) > 1 and LENGTH_RATIO[0] < at / length < LENGTH_RATIO[1]:
            like = likeness(book.title, book.authors, title)
            editions.append(Edition("librivox", str(item.get("id")), title, at, chapters, like))
    return editions


def find(book: Book, length: float) -> list[Edition]:
    """Every edition worth comparing, closest length first."""
    editions, failures = [], []
    for source in (audible, librivox):
        try:
            for edition in source(book, length):
                if all(0 <= start < end <= edition.length for (start, _), (end, _) in pairwise(edition.chapters)):
                    editions.append(edition)
                else:
                    failures.append(Unreachable(f"{edition.source} returned invalid chapter times"))
        except Unreachable as error:
            failures.append(error)
    if failures and not editions:
        raise failures[0]
    for edition in editions:
        log.debug("%s %s: %d chapters, %.0f min, ours %.0f min", edition.source, edition.id,
                 len(edition.chapters), edition.length / 60, length / 60)
    return sorted(editions, key=lambda edition: abs(edition.length - length))
