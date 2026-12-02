"""Trakt live scrobbling from the PC player (shows / movies that aren't anime and are linked to Trakt):
Trakt shows "watching now" while it plays, keeps the spot when it stops (its apps can continue from there), and at the
end the stop itself marks it watched - instead of a second, separate history entry.

  position(path, pos, dur)  every few seconds while playing (the player's on_position) -> start (again after a pause)
  tick()                    from the app loop: no position for 15 s = paused / closed -> pause (Trakt keeps the spot)
  claim(mark, fallback)     the file was watched: the session's stop (progress >= 80%) marks it; False = no session
                            here, the usual history mark is used. If the stop fails, fallback() adds that mark.
Anime is not scrobbled (it goes to AniList, which has no scrobbling)."""

from __future__ import annotations

import time
from pathlib import Path

import local_library
from logs import log

PAUSE_AFTER = 15         # s without a position from the player
FORGET_AFTER = 6 * 3600  # a paused session is dropped after this


class Scrobbler:
    def __init__(self, lib, enabled=lambda: True):
        self.lib = lib
        self.enabled = enabled
        self.sessions: dict[str, dict] = {}   # path -> {target, s, e, pct, last, state}
        self.sent: list[tuple] = []           # (action, title, pct) - for tests / the log

    # ------------------------------------------------------------------ what a file is on Trakt
    def target_for(self, path: str) -> dict | None:
        lib = self.lib
        if not getattr(lib, "trakt_signed_in", False):
            return None
        try:
            if lib.file_episode(path):          # an AniList episode: anime
                return None
        except Exception:   # noqa: BLE001
            pass
        f = next((x for x in getattr(lib, "local_files", []) if x.get("path") == path), None) or \
            {"path": path, **local_library.parse_release(Path(path).name)}
        if lib.is_anime_file(f):
            return None
        t = lib.trakt_for_file(f)
        if not t:
            return None
        if t["kind"] == "show":
            if f.get("episode") is None:
                return None
            return {"kind": "show", "trakt": t["trakt"], "s": f.get("season") or 1, "e": f["episode"],
                    "title": f"{t.get('title') or f.get('series')} S{f.get('season') or 1:02d}E{f['episode']:02d}"}
        return {"kind": "movie", "trakt": t["trakt"], "s": None, "e": None, "title": t.get("title") or f.get("title")}

    # ------------------------------------------------------------------ from the player / app loop
    def position(self, path: str, pos: float, dur: float, now: float | None = None):
        if not dur or not self.enabled():
            return
        now = now or time.time()
        s = self.sessions.get(path)
        if s is None:
            s = self.sessions[path] = {"target": self.target_for(path), "state": "new", "pct": 0.0, "last": now}
        if not s["target"] or s["state"] == "done":
            return
        s["pct"] = max(0.0, min(100.0, pos / dur * 100))
        s["last"] = now
        if s["state"] != "playing":
            s["state"] = "playing"
            self._send("start", s)

    def tick(self, now: float | None = None):
        now = now or time.time()
        for path, s in list(self.sessions.items()):
            if s["state"] == "playing" and now - s["last"] > PAUSE_AFTER:
                s["state"] = "paused"
                self._send("pause", s)
            elif now - s["last"] > FORGET_AFTER:
                del self.sessions[path]

    def claim(self, mark: dict, fallback) -> bool:
        """The usual watched mark for (kind, trakt, season, episode): sent as this session's stop instead."""
        for s in self.sessions.values():
            t = s["target"]
            if (t and s["state"] in ("playing", "paused") and t["kind"] == mark["kind"] and t["trakt"] == mark["trakt"]
                    and t["s"] == mark.get("season") and t["e"] == mark.get("episode")):
                s["state"] = "done"
                s["pct"] = max(s["pct"], 80.0)     # watched (the player's end / credits): Trakt marks it at 80%+
                self._send("stop", s, fallback)
                return True
        return False

    # ------------------------------------------------------------------ network (the library's worker thread)
    def _send(self, action: str, s: dict, fallback=None):
        t, pct = s["target"], round(s["pct"], 2)
        self.sent.append((action, t["title"], pct))
        if t["kind"] == "show":
            body = {"show": {"ids": {"trakt": t["trakt"]}}, "episode": {"season": t["s"], "number": t["e"]}}
        else:
            body = {"movie": {"ids": {"trakt": t["trakt"]}}}
        api = self.lib._trakt()

        def work():
            return api.scrobble(action, body, pct)

        def finished(_result, err):
            if err is None:
                log.info("Trakt scrobble %s: %s at %.0f%%", action, t["title"], pct)
            elif "409" in str(err):          # already marked by a scrobble in the last minutes: fine
                log.info("Trakt scrobble %s: %s already scrobbled", action, t["title"])
            else:
                log.info("Trakt scrobble %s failed (%s): %s", action, err, t["title"])
                if fallback:
                    fallback()               # the mark still goes, as a history entry
        self.lib._run(work, finished)
