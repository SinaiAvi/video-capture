"""Netflix viewing history of every profile on the account, kept on this PC (<data>/netflix.json).

How it is read (checked 2026-12-02): the browser extension opens Netflix's "Viewing activity" page in a minimized
window and asks Netflix's own GraphQL request "ViewingHistoryPaginated" for each profile's GUID (extension/netflix.js).
Every profile can be read that way without switching to it - no PIN, nothing typed, nothing changed on Netflix.
The app asks for it every night (settings `netflix_sync`, `netflix_hour`) and with "Sync now" (Library -> TV & Movies).

Each item: {t: watched at (ms), id: Netflix video id, title, show, showId, season}. A sync sends only what is newer than
what is kept here (`since`). No Qt here.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from logs import log

FILE = "netflix.json"
KEEP = 6000   # items per profile


class NetflixHistory:
    def __init__(self, data_dir: Path):
        self.file = Path(data_dir) / FILE
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        self.profiles: dict[str, dict] = d.get("profiles", {})    # guid -> {name, items, last_sync, error}
        self.last_run: float = d.get("last_run", 0)
        self.last_error: str = d.get("last_error", "")
        self.asked: float = 0.0          # when a sync was last asked for (not saved)
        self.job_id: str = ""

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"profiles": self.profiles, "last_run": self.last_run,
                                   "last_error": self.last_error}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)

    # ------------------------------------------------------------------ sync
    def new_job(self) -> dict:
        """What the extension gets: an id and, per profile, the newest time already kept here."""
        self.job_id = uuid.uuid4().hex[:12]
        self.asked = time.time()
        return {"id": self.job_id, "since": {g: max((i["t"] for i in p.get("items") or []), default=0)
                                             for g, p in self.profiles.items()}}

    @property
    def busy(self) -> bool:
        return bool(self.asked) and time.time() - self.asked < 30 * 60   # (a first sync: minutes)

    def merge(self, report: dict) -> str:
        """A report from the extension -> kept; returns a one-line summary for the status bar."""
        self.asked = 0.0
        self.last_run = time.time()
        if report.get("error"):
            self.last_error = str(report["error"])[:300]
            self.save()
            log.warning("Netflix sync: %s", self.last_error)
            return f"Netflix sync failed: {self.last_error}"
        self.last_error = ""
        new_total, notes = 0, []
        for p in report.get("profiles") or []:
            guid = str(p.get("guid") or "")
            if not guid:
                continue
            rec = self.profiles.setdefault(guid, {"name": "", "items": []})
            rec["name"] = str(p.get("name") or rec.get("name") or "")[:60]
            rec["error"] = str(p.get("error") or "")[:300]
            if p.get("note"):   # (kept: a later sync reads only newer items and says nothing about the old ones)
                rec["note"] = str(p["note"])[:200]
            have = {(i["t"], i["id"]) for i in rec["items"]}
            new = []
            for i in p.get("items") or []:
                if not isinstance(i, dict) or not isinstance(i.get("t"), (int, float)):
                    continue
                item = {"t": int(i["t"]), "id": i.get("id"), "title": str(i.get("title") or "")[:200],
                        "show": str(i.get("show") or "")[:200], "showId": i.get("showId"),
                        "season": str(i.get("season") or "")[:80]}
                if (item["t"], item["id"]) not in have:
                    new.append(item)
            rec["items"] = sorted(rec["items"] + new, key=lambda i: i["t"], reverse=True)[:KEEP]
            rec["last_sync"] = time.time()
            new_total += len(new)
            if rec["error"]:
                notes.append(f"{rec['name']}: {rec['error']}")
            log.info("Netflix sync: %s - %d new (%d kept)%s", rec["name"], len(new), len(rec["items"]),
                     f" - {rec['error']}" if rec["error"] else "")
        self.save()
        names = ", ".join(p["name"] for p in self.profiles.values())
        return f"Netflix synced ({names}): {new_total} new" + (f" - {'; '.join(notes)}" if notes else "")

    def due(self, hour: int, now: float | None = None) -> bool:
        """Nightly: at `hour` (local), or later that day if the PC was off / the app closed then."""
        now = now or time.time()
        lt = time.localtime(now)
        today_at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 0, 0, 0, 0, -1))
        return now >= today_at and self.last_run < today_at and not self.busy

    # ------------------------------------------------------------------ for the Library
    def titles(self, guid: str, limit: int = 40) -> list[dict]:
        """A profile's shows and movies, most recent first: {name, kind, last, count, latest, season, netflix_id}."""
        rec = self.profiles.get(guid) or {}
        out: dict = {}
        for i in rec.get("items") or []:   # newest first
            key = ("show", i["showId"]) if i.get("show") else ("movie", i["id"])
            r = out.get(key)
            if r is None:
                out[key] = {"name": i["show"] or i["title"], "kind": key[0], "last": i["t"], "count": 1,
                            "latest": i["title"] if i.get("show") else "", "season": i.get("season") or "",
                            "netflix_id": key[1]}
            else:
                r["count"] += 1
        return sorted(out.values(), key=lambda r: r["last"], reverse=True)[:limit]
