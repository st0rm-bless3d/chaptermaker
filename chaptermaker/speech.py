"""Turn short clips into text on the processor, without any cloud service."""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from pathlib import Path

import numpy as np

from chaptermaker.audio import RATE


class Listener:
    """English speech recognition with a small NVIDIA Parakeet model through sherpa-onnx."""

    def __init__(self, model: Path, threads: int):
        self.model = model
        self.threads = threads

    @property
    def available(self) -> bool:
        return (self.model / "encoder.int8.onnx").is_file()

    @cached_property
    def _recognizer(self):
        import sherpa_onnx  # loaded only when a book needs it
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            *(str(self.model / name) for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")),
            num_threads=1, model_type="nemo_transducer")

    def text(self, samples: np.ndarray) -> str:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(RATE, samples.astype(np.float32) / 32768)
        self._recognizer.decode_stream(stream)
        return stream.result.text.strip()

    def texts(self, clips: Iterable[tuple[int, np.ndarray]]) -> Iterator[tuple[int, str]]:
        """Listen to several clips at a time. One clip on several threads takes twice the processor time."""
        self.text(np.zeros(RATE, np.int16))         # loads the model once, before the threads start
        with ThreadPoolExecutor(self.threads) as pool:
            running = deque()
            for position, samples in clips:
                running.append((position, pool.submit(self.text, samples)))
                if len(running) > 4 * self.threads:
                    position, job = running.popleft()
                    yield position, job.result()
            for position, job in running:
                yield position, job.result()
