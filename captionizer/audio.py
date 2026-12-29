"""Captures whatever the default speakers are playing, as 16 kHz mono float32."""

import ctypes
import queue
import threading
import time

import numpy as np

SAMPLE_RATE = 16000
BLOCK = SAMPLE_RATE // 10  # 100 ms
DEVICE_CHECK_SECONDS = 1.0


class LoopbackCapture(threading.Thread):
    """Pushes audio blocks into `self.blocks` and follows default-device changes."""

    def __init__(self, on_error=None, on_device=None):
        super().__init__(daemon=True, name="loopback-capture")
        self.blocks: queue.Queue[np.ndarray] = queue.Queue()
        self._stop_event = threading.Event()
        self._on_error = on_error or (lambda message: None)
        self._on_device = on_device or (lambda name: None)

    def stop(self):
        self._stop_event.set()

    def run(self):
        # soundcard is imported here, not at module level, so that it does not
        # claim the Qt main thread's COM apartment. Its import initialises COM and
        # fails if that was already done, so it must come before CoInitializeEx,
        # which later capture threads need because the import only runs once.
        import soundcard

        ctypes.windll.ole32.CoInitializeEx(None, 0)
        try:
            while not self._stop_event.is_set():
                try:
                    self._record_default_speaker(soundcard)
                except Exception as exc:  # device unplugged, driver restarted, ...
                    self._on_error(f"Audio device problem, retrying: {exc}")
                    self._stop_event.wait(1.0)
        finally:
            ctypes.windll.ole32.CoUninitialize()

    def _record_default_speaker(self, soundcard):
        speaker = soundcard.default_speaker()
        source = soundcard.get_microphone(speaker.id, include_loopback=True)
        self._on_device(speaker.name)
        next_check = time.monotonic() + DEVICE_CHECK_SECONDS
        with source.recorder(samplerate=SAMPLE_RATE, channels=2, blocksize=BLOCK) as rec:
            while not self._stop_event.is_set():
                frames = rec.record(numframes=BLOCK)
                self.blocks.put(frames.mean(axis=1).astype(np.float32))
                if time.monotonic() >= next_check:
                    if soundcard.default_speaker().id != speaker.id:
                        return
                    next_check = time.monotonic() + DEVICE_CHECK_SECONDS
