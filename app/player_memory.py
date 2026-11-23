"""What the built-in player remembers between sessions (data dir 'player.json'):

- per file:  chosen subtitles, subtitle delay, audio track
- per show:  last subtitle delay (offered for the next episode), subtitle + audio language
No Qt here.
"""

import json
import re
import time
from pathlib import Path

MAX_FILES = 400


def show_key(video: Path) -> str:
    """'Show S01E02.mkv' / 'Show/Season 01/Show S01E02.mkv' / '[Grp] Show - 05 [1080p].mkv' -> 'show'."""
    try:
        import local_library
        p = local_library.parse_release(Path(video).name)
        name = p.get("series") or ""
    except Exception:
        name = ""
    if not name:
        name = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", Path(video).stem)
        name = re.split(r"\s[-–]\s*\d|\s\d{1,3}\s*$|\bS\d+E\d+|\bE\d+\b|פרק", name, flags=re.I)[0]
    return re.sub(r"\s+", " ", re.sub(r"[._]+", " ", name)).strip().lower()


def sub_lang(name: str, video: Path) -> str:
    """Language tag of a subtitle file name: 'Show S01E02.he.synced.srt' -> 'he'."""
    stem = Path(name).stem
    if stem.lower().startswith(Path(video).stem.lower()):
        stem = stem[len(Path(video).stem):]
    tags = [t for t in stem.lower().split(".") if t and t not in ("synced",) and not t.isdigit()]
    return tags[0] if tags else ""


class PlayerMemory:
    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.data = {"files": {}, "shows": {}}
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    self.data.update(d)
            except (OSError, ValueError):
                pass

    def file(self, video: Path) -> dict:
        return dict(self.data["files"].get(str(video), {}))

    def show(self, video: Path) -> dict:
        k = show_key(video)
        return dict(self.data["shows"].get(k, {})) if k else {}

    def remember(self, video: Path, **values):
        f = self.data["files"].setdefault(str(video), {})
        f.update(values, t=time.time())
        if len(self.data["files"]) > MAX_FILES:  # forget the oldest
            for old in sorted(self.data["files"], key=lambda x: self.data["files"][x].get("t", 0))[:50]:
                self.data["files"].pop(old, None)
        self.save()

    def remember_show(self, video: Path, **values):
        k = show_key(video)
        if k:
            self.data["shows"].setdefault(k, {}).update(values, t=time.time())
            self.save()

    def save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
