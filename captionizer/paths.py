"""Where files live, both from source and as a packaged app."""

import os
import sys
from pathlib import Path

PACKAGED = getattr(sys, "frozen", False)

if PACKAGED:
    APP_DIR = Path(sys.executable).resolve().parent
    CUDA_DIR = Path(sys._MEIPASS) / "nvidia"
    # The app folder may be read-only, for example under Program Files.
    DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "Captionizer"
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    CUDA_DIR = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    DATA_DIR = APP_DIR

MODEL_DIR = APP_DIR / "models" / "large-v3-turbo"
