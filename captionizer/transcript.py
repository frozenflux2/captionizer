"""Keeps finished captions and exports them as TXT or SRT."""

from dataclasses import dataclass, field
from pathlib import Path

from .engine import Word

MAX_CUE_SECONDS = 6.0
MAX_CUE_CHARS = 84


@dataclass
class Transcript:
    utterances: list[list[Word]] = field(default_factory=lambda: [[]])

    def add(self, words: list[Word], utterance_ended: bool):
        self.utterances[-1].extend(words)
        if utterance_ended and self.utterances[-1]:
            self.utterances.append([])

    def clear(self):
        self.utterances = [[]]

    @property
    def empty(self) -> bool:
        return not any(self.utterances)

    def to_text(self) -> str:
        lines = ("".join(w.text for w in words).strip() for words in self.utterances)
        return "\n".join(line for line in lines if line) + "\n"

    def to_srt(self) -> str:
        cues = [cue for words in self.utterances for cue in _split_cues(words)]
        return "\n".join(
            f"{i}\n{_stamp(cue[0].start)} --> {_stamp(cue[-1].end)}\n"
            f"{''.join(w.text for w in cue).strip()}\n"
            for i, cue in enumerate(cues, 1)
        )

    def save(self, path: Path):
        text = self.to_srt() if path.suffix.lower() == ".srt" else self.to_text()
        path.write_text(text, encoding="utf-8")


def _split_cues(words: list[Word]) -> list[list[Word]]:
    cues: list[list[Word]] = []
    for word in words:
        cue = cues[-1] if cues else None
        if (
            cue is None
            or word.end - cue[0].start > MAX_CUE_SECONDS
            or sum(len(w.text) for w in cue) + len(word.text) > MAX_CUE_CHARS
        ):
            cues.append([word])
        else:
            cue.append(word)
    return cues


def _stamp(seconds: float) -> str:
    ms = round(max(0.0, seconds) * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
