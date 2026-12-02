"""One log of everything watched, from every source: the PC player, other players on this PC (VLC & co.), the
phone / TV app, browser pages (aniplus, other sites) and Netflix (each profile). AniList and Trakt only keep "up to
episode N" / a history; this keeps who watched what, where and when, on this PC (watch_log.jsonl, one line per
watch) - for stats, a year in review and undo, and to check what was sent where.

Entry: {t (when watched), kind: anime/show/movie, title, s, e, source, who?, ref?}"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

SAME_WINDOW = 6 * 3600     # the same episode from the same source again within 6 h = the same watch


class WatchLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self._recent: dict[tuple, float] = {}
        self._loaded = False

    def _key(self, e: dict) -> tuple:
        return ((e.get("title") or "").strip().lower(), e.get("s"), e.get("e"), e.get("source"),
                tuple(e.get("who") or ()))

    def _load_recent(self):
        if self._loaded:
            return
        self._loaded = True
        cut = time.time() - SAME_WINDOW
        for e in self.events(since=cut):
            self._recent[self._key(e)] = e["t"]

    def add(self, kind: str, title: str, season=None, episode=None, source: str = "", who=None, ref=None,
            when: float | None = None) -> bool:
        """Note a watch (False = the same one was already noted)."""
        if not title:
            return False
        e = {"t": round(when or time.time()), "kind": kind, "title": str(title)[:200],
             "s": int(season) if season is not None else None, "e": int(episode) if episode is not None else None,
             "source": source or "app"}
        if who:
            e["who"] = sorted(set(who))
        if ref is not None:
            e["ref"] = ref
        with self.lock:
            self._load_recent()
            k = self._key(e)
            if abs(self._recent.get(k, -1e12) - e["t"]) < SAME_WINDOW:
                return False
            self._recent[k] = e["t"]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return True

    def events(self, since: float = 0, until: float | None = None) -> list[dict]:
        """Watches, oldest first (by when watched)."""
        out = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue   # a line cut by a crash
                    if e.get("t", 0) >= since and (until is None or e["t"] < until):
                        out.append(e)
        except OSError:
            return []
        return sorted(out, key=lambda e: e["t"])

    def summary(self, since: float = 0) -> dict:
        """Counts per source / kind / person, for stats pages."""
        ev = self.events(since)
        out = {"total": len(ev), "by_source": {}, "by_kind": {}, "by_who": {}}
        for e in ev:
            out["by_source"][e["source"]] = out["by_source"].get(e["source"], 0) + 1
            out["by_kind"][e["kind"]] = out["by_kind"].get(e["kind"], 0) + 1
            for w in e.get("who") or ["(this PC)"]:
                out["by_who"][w] = out["by_who"].get(w, 0) + 1
        return out

    def size(self) -> int:
        return os.path.getsize(self.path) if self.path.exists() else 0
