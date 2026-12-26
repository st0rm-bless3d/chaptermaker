"""Decide where the chapters of a book are, or say why that is not certain enough."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from chaptermaker import align, audio, editions, headings
from chaptermaker.align import Heard, Placed
from chaptermaker.audio import Pause
from chaptermaker.book import Book
from chaptermaker.editions import Edition
from chaptermaker.speech import Listener

log = logging.getLogger(__name__)

METHOD = 1                      # raise this when chapters are found in a new way: books without any are then looked at again
CLIP = 4.0                      # seconds to listen to after a pause; longer clips give no other headings
KEPT = 1500                     # clips in memory, 128 kB each
SURE = 5.5                      # between a wrong and a right edition, see align.evidence
SHORTEST_FOR_LISTENING = 40 * 60
CREDITS = re.compile(r"\b(audible|audiobooks?|audio|presents|narrated|performed by|read by|written by|production|copyright|"
                     r"recording|hope you have enjoyed|thank you for listening|librivox)\b", re.I)


@dataclass
class Found:
    chapters: list[tuple[float, str]]
    how: str


@dataclass
class NotFound:
    reason: str


class _Ear:
    """What is said after the pauses. Reading the file takes longer than listening, so that happens as rarely as possible."""

    def __init__(self, path: Path, pauses: list[Pause], listener: Listener):
        self.path, self.pauses, self.listener = path, pauses, listener
        self.kept: dict[int, np.ndarray] = {}
        self.heard: dict[int, Heard] = {}

    def listen(self, wanted: set[int], next_wanted: Iterable[int] = ()) -> None:
        """Listen after these pauses. If that means reading the file, keep the sounds that are probably wanted next."""
        for index, text in self.listener.texts(self._sounds(wanted - self.heard.keys(), set(next_wanted) - self.heard.keys())):
            self.heard[index] = Heard(text, headings.read(text))
        align.settle(self.heard)

    def _sounds(self, wanted: set[int], next_wanted: set[int]) -> Iterator[tuple[int, np.ndarray]]:
        ready = sorted(wanted & self.kept.keys())
        missing = wanted.difference(ready)
        for index in ready:
            yield index, self.kept.pop(index)
        if missing:
            others = sorted(next_wanted - wanted - self.kept.keys(), key=lambda index: -self.pauses[index].length)
            order = sorted(missing.union(others[:KEPT - len(self.kept)]))
            for position, samples in audio.clips(self.path, [self.pauses[index].end - 0.25 for index in order], CLIP):
                if order[position] in missing:
                    yield order[position], samples
                else:
                    self.kept[order[position]] = samples


def _numbers(placed: list[Placed], heard: dict[int, Heard]) -> dict[int, int]:
    """Spoken numbers of the placed chapters, as long as they count upward."""
    result = {}
    for chapter, item in enumerate(placed):
        heading = heard[item.pause].heading if item.pause in heard else None
        if heading and heading.kind in ("chapter", "bare") and heading.number:
            result[chapter] = heading.number
    # A bare number has to continue the count; "Two men ..." is a sentence.
    for chapter in [c for c in result if heard[placed[c].pause].heading.kind == "bare"]:
        if not any(result.get(other) == result[chapter] + other - chapter for other in (chapter - 1, chapter + 1, chapter + 2, chapter - 2)):
            del result[chapter]
    return result


def rename(placed: list[Placed], heard: dict[int, Heard], opening: str) -> list[Placed]:
    """Give chapters whose title is only a number the number that the narrator says.

    Many published lists count the credits as chapter one, so their "Chapter 16" is
    the narrator's chapter thirteen.
    """
    plain = [chapter for chapter, item in enumerate(placed) if headings.is_plain(item.title)]
    numbers = _numbers(placed, heard)
    steps = [numbers[b] - numbers[a] for a, b in zip(sorted(numbers), sorted(numbers)[1:]) if b == a + 1]
    if len(plain) < 0.5 * len(placed) or len(numbers) < 0.5 * len(plain) or steps.count(1) < 0.8 * len(steps):
        return placed
    first, last = min(numbers), max(numbers)
    # Where the list counts like the narrator, it also knows the numbers that were not understood.
    alike = sum(headings.title_number(placed[chapter].title) == number for chapter, number in numbers.items()) >= 0.9 * len(numbers)
    result, name = [], ""
    for chapter, item in enumerate(placed):
        said = heard.get(item.pause)
        text = said.text if said else opening if chapter == 0 else ""
        if chapter not in plain:
            name = item.title
        elif chapter in numbers:
            name = f"Chapter {numbers[chapter]}"
        elif said and said.heading and said.heading.kind in ("named", "part", "interlude"):
            name = said.heading.label
        elif chapter > last and CREDITS.search(text):
            name = "End Credits"
        elif alike and headings.title_number(item.title):
            name = f"Chapter {headings.title_number(item.title)}"
        elif chapter < first:
            name = "Opening Credits" if chapter == 0 and CREDITS.search(text) else "Opening"
        elif chapter > last:
            name = "Closing"
        elif chapter - 1 in numbers and numbers.get(chapter + 1) == numbers[chapter - 1] + 2:
            name = f"Chapter {numbers[chapter - 1] + 1}"
            numbers[chapter] = numbers[chapter - 1] + 1
        else:
            name = result[-1].title if result[-1].title.endswith("(continued)") else f"{result[-1].title} (continued)"
        result.append(Placed(item.time, name, item.pause, item.sure))
    return result


def _same_recording(path: Path, length: float, pauses: list[Pause], candidates: list[Edition],
                    listener: Listener, english: bool) -> Found | None:
    best, placed, how = 0.0, [], ""
    for edition in candidates:
        edition, chosen = align.fit_same(edition, length, pauses)
        fitting, evidence = len(chosen) - chosen.count(None), align.evidence(edition, pauses, chosen, length)
        log.debug("%s %s as the same recording: %d of %d chapters at a pause, evidence %.1f",
                  edition.source, edition.id, fitting, len(chosen) - 1, evidence)
        needed = SURE - 1 if abs(edition.length - length) < 5 else SURE     # the same length to the second is a sign of its own
        if evidence > needed and fitting >= max(2, len(chosen) / 2) and evidence * fitting > best:
            best, placed = evidence * fitting, align.place(edition, pauses, chosen, length)
            how = f"{edition.source} {edition.id}, the same recording: {fitting} of {len(chosen) - 1} chapters begin after a fitting pause"
    if not placed:
        # Equal to the second, but with music instead of pauses.
        edition = next((item for item in _well_named(candidates) if abs(item.length - length) < 5), None)
        if edition is None:
            return None
        placed = [Placed(start, title, None) for start, title in edition.chapters if start < length - 1]
        how = f"{edition.source} {edition.id}, as long to the second"
    if listener.available and english and sum(headings.is_plain(item.title) for item in placed) >= 0.5 * len(placed):
        ear = _Ear(path, pauses, listener)
        ear.listen({item.pause for item in placed if item.pause is not None})
        placed = rename(placed, ear.heard, _opening(path, listener))
    return Found([(item.time, item.title) for item in placed], how)


def _well_named(candidates: list[Edition]) -> list[Edition]:
    """The editions whose title is closest to ours. A search for one book also finds the rest of its series."""
    best = max((edition.likeness for edition in candidates), default=0)
    return [edition for edition in candidates if edition.likeness == best > 0]


def _opening(path: Path, listener: Listener) -> str:
    return " ".join(listener.text(samples) for _, samples in audio.clips(path, [0.0], 15))


def _other_narrator(length: float, pauses: list[Pause], heard: dict[int, Heard], candidates: list[Edition]) -> Found | None:
    """An edition of the same text, confirmed by what this narrator says."""
    for edition in _well_named(candidates):
        chosen = align.fit(edition, length, pauses, heard, same_recording=False)
        rest = [(chapter, pause) for chapter, pause in enumerate(chosen) if chapter]
        placed = [Placed(0.0, edition.chapters[0][1], None)]
        confirmed, before, first = 0, 0, None      # counting from nothing, so "One" alone confirms chapter one
        for chapter, pause in rest:
            if pause is None or pause not in heard:
                continue
            title, said = edition.chapters[chapter][1], heard[pause]
            number = said.heading.number if said.heading and said.heading.kind in ("chapter", "bare") else None
            agrees = align.title_agrees(title, said) >= 0.5 or (said.heading is not None and said.heading.kind != "bare") \
                or number == before + 1
            before = number if number is not None else before
            confirmed += agrees
            if agrees:
                first = first or chapter
                placed.append(Placed(align.mark(pauses[pause]), title, pause))
        log.debug("%s %s with another narrator: %d of %d chapters confirmed", edition.source, edition.id, confirmed, len(rest))
        if len(rest) >= 4 and confirmed >= 0.85 * len(rest):
            placed = rename(placed, heard, "")
            # Chapter one may follow no pause, under music or straight after the credits. It is then part of the first mark.
            one = next((title for _, title in edition.chapters[1:first] if headings.title_number(title) == 1), None)
            if one and headings.title_number(edition.chapters[0][1]) != 1:
                placed[0] = replace(placed[0], title="Chapter 1" if headings.is_plain(one) else one)
            return Found([(item.time, item.title) for item in placed],
                         f"{edition.source} {edition.id}, another recording; the narrator confirms {confirmed} of {len(rest)} chapters")
    return None


def _from_headings(length: float, pauses: list[Pause], ear: _Ear) -> Found | NotFound:
    """Chapters from the spoken numbers alone."""
    heard = ear.heard
    numbers, complete = align.chain(pauses, heard)
    rounds = known = 0
    while len(numbers) >= 3 and (rounds < 2 or complete > 0.8 and (rounds < 4 or len(numbers) > known)):
        rounds, known = rounds + 1, len(numbers)
        # Listen to the shorter pauses where a number is missing, or where a part or the book goes on for long after its last one.
        extra: set[int] = set()
        later: set[int] = set()
        typical = np.median(np.diff([pauses[index].end for index in numbers]))
        for left, right in zip([None, *numbers], [*numbers, None]):
            before = numbers[left] if left is not None else 0
            number = numbers[right] if right is not None else 0
            endless = number <= before and (length if right is None else pauses[right].end) - pauses[left].end > 2.5 * typical
            if number - before > 1 or endless:
                between = [index for index in range(left or 0, len(pauses) if right is None else right) if index not in heard]
                between.sort(key=lambda index: -pauses[index].length)
                extra |= set(between[:80])
                later |= set(between[80:320])
        if not extra:
            break
        ear.listen(extra, later)
        numbers, complete = align.chain(pauses, heard)
    if not numbers:
        return NotFound("no edition with this length, and the narrator reads no chapter numbers")
    bare = sum(heard[index].heading is None or heard[index].heading.kind == "bare" for index in numbers) > len(numbers) / 2
    times = [0.0, *(pauses[index].end for index in numbers), length]
    widest = max(np.diff(times))
    log.debug("spoken numbers: %d chapters, %.0f%% complete, longest %.0f min", len(numbers), complete * 100, widest / 60)
    if len(numbers) < (6 if bare else 4) or complete < (0.95 if bare else 0.8) or widest > max(0.25 * length, 5400):
        return NotFound(f"no edition with this length, and only {len(numbers)} chapter numbers were heard ({complete:.0%} of the count)")
    # A prologue or an epilogue may follow a pause that was not needed so far.
    ear.listen({index for index in ear.kept if not min(numbers) < index < max(numbers)})
    marks = {index: f"Chapter {number}" for index, number in numbers.items()}
    for index, item in heard.items():
        named = item.heading and item.heading.kind in ("named", "interlude")
        if named and pauses[index].length >= 1.5 and all(abs(pauses[index].end - pauses[other].end) > 30 for other in marks):
            marks[index] = item.heading.label
    order = sorted(marks)
    chapters = [(align.mark(pauses[index]), marks[index]) for index in order]
    if chapters[0][0] < 90:
        # An introduction and then straight to chapter two: chapter one is in there too.
        alone = order[0] not in numbers and numbers.get(order[1]) == 2
        chapters[0] = (0.0, chapters[0][1] + (" and Chapter 1" if alone else ""))
    else:
        chapters.insert(0, (0.0, "Chapter 1" if numbers.get(order[0]) == 2 else "Opening"))
    return Found(chapters, f"the narrator reads {len(numbers)} chapter numbers ({complete:.0%} of the count)")


def find(path: Path, book: Book, length: float, listener: Listener) -> Found | NotFound:
    candidates = editions.find(book, length)
    pauses = audio.pauses(audio.loudness(path))
    log.debug("%s: %.1f hours, %d pauses, %d editions", book.title, length / 3600, len(pauses), len(candidates))
    found = _same_recording(path, length, pauses, candidates, listener, book.language == "english")
    if found:
        return found
    if length < SHORTEST_FOR_LISTENING and not candidates:
        return NotFound("no edition with chapters, and short enough to go without")
    if not listener.available:
        return NotFound("no edition with this length, and no speech model to listen for headings")
    if book.language != "english":
        return NotFound("no edition with this length, and headings are only understood in English")
    # Chapters mostly follow the longest pauses, so the many shorter ones only matter when those were not enough.
    longest = sorted(range(len(pauses)), key=lambda index: -pauses[index].length)
    few, more = ({0, *longest[:some + int(hourly * length / 3600)]} for some, hourly in ((40, 5), (60, 20)))
    ear = _Ear(path, pauses, listener)
    for wanted in (few, more):
        ear.listen(wanted, more)
        found = _other_narrator(length, pauses, ear.heard, candidates) or _from_headings(length, pauses, ear)
        if isinstance(found, Found):
            break
    return found
