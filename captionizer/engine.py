"""Turns a live audio stream into stable captions with Whisper.

Whisper is not a streaming model, so the current utterance is re-transcribed
every few hundred milliseconds. A word is committed once two consecutive passes
agree on it; everything after that point is reported as a changeable partial.
"""

import os
import queue
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE
from .model_files import find_model
from .paths import CUDA_DIR

STEP_SECONDS = 0.4  # minimum new audio between passes
MIN_SPEECH_SECONDS = 0.6  # shortest utterance worth a partial pass
END_SILENCE_SECONDS = 0.6  # a pause this long ends the utterance
MAX_BUFFER_SECONDS = 14.0  # trim committed audio beyond this
PRE_ROLL_SECONDS = 0.3
LANGUAGE_LOCK_PROBABILITY = 0.7


@dataclass
class Word:
    start: float  # seconds since the stream began
    end: float
    text: str  # includes Whisper's leading space, if any

    @property
    def key(self) -> str:
        return "".join(c for c in self.text.casefold() if c.isalnum())


@dataclass
class Update:
    """What changed after one pass."""

    committed: list[Word]
    partial: str
    utterance_ended: bool
    language: str | None


def add_cuda_libraries():
    """Make the pip-installed CUDA DLLs visible to CTranslate2."""
    for folder in CUDA_DIR.glob("*/bin"):
        os.add_dll_directory(str(folder))
        os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"


def load_model(model_dir: Path | None = None):
    """Return (model, description), using the GPU when it works, else the CPU."""
    add_cuda_libraries()
    from faster_whisper import WhisperModel

    model_dir = model_dir or find_model()
    if model_dir is None:
        raise FileNotFoundError("The speech model has not been downloaded")
    try:
        model = WhisperModel(str(model_dir), device="cuda", compute_type="float16")
        # CUDA libraries load lazily, so run one pass to surface any failure here.
        list(model.transcribe(np.zeros(SAMPLE_RATE, np.float32), language="en")[0])
        return model, "GPU"
    except (RuntimeError, ValueError) as exc:
        print(f"GPU unavailable, using CPU: {exc}", file=sys.stderr)
        return WhisperModel(str(model_dir), device="cpu", compute_type="int8"), "CPU"


class StreamTranscriber:
    """Synchronous core: feed() audio, then call step() to get an Update or None."""

    def __init__(self, model, language: str | None = None, start_time: float = 0.0):
        self.model = model
        self.language = language
        self._buffer = np.zeros(0, np.float32)
        self._offset = start_time  # stream time of buffer[0]
        self._reset_utterance()

    def _reset_utterance(self):
        self._previous: list[Word] = []
        self._committed: list[Word] = []
        self._committed_until = self._offset
        self._samples_at_last_pass = 0
        self._locked_language = None
        self._prompt = None

    @property
    def _seconds(self) -> float:
        return len(self._buffer) / SAMPLE_RATE

    @property
    def end_time(self) -> float:
        return self._offset + self._seconds

    def feed(self, samples: np.ndarray):
        self._buffer = np.concatenate([self._buffer, samples])

    def step(self, flush: bool = False) -> Update | None:
        speech = self._speech_spans()
        if not speech:
            if self._previous or self._committed:
                return self._end_utterance(self._seconds)
            self._drop_before(self._seconds - PRE_ROLL_SECONDS)
            return None

        if not self._previous and not self._committed:
            self._drop_before(speech[0][0] - PRE_ROLL_SECONDS)
            speech = self._speech_spans() or [(0.0, self._seconds)]

        speech_end = speech[-1][1]
        if flush or self._seconds - speech_end >= END_SILENCE_SECONDS:
            return self._end_utterance(speech_end)

        new_seconds = self._seconds - self._samples_at_last_pass / SAMPLE_RATE
        if self._seconds < MIN_SPEECH_SECONDS or new_seconds < STEP_SECONDS:
            return None
        return self._partial_pass()

    def _speech_spans(self) -> list[tuple[float, float]]:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        if len(self._buffer) < SAMPLE_RATE // 10:
            return []
        options = VadOptions(min_silence_duration_ms=300, speech_pad_ms=100)
        spans = get_speech_timestamps(self._buffer, options)
        return [(s["start"] / SAMPLE_RATE, s["end"] / SAMPLE_RATE) for s in spans]

    def _drop_before(self, seconds: float):
        count = max(0, min(len(self._buffer), int(seconds * SAMPLE_RATE)))
        self._buffer = self._buffer[count:]
        self._offset += count / SAMPLE_RATE
        self._samples_at_last_pass = max(0, self._samples_at_last_pass - count)
        self._committed_until = max(self._committed_until, self._offset)

    def _transcribe(self, audio: np.ndarray, beam_size: int) -> list[Word]:
        segments, info = self.model.transcribe(
            audio,
            language=self.language or self._locked_language,
            beam_size=beam_size,
            word_timestamps=True,
            condition_on_previous_text=False,
            initial_prompt=self._prompt,
            temperature=0.0,
        )
        if info.language_probability >= LANGUAGE_LOCK_PROBABILITY:
            self._locked_language = info.language
        words = [
            Word(w.start + self._offset, w.end + self._offset, w.word)
            for segment in segments
            if segment.compression_ratio < 2.4  # repetition loops
            for w in segment.words
        ]
        return self._without_committed(words)

    def _without_committed(self, words: list[Word]) -> list[Word]:
        """Drop the words already committed from a fresh pass over the same audio."""
        words = [w for w in words if w.end > self._committed_until + 0.05]
        # Timestamps wobble between passes, so also remove a repeated tail.
        for n in range(min(5, len(words), len(self._committed)), 0, -1):
            tail = [w.key for w in self._committed[-n:]]
            near = words[0].start < self._committed_until + 0.3
            if near and tail == [w.key for w in words[:n]]:
                return words[n:]
        return words

    def _partial_pass(self) -> Update:
        self._samples_at_last_pass = len(self._buffer)
        words = self._transcribe(self._buffer, beam_size=1)
        agreed = 0
        for old, new in zip(self._previous, words):
            if old.key != new.key:
                break
            agreed += 1
        # The newest word sits at the edge of the audio, where Whisper tends to
        # add a false full stop, so it stays tentative until another word follows.
        agreed = min(agreed, max(0, len(words) - 1))
        newly_committed = words[:agreed]
        self._commit(newly_committed)
        self._previous = words[agreed:]
        partial = "".join(w.text for w in self._previous)

        if self._seconds > MAX_BUFFER_SECONDS:
            self._trim_long_buffer()
        return Update(newly_committed, partial, False, self._current_language())

    def _commit(self, words: list[Word]):
        if words:
            self._committed.extend(words)
            self._committed_until = words[-1].end

    def _trim_long_buffer(self):
        """Cut a long utterance at a sentence end, or else at the last commit."""
        cut = self._committed_until
        for word in reversed(self._committed):
            if word.end <= self._offset + 2.0:
                break
            if word.text.rstrip().endswith((".", "?", "!", "。", "؟")):
                cut = word.end
                break
        if cut <= self._offset + 0.5:  # nothing agreed on; do not grow forever
            cut = self._offset + self._seconds - MAX_BUFFER_SECONDS / 2
        self._prompt = "".join(w.text for w in self._committed if w.end <= cut)[-200:]
        self._drop_before(cut - self._offset)

    def _end_utterance(self, speech_end: float) -> Update:
        end = min(len(self._buffer), int((speech_end + 0.2) * SAMPLE_RATE))
        words = self._transcribe(self._buffer[:end], beam_size=5) if end else []
        self._commit(words)
        language = self._current_language()
        self._buffer = self._buffer[end:]
        self._offset += end / SAMPLE_RATE
        self._reset_utterance()
        return Update(words, "", True, language)

    def _current_language(self) -> str | None:
        return self.language or self._locked_language


class EngineThread(threading.Thread):
    """Pulls captured blocks and reports updates until stopped."""

    def __init__(self, model, blocks: queue.Queue, on_update, on_error, language=None,
                 start_time: float = 0.0):
        super().__init__(daemon=True, name="transcriber")
        self._blocks = blocks
        self._on_update = on_update
        self._on_error = on_error
        self._stop_event = threading.Event()
        self._stream = StreamTranscriber(model, language, start_time)

    def stop(self):
        self._stop_event.set()

    @property
    def stream_time(self) -> float:
        return self._stream.end_time

    def run(self):
        try:
            while not self._stop_event.is_set():
                if self._drain():
                    self._report(self._stream.step())
            self._drain()
            self._report(self._stream.step(flush=True))
        except Exception as exc:
            self._on_error(f"Transcription stopped: {exc}")

    def _drain(self) -> bool:
        """Feed everything captured so far, waiting briefly for the first block."""
        try:
            blocks = [self._blocks.get(timeout=0.2)]
        except queue.Empty:
            return False
        while True:
            try:
                blocks.append(self._blocks.get_nowait())
            except queue.Empty:
                break
        self._stream.feed(np.concatenate(blocks))
        return True

    def _report(self, update: Update | None):
        if update:
            self._on_update(update)
