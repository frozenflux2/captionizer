"""Replay a WAV through the live engine and report delay and accuracy.

Usage: python tools/simulate_live.py speech.wav [reference.txt] [--language en]

The clock is simulated: while a pass runs, the audio that would have arrived in
that time is queued, exactly as it would be live. Idle time is skipped.
"""

import argparse
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from captionizer.audio import BLOCK, SAMPLE_RATE  # noqa: E402
from captionizer.engine import StreamTranscriber, Word, load_model  # noqa: E402


def read_wav(path: str) -> np.ndarray:
    """Read a 16-bit PCM WAV as 16 kHz mono float32."""
    with wave.open(path) as wav:
        if wav.getsampwidth() != 2:
            raise SystemExit("Only 16-bit PCM WAV files are supported.")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), np.int16)
        mono = samples.reshape(-1, wav.getnchannels()).mean(axis=1) / 32768
        seconds = len(mono) / wav.getframerate()
        times = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
        return np.interp(times, np.arange(len(mono)) / wav.getframerate(), mono).astype(np.float32)


def word_error_rate(reference: list[str], actual: list[str]) -> float:
    row = list(range(len(actual) + 1))
    for i, ref in enumerate(reference, 1):
        diagonal, row[0] = row[0], i
        for j, act in enumerate(actual, 1):
            diagonal, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, diagonal + (ref != act))
    return row[-1] / max(1, len(reference))


def keys(text: str) -> list[str]:
    return [k for k in (Word(0, 0, w).key for w in text.split()) if k]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("wav")
    parser.add_argument("reference", nargs="?")
    parser.add_argument("--language")
    args = parser.parse_args()

    audio = read_wav(args.wav)
    audio = np.concatenate([audio, np.zeros(SAMPLE_RATE, np.float32)])
    began = time.perf_counter()
    model, engine_name = load_model()
    print(f"model on {engine_name}, loaded in {time.perf_counter() - began:.1f}s")

    stream = StreamTranscriber(model, args.language)
    clock, fed = 0.0, 0
    commit_delays, first_seen_delays, passes, text = [], [], [], ""
    newest_shown = 0.0
    while fed < len(audio):
        due = max(fed + BLOCK, int(clock * SAMPLE_RATE))
        stream.feed(audio[fed:due])
        fed = min(due, len(audio))
        clock = max(clock, fed / SAMPLE_RATE)

        started = time.perf_counter()
        update = stream.step()
        elapsed = time.perf_counter() - started
        clock += elapsed
        if not update:
            continue
        passes.append(elapsed)
        commit_delays += [clock - w.end for w in update.committed]
        for word in update.committed + stream._previous:
            if word.end > newest_shown + 0.05:
                first_seen_delays.append(clock - word.end)
                newest_shown = word.end
        text += "".join(w.text for w in update.committed)
        if update.utterance_ended:
            text += "\n"
            print(f"[{clock:6.1f}s {update.language}] {text.splitlines()[-1].strip()}")

    def summary(name, values):
        if values:
            print(f"{name}: median {np.median(values):.2f}s, 95% {np.percentile(values, 95):.2f}s")

    summary("time per pass", passes)
    summary("word first shown after", first_seen_delays)
    summary("word final after", commit_delays)
    if args.reference:
        reference = Path(args.reference).read_text(encoding="utf-8-sig")
        print(f"word error rate: {word_error_rate(keys(reference), keys(text)):.1%}")


if __name__ == "__main__":
    main()
