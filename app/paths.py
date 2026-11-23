"""Where things live, both when run from source (python main.py) and as the built .exe.

PROGRAM_DIR  the folder with VideoCapture.exe (or this source folder); bundled ffmpeg and
             the extension are next to it
DATA_DIR     the user's list, settings, keys, logs:  %LOCALAPPDATA%\\VideoCapture
             (kept when the program folder is replaced/rebuilt; override with VC_DATA_DIR)
"""

import os
import shutil
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
SOURCE_DIR = Path(__file__).parent
PROGRAM_DIR = Path(sys.executable).parent if FROZEN else SOURCE_DIR
DATA_DIR = Path(os.environ.get("VC_DATA_DIR") or
                Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "VideoCapture")
DATA_FILES = ("captures.json", "settings.json", "keys.json")


def extension_dir() -> Path:
    for p in (PROGRAM_DIR / "extension", SOURCE_DIR.parent / "extension"):
        if p.is_dir():
            return p
    return PROGRAM_DIR / "extension"


def prepare_data_dir():
    """Create the data folder; the first time, copy the list/settings from the source folder
    (where older versions kept them). The originals are left in place."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if any((DATA_DIR / f).exists() for f in DATA_FILES):
        return
    for f in DATA_FILES:
        old = SOURCE_DIR / f
        if old.exists():
            shutil.copy2(old, DATA_DIR / f)
