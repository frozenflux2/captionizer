# PyInstaller build definition. Run it through build.ps1.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).parent
nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("ctranslate2"),
    datas=[
        *collect_data_files("faster_whisper"),  # speech detection model
        *collect_data_files("soundcard", include_py_files=False),  # Windows audio headers
        # Copied as plain files: they load on demand, from these folders.
        *((str(dll), f"nvidia/{dll.parent.parent.name}/bin") for dll in nvidia.glob("*/bin/*.dll")),
    ],
    hiddenimports=["_cffi_backend", "soundcard", "soundcard.mediafoundation"],
    excludes=["tkinter"],
)
exe = EXE(
    PYZ(a.pure),
    a.scripts,
    exclude_binaries=True,
    name="Captionizer",
    icon=str(root / "build" / "captionizer.ico"),
    console=False,
    upx=False,
)
COLLECT(exe, a.binaries, a.datas, name="Captionizer", upx=False)
