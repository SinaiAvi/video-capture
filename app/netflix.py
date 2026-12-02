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
import re
import time
import uuid
from pathlib import Path

from logs import log

FILE = "netflix.json"
KEEP = 6000   # items per profile
FROM = "2026-01-01"   # nothing older is kept or read (the user, 2026-12-02); setting netflix_from changes it


def _ms(day: str) -> int:
    """'2026-01-01' -> ms (local midnight)."""
    try:
        return int(time.mktime(time.strptime(day, "%Y-%m-%d")) * 1000)
    except (TypeError, ValueError):
        return int(time.mktime(time.strptime(FROM, "%Y-%m-%d")) * 1000)


def base_name(name: str) -> str:
    """Netflix names a second profile with the same name "דנה_1": both are one person here."""
    return re.sub(r"[_\s]*\d+$", "", (name or "").strip()) or (name or "?")


class NetflixHistory:
    def __init__(self, data_dir: Path, from_day: str = FROM):
        self.file = Path(data_dir) / FILE
        self.floor = _ms(from_day)
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        self.profiles: dict[str, dict] = d.get("profiles", {})    # guid -> {name, items, last_sync, error}
        # show id -> {episode video id: [season, episode]} (Netflix's history names episodes but doesn't number them)
        self.shows: dict[str, dict] = d.get("shows", {})
        if d.get("lang") != "en":   # read before the English titles (2026-12-02): read again, in English
            for p in self.profiles.values():
                p["items"] = []
            self.shows = {}
        self.last_run: float = d.get("last_run", 0)
        self.last_error: str = d.get("last_error", "")
        self.asked: float = 0.0          # when a sync was last asked for (not saved)
        self.job_id: str = ""
        if self._drop_old():
            self.save()

    def _drop_old(self) -> bool:
        """Items from before the start date are dropped (kept data and every sync)."""
        dropped = 0
        for p in self.profiles.values():
            items = p.get("items") or []
            keep = [i for i in items if i.get("t", 0) >= self.floor]
            dropped += len(items) - len(keep)
            p["items"] = keep
        if dropped:
            log.info("Netflix: %d items from before %s dropped", dropped,
                     time.strftime("%Y-%m-%d", time.localtime(self.floor / 1000)))
        return bool(dropped)

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"profiles": self.profiles, "last_run": self.last_run, "lang": "en",
                                   "shows": self.shows, "last_error": self.last_error}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(self.file)

    # ------------------------------------------------------------------ sync
    def new_job(self) -> dict:
        """What the extension gets: an id and, per profile, the newest time already kept here."""
        self.job_id = uuid.uuid4().hex[:12]
        self.asked = time.time()
        # per profile: read back only to what is kept already (each sync takes only what is new), never before floor
        return {"id": self.job_id, "floor": self.floor, "known": list(self.shows),
                "since": {g: max([i["t"] for i in p.get("items") or []] + [self.floor])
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
        for sid, eps in (report.get("shows") or {}).items():   # episode numbers of shows met for the first time
            if isinstance(eps, dict):
                self.shows[str(sid)] = {str(v): list(se)[:2] for v, se in eps.items()
                                        if isinstance(se, (list, tuple)) and len(se) >= 2}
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
                if not isinstance(i, dict) or not isinstance(i.get("t"), (int, float)) or i["t"] < self.floor:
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
    def watched(self) -> tuple[list[dict], list[dict]]:
        """Every profile's watching together, each episode once (the latest time it was watched, by anyone):
        ([{show, showId, s, e, t}], [{title, id, t}]) - what AniList / Trakt should know. Episodes whose number
        Netflix didn't give are left out."""
        eps: dict = {}
        movies: dict = {}
        who: dict = {}     # key -> the people (profiles, same-name ones as one) who watched it
        for p in self.profiles.values():
            name = base_name(p.get("name") or "")
            for i in p.get("items") or []:
                if i.get("show"):
                    se = (self.shows.get(str(i.get("showId"))) or {}).get(str(i.get("id")))
                    if not se:
                        continue
                    k = (i["showId"], int(se[0]), int(se[1]))
                    who.setdefault(k, set()).add(name)
                    if k not in eps or i["t"] > eps[k]["t"]:
                        eps[k] = {"show": i["show"], "showId": i["showId"], "s": k[1], "e": k[2], "t": i["t"]}
                elif i.get("title"):
                    who.setdefault(i["id"], set()).add(name)
                    if i["id"] not in movies or i["t"] > movies[i["id"]]["t"]:
                        movies[i["id"]] = {"title": i["title"], "id": i["id"], "t": i["t"]}
        for k, x in eps.items():
            x["who"] = sorted(who.get(k) or ())
        for k, x in movies.items():
            x["who"] = sorted(who.get(k) or ())
        return list(eps.values()), list(movies.values())

    def groups(self) -> dict[str, list[str]]:
        """Shown as one: profiles with the same name ("דנה" and "דנה_1") -> {name: [guids]}. Each is still read
        on its own (its own "newest kept" point)."""
        out: dict[str, list[str]] = {}
        for g, p in self.profiles.items():
            out.setdefault(base_name(p.get("name") or ""), []).append(g)
        return out

    def titles(self, guid, limit: int = 40) -> list[dict]:
        """Shows and movies of a profile (or a list of profiles, joined), most recent first:
        {name, kind, last, count, latest, season, netflix_id}."""
        guids = [guid] if isinstance(guid, str) else list(guid)
        items = sorted((i for g in guids for i in (self.profiles.get(g) or {}).get("items") or []),
                       key=lambda i: i["t"], reverse=True)
        out: dict = {}
        seen: dict = {}   # key -> episode ids counted: one watched by two profiles (or twice) counts once
        for i in items:   # newest first
            key = ("show", i["showId"]) if i.get("show") else ("movie", i["id"])
            r = out.get(key)
            if r is None:
                out[key] = {"name": i["show"] or i["title"], "kind": key[0], "last": i["t"], "count": 1,
                            "latest": i["title"] if i.get("show") else "", "season": i.get("season") or "",
                            "netflix_id": key[1]}
                seen[key] = {i["id"]}
            elif i["id"] not in seen[key]:
                seen[key].add(i["id"])
                r["count"] += 1
        return sorted(out.values(), key=lambda r: r["last"], reverse=True)[:limit]
