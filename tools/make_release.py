"""Turn dist/Captionizer into the two files that a GitHub release needs.

Run build.ps1 first. The version comes from captionizer/__init__.py. Attach both files
to a release tagged v<version>; without update.json, installed apps will not update.
"""

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from captionizer import __version__  # noqa: E402
from captionizer.updater import LIBRARIES, MANIFEST, PROGRAM  # noqa: E402


def make_release(app: Path, output: Path, version: str) -> tuple[Path, Path]:
    # The speech model is left out. The app downloads it when it is missing.
    paths = [app / PROGRAM, *sorted(p for p in (app / LIBRARIES).rglob("*") if p.is_file())]
    archive = output / f"Captionizer-v{version}-windows-x64.zip"
    files = {}
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as target:
        for path in paths:
            name = path.relative_to(app).as_posix()
            target.write(path, f"Captionizer/{name}")
            with path.open("rb") as file:
                checksum = hashlib.file_digest(file, "sha256").hexdigest()
            files[name] = (path.stat().st_size, checksum)
    manifest = output / MANIFEST
    details = {
        "version": version,
        "archive": archive.name,
        "archive_size": archive.stat().st_size,
        "files": files,
    }
    manifest.write_text(json.dumps(details, indent=1), encoding="utf-8")
    return archive, manifest


if __name__ == "__main__":
    for created in make_release(ROOT / "dist" / "Captionizer", ROOT / "dist", __version__):
        print(f"{created} ({created.stat().st_size / 1e6:.1f} MB)")
