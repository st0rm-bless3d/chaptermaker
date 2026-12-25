"""Books for the tests are generated: a voice is noise, and a spoken chapter number is a tone of a certain pitch."""

import subprocess
from pathlib import Path

import numpy as np
import pytest

from chaptermaker.speech import Listener

RATE = 16000
STEP = 40           # hertz between two chapter numbers
BASE = 400


def speech(seconds: float, number: int = 0) -> np.ndarray:
    """Noise like a voice. With a number, its first two seconds are the tone that stands for "Chapter <number>"."""
    voice = np.random.default_rng(int(seconds * 100) + number).normal(0, 3000, int(seconds * RATE))
    if number:
        tone = np.arange(min(2 * RATE, len(voice)))
        voice[:len(tone)] = 9000 * np.sin(2 * np.pi * (BASE + STEP * number) * tone / RATE)
    return voice


def silence(seconds: float) -> np.ndarray:
    return np.random.default_rng(1).normal(0, 3, int(seconds * RATE))


def save(path: Path, sound: np.ndarray, *options: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-", *options, str(path)],
                   input=np.clip(sound, -32768, 32767).astype(np.int16).tobytes(), check=True)
    return path


class Ears(Listener):
    """Stands in for the speech model and reads the tones."""
    available = True

    def __init__(self):
        super().__init__(Path("/nowhere"), 2)

    def text(self, samples: np.ndarray) -> str:
        part = samples[RATE // 2:3 * RATE // 2]
        spectrum = np.abs(np.fft.rfft(part))
        pitch = int(spectrum.argmax()) * RATE / len(part)
        number = round((pitch - BASE) / STEP)
        clear = spectrum.max() > 20 * np.median(spectrum)
        return f"Chapter {number}. It was a dark and stormy night." if clear and number > 0 else "and then they went home"


@pytest.fixture
def ears():
    return Ears()
