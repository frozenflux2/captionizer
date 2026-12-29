"""Updates the packaged app from its GitHub releases.

Each release holds a zip of the app and a small `update.json` listing the size and
checksum of every file in it. Most of the app is GPU libraries that rarely change,
so only the files that differ are read from inside the zip.

Files are downloaded to a staging folder while the app runs, and swapped in when it
closes. Windows allows files that are in use to be renamed, though not overwritten.
"""

import gc
import http.client
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import __version__
from .model_files import RETRY_WAITS, TIMEOUT_SECONDS, sha256_of
from .paths import APP_DIR

RELEASES_URL = "https://github.com/frozenflux2/captionizer/releases"
MANIFEST = "update.json"
PROGRAM = "Captionizer.exe"
LIBRARIES = "_internal"
STAGING = APP_DIR / ".update"
READ_AHEAD = 1024 * 1024


class UpdateError(Exception):
    """The update did not work. The message is meant for the user."""


@dataclass
class Release:
    version: str
    archive: str
    archive_size: int
    files: dict[str, tuple[int, str]]  # path: (size in bytes, SHA-256)


@dataclass
class StagedUpdate:
    """A complete, verified update waiting to be installed."""

    release: Release
    changed: list[str]


def find_update() -> Release | None:
    """Return the latest release if it is newer than this app."""
    try:
        with _request(f"{RELEASES_URL}/latest/download/{MANIFEST}") as response:
            data = json.load(response)
        release = Release(
            version=data["version"],
            archive=data["archive"],
            archive_size=int(data["archive_size"]),
            files={path: (int(size), sha) for path, (size, sha) in data["files"].items()},
        )
        newer = _number(release.version) > _number(__version__)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # the latest release cannot be updated to
            return None
        raise UpdateError("Could not check for updates. Please try again later.") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise UpdateError(
            "Could not check for updates. Check your internet connection."
        ) from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError("The update information could not be read.") from exc
    if not newer:
        return None
    if PROGRAM not in release.files or not all(map(_is_app_file, release.files)):
        raise UpdateError("The update information could not be read.")
    return release


def download_update(release: Release, report: Callable[[int], None]) -> StagedUpdate:
    """Fetch and verify the files that differ. `report` receives a percentage.

    Files that were already fetched are kept, so an interrupted download continues.
    """
    new = STAGING / "new"
    try:
        new.mkdir(parents=True, exist_ok=True)
        changed = [p for p, f in release.files.items() if not _matches(APP_DIR / p, *f)]
        missing = [p for p in changed if not _matches(new / p, *release.files[p])]
        total = sum(release.files[p][0] for p in missing)
        if shutil.disk_usage(new).free < total + 100_000_000:
            raise UpdateError(f"Not enough disk space to update: {total / 1e6:.0f} MB needed.")
        if missing:
            _fetch(release, missing, new, total, report)
    except (OSError, http.client.HTTPException, zipfile.BadZipFile, KeyError) as exc:
        if isinstance(exc, PermissionError):
            raise UpdateError(
                f"Captionizer cannot change its own folder. Get the new version from {RELEASES_URL}"
            ) from exc
        raise UpdateError("Could not download the update. Please try again later.") from exc
    return StagedUpdate(release, changed)


def install(update: StagedUpdate):
    """Swap the new files in. If anything fails, put every old file back."""
    # Python's package lookup keeps base_library.zip open, which blocks replacing it.
    importlib.invalidate_caches()
    gc.collect()
    new = STAGING / "new"
    old = Path(tempfile.mkdtemp(prefix="old-", dir=STAGING))
    obsolete = [
        path
        for file in (APP_DIR / LIBRARIES).rglob("*")
        if file.is_file()
        and (path := file.relative_to(APP_DIR).as_posix()) not in update.release.files
    ]
    # The program goes last. If the PC loses power before that, it still reports the
    # old version, and the next check fetches whatever is missing.
    libraries = [path for path in update.changed if path != PROGRAM]
    program = [path for path in update.changed if path == PROGRAM]
    moves: list[tuple[Path, Path]] = []
    try:
        for path in obsolete:
            _move(APP_DIR / path, old / path, moves)
        for path in libraries + program:
            if (APP_DIR / path).exists():
                _move(APP_DIR / path, old / path, moves)
            _move(new / path, APP_DIR / path, moves)
    except OSError as exc:
        for source, target in reversed(moves):
            _rename(target, source)
        raise UpdateError(f"Could not install the update: {exc.strerror}") from exc


def restart():
    """Start the app again. The caller should exit straight afterwards."""
    # Tells PyInstaller that this is a new app rather than a helper of this one.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen([sys.executable], cwd=APP_DIR, env=env, close_fds=True)


def remove_old_files():
    """Delete what the last update replaced. The old app may still be closing."""
    for _ in range(10):
        folders = list(STAGING.glob("old-*"))
        if not folders:
            break
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        time.sleep(0.5)


def _fetch(release: Release, paths: list[str], new: Path, total: int, report):
    url = f"{RELEASES_URL}/download/v{release.version}/{release.archive}"
    received, shown = 0, -1
    remote = io.BufferedReader(_RemoteFile(url, release.archive_size), READ_AHEAD)
    with remote, zipfile.ZipFile(remote) as archive:
        entries = [(archive.getinfo(f"Captionizer/{path}"), path) for path in paths]
        # In file order, one connection can serve neighbouring files.
        for entry, path in sorted(entries, key=lambda e: e[0].header_offset):
            target = new / path
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            with archive.open(entry) as source, part.open("wb") as file:
                while data := source.read(256 * 1024):
                    file.write(data)
                    received += len(data)
                    if (percent := min(100, received * 100 // max(total, 1))) != shown:
                        report(percent)
                        shown = percent
            if not _matches(part, *release.files[path]):
                part.unlink()
                raise UpdateError("The update arrived damaged. Please try again later.")
            part.replace(target)


class _RemoteFile(io.RawIOBase):
    """Reads parts of a file on a web server, reconnecting when the line drops."""

    def __init__(self, url: str, size: int):
        self._url, self._size = url, size
        self._position = 0
        self._response = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        if base + offset != self._position:
            self._disconnect()
            self._position = base + offset
        return self._position

    def readinto(self, buffer) -> int:
        wanted = min(len(buffer), self._size - self._position)
        if wanted <= 0:
            return 0
        for wait in (*RETRY_WAITS, None):
            try:
                if self._response is None:
                    self._response = self._connect()
                data = self._response.read(wanted)
                if not data:
                    raise ConnectionError("The connection closed early")
                buffer[: len(data)] = data
                self._position += len(data)
                return len(data)
            except (OSError, http.client.HTTPException):
                self._disconnect()
                if wait is None:
                    raise
                time.sleep(wait)

    def close(self):
        self._disconnect()
        super().close()

    def _connect(self):
        response = _request(self._url, {"Range": f"bytes={self._position}-"})
        if response.status != 206:
            response.close()
            raise ConnectionError("The server does not send parts of files")
        return response

    def _disconnect(self):
        if self._response is not None:
            self._response.close()
            self._response = None


def _request(url: str, headers: dict[str, str] | None = None):
    request = urllib.request.Request(url, headers={"User-Agent": "Captionizer", **(headers or {})})
    return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _is_app_file(path: str) -> bool:
    """Only ever touch the program and its libraries, not the model or other files."""
    parts = PurePosixPath(path).parts
    if "\\" in path or ":" in path or ".." in parts:
        return False
    return path == PROGRAM or (len(parts) > 1 and parts[0] == LIBRARIES)


def _matches(path: Path, size: int, checksum: str) -> bool:
    try:
        return path.stat().st_size == size and sha256_of(path) == checksum
    except FileNotFoundError:
        return False


def _move(source: Path, target: Path, moves: list[tuple[Path, Path]]):
    target.parent.mkdir(parents=True, exist_ok=True)
    _rename(source, target)
    moves.append((source, target))


def _rename(source: Path, target: Path):
    """Rename, waiting out virus scanners that briefly hold on to new files."""
    for attempt in range(10):
        try:
            source.rename(target)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.2)
