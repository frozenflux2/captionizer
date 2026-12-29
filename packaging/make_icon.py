"""Write the app's tray icon as an .ico file for the executable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from captionizer.app import _icon  # noqa: E402

app = QGuiApplication([])
if not _icon().pixmap(64, 64).save(sys.argv[1], "ICO"):
    raise SystemExit("Could not write the icon")
