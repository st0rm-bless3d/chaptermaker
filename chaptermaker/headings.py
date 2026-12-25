"""Read spoken chapter headings: "Chapter twenty-one", "Seven", "Part two", "Epilogue"."""

from __future__ import annotations

import re
from dataclasses import dataclass

UNITS = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {word: value * 10 for value, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
ORDINALS = {word: value for value, word in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split(), 1)}
# What a recognizer hears instead of a number. Only trusted right after "chapter", or where just this number is missing.
SOUNDS_LIKE = {"won": 1, "to": 2, "too": 2, "tree": 3, "for": 4, "fore": 4, "or": 4, "sex": 6, "ate": 8, "tan": 10}

NUMBERED = {"chapter": "chapter", "chapters": "chapter", "part": "part", "book": "part", "act": "part",
            "phase": "part", "section": "part", "volume": "part", "interlude": "interlude"}
# "As we saw in chapter one" and "the end of chapter one" speak about a chapter; they don't begin it.
MENTIONS = frozenset("in of from see since until till to at with and or the this that next last previous "
                     "for through read reread by than like after before between".split())
NAMED = ("prologue", "epilogue", "introduction", "foreword", "preface", "afterword", "interlude", "prelude",
         "postlude", "acknowledgments", "acknowledgements", "dedication", "coda", "appendix", "conclusion")


@dataclass(frozen=True)
class Heading:
    kind: str               # chapter, part, interlude, named, or bare (only a number)
    number: int | None = None
    name: str = ""          # Prologue, Epilogue ...
    other: int | None = None    # "Chapter one ten" is chapter 110, or chapter one and "Ten years later"

    @property
    def label(self) -> str:
        if self.kind in ("chapter", "bare"):
            return f"Chapter {self.number}"
        if self.name and self.number:
            return f"{self.name} {self.number}"
        return self.name


def words(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+", text.lower().replace("'", "").replace("’", "").replace("epilog ", "epilogue "))


def number(tokens: list[str]) -> tuple[int, int] | None:
    """The number at the start of these words, and how many words it takes."""
    if not tokens:
        return None
    first = tokens[0]
    if first.isdigit():
        return (int(first), 1) if len(first) <= 3 else None
    if first in TENS:
        if len(tokens) > 1 and 0 < UNITS.get(tokens[1], 0) < 10:
            return TENS[first] + UNITS[tokens[1]], 2
        return TENS[first], 1
    if first not in UNITS:
        return None
    if len(tokens) > 1 and tokens[1] == "hundred":
        skip = 3 if tokens[2:3] == ["and"] else 2
        rest = number(tokens[skip:])
        if rest and rest[0] < 100:
            return UNITS[first] * 100 + rest[0], skip + rest[1]
        return UNITS[first] * 100, 2
    if tokens[1:2] in (["o"], ["oh"]) and 0 < UNITS[first] < 10 and 0 < UNITS.get(" ".join(tokens[2:3]), 0) < 10:
        return UNITS[first] * 100 + UNITS[tokens[2]], 3
    return UNITS[first], 1


def _with_hundred(tokens: list[str]) -> int | None:
    """The number when "one twenty five" means 125."""
    rest = number(tokens[1:])
    return UNITS[tokens[0]] * 100 + rest[0] if 0 < UNITS.get(tokens[0], 0) < 10 and rest and 10 <= rest[0] < 100 else None


def read(text: str) -> Heading | None:
    """The heading that this text starts with, if it starts with one."""
    tokens = words(text)
    for at, token in enumerate(tokens[:7]):
        if at and tokens[at - 1] in MENTIONS:
            continue
        if token == "chapter" or (token in NUMBERED and at == 0):
            after = tokens[at + 1:]
            found = number(after)
            if not found and token == "chapter" and after[:1] and after[0] in SOUNDS_LIKE:
                found = SOUNDS_LIKE[after[0]], 1
            if not found and token != "chapter" and after[:1] and after[0] in ORDINALS:
                found = ORDINALS[after[0]], 1
            if found:
                # "Part two. Chapter seven" is the start of chapter seven.
                if token == "chapter":
                    return Heading("chapter", found[0], other=_with_hundred(after))
                if "chapter" not in after[found[1]:][:6]:
                    return Heading(NUMBERED[token], found[0], token.capitalize())
    if tokens and tokens[0] in NAMED:
        return Heading("named", None, tokens[0].capitalize())
    found = number(tokens)
    if found and found[0] > 0 and tokens[found[1]:][:1] != ["of"]:      # "One of the guards nodded"
        return Heading("bare", found[0], other=_with_hundred(tokens))
    return None


def title_number(title: str) -> int | None:
    """The chapter number in a written title: "Chapter 12: Home", "12. Home", "012"."""
    tokens = words(title)
    if tokens[:1] in (["chapter"], ["track"]):
        tokens = tokens[1:]
    found = number(tokens)
    return found[0] if found else None


def is_plain(title: str) -> bool:
    """True when a written title says nothing but a number."""
    tokens = [token for token in words(title) if token not in ("chapter", "track", "part", "section", "disc", "cd")]
    found = number(tokens)
    return not tokens or bool(found and found[1] == len(tokens))
