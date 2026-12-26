"""Pauses and short clips, read with FFmpeg in one go from start to end.

Jumping into an MP3 with a variable bitrate lands seconds off, so nothing here seeks.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from chaptermaker.book import media_input

RATE = 16000
FRAME = RATE // 20              # 50 milliseconds
QUIET_BELOW_SPEECH = 25         # decibels
SHORTEST_PAUSE = 0.7            # seconds


class Unreadable(Exception):
    """FFmpeg cannot decode the file."""


@dataclass(frozen=True)
class Pause:
    start: float
    end: float                  # where the voice comes back

    @property
    def length(self) -> float:
        return self.end - self.start


def _samples(path: Path, seconds: int = 60) -> Iterator[np.ndarray]:
    """The file as mono blocks of up to a minute."""
    # Large frames and no flushing: FFmpeg otherwise spends a third of its time on handing over tiny packets.
    command = ["ffmpeg", "-v", "error", "-nostdin", *media_input(path), "-map", "0:a:0",
               "-af", f"asetnsamples=16384:p=0,aresample={RATE}:ochl=mono:osf=s16:filter_size=8:phase_shift=4:linear_interp=0",
               "-flush_packets", "0", "-f", "s16le", "-"]
    size = RATE * 2 * seconds
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20) as process:
        try:
            while block := process.stdout.read(size):
                yield np.frombuffer(block[:len(block) // 2 * 2], np.int16)
        finally:
            process.kill()


def loudness(path: Path) -> np.ndarray:
    """Decibels for every 50 milliseconds of the file."""
    parts = []
    for block in _samples(path):
        frames = block[:len(block) // FRAME * FRAME].reshape(-1, FRAME).astype(np.float32)
        parts.append(10 * np.log10((frames * frames).mean(1) / 32768 ** 2 + 1e-10))
    if not parts or not sum(map(len, parts)):
        raise Unreadable("no audio could be decoded")
    return np.concatenate(parts)


def pauses(levels: np.ndarray) -> list[Pause]:
    """Stretches that are much quieter than the voice of this recording. The first one is the beginning of the file."""
    speech, floor = np.percentile(levels, 75), np.percentile(levels, 3)
    limit = min(max(speech - QUIET_BELOW_SPEECH, floor + 5), speech - 8)
    quiet = np.concatenate(([0], (levels < limit).astype(np.int8), [0]))
    edges = np.diff(quiet)
    result: list[list[int]] = []
    for start, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        # A click or a breath of a tenth of a second does not end a pause.
        if result and start - result[-1][1] <= 2:
            result[-1][1] = end
        else:
            result.append([start, end])
    seconds = FRAME / RATE
    found = [Pause(float(start * seconds), float(end * seconds)) for start, end in result
             if (end - start) * seconds >= SHORTEST_PAUSE and end < len(levels)]
    return found if found and found[0].start == 0 else [Pause(0.0, 0.0), *found]


def clips(path: Path, starts: list[float], seconds: float) -> Iterator[tuple[int, np.ndarray]]:
    """The audio after each of these times, as (position in the list, samples)."""
    wanted = sorted(range(len(starts)), key=lambda index: starts[index])
    length = int(seconds * RATE)
    held = np.zeros(0, np.int16)
    offset = 0                  # position of the first held sample
    for block in _samples(path):
        held = np.concatenate((held, block))
        while wanted:
            first = int(max(0.0, starts[wanted[0]]) * RATE)
            if first + length > offset + len(held):
                break
            yield wanted.pop(0), held[first - offset:first - offset + length].copy()
        if not wanted:
            return
        keep = min(int(max(0.0, starts[wanted[0]]) * RATE), offset + len(held))
        held, offset = held[keep - offset:], keep
    for index in wanted:        # the last clips may be cut off by the end of the file
        first = int(starts[index] * RATE) - offset
        if 0 <= first < len(held):
            yield index, held[first:first + length].copy()
