"""Auto-download: new episodes of the shows you switched it on for, with no clicks.

Every minute (inside the download schedule, e.g. at night, when one is set in Settings):
  1. pick episodes to fetch: shows marked "auto" (library.json `auto_dl`), the next `auto_ahead`
     (default 2) episodes after your progress that are out on AniList and not on this PC yet - plus any
     episodes asked for by hand (a whole season from the show page, `POST /auto-try`), now;
  2. find each one's exact aniplus page (`Library.watch_link`; search pages are skipped);
  3. offer them to the browser extension (`/auto-next`), up to `auto_parallel` (default 3) at once: each opens
     in its OWN minimized, muted window/tab; Chrome tags every request with its tab, so each capture belongs to
     exactly one episode page (no mix-ups); the free server buttons are tried (never the 🔒 donor ones) and
     each page reports back (`/auto-done`);
  4. the captured servers OF THAT PAGE are compared (`servers.py`: working, sound, resolution, real bitrate,
     speed) and the best one is downloaded straight away - no window to confirm.
An episode that fails is retried later (at most 3 times a day; from the hand line: 2 more times at its end, then
again after 1 / 3 / 6 / 12 h and once a day, 10 rounds - not if it was watched or downloaded meanwhile). The hand
line is kept in settings (an app restart doesn't lose it). A season that is complete (every episode on this PC or
watched, none coming) leaves auto-download with a message; switching it on again asks first (`turn_on`).
Watched episodes are never fetched by themselves - only when you ask for them.
Needs Chrome (with the extension) running while the PC is on.

Smarts:
  - a paused / waiting download whose captured link is older than ~30 min (aniplus links expire) doesn't
    block its episode: the page is opened again, the fresh link resumes it (or a new download starts);
  - pacing: when aniplus starts refusing (HTTP 401/403/429/5xx on downloads, pages where no server plays) the
    line slows down by itself - fewer pages at once and a gap between pages - and speeds up after a success;
  - when an auto show's season is all on this PC (or watched) and the next season is out, the next season
    takes its place on auto-download;
  - not enough free disk space (Settings) -> nothing new is fetched, one warning (disk_care.py);
  - the PC is kept awake while the line works and may sleep again after it (disk_care.py).
"""

import os
from pathlib import Path
import re
import threading
import time

from PySide6.QtCore import QTimer

import jobs
import nakama
import servers
from anilist import title_of
from config import in_schedule
from logs import log

FAIL_LIMIT = 3
JOB_TIMEOUT = 7 * 60
STALE = 30 * 60            # aniplus links expire ~30 min after the page was opened
REFUSED = re.compile(r"HTTP (401|403|429|5\d\d)\b")
# refusals in a row below <top> -> (most pages at once (None = the setting), seconds between two pages)
PACE = [(2, None, 0), (4, 2, 60), (6, 1, 180), (10 ** 9, 1, 600)]
PACE_RESET = 3600          # an hour without refusals: back to full speed


class AutoDownloader:
    def __init__(self, window):
        from show_page import _Bus
        self.w = window
        self.bus = _Bus()
        self.jobs: dict[str, dict] = {}          # id -> job being tried in the browser right now
        self._resolving = 0
        self.failures: dict[str, list] = {}   # "mid:ep" -> [count, last time]
        self.last_result = ""
        st = window.m.settings
        # (episode page, label, visible, tries) asked for by hand - kept in settings: an app restart doesn't lose it
        self.waiting: list[tuple] = [tuple(x) for x in (st.get("auto_line") or []) if isinstance(x, list) and x]
        # episodes of the hand line that kept failing (aniplus page broken...): tried again LATER, not dropped
        # page -> {label, mid, ep, n (rounds failed), next (time)}
        self.retry: dict[str, dict] = dict(st.get("auto_retry") or {})
        self._saved_line = None
        self._dl_fails: dict[str, int] = {}    # One Piece page -> downloads failed in a row
        self._has_dl_eps: dict[tuple, float] = {}   # (show, episode) found downloading when its page was looked up
        self._tick_waiting = False
        self.history: list[dict] = []          # last results, newest first (Auto-download page)
        self.run_now_until = 0.0               # "Run now": ignore the schedule until then
        self.refusals = 0                      # aniplus refusals in a row (pacing)
        self.last_refusal = 0.0
        self.last_offer = 0.0
        self._cancelled: dict[str, float] = {}   # page -> when you stopped it (its late captures are ignored)
        self._stopped_eps: dict[str, tuple] = {}  # page -> (AniList id, episode) of pages you stopped
        import disk_care
        self.care = disk_care.DiskCare(window)  # free space, watched-file cleanup, wake / sleep
        import auto_subs
        self.subs = auto_subs.AutoSubs(window)  # Hebrew subtitles for finished downloads that have none
        hooks = getattr(window.m, "finish_hooks", None)
        if isinstance(hooks, list):
            hooks += [self.download_finished, self.subs.download_finished]

    # ------------------------------------------------------------------ settings / helpers
    @property
    def lib(self):
        return self.w.lib

    @property
    def current(self) -> dict | None:
        """The oldest job in the browser (None when idle)."""
        return min(self.jobs.values(), key=lambda j: j["start"]) if self.jobs else None

    def _int_setting(self, key: str, default: int, top: int) -> int:
        try:
            return max(1, min(top, int(self.w.m.settings.get(key) or default)))
        except (TypeError, ValueError):
            return default

    def ahead(self) -> int:
        return self._int_setting("auto_ahead", 2, 24)

    def parallel(self) -> int:
        return self._int_setting("auto_parallel", 3, 6)

    def pace(self) -> tuple[int, int]:
        """(most episode pages at once, seconds between two pages) - slower while aniplus refuses."""
        if self.refusals and time.time() - self.last_refusal > PACE_RESET:
            self.refusals = 0
        for top, most, gap in PACE:
            if self.refusals < top:
                return min(self.parallel(), most or self.parallel()), gap
        return 1, PACE[-1][2]

    def pace_text(self) -> str:
        most, gap = self.pace()
        if not gap:
            return ""
        return (f"slowed down - aniplus refused {self.refusals} times in a row: {most} at once, "
                f"{gap // 60} min between pages")

    def refused(self, why: str):
        """aniplus said no (a download got HTTP 401/5xx, or no server played): slow the line down."""
        self.refusals += 1
        self.last_refusal = time.time()
        if self.pace()[1]:
            log.info("auto-download: %s - %s", why, self.pace_text())

    def succeeded(self):
        if self.refusals:
            log.info("auto-download: aniplus works again - back to full speed")
        self.refusals = 0

    def download_finished(self, item: dict, outcome: str, payload):
        """From the manager: a download ended (done / failed / paused)."""
        if outcome == "done":
            self.auto_4k(item)
        if nakama.episode_of(item.get("pageUrl")):
            self._nakama_finished(item, outcome, payload)
            return
        if "aniplus.co" not in (item.get("pageUrl") or ""):
            return
        if outcome == "done":
            self.succeeded()
        elif outcome == "failed":
            m = REFUSED.search(str(payload or ""))
            if m:
                self.refused(f"download refused ({m.group(0)})")

    def _nakama_finished(self, item: dict, outcome: str, payload):
        """A One Piece download that failed is tried again in an hour, then later and later (from its pieces).
        (MEGA's used-up allowance is no failure: that download just waits in the list.)"""
        url, n = item["pageUrl"], nakama.episode_of(item["pageUrl"])
        if outcome == "done":
            self._dl_fails.pop(url, None)
        elif outcome == "failed":
            k = self._dl_fails[url] = self._dl_fails.get(url, 0) + 1
            label = f"One Piece episode {n}"
            why = str(payload or "download failed")
            if k <= len(self.RETRY_AFTER):
                wait = self.RETRY_AFTER[k - 1]
                self.retry[url] = {"label": label, "mid": nakama.ANILIST_ID, "ep": n, "n": k, "queued": False,
                                   "next": time.time() + wait}
                why += f" - will try again in {wait // 3600} h"
            self._note_fail(nakama.ANILIST_ID, n, why, label)

    def auto_4k(self, item: dict):
        """A finished episode of a show with "Auto 4K" on: its 4K copy goes into the list (made in the background)."""
        try:
            path = (item.get("job") or {}).get("output") or ""
            s = self.w.m.settings
            if not path or not s.get("auto_4k"):
                return
            got = self.lib.file_episode(path)
            engine = (s.get("auto_4k") or {}).get(str(got[0])) if got else None
            if not engine:
                return
            import upscale
            import upscale_menu
            if upscale_menu.queue(s, self.w.m.save_settings, [path], engine):
                self._record(Path(path).name, f"{upscale.full_name(engine, s)} copy in the list", True)
                bar = getattr(self.w, "upscale_bar", None)
                if bar is not None:
                    bar.refresh()
        except Exception:  # noqa: BLE001 - never breaks the download
            log.exception("auto 4K")

    def paused(self) -> bool:
        return bool(self.w.m.settings.get("auto_paused"))

    def set_paused(self, on: bool):
        self.w.m.settings["auto_paused"] = bool(on)
        self.w.m.save_settings()
        if not on:
            self.tick()

    def run_now(self):
        """Fetch the auto shows' next episodes now, whatever the schedule (for the next hour)."""
        self.run_now_until = time.time() + 3600
        self.set_paused(False)
        self.tick()

    # ------------------------------------------------------------------ stopping (by you)
    def skipped(self) -> set:
        """Episodes you cancelled: auto-download doesn't fetch them again by itself ("mid:ep")."""
        return set(self.w.m.settings.get("auto_skip") or [])

    def _skip(self, mid, ep):
        if mid and ep:
            sk = self.skipped() | {f"{mid}:{ep}"}
            self.w.m.settings["auto_skip"] = sorted(sk)[-500:]
            self.w.m.save_settings()

    def unskip(self, mid, ep):
        sk = self.skipped() - {f"{mid}:{ep}"}
        self.w.m.settings["auto_skip"] = sorted(sk)
        self.w.m.save_settings()

    def stop_job(self, jid: str):
        """Stop a page being tried in the browser: its window closes, nothing is downloaded from it."""
        job = self.jobs.pop(jid, None)
        if not job:
            return
        self._cancelled[job["url"]] = time.time()
        if job.get("mid") and job.get("ep"):
            self._stopped_eps[job["url"]] = (job["mid"], job["ep"])
        if self.w.m.server:
            self.w.m.server.cancel_auto(jid)
        self._skip(job.get("mid"), job.get("ep"))
        self._record(job["label"], "stopped by you", False)
        QTimer.singleShot(1500, self.tick)

    def stop_all(self):
        """Stop everything: the line is emptied, the pages in the browser close, auto shows wait (paused)."""
        self.waiting.clear()
        for jid in list(self.jobs):
            self.stop_job(jid)
        self.run_now_until = 0.0
        self.set_paused(True)

    def downloads(self) -> list[dict]:
        """aniplus downloads not finished yet (started by auto-download or by hand): for the Auto page."""
        return [it for it in self.w.m.items
                if ("aniplus.co" in (it.get("pageUrl") or "") or nakama.episode_of(it.get("pageUrl")))
                and it.get("job_state") in ("queued", "downloading", "paused", "failed")]

    def cancel_download(self, item: dict):
        """Cancel a download: stopped, removed from the list and its downloaded pieces deleted. Its episode
        is not fetched again by itself (it can be asked for again by hand)."""
        known = self._episode_of(item.get("pageUrl"))
        if known:
            self._skip(*known)
        self._cancelled[item.get("pageUrl") or ""] = time.time()
        m = self.w.m
        label = (item.get("job") or {}).get("output") or item.get("pageTitle") or "download"
        self._record(os.path.basename(label), "download cancelled by you", False)
        if item["id"] in (getattr(m, "active", None) or {}):
            m.stop([item])
            tries = [0]

            def later():
                tries[0] += 1
                if item["id"] in m.active and tries[0] < 60:
                    QTimer.singleShot(500, later)
                else:
                    m.remove([item], delete_pieces=True)
            QTimer.singleShot(500, later)
        else:
            m.remove([item], delete_pieces=True)

    def _episode_of(self, url):
        if nakama.episode_of(url):
            return nakama.ANILIST_ID, nakama.episode_of(url)
        mm = re.search(r"/episode/(\d+)", url or "")
        known = self.lib.episode_ids.get(mm.group(1)) if mm else None
        return (int(known[0]), int(known[1])) if known else None

    def remove_waiting(self, k: int):
        if 0 <= k < len(self.waiting):
            self.waiting.pop(k)

    def move_waiting(self, k: int, to: int = 0):
        if 0 <= k < len(self.waiting):
            self.waiting.insert(to, self.waiting.pop(k))

    def _record(self, label: str, text: str, ok: bool):
        self.history.insert(0, {"time": time.time(), "label": label, "text": text, "ok": ok})
        del self.history[60:]

    def _busy_with(self, url: str) -> bool:
        return any(_same_page(j["url"], url) for j in self.jobs.values())

    def candidates(self) -> list[tuple[int, int]]:
        out = []
        dl = self.lib.downloaded(self.w.m.items)
        downloading = [it.get("pageUrl") for it in self.w.m.items if self._blocks(it)]
        skipped = self.skipped()
        for mid in sorted(self.lib.auto_shows):
            e = self.lib.entries.get(mid)
            if e and e.get("status") not in ("CURRENT", "PLANNING", "REPEATING", "PAUSED"):
                continue
            if not e and not self.lib.media_for(mid).get("title"):
                continue   # (not on the list - a next season moved on to - and nothing known about it yet)
            total = ((e or {}).get("media") or {}).get("episodes") or self.lib.media_for(mid).get("episodes")
            prog = (e or {}).get("progress") or 0
            for ep in range(prog + 1, prog + 1 + self.ahead()):
                if total and ep > total:
                    break
                if ep in dl.get(mid, {}) or self.lib.not_out(mid, ep) or f"{mid}:{ep}" in skipped:
                    continue
                if any(j["mid"] == mid and j["ep"] == ep for j in self.jobs.values()):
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

    def move_on(self) -> list[str]:
        """Auto shows whose season is done (every episode on this PC or watched, nothing more coming): the
        next season takes its place on auto-download once it is out."""
        msgs = []
        dl = None
        for mid in sorted(self.lib.auto_shows):
            m = self.lib.media_for(mid)
            total = m.get("episodes")
            if not total or m.get("status") != "FINISHED":
                continue
            e = self.lib.entries.get(mid) or {}
            if e.get("status") == "DROPPED":
                continue
            if dl is None:
                dl = self.lib.downloaded(self.w.m.items)
            prog = e.get("progress") or 0
            if any(ep not in dl.get(mid, {}) for ep in range(prog + 1, total + 1)):
                continue   # still episodes to fetch
            nxt = self.lib.next_season(mid)
            while nxt and (self.lib.entries.get(nxt["id"]) or {}).get("status") == "COMPLETED":
                nxt = self.lib.next_season(nxt["id"])
            if not nxt or nxt["id"] in self.lib.auto_shows:
                # nothing left to fetch and nowhere to move on to: off auto-download, and say why
                self.lib.set_auto(mid, False)
                old = title_of(m) or f"#{mid}"
                why = "the next season is on auto-download already" if nxt else "no more episodes are coming"
                text = f"{old} is off auto-download: all {total} episodes are on this PC or watched, and {why}"
                log.info("auto-download: %s", text)
                self._record(old, text, True)
                self.w.notify("Auto-download", text, False)
                msgs.append(text)
                continue
            if (self.lib.entries.get(nxt["id"]) or {}).get("status") == "DROPPED" or self.lib.not_out(nxt["id"], 1):
                continue
            self.lib.set_auto(nxt["id"], True)
            self.lib.set_auto(mid, False)
            old = title_of(m) or f"#{mid}"
            new = title_of(self.lib.media_for(nxt["id"])) or nxt.get("label") or f"#{nxt['id']}"
            text = f"{old} is all on this PC - moved on: {new} is on auto-download now"
            log.info("auto-download: %s", text)
            self._record(new, text, True)
            self.w.notify("Auto-download", text, False)
            msgs.append(text)
        return msgs

    def season_complete(self, mid: int) -> list[int] | None:
        """None = there is still something to fetch. Else the season is finished on AniList and every episode is on
        this PC or watched: the list of watched episodes that are NOT on this PC (what "download again" would get)."""
        m = self.lib.media_for(mid)
        total = m.get("episodes")
        if not total or m.get("status") != "FINISHED":
            return None
        prog = (self.lib.entries.get(mid) or {}).get("progress") or 0
        have = self.lib.downloaded(self.w.m.items).get(mid, {})
        if any(ep not in have for ep in range(prog + 1, total + 1)):
            return None
        return [ep for ep in range(1, min(prog, total) + 1) if ep not in have]

    def turn_on(self, parent, mid: int) -> bool:
        """Auto-download on for a show (show page, Library, Auto-download page). A complete season isn't: you're told
        why, and asked whether to download its watched episodes that aren't on this PC (only then are they)."""
        from PySide6.QtWidgets import QMessageBox
        missing = self.season_complete(mid)
        if missing is None:
            self.lib.set_auto(mid, True)
            self.tick()
            return True
        name = title_of(self.lib.media_for(mid)) or f"#{mid}"
        total = self.lib.media_for(mid).get("episodes")
        why = (f"{name} is complete: all {total} episodes are on this PC or watched, and no more are coming - "
               "auto-download has nothing to fetch, so it stays off.")
        if not missing:
            QMessageBox.information(parent, "Auto-download", why)
            return False
        eps = ", ".join(str(e) for e in missing[:12]) + ("…" if len(missing) > 12 else "")
        if QMessageBox.question(parent, "Auto-download",
                                why + "\n\n" + f"Download the watched episodes that aren't on this PC again ({eps})?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        for ep in missing:   # you asked: into the line (also watched ones)
            def got(url, message, ep=ep):
                if "/episode/" in (url or ""):
                    self.try_now(url, f"{name} episode {ep}")
            self.lib.watch_link(mid, ep, got)
        self.w.status(f"{len(missing)} watched episodes of {name} in the auto-download line")
        return False

    # ------------------------------------------------------------------ the loop
    RETRY_AFTER = [3600, 3 * 3600, 6 * 3600, 12 * 3600]   # then once a day
    RETRY_ROUNDS = 10

    def _episode_done(self, mid, ep) -> str:
        """Why an episode needn't be fetched by itself any more ("" = it still should)."""
        if not mid or not ep:
            return ""
        e = self.lib.entries.get(int(mid)) or {}
        if (e.get("progress") or 0) >= int(ep):
            return "watched"
        if int(ep) in self.lib.downloaded(self.w.m.items).get(int(mid), {}):
            return "on this PC"
        if f"{mid}:{ep}" in self.skipped():
            return "you cancelled it"
        return ""

    def _retry_due(self):
        now = time.time()
        for url, r in list(self.retry.items()):
            if r.get("queued"):
                if not any(_same_page(w[0], url) for w in self.waiting) and not self._busy_with(url):
                    del self.retry[url]   # you took it off the line: no more retries
                continue
            if now < r.get("next", 0):
                continue
            why = self._episode_done(r.get("mid"), r.get("ep"))
            if why:
                log.info("auto-download: %s - no more retries (%s)", r.get("label") or url, why)
                del self.retry[url]
                continue
            if not any(_same_page(w[0], url) for w in self.waiting) and not self._busy_with(url):
                r["queued"] = True
                self.waiting.append((url, r.get("label") or "", False, 0))
                log.info("auto-download: %s - trying again (round %d)", r.get("label") or url, r.get("n", 0) + 1)

    def _save_line(self):
        line = [list(w) for w in self.waiting]
        if (line, self.retry) == self._saved_line:
            return
        self._saved_line = (line, {k: dict(v) for k, v in self.retry.items()})
        self.w.m.settings["auto_line"] = line
        self.w.m.settings["auto_retry"] = self.retry
        try:
            self.w.m.save_settings()
        except Exception:  # noqa: BLE001
            log.exception("auto-download: saving the line")

    def tick(self):
        try:
            self._retry_due()
            self._tick()
        finally:
            self._save_line()

    def _tick(self):
        for j in list(self.jobs.values()):
            if time.time() - j["start"] > JOB_TIMEOUT:
                self._fail(j, "the browser didn't report back (is Chrome open with the Video Capture extension?)")
        try:
            self.care.tick()
        except Exception:
            log.exception("disk care")
        if self.lib.auto_shows:
            try:
                self.move_on()
            except Exception:
                log.exception("auto-download: moving on to the next season")
        guard = 0
        most, gap = self.pace()
        while len(self.jobs) + self._resolving < most and guard < 50:
            guard += 1
            if gap and time.time() - self.last_offer < gap:   # aniplus refused lately: one page at a time, slowly
                if not getattr(self, "_pace_timer", False):
                    self._pace_timer = True

                    def again():
                        self._pace_timer = False
                        self.tick()
                    QTimer.singleShot(int((gap - (time.time() - self.last_offer)) * 1000) + 500, again)
                return
            if (self.waiting or self._wants_auto()) and not self.care.space_ok():
                return   # not enough free space: nothing new (warned once)
            if self.waiting:   # asked for by hand (a whole season...): now, whatever the schedule
                url, label, visible, *tries = self.waiting.pop(0)
                job = self._start_url(url, label, visible)
                if job:
                    job["manual"] = tries[0] if tries else 0   # None = an episode of an auto show (not by hand)
                    if job["manual"] is None:
                        job.pop("manual")
                continue
            if not self._wants_auto():
                return
            now = time.time()
            self._has_dl_eps = {k: t for k, t in self._has_dl_eps.items() if now - t < 600}
            cands = [c for c in self.candidates() if c not in getattr(self, "_resolving_eps", set())
                     and c not in self._has_dl_eps]
            if not cands:
                return
            self._resolve(*cands[0])

    def _wants_auto(self) -> bool:
        """Auto shows may be fetched now (switched on, not paused, inside the schedule / Run now)."""
        if self.paused() or not self.lib.auto_shows:
            return False
        return in_schedule(self.w.m.settings) or time.time() <= self.run_now_until

    def busy(self) -> bool:
        """Something to do or being done (keeps the PC awake)."""
        if self.jobs or self._resolving or self.waiting:
            return True
        return self._wants_auto() and bool(self.candidates())

    def _resolve(self, mid: int, ep: int):
        self._resolving += 1
        self._resolving_eps = getattr(self, "_resolving_eps", set()) | {(mid, ep)}

        def got(url, message):
            self._resolving -= 1
            self._resolving_eps.discard((mid, ep))
            if "/episode/" not in (url or ""):
                have = sorted(int(n) for n in (self.lib.shows.get(str(mid)) or {}).get("episodes") or {})
                self._note_fail(mid, ep, f"not on aniplus (it has episodes {have[0]}-{have[-1]} of this season)"
                                if have else "no exact aniplus page yet (open the show on aniplus once)")
            elif self._has_download(url):
                # (candidates() only knew the page once its link was looked up: an episode whose download
                # had just started was offered to the browser a second time - 2026-12-02, Re:Zero S4E02).
                # Set aside for 10 min: else every tick picked it again - with an instant answer, in a loop
                # that froze the app (2026-12-02, Dr. Stone episode 7)
                self._has_dl_eps[(mid, ep)] = time.time()
                log.info("auto-download: %s is already on this PC / downloading - skipped", url)
            elif not self._busy_with(url):
                self.start(mid, ep, url)
            self._tick_soon()
        self.lib.watch_link(mid, ep, got)

    def _tick_soon(self):
        """One more tick in half a second - only one waits at a time (many at once multiplied: the app froze)."""
        if self._tick_waiting:
            return
        self._tick_waiting = True

        def go():
            self._tick_waiting = False
            self.tick()
        QTimer.singleShot(500, go)

    def try_now(self, url: str, label: str = "", visible: bool = False) -> str:
        """Download this aniplus episode page soon (best free server, no window), whatever the schedule.
        Several requests wait in line; `auto_parallel` of them are tried at the same time."""
        if any(_same_page(w[0], url) for w in self.waiting) or self._busy_with(url):
            return "That episode is already in the auto-download line."
        known = self._episode_of(url) or next((e for u, e in self._stopped_eps.items() if _same_page(u, url)), None)
        if known and f"{known[0]}:{known[1]}" in self.skipped():
            self.unskip(*known)   # asked for again by hand
        self._cancelled.pop(url, None)
        self.waiting.append((url, label, visible, 0))
        self.tick()
        n = len(self.waiting)
        return f"Added to the auto-download line ({n} waiting)." if n else ""

    def _blocks(self, it: dict) -> bool:
        """A download in progress that its episode should wait for. A paused / waiting one whose captured
        link is older than ~30 min doesn't count: its link has expired, it can only go on with a fresh link -
        which opening the page again gives (the manager then resumes it from its pieces, `_refresh_link`)."""
        st = it.get("job_state")
        if st not in ("queued", "downloading", "paused"):
            return False
        if st == "downloading" or it.get("id") in (getattr(self.w.m, "active", None) or {}):
            return True
        if nakama.episode_of(it.get("pageUrl")):
            return True   # its link doesn't expire (it may wait hours for MEGA's allowance)
        return time.time() - (it.get("time") or 0) / 1000 < STALE

    def _has_download(self, url: str) -> bool:
        for it in self.w.m.items:
            if not _same_page(it.get("pageUrl"), url):
                continue
            st = it.get("job_state")
            if self._blocks(it):
                return True
            if st == "done" and os.path.exists((it.get("job") or {}).get("output") or ""):
                return True
        return False

    def _start_url(self, url: str, label: str = "", visible: bool = False) -> dict | None:
        if self._has_download(url):
            log.info("auto-download: %s is already on this PC / downloading - skipped", url)
            return None
        if self._busy_with(url):
            return None
        m = re.search(r"/episode/(\d+)", url or "")
        known = self.lib.episode_ids.get(m.group(1)) if m else None
        if known:
            return self.start(int(known[0]), int(known[1]), url, visible=visible)
        return self.start(None, None, url, label or "this episode", visible)

    def start(self, mid, ep, url: str, label: str = "", visible: bool = False) -> dict:
        from anilist import title_of
        if mid and title_of(self.lib.media_for(mid)):
            label = f"{title_of(self.lib.media_for(mid))} episode {ep}"
        import uuid
        job = {"id": uuid.uuid4().hex[:12], "mid": mid, "ep": ep, "url": url,   # unique, even in the same ms
               "start": time.time(), "label": label or url, "visible": visible}
        self.jobs[job["id"]] = job
        if nakama.episode_of(url):    # One Piece: straight from onepiece-nakama.com's servers, no browser
            self._start_nakama(job)
            return job
        self.last_offer = time.time()
        if self.w.m.server:
            self.w.m.server.offer_auto({"id": job["id"], "url": url, "visible": visible})
        log.info("auto-download: offered %s (%s), %d in the browser", job["label"], url, len(self.jobs))
        self.w.status(f"Auto-download: opening {job['label']} in the browser…")
        return job

    def _start_nakama(self, job: dict):
        n = nakama.episode_of(job["url"])
        job["mid"], job["ep"] = job["mid"] or nakama.ANILIST_ID, job["ep"] or n
        if job["label"].startswith(("http", "this episode")):
            job["label"] = f"One Piece episode {n}"
        log.info("auto-download: %s from onepiece-nakama.com", job["label"])
        self.w.status(f"Auto-download: {job['label']} - looking at onepiece-nakama.com's servers…")

        def work():
            try:
                return nakama.pick(n)
            except Exception as e:  # noqa: BLE001
                return e

        def chosen(res):
            if job["id"] not in self.jobs:
                return
            if isinstance(res, Exception):
                self._fail(job, str(res) if isinstance(res, (nakama.NotOut, nakama.DownloadError))
                           else f"onepiece-nakama.com not reachable ({res})")
                return
            server, direct, tried = res
            item = nakama.add(self.w.m, n, server, direct, start_now=job.get("manual") is not None)
            if item is None:
                log.info("auto-download: %s - already downloading", job["label"])
                self._finish(job)
                return
            size = f"{direct['size'] / 1048576:,.0f} MB" if direct.get("size") else ""
            label = " · ".join(x for x in (server["label"], nakama.quality_of(direct.get("name")), size) if x)
            self.last_result = f"Auto-download started: {job['label']} ({label})"
            log.info("auto-download: %s -> %s%s", self.last_result, item["job"]["output"],
                     f" (not used: {'; '.join(tried)})" if tried else "")
            self.w.status(self.last_result)
            self.w.notify("Auto-download", f"{job['label']} is downloading ({label})", False)
            self._record(job["label"], f"downloading · {label}", True)
            self.retry.pop(job["url"], None)
            self._finish(job)

        threading.Thread(target=lambda: self.bus.call.emit(chosen, work()), daemon=True,
                         name="nakama-pick").start()

    def owns(self, item: dict) -> bool:
        """Captures of a page being auto-downloaded (or one you just stopped): no download window for them."""
        url = item.get("pageUrl")
        if any(_same_page(url, u) and time.time() - t < 600 for u, t in self._cancelled.items()):
            return True
        return self._busy_with(url)

    # ------------------------------------------------------------------ result
    def done(self, ev: dict):
        cur = self.jobs.get(ev.get("id")) or next(
            (j for j in self.jobs.values() if _same_page(ev.get("pageUrl"), j["url"])), None)
        if not cur:   # (same page with another id = the browser finished it for the app before a restart)
            return
        tried = ev.get("tried") or []
        since = (cur["start"] - 10) * 1000   # only this visit's captures: older links have expired
        # ONLY this page's captures: the browser tags each request with its own tab, the tab with its page
        items = [it for it in self.w.m.items if _same_page(it.get("pageUrl"), cur["url"]) and not it.get("hidden")
                 and not it.get("job_state") and (it.get("info") or it.get("status") == "error")
                 and (it.get("time") or 0) >= since]
        for it in items:
            if not it.get("server"):
                it["server"] = "default server"   # loaded with the page, before any button (usually ניסיון)
        if cur["label"].startswith(("#", "http", "this episode")) and items:
            import naming
            cur["label"] = naming.strip_site(items[0].get("pageTitle") or "", cur["url"]) or cur["label"]
        log.info("auto-download: %s - %d buttons, %d captured, %d streams", cur["label"], ev.get("found") or 0,
                 sum(1 for t in tried if t["captured"]), len(items))
        if not items and self._has_download(cur["url"]):   # its link went to an earlier, unfinished download
            log.info("auto-download: %s - already downloading / downloaded", cur["label"])
            self._finish(cur)
            return
        if not items:
            why = "aniplus's own page for it is broken (Application error)" if ev.get("broken") else \
                "timed out" if ev.get("timeout") else \
                f"no free server played ({len(tried)} tried)" if tried else "no server buttons found"
            self._fail(cur, why)
            return

        def work():
            for it in items:
                if servers.needs_measure(it):
                    it["measured"] = servers.measure(it)
            return servers.rank(items)

        def chosen(ranked):
            if cur["id"] not in self.jobs:
                return
            # an encrypted stream is only usable when the player's key arrived (else: 401 from the key server)
            usable = [it for it in ranked if not (it.get("measured") or {}).get("key")
                      or self.w.m.key_lookup(it["measured"]["key"]).get("keyHex")]
            if not usable and ranked and servers.score(ranked[0])[0]:
                self._fail(cur, "the player's decryption key didn't arrive")
                return
            ranked = usable or ranked
            best = ranked[0]
            if not servers.score(best)[0]:
                self._fail(cur, "none of the captured servers works")
                return
            if not _same_page(best.get("pageUrl"), cur["url"]):   # never another page's stream
                self._fail(cur, "internal mix-up guard: a stream of another page")
                return
            info = best["info"]
            uri = servers.media_playlist(best)
            qi = next((k for k, q in enumerate(info.get("qualities") or []) if q.get("uri") == uri), 0)
            job = jobs.make_job(best, self.w.m.settings, qi, start_now=True)
            if not self.w.m.queue_download(best, job):
                self._fail(cur, "it is already downloading")
                return
            # an older download of this page whose link expired is replaced by this one (its pieces stay
            # on disk: the new download reuses them if they are the same stream, else starts fresh)
            old = [it for it in self.w.m.items if it is not best and _same_page(it.get("pageUrl"), cur["url"])
                   and it.get("job_state") in ("paused", "queued", "failed")
                   and it.get("id") not in (getattr(self.w.m, "active", None) or {})]
            if old and hasattr(self.w.m, "remove"):
                log.info("auto-download: %d expired download(s) of %s replaced", len(old), cur["label"])
                self.w.m.remove(old)
            label = (best.get("server") or "best server") + " · " + servers.label(best, short=True)
            self.last_result = f"Auto-download started: {cur['label']} ({label})"
            log.info("auto-download: %s -> %s", self.last_result, job["output"])
            self.w.status(self.last_result)
            self.w.notify("Auto-download", f"{cur['label']} is downloading ({label})", False)
            self._record(cur["label"], f"downloading · {label}", True)
            self.retry.pop(cur["url"], None)
            self.succeeded()
            self._finish(cur)

        threading.Thread(target=lambda: self.bus.call.emit(chosen, work()), daemon=True).start()

    def _finish(self, job: dict):
        self.jobs.pop(job["id"], None)
        QTimer.singleShot(1500, self.tick)   # next ones in line

    def _fail(self, job: dict, why: str):
        self._finish(job)
        # Chrome can stop hidden pages (Energy Saver on battery, memory saver): the player then never starts.
        # A minimized page that got no buttons / no key is tried again AT ONCE in a small unfocused window
        # (visible to Chrome, so it runs; still muted, never takes the focus) - not counted as a try.
        stalled = any(k in why for k in ("decryption key", "no server buttons", "timed out", "no free server"))
        if stalled and not job.get("visible"):
            log.info("auto-download: %s - %s; trying again in a small window", job["label"], why)
            self._record(job["label"], f"{why} - trying again in a small window", False)
            again = self.start(job["mid"], job["ep"], job["url"], job["label"], visible=True)
            if "manual" in job:
                again["manual"] = job["manual"]
            return
        if any(k in why for k in ("no free server", "decryption key", "none of the captured")):
            self.refused(why)   # (after the small-window retry: a real "no")
        quick = not nakama.episode_of(job["url"])   # (its servers: asking again within seconds only annoys them)
        if quick and job.get("manual") is not None and job["manual"] < 2:   # from the line: back to its end
            self.waiting.append((job["url"], job["label"], job.get("visible", False), job["manual"] + 1))
            why += " - will try again at the end of the line"
        elif job.get("manual") is not None:   # its last try in the line: again later (hours), not dropped
            r = self.retry.setdefault(job["url"], {"label": job["label"], "mid": job.get("mid"), "ep": job.get("ep"),
                                                   "n": 0})
            r["n"] = r.get("n", 0) + 1
            r["queued"] = False
            if r["n"] > self.RETRY_ROUNDS:
                del self.retry[job["url"]]
                why += f" - gave up after {self.RETRY_ROUNDS} rounds"
            else:
                wait = self.RETRY_AFTER[r["n"] - 1] if r["n"] <= len(self.RETRY_AFTER) else 86400
                r["next"] = time.time() + wait
                why += f" - will try again in {wait // 3600} h"
        self._note_fail(job["mid"], job["ep"], why, job["label"])
        self.w.notify("Auto-download", f"{job['label']}: {why}", True)

    def _note_fail(self, mid, ep, why: str, label: str = ""):
        n, _ = self.failures.get(f"{mid}:{ep}", [0, 0])
        if mid:
            self.failures[f"{mid}:{ep}"] = [n + 1, time.time()]
        self.last_result = f"Auto-download: {label or f'episode {ep}'} - {why}" + \
            (" (will try again later)" if n + 1 < FAIL_LIMIT else " (gave up for today)")
        log.info(self.last_result)
        self.w.status(self.last_result)
        self._record(label or f"episode {ep}", why, False)


def _same_page(a, b) -> bool:
    norm = lambda u: (u or "").split("#")[0].split("?")[0].rstrip("/").replace("://www.", "://")  # noqa: E731
    return bool(a) and bool(b) and norm(a) == norm(b)
