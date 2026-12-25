"""Put chapters onto the pauses of a recording.

Real chapter starts sit at the end of a pause, and that pause is one of the longest
in the book. Two sources say which of the pauses are chapters: the chapter lengths of
a published edition, and the headings that the narrator reads.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, replace

import numpy as np

from chaptermaker import headings as spoken
from chaptermaker.audio import Pause
from chaptermaker.editions import Edition
from chaptermaker.headings import Heading

# A chapter mark sits this long before the voice.
LEAD = 0.75
MOST_SKIPPED = 3        # chapters in a row that may stay without a pause
FARTHEST = 900          # seconds that something extra or missing at the beginning may move the chapters
SHORTEST = 15           # seconds between two spoken numbers; a table of contents reads them faster
RESTART = {"chapter": 2.0, "bare": 1.0}     # what a count has to make up for when it starts again at one


@dataclass
class Heard:
    """What the narrator says right after a pause."""
    text: str
    heading: Heading | None


@dataclass
class Placed:
    time: float
    title: str
    pause: int | None           # position in the list of pauses, None when only calculated
    sure: bool = True


def mark(pause: Pause) -> float:
    return max(0.0, pause.end - min(LEAD, pause.length / 2))


def title_agrees(title: str, heard: Heard) -> float:
    """How much of a written title, apart from its number, the narrator says: 0 to 1."""
    wanted = [word for word in spoken.words(title) if word not in ("chapter", "part", "track")]
    found = spoken.number(wanted)
    wanted = wanted[found[1]:] if found and len(wanted) > found[1] else wanted
    wanted = [word for word in wanted if word not in spoken.UNITS and not word.isdigit()][:6]
    if not wanted:
        return 0.0
    said = spoken.words(heard.text)[:len(wanted) + 8]
    return sum(word in said for word in wanted) / len(wanted)


def fit(edition: Edition, length: float, pauses: list[Pause], heard: dict[int, Heard], same_recording: bool) -> list[int | None]:
    """The pause for each chapter of the edition, None where nothing fits.

    Compares the distances between chapters, so credits that were cut off or an
    offset that grows along the way do no harm. With the same recording those
    distances match to the second. Another narrator is several percent off, and the
    spoken headings have to make up for it.
    """
    ends = np.array([pause.end for pause in pauses])
    long = np.array([pause.length for pause in pauses])
    starts = np.array([start for start, _ in edition.chapters])
    scale = 1.0 if same_recording else length / edition.length
    slack, share = (0.8, 0.002) if same_recording else (4.0, 0.05)
    window = min(30 + abs(length - edition.length), FARTHEST) if same_recording else max(120, 0.07 * length)

    worth = (0.5 if same_recording else 1.0) * np.clip(np.log2(np.maximum(long, 0.1) / 1.2), -1, 2)
    numbers = np.zeros(len(pauses), int)
    for index, item in heard.items():
        if item.heading:
            worth[index] += 1.0 if item.heading.kind == "bare" else 2.0
            numbers[index] = item.heading.number or 0 if item.heading.kind in ("chapter", "bare") else 0
        elif not same_recording:
            worth[index] -= 0.5

    # One entry per chapter: candidate pauses, their best score, and where that score came from.
    candidates, scores, origins = [np.array([-1])], [np.array([0.0])], [None]
    for chapter in range(1, len(starts)):
        near = np.flatnonzero(np.abs(ends - starts[chapter] * scale) < window)
        best = np.full(len(near), -np.inf)
        origin = np.zeros((len(near), 2), int)
        here = worth[near] + np.array([2 * title_agrees(edition.chapters[chapter][1], heard[i]) if i in heard else 0.0 for i in near])
        for before in range(max(0, chapter - 1 - MOST_SKIPPED), chapter):
            earlier = candidates[before]
            if not len(earlier) or not len(near):
                continue
            expected = (starts[chapter] - starts[before]) * scale
            at = np.where(earlier < 0, 0.0, ends[earlier])
            distance = ends[near][:, None] - at[None, :]
            allowed = slack + share * expected + (abs(length - edition.length) + 5 if before == 0 else 0)
            score = scores[before][None, :] - np.minimum(np.abs(distance - expected) / allowed, 6) - 2.5 * (chapter - before - 1)
            both = (numbers[near][:, None] > 0) & (np.where(earlier < 0, 0, numbers[earlier])[None, :] > 0)
            follows = numbers[near][:, None] - np.where(earlier < 0, 0, numbers[earlier])[None, :] == chapter - before
            score = score + np.where(both, np.where(follows, 1.5, -2.0), 0.0)
            score[distance <= 0.5] = -np.inf
            choice = score.argmax(1)
            better = score[np.arange(len(near)), choice] > best
            best = np.where(better, score[np.arange(len(near)), choice], best)
            origin[better] = np.stack((np.full(better.sum(), before), choice[better]), 1)
        candidates.append(near)
        scores.append(best + here)
        origins.append(origin)

    # The best end: any of the last chapters, minus the penalty for those after it.
    result: list[int | None] = [None] * len(starts)
    ending = max(((scores[chapter].max() - 2.5 * (len(starts) - 1 - chapter), chapter)
                  for chapter in range(1, len(starts)) if len(candidates[chapter])), default=None)
    if ending is None or not np.isfinite(ending[0]):
        return result
    chapter = ending[1]
    index = int(scores[chapter].argmax())
    while chapter > 0:
        result[chapter] = int(candidates[chapter][index])
        chapter, index = (int(value) for value in origins[chapter][index])
    return result


def fit_same(edition: Edition, length: float, pauses: list[Pause]) -> tuple[Edition, list[int | None]]:
    """The same recording, also when every chapter lost or gained the same few seconds.

    Some releases leave out the spoken chapter numbers. The edition that comes back has its
    chapters moved by what is missing.
    """
    chosen = fit(edition, length, pauses, {}, same_recording=True)
    each = [error / (chapter - before) for chapter, before, error in _steps(edition, pauses, chosen) if before is not None]
    extra = float(np.median(each)) if len(each) >= 7 else 0.0
    if abs(extra) > 0.5:
        edition = replace(edition, chapters=[(start + extra * index, title) for index, (start, title) in enumerate(edition.chapters)])
        chosen = fit(edition, length, pauses, {}, same_recording=True)
    return edition, chosen


def _steps(edition: Edition, pauses: list[Pause], chosen: list[int | None]) -> Iterator[tuple[int, int | None, float]]:
    """Every chapter with a pause, the one before it, and how many seconds more than published lie between them."""
    before = None
    for chapter, choice in enumerate(chosen):
        if chapter == 0 or choice is None:
            continue
        error = pauses[choice].end - edition.chapters[chapter][0]
        if before is not None:
            error -= pauses[chosen[before]].end - edition.chapters[before][0]
        yield chapter, before, error
        before = chapter


def evidence(edition: Edition, pauses: list[Pause], chosen: list[int | None], length: float) -> float:
    """How well the chapters fit these pauses, compared with chance.

    The average over the chapters of the logarithm of how unlikely such a good pause is
    in this place. A narrator who pauses every six seconds offers something for every
    chapter of every book, so a wrong edition gets 2 to 4. The right one gets 6 or more.
    """
    lengths = np.sort([pause.length for pause in pauses])
    total, count = 0.0, 0
    for chapter, before, error in _steps(edition, pauses, chosen):
        as_long = len(lengths) - np.searchsorted(lengths, pauses[chosen[chapter]].length)
        total -= math.log(-math.expm1(-2 * max(0.1 if before is not None else 1.5, abs(error)) * as_long / length))
        count += 1
    return total / max(1, count)


def place(edition: Edition, pauses: list[Pause], chosen: list[int | None], length: float) -> list[Placed]:
    """Chapter marks for the same recording: on the pause, or calculated from its neighbours."""
    result, shift = [], 0.0
    known = [chapter for chapter, pause in enumerate(chosen) if pause is not None]
    if known:
        shift = pauses[chosen[known[0]]].end - LEAD - edition.chapters[known[0]][0]
    for chapter, (start, title) in enumerate(edition.chapters):
        pause = chosen[chapter]
        if chapter == 0:
            result.append(Placed(0.0, title, None))
            continue
        time = start + shift if pause is None else mark(pauses[pause])
        if pause is not None:
            shift = pauses[pause].end - LEAD - start
        if result[-1].time + 1 < time < length - 1:
            result.append(Placed(time, title, pause, pause is not None))
    return result


def settle(heard: dict[int, Heard]) -> None:
    """Decide what "Chapter one ten" means: 110 when the numbers just below were read before it."""
    known: set[int] = set()
    for index in sorted(heard):
        heading = heard[index].heading
        if heading and heading.number and heading.kind in RESTART:
            if heading.other and known.intersection(range(heading.other - 12, heading.other)):
                heading = heard[index].heading = replace(heading, number=heading.other, other=None)
            known.add(heading.number)


def chain(pauses: list[Pause], heard: dict[int, Heard]) -> tuple[dict[int, int], float]:
    """The best rising run of chapter numbers, by pause, and how complete it is (0 to 1).

    Numbers may start again at one, as they do in the parts of some books.
    """
    items = [(index, heard[index].heading) for index in sorted(heard)
             if heard[index].heading and heard[index].heading.kind in RESTART]
    if not items:
        return {}, 0.0
    lengths = np.array([pauses[index].length for index, _ in items])
    longer = np.minimum(np.log2(np.maximum(lengths / np.median([pause.length for pause in pauses]), 1)), 2)
    bare = np.array([heading.kind == "bare" for _, heading in items])
    worth = np.where(bare, 0.1 + 0.35 * longer, 1 + 0.2 * longer)
    run = _rising(pauses, items, worth)
    # A sentence can begin with a number too, but hardly ever after a pause like those before this book's headings.
    run = _rising(pauses, items, worth - (bare & (lengths < 0.4 * np.median(lengths[run]))))
    numbers = {items[at][0]: items[at][1].number for at in run}
    for left, right in list(zip(numbers, list(numbers)[1:])):
        if numbers[right] == numbers[left] + 2 and (index := _misheard(pauses, heard, left, right, numbers[left] + 1)):
            numbers[index] = numbers[left] + 1
    numbers = dict(sorted(numbers.items()))
    # The first chapter can begin with the file, where no pause comes before its number.
    expected, before = 0, 1 if next(iter(numbers.values())) == 2 else 0
    for value in numbers.values():
        expected += value - before if value > before else value
        before = value
    return numbers, len(numbers) / expected


def _rising(pauses: list[Pause], items: list[tuple[int, Heading]], worth: np.ndarray) -> list[int]:
    """The items that count upward and are worth the most together."""
    best: list[tuple[float, int | None]] = []
    for at, (index, heading) in enumerate(items):
        # The first chapter often begins with the file, and its number was not heard.
        top, origin = worth[at] - (0.3 if heading.number == 2 else 0.7 * (heading.number - 1)), None
        for back in range(at - 1, -1, -1):
            other, earlier = items[back]
            if pauses[index].end - pauses[other].end < SHORTEST:
                continue
            step = heading.number - earlier.number
            if 1 <= step <= 6:
                link = worth[at] - 0.7 * (step - 1)
            elif heading.number == 1 and earlier.number >= 3 and heading.kind == earlier.kind:
                link = worth[at] - RESTART[heading.kind]
            else:
                continue
            if best[back][0] + link > top:
                top, origin = best[back][0] + link, back
        best.append((top, origin))
    at = max(range(len(best)), key=lambda position: best[position][0])
    run = []
    while at is not None:
        run.append(at)
        at = best[at][1]
    return run[::-1]


def _misheard(pauses: list[Pause], heard: dict[int, Heard], left: int, right: int, number: int) -> int | None:
    """The pause before the only number that is missing between two others.

    "Chapter eight" between 17 and 19 is chapter 18, and "For when he came" between 3 and 5 is "Four. When he came".
    """
    enough = 0.7 * min(pauses[left].length, pauses[right].length)
    instead = [index for index in range(left + 1, right) if index in heard and pauses[index].length >= enough
               and pauses[index].end - pauses[left].end >= SHORTEST <= pauses[right].end - pauses[index].end
               and (heard[index].heading and heard[index].heading.kind == "chapter"
                    or spoken.SOUNDS_LIKE.get(" ".join(spoken.words(heard[index].text)[:1])) == number)]
    return max(instead, key=lambda index: pauses[index].length, default=None)
