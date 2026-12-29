"""Finds the speech model on disk, or downloads it when it is missing.

Run `python -m captionizer.model_files` to download it ahead of time.
"""

import hashlib
import http.client
import shutil
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .paths import APP_DIR, DATA_DIR

MODEL_FOLDER = Path("models") / "large-v3-turbo"
# Pinned to one version, so that the sizes and checksums below always apply.
BASE_URL = (
    "https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo/resolve/"
    "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf/"
)
# name: (size in bytes, SHA-256)
FILES = {
    "config.json": (
        2263,
        "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e",
    ),
    "preprocessor_config.json": (
        340,
        "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711",
    ),
    "tokenizer.json": (
        2710337,
        "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd",
    ),
    "vocabulary.json": (
        1068114,
        "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
    ),
    "model.bin": (
        1617884929,
        "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da",
    ),
}
CHUNK = 1024 * 256
TIMEOUT_SECONDS = 30
RETRY_WAITS = (2, 5, 10, 20)  # seconds; starts over whenever data arrives

Report = Callable[[str], None]


class DownloadError(Exception):
    """The model could not be downloaded. The message is meant for the user."""


def find_model() -> Path | None:
    """Return the folder holding a complete model, if there is one."""
    for base in (APP_DIR, DATA_DIR):
        folder = base / MODEL_FOLDER
        if all(_has_size(folder / name, size) for name, (size, _) in FILES.items()):
            return folder
    return None


def download_model(report: Report) -> Path:
    """Fetch whatever is missing and return the model's folder.

    An interrupted download continues where it stopped, even after a restart.
    """
    folder = _writable_folder()
    missing = {n: f for n, f in FILES.items() if not _has_size(folder / n, f[0])}
    remaining = sum(size - _size(_part(folder / n)) for n, (size, _) in missing.items())
    free = shutil.disk_usage(folder).free
    if free < remaining + 100_000_000:
        raise DownloadError(
            f"Not enough disk space for the speech model: {_gb(remaining)} needed "
            f"on {folder.anchor}, {_gb(free)} free."
        )
    total = sum(size for size, _ in FILES.values())
    done = total - sum(size for size, _ in missing.values())
    for name, (size, checksum) in missing.items():
        _fetch(folder / name, size, checksum, done, total, report)
        done += size
    return folder


def _fetch(target: Path, size: int, checksum: str, done: int, total: int, report: Report):
    part = _part(target)
    failures = damaged = 0
    while True:
        before = _size(part)
        try:
            if before < size:
                _receive(target.name, part, size, done, total, report)
            if _size(part) == size:
                report("Checking the speech model…")
                if sha256_of(part) == checksum:
                    part.replace(target)
                    return
            # Wrong size or contents: resuming cannot repair it, so start again.
            part.unlink(missing_ok=True)
            damaged += 1
            if damaged == 2:
                raise DownloadError("The speech model arrived damaged. Please try again later.")
            continue
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, OSError) and not _is_network_error(exc):
                raise DownloadError(f"Could not save the speech model: {exc}") from exc
            if _size(part) > before:
                failures = 0
            if failures == len(RETRY_WAITS):
                raise DownloadError(
                    "Could not download the speech model. Check your internet connection."
                ) from exc
            for left in range(RETRY_WAITS[failures], 0, -1):
                report(f"Connection problem. Trying again in {left} s…")
                time.sleep(1)
            failures += 1


def _receive(name: str, part: Path, size: int, done: int, total: int, report: Report):
    """Append to the partial file until the connection ends."""
    start = _size(part)
    request = urllib.request.Request(BASE_URL + name, headers={"User-Agent": "Captionizer"})
    if start:
        request.add_header("Range", f"bytes={start}-")
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        if start and response.status != 206:  # the server sent the whole file
            start = 0
        received, next_report = start, 0.0
        with part.open("ab" if start else "wb") as file:
            while received < size:
                data = response.read(min(CHUNK, size - received))
                if not data:
                    raise ConnectionError("The connection closed early")
                file.write(data)
                received += len(data)
                if time.monotonic() >= next_report:
                    report(_progress(done + received, total))
                    next_report = time.monotonic() + 0.25


def _is_network_error(exc: OSError) -> bool:
    # URLError and TimeoutError are OSErrors too, as are errors from the disk.
    return isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError)) or (
        exc.filename is None and type(exc).__module__ == "ssl"
    )


def _writable_folder() -> Path:
    """Prefer the app's own folder, unless it is read-only."""
    error = None
    for base in (APP_DIR, DATA_DIR):
        folder = base / MODEL_FOLDER
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write-test"
            probe.touch()
            probe.unlink()
            return folder
        except OSError as exc:
            error = exc
    raise DownloadError(f"There is nowhere to save the speech model: {error}")


def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _has_size(path: Path, size: int) -> bool:
    return _size(path) == size


def sha256_of(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _gb(count: int) -> str:
    return f"{count / 1e9:.1f} GB"


def _progress(received: int, total: int) -> str:
    return f"Downloading speech model… {received / 1e6:.0f} of {total / 1e6:.0f} MB"


def main() -> int:
    folder = find_model()
    if folder is None:
        last = ""

        def show(message: str):
            nonlocal last
            if message != last:
                print(message, flush=True)
                last = message

        try:
            folder = download_model(show)
        except DownloadError as exc:
            print(exc, file=sys.stderr)
            return 1
    print(f"Speech model: {folder}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
