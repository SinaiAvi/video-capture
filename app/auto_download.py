"""Auto-download: new episodes of the shows you switched it on for, with no clicks.

Every minute (inside the download schedule, e.g. at night, when one is set in Settings):
  1. pick the next episode to fetch: shows marked "auto" (library.json `auto_dl`), the next `auto_ahead`
     (default 2) episodes after your progress that are out on AniList and not on this PC yet;
  2. find its exact aniplus page (`Library.watch_link`; search pages are skipped);
  3. offer it to the browser extension (`/auto-next`): it opens the page in a small window, waits out the
     loading screen, tries every FREE server button (never the 🔒 donor ones) and reports (`/auto-done`);
  4. the captured servers are compared (`servers.py`: working, sound, resolution, real bitrate, speed) and the
     best one is downloaded straight away - no window to confirm.
One episode at a time; an episode that fails is retried later (at most 3 times a day).
Needs Chrome (with the extension) running while the PC is on.
"""

import re
import threading
import time

from PySide6.QtCore import QTimer

import jobs
import servers
from config import get as setting, in_schedule
from logs import log

FAIL_LIMIT = 3
JOB_TIMEOUT = 7 * 60


class AutoDownloader:
    def __init__(self, window):
        from show_page import _Bus
        self.w = window
        self.bus = _Bus()
        self.current: dict | None = None
        self._resolving = False
        self.failures: dict[str, list] = {}   # "mid:ep" -> [count, last time]
        self.last_result = ""
        self.waiting: list[tuple] = []   # (episode page, label) asked for by hand: done one by one, now

    # ------------------------------------------------------------------ what to fetch
    @property
    def lib(self):
        return self.w.lib

    def ahead(self) -> int:
        try:
            return max(1, int(self.w.m.settings.get("auto_ahead") or 2))
        except (TypeError, ValueError):
            return 2

    def candidates(self) -> list[tuple[int, int]]:
        out = []
        dl = self.lib.downloaded(self.w.m.items)
        downloading = [it.get("pageUrl") for it in self.w.m.items
                       if it.get("job_state") in ("queued", "downloading", "paused")]
        for mid in self.lib.auto_shows:
            e = self.lib.entries.get(mid)
            if not e or e.get("status") not in ("CURRENT", "PLANNING", "REPEATING", "PAUSED"):
                continue
            total = (e.get("media") or {}).get("episodes")
            prog = e.get("progress") or 0
            for ep in range(prog + 1, prog + 1 + self.ahead()):
                if total and ep > total:
                    break
                if ep in dl.get(mid, {}) or self.lib.not_out(mid, ep):
                    continue
                url = self.lib.episode_url(mid, ep)
                if any(_same_page(u, url) for u in downloading):
                    continue
                n, t = self.failures.get(f"{mid}:{ep}", [0, 0])
                if n >= FAIL_LIMIT and time.time() - t < 86400:
                    continue
                if n and time.time() - t < 20 * 60:   # wait a bit before trying again
                    continue
                out.append((mid, ep))
        return out

    # ------------------------------------------------------------------ the loop
    def tick(self):
        if self.current and time.time() - self.current["start"] > JOB_TIMEOUT:
            self._fail("the browser didn't report back (is Chrome open with the Video Capture extension?)")
        if self.current or self._resolving:
            return
        if self.waiting:   # asked for by hand (a whole season...): now, whatever the schedule
            url, label, visible, *tries = self.waiting.pop(0)
            self._start_url(url, label, visible)
            if self.current:
                self.current["manual"] = tries[0] if tries else 0
            return
        if not self.lib.auto_shows:
            return
        if not in_schedule(self.w.m.settings):
            return
        cands = self.candidates()
        if not cands:
            return
        mid, ep = cands[0]
        self._resolving = True

        def got(url, message):
            self._resolving = False
            if "/episode/" not in (url or ""):
                self._note_fail(mid, ep, "no exact aniplus page yet (open the show on aniplus once)")
                return
            self.start(mid, ep, url)
        self.lib.watch_link(mid, ep, got)

    def try_now(self, url: str, label: str = "", visible: bool = False) -> str:
        """Download this aniplus episode page soon (best free server, no window), whatever the schedule.
        Several requests wait in line and are done one after the other."""
        if any(_same_page(w[0], url) for w in self.waiting) or (self.current and _same_page(self.current["url"], url)):
            return "That episode is already in the auto-download line."
        if self.current or self._resolving:
            self.waiting.append((url, label, visible))
            return f"Added to the auto-download line ({len(self.waiting)} waiting)."
        self._start_url(url, label, visible)
        if self.current:
            self.current["manual"] = 0
        return ""

    def _has_download(self, url: str) -> bool:
        import os
        for it in self.w.m.items:
            if not _same_page(it.get("pageUrl"), url):
                continue
            st = it.get("job_state")
            if st in ("queued", "downloading", "paused"):
                return True
            if st == "done" and os.path.exists((it.get("job") or {}).get("output") or ""):
                return True
        return False

    def _start_url(self, url: str, label: str = "", visible: bool = False):
        if self._has_download(url):
            log.info("auto-download: %s is already on this PC / downloading - skipped", url)
            QTimer.singleShot(500, self.tick)
            return
        m = re.search(r"/episode/(\d+)", url or "")
        known = self.lib.episode_ids.get(m.group(1)) if m else None
        if known:
            self.start(int(known[0]), int(known[1]), url, visible=visible)
        else:
            self.start(None, None, url, label or "this episode", visible)

    def start(self, mid, ep, url: str, label: str = "", visible: bool = False):
        from anilist import title_of
        if mid and title_of(self.lib.media_for(mid)):
            label = f"{title_of(self.lib.media_for(mid))} episode {ep}"
        self.current = {"id": f"{mid}-{ep}-{int(time.time())}", "mid": mid, "ep": ep, "url": url,
                        "start": time.time(), "label": label or url, "visible": visible}
        if self.w.m.server:
            self.w.m.server.offer_auto({"id": self.current["id"], "url": url, "visible": visible})
        log.info("auto-download: offered %s (%s)", self.current["label"], url)
        self.w.status(f"Auto-download: opening {self.current['label']} in the browser…")

    def owns(self, item: dict) -> bool:
        """Captures of the page being auto-downloaded: no download window for them."""
        return bool(self.current) and _same_page(item.get("pageUrl"), self.current["url"])

    # ------------------------------------------------------------------ result
    def done(self, ev: dict):
        cur = self.current
        if not cur or (ev.get("id") != cur["id"] and not _same_page(ev.get("pageUrl"), cur["url"])):
            return   # (same page with another id = the browser finished it for the app before a restart)
        tried = ev.get("tried") or []
        since = (cur["start"] - 10) * 1000   # only this visit's captures: older links have expired
        items = [it for it in self.w.m.items if _same_page(it.get("pageUrl"), cur["url"]) and not it.get("hidden")
                 and not it.get("job_state") and (it.get("info") or it.get("status") == "error")
                 and (it.get("time") or 0) >= since]
        for it in items:
            it.setdefault("server", "")
            if not it["server"]:
                it["server"] = "default server"   # loaded with the page, before any button (usually ניסיון)
        if cur["label"].startswith(("#", "http", "this episode")) and items:
            import naming
            cur["label"] = naming.strip_site(items[0].get("pageTitle") or "", cur["url"]) or cur["label"]
        log.info("auto-download: %s - %d buttons, %d captured, %d streams", cur["label"], ev.get("found") or 0,
                 sum(1 for t in tried if t["captured"]), len(items))
        if not items and self._has_download(cur["url"]):   # its link went to an earlier, unfinished download
            log.info("auto-download: %s - already downloading / downloaded", cur["label"])
            self.current = None
            QTimer.singleShot(2000, self.tick)
            return
        if not items:
            why = "aniplus's own page for it is broken (Application error)" if ev.get("broken") else \
                "timed out" if ev.get("timeout") else \
                f"no free server played ({len(tried)} tried)" if tried else "no server buttons found"
            self._fail(why)
            return

        def work():
            for it in items:
                if servers.needs_measure(it):
                    it["measured"] = servers.measure(it)
            return servers.rank(items)

        def chosen(ranked):
            if self.current is not cur:
                return
            best = ranked[0]
            if not servers.score(best)[0]:
                self._fail("none of the captured servers works")
                return
            info = best["info"]
            uri = servers.media_playlist(best)
            qi = next((k for k, q in enumerate(info.get("qualities") or []) if q.get("uri") == uri), 0)
            job = jobs.make_job(best, self.w.m.settings, qi, start_now=True)
            if not self.w.m.queue_download(best, job):
                self._fail("it is already downloading")
                return
            label = (best.get("server") or "best server") + " · " + servers.label(best, short=True)
            self.last_result = f"Auto-download started: {cur['label']} ({label})"
            log.info("auto-download: %s", self.last_result)
            self.w.status(self.last_result)
            self.w.notify("Auto-download", f"{cur['label']} is downloading ({label})", False)
            self.current = None
            QTimer.singleShot(2000, self.tick)   # next one in line

        threading.Thread(target=lambda: self.bus.call.emit(chosen, work()), daemon=True).start()

    def _fail(self, why: str):
        cur, self.current = self.current, None
        QTimer.singleShot(2000, self.tick)
        if cur and cur.get("manual") is not None and cur["manual"] < 2:   # from the line: back to its end
            self.waiting.append((cur["url"], cur["label"], cur.get("visible", False), cur["manual"] + 1))
            why += " - will try again at the end of the line"
        if cur:
            self._note_fail(cur["mid"], cur["ep"], why, cur["label"])
            self.w.notify("Auto-download", f"{cur['label']}: {why}", True)

    def _note_fail(self, mid, ep, why: str, label: str = ""):
        n, _ = self.failures.get(f"{mid}:{ep}", [0, 0])
        if mid:
            self.failures[f"{mid}:{ep}"] = [n + 1, time.time()]
        self.last_result = f"Auto-download: {label or f'episode {ep}'} - {why}" + \
            (" (will try again later)" if n + 1 < FAIL_LIMIT else " (gave up for today)")
        log.info(self.last_result)
        self.w.status(self.last_result)


def _same_page(a, b) -> bool:
    norm = lambda u: (u or "").split("#")[0].split("?")[0].rstrip("/").replace("://www.", "://")  # noqa: E731
    return bool(a) and norm(a) == norm(b)
