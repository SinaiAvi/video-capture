"""Reading the app's own data files without ever losing them. A file that is held by another program for a moment is
waited for; one that can't be read (a power cut while Windows was writing it) is put aside as <name>.broken and the
copy of the day before is used. (Before, both looked like "no data yet" and the next save wrote an empty library.)"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from logs import log

DAY = 86400


def read(path: Path, default, backup: bool = False):
    """The file's data, or `default` when there is none. backup: keep a daily copy (<name>.bak) to fall back to."""
    path = Path(path)
    bak = path.with_name(path.name + ".bak")
    try:
        data = _load(path)
    except FileNotFoundError:
        return default
    except ValueError as e:          # not JSON / not text
        log.error("%s can't be read (%s): kept as %s.broken", path.name, e, path.name)
        try:
            shutil.copy2(path, path.with_name(path.name + ".broken"))
        except OSError:
            pass
        if backup:
            try:
                data = _load(bak)
                log.warning("%s: using the copy of %s", path.name,
                            time.strftime("%d/%m %H:%M", time.localtime(bak.stat().st_mtime)))
                return data
            except (OSError, ValueError):
                pass
        return default
    if backup:
        try:
            if not bak.exists() or time.time() - bak.stat().st_mtime > DAY:
                tmp = bak.with_name(bak.name + ".tmp")
                shutil.copyfile(path, tmp)     # (not copy2: the copy's own time says when it was made)
                os.replace(tmp, bak)
        except OSError:
            pass
    return data


def _load(path: Path, secs: float = 3):
    end = time.monotonic() + secs
    while True:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.1)
