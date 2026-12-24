"""The AniList library on the PC (no window code): the user's list, watched marks, show matching.

- The list comes from AniList (same list as the phone app). Changes are saved to AniList at once;
  if that fails (offline) they stay queued and are retried on the next sync.
- "Watched" events come from the browser extension (an aniplus episode played to ~85%) and from
  the built-in player. They name a page title like "תלתן שחור עונה 2 פרק 8", so each aniplus show +
  season is matched to its AniList entry once (automatically when obvious, otherwise the user picks)
  and remembered in library.json.
- Every aniplus episode page seen (captured or watched) is remembered, so "Watch next" can open
  the exact next episode.

Network work runs on one worker thread; poll() (called by the window's timer) applies results on
the GUI thread and calls the listener.
"""

import json
import os
import queue
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

import aniplus
import nakama
import franchise
import naming
import titles_he
import trakt as trakt_api
import local_library
import safe_json
import watch_log
from netflix import base_name as netflix_base_name
from anilist import AniList, AniListError, AuthExpired, TokenStore, title_of
from http_engine import replace_busy
from logs import log

ANIPLUS_EPISODE = re.compile(r"^https?://(?:www\.)?aniplus\.co/episode/(\d+)")
WATCHED_FRACTION = 0.85


def show_key(series: str, season: int | None) -> str:
    s = re.sub(r"[\s\-–—_:.,!?'\"״׳]+", " ", (series or "").lower()).strip()
    return f"{s}|{season or 1}"


class _Silent:
    def __getattr__(self, name):
        return lambda *a, **k: None


class Library:
    def __init__(self, data_dir: Path, listener=None, api_factory=AniList, client_id: str = "",
                 trakt_client_id: str = "", trakt_factory=trakt_api.Trakt):
        self.data_dir = data_dir
        self.file = data_dir / "library.json"
        self.tokens = TokenStore(data_dir / "anilist_account.json")
        self.listener = listener or _Silent()
        self.api_factory = api_factory
        self.client_id = client_id
        self.watch_log = watch_log.WatchLog(data_dir / "watch_log.jsonl")   # every watch, every source
        self.scrobbler = None    # scrobble.Scrobbler (set by the app): a watched mark of a scrobbled file = its stop
        d = self._read()
        self.map: dict[str, int] = d.get("map", {})                     # show key -> AniList media id
        self.urls: dict[str, dict[str, str]] = d.get("urls", {})        # show key -> {episode: aniplus url}
        self.unmatched: dict[str, dict] = d.get("unmatched", {})        # show key -> {series, season, episodes, ...}
        self.pending: dict[str, dict] = d.get("pending", {})            # media id -> {status, progress}
        self.resume: dict[str, float] = d.get("resume", {})             # file path (ppath) -> seconds
        self.file_ids: dict[str, list] = d.get("file_ids", {})          # downloaded file -> [AniList id, episode]
        self.auto_shows: set[int] = {int(x) for x in d.get("auto_dl", [])}  # shows whose new episodes download alone
        self._exact_cache: dict[str, dict | None] = {}
        # AniList media id -> aniplus show: {anime_id, season, episodes: {n: url}, seasons, fetched}
        self.shows: dict[str, dict] = d.get("shows", {})
        self.episode_ids: dict[str, list] = d.get("episode_ids", {})    # aniplus episode id -> [media id, ep]
        # every aniplus show page read, by aniplus anime id - also the ones not linked to AniList yet
        # (aniplus often has no anilistId; they are linked by name + season once the list/franchise is known)
        self.aniplus: dict[str, dict] = d.get("aniplus", {})
        for mid, sh in self.shows.items():  # older library.json: only linked shows were kept
            self.aniplus.setdefault(str(sh["anime_id"]), {**sh, "media_id": int(mid)})
        self.ui: dict = d.get("ui", {})                                 # Library page state (folds, columns)
        self._learning: set = set()
        self._learn_waiting: dict = {}   # url -> done callbacks of asks made while it was being read
        # Trakt (TV & movies that aren't anime)
        self.trakt_client_id = trakt_client_id
        self.trakt_factory = trakt_factory
        self.trakt_tokens = trakt_api.TraktTokens(data_dir / "trakt_account.json")
        tl = self.trakt_tokens.load()
        self.trakt_token, self.trakt_user = tl if tl else (None, None)
        self.trakt_map: dict[str, dict] = d.get("trakt_map", {})      # show key -> {kind, trakt, imdb, title}
        self.trakt_pending: list = d.get("trakt_pending", [])          # marks not sent yet
        self.trakt_shows: list = d.get("trakt_shows", [])              # shows in progress (for the Library)
        self.trakt_movies: list = d.get("trakt_movies", [])            # movies watched (Trakt history)
        self.trakt_sent: list = d.get("trakt_sent", [])                # marks already sent (never twice: a 2nd
        #                                                                send would be a 2nd play on Trakt)
        self.trakt_tried: dict = d.get("trakt_tried", {})              # key -> time an automatic link found none
        self.trakt_images: dict = d.get("trakt_images", {})            # "show:<id>" / "movie:<id>" -> {poster..}
        self.air_times: dict = d.get("air_times", {})                # AniList id -> {episode: aired (Japan)}
        self.netflix_ids: dict = d.get("netflix_ids", {})            # "Netflix showId|season" -> AniList id
        self.netflix_review: list = d.get("netflix_review", [])        # Netflix watches waiting for your OK
        self.netflix_mode = lambda: "auto"     # auto (send) / review (ask first) / off - set by the app's settings
        self.watch_log_filled = bool(d.get("watch_log_filled"))         # past watches copied into the log once
        self.netflix_done: list = d.get("netflix_done", [])            # Netflix episodes / movies already handled
        self.trakt_state, self.trakt_error = "idle", ""
        # videos on this PC (library folders) and how far each file was watched (any player)
        self.local_folders: list = d.get("local_folders", [])
        self.local_files: list = d.get("local_files", [])
        for f in self.local_files:
            if isinstance(f, dict) and f.get("path"):
                f["path"] = ppath(f["path"])
        self.local_progress: dict = d.get("local_progress", {})       # ppath -> {pos, dur, watched, updated, player}
        self.local_progress, self.resume = _merge_paths(self.local_progress, self.resume)
        self.vlc_seen: dict | None = d.get("vlc_seen")   # VLC's recent files: {name: stop position} already handled
        self._scanning = False
        self._groups = None      # groups(): (what it was made from, groups, id -> season line)
        self.franchise: dict[str, dict] = d.get("franchise", {})       # AniList relation graph cache
        self._franchise_busy = False
        self._franchise_again = False
        self.entries: dict[int, dict] = {int(k): v for k, v in d.get("entries", {}).items()}  # cached list
        loaded = self.tokens.load()
        self.token, self.user = loaded if loaded else (None, None)
        self.state = "idle"          # idle | syncing | error
        self.error = ""
        self.last_sync = d.get("last_sync", 0)
        self._jobs: "queue.Queue" = queue.Queue()
        self._results: "queue.Queue" = queue.Queue()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ storage
    def _read(self) -> dict:
        d = safe_json.read(self.file, {}, backup=True)
        return d if isinstance(d, dict) else {}

    def save(self):
        data = {"map": self.map, "urls": self.urls, "unmatched": self.unmatched, "pending": self.pending,
                "resume": self.resume, "file_ids": self.file_ids, "auto_dl": sorted(self.auto_shows), "shows": self.shows, "episode_ids": self.episode_ids,
                "aniplus": self.aniplus, "ui": self.ui,
                "franchise": self.franchise, "trakt_map": self.trakt_map, "trakt_pending": self.trakt_pending,
                "trakt_shows": self.trakt_shows, "trakt_movies": self.trakt_movies, "trakt_sent": self.trakt_sent,
                "trakt_tried": self.trakt_tried, "trakt_images": self.trakt_images, "netflix_done": self.netflix_done,
                "netflix_review": self.netflix_review, "netflix_ids": self.netflix_ids, "air_times": self.air_times, "watch_log_filled": self.watch_log_filled,
                "local_folders": self.local_folders,
                "local_files": self.local_files, "local_progress": self.local_progress, "vlc_seen": self.vlc_seen, "entries": {str(k): v for k, v in self.entries.items()},
                "last_sync": self.last_sync}
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        replace_busy(tmp, self.file, 2)     # (a virus scanner / the nightly backup may hold it for a moment)

    # ------------------------------------------------------------------ worker
    def _worker(self):
        while True:
            fn, done = self._jobs.get()
            try:
                self._results.put((done, fn(), None))
            except Exception as e:  # reported on the GUI thread
                self._results.put((done, None, e))

    def _run(self, fn, done):
        self._jobs.put((fn, done))

    def run_aside(self, fn, done):
        """Like _run, on a thread of its own: not held up by the network work waiting in line."""
        def go():
            try:
                self._results.put((done, fn(), None))
            except Exception as e:  # noqa: BLE001 - reported on the GUI thread
                self._results.put((done, None, e))
        threading.Thread(target=go, daemon=True).start()

    def poll(self):
        """Apply finished network work. Call often from the GUI thread."""
        while True:
            try:
                done, result, err = self._results.get_nowait()
            except queue.Empty:
                return
            if isinstance(err, AuthExpired):
                self.sign_out(keep_message=str(err))
                continue
            try:
                done(result, err)
            except Exception:
                log.exception("library result handler failed")

    def _api(self) -> AniList:
        return self.api_factory(self.token)

    # ------------------------------------------------------------------ account
    @property
    def signed_in(self) -> bool:
        return bool(self.token and self.user)

    def sign_in_with_token(self, token: str):
        self.state, self.error = "syncing", ""
        self.listener.library_changed()

        def done(user, err):
            if err:
                log.warning("AniList sign-in failed: %s", err)
                self.state, self.error = "error", f"Sign-in failed: {err}"
                self.listener.library_changed()
                return
            log.info("AniList sign-in ok: %s", user.get("name"))
            self.token, self.user = token, user
            self.tokens.save(token, user)
            self.listener.library_message(f"Signed in to AniList as {user['name']}")
            self.sync()
        self._run(lambda: self.api_factory(token).viewer(), done)

    def sign_out(self, keep_message: str = ""):
        self.tokens.clear()
        self.token = self.user = None
        self.entries = {}
        self.pending = {}
        self.state, self.error = ("error", keep_message) if keep_message else ("idle", "")
        self.save()
        self.listener.library_changed()

    # ------------------------------------------------------------------ sync
    def sync(self):
        """Upload queued changes, then download the whole list."""
        if not self.signed_in or self.state == "syncing" and self._jobs.qsize():
            return
        self.state = "syncing"
        self.listener.library_changed()
        pending = dict(self.pending)
        user_id = self.user["id"]
        api = self._api()

        def work():
            uploaded = []
            for mid, p in pending.items():
                if p.get("delete"):
                    eid = p.get("entry_id") or api.entry_id(user_id, int(mid))
                    if eid:
                        api.delete_entry(eid)
                else:
                    api.save_entry(int(mid), p["status"], p["progress"])
                uploaded.append(mid)
            return uploaded, api.list_entries(user_id)

        def done(result, err):
            if err:
                self.state, self.error = "error", str(err)
                self.listener.library_changed()
                return
            uploaded, entries = result
            for mid in uploaded:
                if self.pending.get(mid) == pending.get(mid):  # not changed again meanwhile
                    self.pending.pop(mid, None)
            fresh = {e["mediaId"]: e for e in entries}
            for mid, p in self.pending.items():  # still-queued local changes win
                if p.get("delete"):
                    fresh.pop(int(mid), None)
                elif int(mid) in fresh:
                    fresh[int(mid)].update(status=p["status"], progress=p["progress"])
            self.entries = fresh
            self.state, self.error = "idle", ""
            self.last_sync = time.time()
            self._auto_match_all()
            self.auto_link_local()
            self.relink_shows()
            self.save()
            self.listener.library_changed()
            self.refresh_franchises()
        self._run(work, done)

    # ------------------------------------------------------------------ franchises (seasons, movies, sequels)
    def refresh_franchises(self, force: bool = False):
        """Read AniList's relation graph for the list (only what is missing or older than a week)."""
        if not self.entries:
            return
        if self._franchise_busy:
            self._franchise_again = True   # e.g. a show added while reading: read again when done
            return
        self._franchise_again = False
        ids = list(self.entries)
        cache = {k: dict(v) for k, v in self.franchise.items()}
        for v in cache.values():
            if force or "next_airing" not in v:  # cached by an older version (no airing info)
                v["fetched"] = 0
        self._franchise_busy = True
        fetch = franchise.fetch_with(self.api_factory(None))

        def done(result, err):
            self._franchise_busy = False
            if err:
                log.warning("franchise refresh failed: %s", err)
                return
            self.franchise = result
            self._exact_cache.clear()
            self.relink_shows()
            self.save()
            self.listener.library_changed()
            if self._franchise_again:
                self.refresh_franchises()
        self._run(lambda: franchise.crawl(ids, cache, fetch), done)

    def groups(self) -> list[dict]:
        """_make_groups, worked out again only when the list or the relations changed (the pages ask for it once per
        file: 177 times for one refresh, a third of a second). Shared result: callers must not change it."""
        key = ([(mid, e.get("status"), None if str(mid) in self.franchise else e.get("media"))
                for mid, e in self.entries.items()], list(self.franchise.items()))
        if self._groups is None or self._groups[0] != key:
            out = self._make_groups()
            lines = {}
            for g in out:
                both = g["items"] + g["missing"]
                line = sorted((i for i in both if i.get("season")), key=lambda i: i["order"])
                for i in both:
                    lines.setdefault(i["id"], line)
            self._groups = (key, out, lines)
        return self._groups[1]

    def _make_groups(self) -> list[dict]:
        """Franchise groups of the list (see franchise.group), plus per group:
        earlier_missing - seasons before the furthest one on the list that aren't on it;
        next_missing    - seasons after it (the next season to add, announced seasons);
        new_season      - the next season is out and the one before it is completed."""
        cache = dict(self.franchise)
        for mid, e in self.entries.items():  # not loaded yet: use what the list knows (name, format, year)
            if str(mid) not in cache:
                m = e.get("media") or {}
                cache[str(mid)] = {"id": mid, "format": m.get("format"), "status": m.get("status"),
                                   "episodes": m.get("episodes"), "title": m.get("title") or {},
                                   "startDate": {"year": m.get("seasonYear")}, "relations": [], "fetched": 0}
        out = franchise.group(list(self.entries), cache)
        for g in out:
            on = [i for i in g["items"] if i.get("season")]
            furthest = max((i["order"] for i in on), default=None)
            g["earlier_missing"] = [m for m in g["missing"] if furthest and m["order"] < furthest]
            g["next_missing"] = [m for m in g["missing"] if not furthest or m["order"] > furthest]
            last = max(on, key=lambda i: i["order"]) if on else None
            done_last = last and (self.entries.get(last["id"]) or {}).get("status") == "COMPLETED"
            nxt = g["next_missing"][0] if g["next_missing"] else None
            g["new_season"] = bool(done_last and nxt and nxt.get("status") in ("RELEASING", "FINISHED"))
            g["movies"] = g.get("movies", [])
        return out

    def media_for(self, media_id: int) -> dict:
        """Media info for an entry that may not be on the list yet (from the relation cache)."""
        e = self.entries.get(media_id)
        n = self.franchise.get(str(media_id)) or {}
        if e and e.get("media"):
            m = dict(e["media"])
            if not m.get("nextAiringEpisode") and n.get("next_airing"):
                m["nextAiringEpisode"] = n["next_airing"]
            m.setdefault("startDate", n.get("startDate") or {})
            return m
        return {"id": media_id, "title": n.get("title") or {}, "episodes": n.get("episodes"),
                "format": n.get("format"), "status": n.get("status"), "nextAiringEpisode": n.get("next_airing"),
                "startDate": n.get("startDate") or {}, "seasonYear": (n.get("startDate") or {}).get("year")}

    # ------------------------------------------------------------------ seasons: what's out, what's next
    def season_line(self, media_id: int) -> list[dict]:
        """The main-line seasons/parts of media_id's franchise in watch order (on the list or not)."""
        self.groups()
        return self._groups[2].get(media_id, [])

    def next_season(self, media_id: int) -> dict | None:
        """The season/part that comes after media_id (None: last one, or not a season)."""
        line = self.season_line(media_id)
        ids = [i["id"] for i in line]
        if media_id not in ids:
            return None
        k = ids.index(media_id)
        return line[k + 1] if k + 1 < len(line) else None

    def season_label(self, media_id: int) -> str:
        for i in self.season_line(media_id):
            if i["id"] == media_id:
                return i["label"]
        return title_of(self.media_for(media_id))

    def not_out(self, media_id: int, episode: int, now: float | None = None) -> str:
        """"" when the episode is out; else why not, from AniList's data (season not released yet,
        episode airs later). Weekly shows: episodes after the next airing one are a week apart each."""
        now = now or time.time()
        m = self.media_for(media_id)
        name = title_of(m) or self.season_label(media_id)
        if m.get("status") == "NOT_YET_RELEASED":
            d = m.get("startDate") or {}
            when = ("starts " + "/".join(str(x) for x in (d.get("day"), d.get("month"), d.get("year")) if x)
                    if d.get("year") else "no date yet")
            return f"{name} isn't out yet ({when})."
        na = m.get("nextAiringEpisode") or {}
        if na.get("episode") and na.get("airingAt") and episode >= na["episode"]:
            at = na["airingAt"] + (episode - na["episode"]) * 7 * 86400
            if at > now:
                return f"{name} episode {episode} isn't out yet - it airs {_when_text(at - now)}."
        return ""

    def next_step(self, media_id: int) -> tuple[int, int | None]:
        """What Watch next should open for an entry: (media id, episode). A finished season moves on to
        the next season (on the list or not); episode None = everything watched, nothing later known."""
        e = self.entries.get(media_id) or {}
        prog = e.get("progress") or 0
        total = self.media_for(media_id).get("episodes")
        if (total and prog >= total) or (e.get("status") == "COMPLETED" and not total):
            nxt = self.next_season(media_id)
            if not nxt:
                return media_id, None
            return self.next_step(nxt["id"]) if (self.entries.get(nxt["id"]) or {}).get("status") == "COMPLETED" \
                else (nxt["id"], ((self.entries.get(nxt["id"]) or {}).get("progress") or 0) + 1)
        return media_id, prog + 1

    def _advance(self, media_id: int) -> str:
        """A season was just finished: put the next one in Watching when it is out (no manual step)."""
        nxt = self.next_season(media_id)
        if not nxt:
            return ""
        e = self.entries.get(nxt["id"])
        if e and e.get("status") not in (None, "PLANNING", "PAUSED"):
            return ""
        if self.not_out(nxt["id"], 1):
            return f" {nxt['label']} isn't out yet."
        self.set_progress(nxt["id"], (e or {}).get("progress") or 0, "CURRENT", self.media_for(nxt["id"]))
        return f" Moved on: {nxt['label']} is now in Watching."

    def also_in_franchise(self, media_id: int) -> list[dict] | None:
        """Other seasons and movies of this show's franchise that aren't on the list (for "Also add?").
        None while its relations haven't been read yet."""
        if str(media_id) not in self.franchise:
            return None
        g = next((g for g in self.groups() if any(i["id"] == media_id for i in g["items"])), None)
        if not g:
            return []
        return sorted(g["missing"] + g["movies"], key=lambda m: m["order"])

    def mark_completed(self, media_ids: list[int]):
        """"I watched these" - e.g. all earlier seasons in one click."""
        for mid in media_ids:
            m = self.media_for(mid)
            self.set_progress(mid, m.get("episodes") or 0, "COMPLETED", m)

    def set_progress(self, media_id: int, progress: int, status: str | None = None, media: dict | None = None):
        """Change an entry (or add a show to the list) and save it to AniList."""
        e = self.entries.get(media_id)
        if e is None:
            if media is None:
                return
            e = {"id": None, "mediaId": media_id, "status": None, "progress": 0, "media": media}
            self.entries[media_id] = e
            new = True
        else:
            new = False
        total = (e.get("media") or {}).get("episodes")
        progress = max(0, min(progress, total)) if total else max(0, progress)
        if status is None:
            if total and progress >= total:
                status = "COMPLETED"
            elif progress > 0 and e.get("status") in (None, "PLANNING", "PAUSED", "DROPPED"):
                status = "CURRENT"
            elif progress < (total or 10 ** 6) and e.get("status") == "COMPLETED":
                status = "CURRENT"
            else:
                status = e.get("status") or "PLANNING"
        e.update(status=status, progress=progress, updatedAt=int(time.time()))
        self.pending[str(media_id)] = {"status": status, "progress": progress}
        self.save()
        self.listener.library_changed()
        if new:
            self.refresh_franchises()   # its seasons and movies, so it is grouped and suggestions show now
        if not self.signed_in:
            return
        api, want = self._api(), dict(self.pending[str(media_id)])

        def done(saved, err):
            if err:
                self.state, self.error = "error", f"Not saved yet ({err}) - will retry"
            elif self.pending.get(str(media_id)) == want:
                self.pending.pop(str(media_id), None)
                if saved and media_id in self.entries:
                    self.entries[media_id]["id"] = saved.get("id")
                self.state, self.error = "idle", ""
            self.save()
            self.listener.library_changed()
        self._run(lambda: api.save_entry(media_id, want["status"], want["progress"]), done)

    def remove(self, media_id: int):
        """Take a show off the list (added by mistake) - also on AniList."""
        e = self.entries.pop(media_id, None)
        if e is None:
            return
        want = {"delete": True, "entry_id": e.get("id")}
        self.pending[str(media_id)] = want
        self.save()
        self.listener.library_changed()
        if not self.signed_in:
            return
        api, user_id = self._api(), self.user["id"]

        def work():
            eid = want["entry_id"] or api.entry_id(user_id, media_id)
            return api.delete_entry(eid) if eid else True

        def done(_ok, err):
            if err:
                self.state, self.error = "error", f"Not removed on AniList yet ({err}) - will retry"
            elif self.pending.get(str(media_id)) == want:
                self.pending.pop(str(media_id), None)
                self.state, self.error = "idle", ""
            self.save()
            self.listener.library_changed()
        self._run(work, done)

    def search(self, text: str, done):
        """AniList search on the worker; done(list_of_media | None, error)."""
        api = self._api()
        self._run(lambda: api.search(text), done)

    # ------------------------------------------------------------------ pages, episodes, watched
    # ------------------------------------------------------------------ aniplus pages (exact links)
    def learn_url(self, url: str, done=None):
        """Read an aniplus episode or show page (in the background) and remember the whole series:
        every episode link of every season, keyed by AniList id. done(info|None) gets the episode info."""
        m_ep, m_show = aniplus.EPISODE_URL.match(url or ""), aniplus.SHOW_URL.match(url or "")
        if not (m_ep or m_show):
            return
        known = self.episode_ids.get(m_ep.group(1)) if m_ep else None
        if known and not done:
            return
        if m_ep and not done and self._read_recently(url):
            return  # show already read, just not linked to AniList yet (relinked after each sync)
        if url in self._learning:
            # being read already: wait for that read. (Each ask used to read the page again: 40 episodes of
            # One Piece asked at once = 40 reads of a 1,180-episode page, each saved + redrawn: the app froze and
            # Windows closed it - 2026-12-06)
            if done:
                self._learn_waiting.setdefault(url, []).append(done)
            return
        self._learning.add(url)

        def work():
            info = aniplus.episode_info(url) if m_ep else None
            anime_id = info["anime_id"] if info else int(m_show.group(1))
            shows = []
            if anime_id:
                first = aniplus.show_info(anime_id)
                shows.append(first)
                for season, other in first["seasons"].items():  # the other seasons of the series
                    if other != anime_id and str(other) not in {str(x.get("anime_id")) for x in self.shows.values()}:
                        try:
                            shows.append(aniplus.show_info(other))
                        except Exception:  # one season failing must not lose the rest
                            log.warning("aniplus season page %s failed", other)
            return info, shows

        def finished(result, err):
            self._learning.discard(url)
            waiting = [d for d in [done] + self._learn_waiting.pop(url, []) if d]
            if err:
                log.warning("aniplus page %s not read: %s", url, err)
                info = None
            else:
                info, shows = result
                for sh in shows:
                    self._store_show(sh)
                self.save()
                self.listener.library_changed()
            for d in waiting:
                try:
                    d(info)
                except Exception:  # noqa: BLE001 - one asker failing must not stop the others
                    log.exception("after reading %s", url)
        self._run(work, finished)

    def _read_recently(self, url: str) -> bool:
        for sh in self.aniplus.values():
            if url in sh.get("episodes", {}).values() and time.time() - sh.get("fetched", 0) < 86400:
                return True
        return False

    def _store_show(self, sh: dict):
        """Remember an aniplus show page and link it to its AniList entry (if it can be found)."""
        rec = {"anime_id": sh["anime_id"], "season": sh.get("season"), "name": sh.get("name"),
               "group": sh.get("group"), "anilist_id": sh.get("anilist_id"), "mal_id": sh.get("mal_id"),
               "episodes": {str(k): v for k, v in sh["episodes"].items()},
               "seasons": {str(k): v for k, v in sh.get("seasons", {}).items()},
               "fetched": time.time()}
        old = self.aniplus.get(str(sh["anime_id"])) or {}
        # when each episode first showed up on aniplus (= Hebrew subtitles out): for the calendar's "subs ~" times.
        # Only episodes new since an earlier read count (a first read can't say when they came)
        rec["seen"] = dict(old.get("seen") or {})
        if old.get("episodes"):
            for n in rec["episodes"]:
                if n not in old["episodes"] and n not in rec["seen"]:
                    rec["seen"][n] = time.time()
        if old.get("media_id") and rec["anilist_id"] in (None, 0, old["media_id"]):
            rec["media_id"] = old["media_id"]  # keep an earlier link
        if old.get("episodes") and not rec["episodes"]:
            # aniplus changed its pages (2026-12) and every read came back without episodes: never lose known links
            log.warning("aniplus show %s: no episodes on its page any more - keeping the %d known", sh["anime_id"],
                        len(old["episodes"]))
            rec["episodes"] = old["episodes"]
        self.aniplus[str(sh["anime_id"])] = rec
        self._link(rec)

    def _link(self, rec: dict) -> int | None:
        mid = rec.get("media_id") or self._resolve(rec)
        if not mid:
            log.info("aniplus show %s (%s, season %s) not linked to AniList yet", rec["anime_id"], rec.get("name"),
                     rec.get("season"))
            return None
        if rec.get("media_id") != mid:
            log.info("aniplus show %s (%s) -> AniList %s", rec["anime_id"], rec.get("name"), mid)
        rec["media_id"] = mid
        self.shows[str(mid)] = {k: rec.get(k) for k in ("anime_id", "season", "name", "episodes", "seasons", "fetched",
                                                       "seen")}
        for n, url in rec["episodes"].items():
            self.episode_ids[url.rsplit("/", 1)[1]] = [mid, int(n)]
        return mid

    def relink_shows(self) -> int:
        """Link aniplus shows read earlier that weren't linked yet (list or franchise data arrived since)."""
        n = 0
        for rec in list(self.aniplus.values()):
            if not rec.get("media_id") and self._link(rec):
                n += 1
        return n

    def _season_numbers(self, groups=None) -> dict[int, int]:
        """AniList id -> season number in its franchise (list entries and their missing seasons). Only from
        AniList's relation graph: before it is loaded every entry would look like its own "season 1"."""
        out = {}
        for g in groups if groups is not None else self.groups():
            for it in g["items"] + g["missing"]:
                if it.get("season") and (self.franchise.get(str(it["id"])) or {}).get("fetched"):
                    out[it["id"]] = it["season"]
        return out

    def _resolve(self, rec: dict) -> int | None:
        """The AniList id of an aniplus show page. In order: aniplus's own anilistId; its MAL id; another
        season of the same aniplus series that is already linked + the franchise's season numbers;
        the show's name (romaji, as aniplus lists it) + season number."""
        if rec.get("anilist_id"):
            return int(rec["anilist_id"])
        if rec.get("mal_id"):
            for mid, e in self.entries.items():
                if (e.get("media") or {}).get("idMal") == rec["mal_id"]:
                    return mid
        groups = self.groups() if self.entries else []
        seasons = self._season_numbers(groups)
        season = rec.get("season")
        if season:  # a linked sibling season: same franchise group, the entry with this season number
            mine = {str(a) for a in rec.get("seasons", {}).values()}  # a new season's page lists the old ones
            for other in self.aniplus.values():
                sib = other.get("media_id")
                theirs = {str(a) for a in other.get("seasons", {}).values()}
                if not sib or other is rec or (str(rec["anime_id"]) not in theirs
                                               and str(other["anime_id"]) not in mine):
                    continue
                for g in groups:
                    members = g["items"] + g["missing"]
                    if sib not in [i["id"] for i in members]:
                        continue
                    hits = [i for i in members if i.get("season") == season]
                    best = self._best_by_name(rec, [i["id"] for i in hits], seasons, need_season=False)
                    if best:
                        return best
                    if hits:
                        return min(hits, key=lambda i: i["order"])["id"]  # Part 1 of a split season
        cands = set(self.entries) | {int(k) for k in self.franchise}
        return self._best_by_name(rec, cands, seasons)

    def _best_by_name(self, rec: dict, cands, seasons: dict, need_season: bool = True) -> int | None:
        name, group, season = _norm(rec.get("name")), _norm(rec.get("group")), rec.get("season") or 1
        if not name:
            return None
        scored = []
        for mid in cands:
            m = self.media_for(mid)
            t = m.get("title") or {}
            names = [_norm(x) for x in (t.get("romaji"), t.get("english"), *(m.get("synonyms") or [])) if x]
            if not names:
                continue
            season_ok = seasons[mid] == season if mid in seasons else _season_score(names, season) >= 5
            if any(n == name for n in names):
                score = 100
            elif need_season and not season_ok:
                continue
            elif any(len(n) >= 4 and (n.startswith(name) or name.startswith(n)) for n in names):
                score = 40
            elif group and any(n.startswith(group) for n in names):
                score = 20
            else:
                continue
            score += 5 if mid in self.entries else 0
            score += 3 if (franchise.part_number({"title": t}) or 1) == 1 else 0
            scored.append((score, mid))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        if len(scored) > 1 and scored[0][0] == scored[1][0] and scored[0][0] < 100:
            return None  # two equally good guesses: better no link than a wrong one
        return scored[0][1]

    def note_page(self, page_url: str, page_title: str):
        """A page was captured or visited: remember its link (title-based) and learn the series exactly."""
        p = naming.parse_title(page_title or "", page_url or "")
        if p["series"] and p["episode"] is not None and ANIPLUS_EPISODE.match(page_url or ""):
            key = show_key(p["series"], p["season"])
            eps = self.urls.setdefault(key, {})
            if eps.get(str(p["episode"])) != page_url:
                eps[str(p["episode"])] = page_url
                self.save()
        if aniplus.EPISODE_URL.match(page_url or "") or aniplus.SHOW_URL.match(page_url or ""):
            self.learn_url(page_url)
        return p

    def watched(self, page_url: str, page_title: str, source: str = "browser", duration: float = 0) -> str:
        """An episode was watched. On aniplus the page itself says which AniList entry and episode it is,
        so it is identified exactly; the answer comes back via listener.library_message().
        Other sites (or if aniplus can't be read) fall back to the page title ("<name> עונה 2 פרק 8")."""
        m = aniplus.EPISODE_URL.match(page_url or "")
        if m:
            known = self.episode_ids.get(m.group(1))
            if known:
                return self._mark(int(known[0]), int(known[1]), page_title, source=source)

            def done(info):
                linked = self.episode_ids.get(m.group(1))
                if linked:
                    msg = self._mark(int(linked[0]), int(linked[1]), (info or {}).get("name") or page_title,
                                     source=source)
                elif info and info.get("anilist_id") and info.get("episode"):
                    msg = self._mark(info["anilist_id"], info["episode"], info.get("name") or page_title,
                                     source=source)
                else:
                    msg = self._watched_by_title(page_url, page_title, source=source)
                if msg:
                    self.listener.library_message(msg)
            self.learn_url(page_url, done)
            return ""
        return self._watched_by_title(page_url, page_title, duration, source=source)

    def _watched_by_title(self, page_url: str, page_title: str, duration: float = 0, source: str = "") -> str:
        p = naming.parse_title(page_title or "", page_url or "")
        if not p["series"] or p["episode"] is None:
            return self._watched_movie(page_url, p["title"], duration, source=source)
        key = show_key(p["series"], p["season"])
        label = f"{p['series']} S{p['season']:02d}E{p['episode']:02d}"
        tk = self.trakt_key_for(p["series"], p["season"])
        if tk:  # matched to a Trakt show (not anime) - any season of it
            return self._trakt_mark(tk, p["season"], p["episode"], label, source=source)
        mid = self.map.get(key) or self._auto_match(p["series"], p["season"])
        if not mid:
            # not known yet: noted now (it is sent to AniList / Trakt later, when linked, without a 2nd note)
            self.watch_log.add("unlinked", p["series"], p["season"], p["episode"], source)
            u = self.unmatched.setdefault(key, {"series": p["series"], "season": p["season"], "episodes": []})
            if p["episode"] not in u["episodes"]:
                u["episodes"].append(p["episode"])
            self.save()
            self.listener.library_changed()
            where = "AniList or Trakt" if self.trakt_signed_in else "AniList"
            return f"Watched {label} - open Library to match it to {where} once"
        mid, ep = self.in_season(mid, p["episode"])
        return self._mark(mid, ep, label, source=source)

    def in_season(self, media_id: int, episode: int) -> tuple[int, int]:
        """A season split into parts on AniList, numbered on in file names (S04E14): find the part and its own
        episode number (Part 1 has 12 -> Part 2 episode 2). Seasons that aren't split are left as they are."""
        line = self.season_line(media_id)
        me = next((i for i in line if i["id"] == media_id), None)
        if not me or not me.get("season"):
            return media_id, episode
        parts = [i for i in line if i.get("season") == me["season"]]
        if len(parts) < 2:
            return media_id, episode
        n = episode
        for i in parts:
            eps = i.get("episodes")
            if not eps or n <= eps:
                return i["id"], n
            n -= eps
        return media_id, episode

    # ------------------------------------------------------------------ Trakt (TV & movies)
    @property
    def trakt_signed_in(self) -> bool:
        return bool(self.trakt_token and self.trakt_user)

    def _trakt(self):
        def store(tok):
            self.trakt_token = tok
            self.trakt_tokens.save(tok, self.trakt_user or {})
        return self.trakt_factory(self.trakt_client_id, token=self.trakt_token, on_token=store)

    def trakt_start(self, done):
        """done(code_info|None, err): code_info has user_code + verification_url to show the user."""
        api = self.trakt_factory(self.trakt_client_id)
        self._run(api.device_code, done)

    def trakt_poll(self, device_code: str, done):
        """done(True) when connected, done(False) while waiting, done(None, err) on failure."""
        api = self.trakt_factory(self.trakt_client_id)

        def work():
            tok = api.poll_token(device_code)
            if not tok:
                return None
            tok.setdefault("created_at", int(time.time()))
            user = self.trakt_factory(self.trakt_client_id, token=tok).me()
            return tok, user

        def finished(result, err):
            if err:
                done(None, err)
                return
            if not result:
                done(False, None)
                return
            self.trakt_token, self.trakt_user = result
            self.trakt_tokens.save(*result)
            log.info("Trakt connected: %s", self.trakt_user.get("username"))
            self.listener.library_message(f"Connected to Trakt as {self.trakt_user.get('name')}")
            done(True, None)
            self.trakt_refresh()
        self._run(work, finished)

    def trakt_sign_out(self, message: str = ""):
        self.trakt_tokens.clear()
        self.trakt_token = self.trakt_user = None
        self.trakt_shows = []
        self.trakt_state, self.trakt_error = ("error", message) if message else ("idle", "")
        self.save()
        self.listener.library_changed()

    def trakt_search(self, text: str, done, kinds: str = "show,movie"):
        api = self.trakt_factory(self.trakt_client_id)
        self._run(lambda: api.search(text, kinds), done)

    # --- TV shows and movies on this PC that aren't anime: linked to Trakt by themselves when it's clear
    on_trakt_linked = None   # set by the window: run the Netflix import again after automatic links

    def netflix_import(self, eps: list[dict], movies: list[dict]) -> str:
        """Every Netflix profile's watching (netflix.NetflixHistory.watched: each episode once, latest time) into
        AniList (anime: progress up to the furthest episode) and Trakt (the rest, with when it was watched). Each
        episode / movie is handled once (`netflix_done`); one that can't be matched waits under "Link once" and is
        sent after you (or the automatic Trakt link) link its show."""
        done = set(self.netflix_done)
        marks, al, waiting = [], {}, 0
        mark_labels: list[str] = []
        for x in eps:
            key = f"{x['showId']}:{x['s']}:{x['e']}"
            if key in done:
                continue
            series, s, e = x["show"], x["s"], x["e"]
            label = f"{series} S{s:02d}E{e:02d}"
            self.watch_log.add("show", series, s, e, "Netflix", who=x.get("who"), when=x["t"] / 1000
                               if x["t"] > 1e11 else x["t"])
            tk = self.trakt_key_for(series, s)
            if tk:
                t = self.trakt_map[tk]
                marks.append({"kind": "show", "trakt": t["trakt"], "season": s, "episode": e, "at": x["t"]})
                mark_labels.append(label)
                done.add(key)
                continue
            nid = f"{x['showId']}|{s}"
            mid = self.netflix_ids.get(nid) or self.map.get(show_key(series, s)) or self._auto_match(series, s)
            if mid:
                self.netflix_ids[nid] = mid      # known by its Netflix id from now on (id_map)
                mid, ep = self.in_season(mid, e)
                if ep > al.get(mid, (0, ""))[0]:
                    al[mid] = (ep, label)
                done.add(key)
                continue
            u = self.unmatched.setdefault(show_key(series, s), {"series": series, "season": s, "episodes": [],
                                                                "source": "netflix"})
            if e not in u["episodes"]:
                u["episodes"].append(e)
            waiting += 1
        for m in movies:
            key = f"movie:{m['id']}"
            if key in done:
                continue
            self.watch_log.add("movie", m["title"], source="Netflix", who=m.get("who"),
                               when=m["t"] / 1000 if m["t"] > 1e11 else m["t"])
            mk = "movie|" + m["title"].lower().strip()
            if mk in self.trakt_map:
                marks.append({"kind": "movie", "trakt": self.trakt_map[mk]["trakt"], "season": None,
                              "episode": None, "at": m["t"]})
                mark_labels.append(m["title"])
                done.add(key)
            else:
                self.unmatched.setdefault(mk, {"series": m["title"], "season": None, "episodes": [],
                                               "kind": "movie", "source": "netflix"})
                waiting += 1
        mode = self.netflix_mode()
        if mode == "review":        # nothing sent: listed for you (Library → Review Netflix…)
            have = {(r["to"], r["label"]) for r in self.netflix_review}
            for mid, (ep, label) in al.items():
                if ("AniList", label) not in have:
                    self.netflix_review.append({"to": "AniList", "label": label, "mid": mid, "ep": ep})
            for m, label in zip(marks, mark_labels):
                if ("Trakt", label) not in have:
                    self.netflix_review.append({"to": "Trakt", "label": label, "mark": m})
        elif mode != "off":
            self._netflix_send(al, marks)
        self.netflix_done = sorted(done)[-60000:]
        self.save()
        if waiting and self.trakt_signed_in and mode == "auto" and not marks:
            self.trakt_refresh()   # links what it can, then this runs again (on_trakt_linked)
        self.listener.library_changed()
        if mode == "review":
            n = len(self.netflix_review)
            return f"Netflix: {n} watches waiting for your OK (Library → Review Netflix…)" if (marks or al) else ""
        if mode == "off":
            return ""
        bits = ([f"{len(marks)} to Trakt"] if marks else []) + ([f"{len(al)} shows on AniList"] if al else []) + \
            ([f"{waiting} waiting for a link"] if waiting else [])
        return "Netflix → " + ", ".join(bits) if bits else ""

    def _netflix_send(self, al: dict, marks: list):
        for mid, (ep, label) in al.items():   # AniList: the furthest episode anyone watched
            self._mark(mid, ep, label, log_watch=False)
        for m in marks:
            if m not in self.trakt_pending:
                self.trakt_pending.append(m)
        self.save()
        if marks and self.trakt_signed_in:
            self.trakt_refresh()   # sends the marks; links what it can, then this runs again (on_trakt_linked)

    def netflix_review_done(self, send: list[int], drop: list[int]) -> str:
        """From the review list: send these (indexes) to AniList / Trakt, forget those. The rest stay."""
        al, marks = {}, []
        for i in send:
            r = self.netflix_review[i]
            if r["to"] == "AniList":
                if r["ep"] > al.get(r["mid"], (0, ""))[0]:
                    al[r["mid"]] = (r["ep"], r["label"])
            else:
                marks.append(r["mark"])
        gone = set(send) | set(drop)
        self.netflix_review = [r for i, r in enumerate(self.netflix_review) if i not in gone]
        self._netflix_send(al, marks)
        self.save()
        self.listener.library_changed()
        bits = ([f"{len(marks)} to Trakt"] if marks else []) + ([f"{len(al)} shows on AniList"] if al else [])
        return ("Sent " + ", ".join(bits) if bits else "Nothing sent") + (
            f" · {len(set(drop))} left out" if drop else "")

    # ------------------------------------------------------------------ Hebrew subtitles timing (calendar)
    def note_airing(self, schedules: list[dict]):
        """AniList airing times seen by the calendar (kept: past ones give each show's subtitle delay)."""
        for a in schedules:
            self.air_times.setdefault(str(a["mediaId"]), {})[str(a["episode"])] = int(a["airingAt"])
        for k in list(self.air_times):          # only the last 26 episodes per show
            eps = self.air_times[k]
            if len(eps) > 26:
                self.air_times[k] = dict(sorted(eps.items(), key=lambda kv: kv[1])[-26:])

    def on_aniplus(self, mid: int, ep: int) -> bool:
        return str(ep) in ((self.shows.get(str(mid)) or {}).get("episodes") or {})

    def subs_delay(self, mid: int) -> tuple[float, bool] | None:
        """(seconds from the Japanese airing to Hebrew subtitles on aniplus, this show's own?) - the median of what
        was seen; a show with nothing seen yet gets the median of all shows (own=False)."""
        def delays(m) -> list[float]:
            seen = (self.shows.get(str(m)) or {}).get("seen") or {}
            air = self.air_times.get(str(m)) or {}
            return [seen[e] - air[e] for e in seen if e in air and 0 < seen[e] - air[e] < 14 * 86400]

        def median(xs):
            xs = sorted(xs)
            return xs[len(xs) // 2]
        own = delays(mid)
        if own:
            return median(own), True
        every = [d for m in self.shows for d in delays(m)]
        return (median(every), False) if len(every) >= 3 else None

    def hebrew_name(self, mid: int) -> str:
        """The show's Hebrew name as aniplus / the files call it: its folder on this PC ("<show>/Season NN/..."),
        else the name it was linked under, or ""."""
        for key, v in self.file_ids.items():
            if int(v[0]) == int(mid):
                folder = Path(key).parent
                if re.fullmatch(r"season \d+", folder.name.lower()):
                    folder = folder.parent
                # (normcase lowered the path; Hebrew has no case, so the folder name is as on disk)
                if _hebrew(folder.name):
                    return folder.name
        for k in self.keys_for(mid):
            name = k.rsplit("|", 1)[0]
            if _hebrew(name):
                return name
        return ""

    def write_id_map(self) -> int:
        import id_map
        return id_map.write(self, self.data_dir / "id_map.json")

    def fill_watch_log(self, netflix=None) -> int:
        """Once: watches from before the log (files watched on this PC, each Netflix profile's history) go into
        it with their own time, so the year in review has them. Newer Netflix watches are noted by netflix_import."""
        if self.watch_log_filled:
            return 0
        n = 0
        for path, p in list(self.local_progress.items()):
            if not p.get("watched") or not p.get("updated"):
                continue
            src = p.get("player") or "this PC"
            exact = self.file_episode(path)
            if exact:
                name = title_of(self.media_for(exact[0]) or {}) or Path(path).stem
                n += self.watch_log.add("anime", name, None, exact[1], src, ref=exact[0], when=p["updated"])
                continue
            f = next((x for x in self.local_files if x.get("path") == path), None) or \
                {"path": path, **local_library.parse_release(Path(path).name)}
            if f.get("series") and f.get("episode") is not None:
                kind = "anime" if self.is_anime_file(f) else "show"
                n += self.watch_log.add(kind, f["series"], f.get("season"), f["episode"], src, when=p["updated"])
            elif f.get("title"):
                n += self.watch_log.add("movie", f["title"], source=src, when=p["updated"])
        if netflix is not None:
            for p in netflix.profiles.values():
                who = [netflix_base_name(p.get("name") or "")]
                for i in p.get("items") or []:
                    t = i["t"] / 1000 if i["t"] > 1e11 else i["t"]
                    if i.get("show"):
                        se = (netflix.shows.get(str(i.get("showId"))) or {}).get(str(i.get("id")))
                        n += self.watch_log.add("show", i["show"], se[0] if se else None, se[1] if se else None,
                                                "Netflix", who=who, when=t)
                    elif i.get("title"):
                        n += self.watch_log.add("movie", i["title"], source="Netflix", who=who, when=t)
        self.watch_log_filled = True
        self.save()
        return n

    def trakt_key_for(self, series: str, season, tmap: dict | None = None) -> str | None:
        """The trakt_map key a show's episodes go to. A Trakt show is the whole show: a link made for one season
        counts for its other seasons too (Smallville S01 files go where the S02 link points)."""
        tmap = self.trakt_map if tmap is None else tmap
        key = show_key(series, season)
        if key in tmap:
            return key
        base = key.rpartition("|")[0]
        return next((k for k, v in tmap.items() if v.get("kind") == "show" and k.rpartition("|")[0] == base), None)

    def is_anime_file(self, f: dict) -> bool:
        """Anime never goes to Trakt (AniList has it): a file from an aniplus page, a Hebrew name (aniplus's),
        or a show / movie linked to AniList."""
        if self.file_episode(f["path"]) or _hebrew(f.get("series") or f.get("title") or ""):
            return True
        return bool(f.get("series") and self.map.get(show_key(f["series"], f["season"])))

    def local_non_anime(self) -> tuple[dict, list]:
        """({series: [episode files]}, [movie files]) on this PC that aren't anime. A movie = no episode number
        and a year in its name (not screen recordings and such)."""
        shows: dict[str, list] = {}
        movies = []
        for f in self.local_files:
            if not isinstance(f, dict) or self.is_anime_file(f):
                continue
            if f.get("series") and f.get("episode") is not None:
                shows.setdefault(f["series"], []).append(f)
            elif not f.get("series") and f.get("year"):
                movies.append(f)
        return shows, movies

    def trakt_for_file(self, f: dict, tmap: dict | None = None) -> dict | None:
        """{kind, trakt, imdb, title} of the Trakt show / movie a file on this PC is linked to."""
        tmap = self.trakt_map if tmap is None else tmap
        if f.get("series"):
            k = self.trakt_key_for(f["series"], f["season"], tmap)
        else:
            k = "movie|" + (f.get("title") or "").lower().strip()
            k = k if k in tmap else None
        return tmap.get(k) if k else None

    def trakt_picture(self, kind: str, trakt_id, which: str = "poster") -> str | None:
        im = self.trakt_images.get(f"{kind}:{trakt_id}") or {}
        return im.get(which) or im.get("poster") or im.get("thumb") or im.get("fanart")

    def picture_for_file(self, path: str, which: str = "poster") -> str | None:
        """A cover for a video on this PC that isn't anime (Home cards): its Trakt poster, if linked."""
        f = next((x for x in self.local_files if x.get("path") == ppath(path)), None) or \
            {"path": path, **local_library.parse_release(Path(path).name)}
        t = self.trakt_for_file(f)
        return self.trakt_picture(t["kind"], t["trakt"], which) if t else None

    def _trakt_link_candidates(self) -> list[dict]:
        """Shows / movies on this PC not linked yet (and not tried in the last 7 days)."""
        shows, movies = self.local_non_anime()
        out, now = [], time.time()
        for series, files in shows.items():
            key = show_key(series, files[0]["season"])
            if self.trakt_key_for(series, files[0]["season"]) or now - self.trakt_tried.get(key, 0) < 7 * 86400:
                continue
            year = next((f.get("year") for f in files if f.get("year")), None)
            out.append({"key": key, "kind": "show", "title": series, "year": year})
        for f in movies:
            key = "movie|" + f["title"].lower().strip()
            if key in self.trakt_map or now - self.trakt_tried.get(key, 0) < 7 * 86400 or \
                    any(c["key"] == key for c in out):
                continue
            out.append({"key": key, "kind": "movie", "title": f["title"], "year": f.get("year")})
        for key, u in self.unmatched.items():   # Netflix shows / movies not linked yet (English names)
            if u.get("source") != "netflix" or now - self.trakt_tried.get(key, 0) < 7 * 86400 or \
                    any(c["key"] == key for c in out):
                continue
            out.append({"key": key, "kind": "movie" if u.get("kind") == "movie" else "show", "title": u["series"],
                        "year": None, "netflix": True})
        return out[:60]

    def _watched_non_anime(self) -> list[dict]:
        """Copies of the files on this PC that aren't anime and were watched (any player)."""
        shows, movies = self.local_non_anime()
        return [dict(f) for f in [x for fs in shows.values() for x in fs] + movies
                if (self.local_progress.get(f["path"]) or {}).get("watched")]

    def _trakt_backfill(self, files: list[dict], tmap: dict) -> list[dict]:
        """Marks for watched files (from _watched_non_anime) that are linked to Trakt in `tmap`."""
        marks = []
        for f in files:
            t = self.trakt_for_file(f, tmap)
            if not t or not t.get("trakt"):
                continue
            if t["kind"] == "movie":
                marks.append({"kind": "movie", "trakt": t["trakt"], "season": None, "episode": None})
            else:
                marks.append({"kind": "show", "trakt": t["trakt"], "season": f["season"], "episode": f["episode"]})
        return marks

    def trakt_refresh(self):
        """Link new shows / movies on this PC (when Trakt has exactly one with that name [and year]), send what
        was watched here and not sent yet, then read the shows in progress (most recent 25, next episode) and
        the movies watched, with their pictures."""
        if not self.trakt_signed_in:
            return
        if self.trakt_state == "syncing":   # never two at once: both would send the same marks (a 2nd play)
            self._trakt_again = True
            return
        self._trakt_again = False
        api, pending = self._trakt(), list(self.trakt_pending)
        cands, tmap = self._trakt_link_candidates(), dict(self.trakt_map)
        watched, have_pics = self._watched_non_anime(), set(self.trakt_images)
        sent_before = set(self.trakt_sent)
        self.trakt_state = "syncing"

        def mark_id(m):
            return f"{m['kind']}:{m['trakt']}:{m.get('season')}:{m.get('episode')}"

        def work():
            links, tried = {}, []
            for c in cands:
                try:
                    found = api.search(c["title"], c["kind"])
                except Exception as e:  # noqa: BLE001 - linking is extra: what was watched still goes
                    log.info("Trakt: automatic link stopped: %s", e)
                    break
                if c.get("netflix"):   # anime belongs on AniList: a Trakt show tagged "anime" isn't linked
                    found = [r for r in found if "anime" not in [g.lower() for g in r.get("genres") or []]]
                same = [r for r in found if _norm(r.get("title")) == _norm(c["title"])
                        and (not c["year"] or not r.get("year") or abs(r["year"] - c["year"]) <= (0 if c["kind"] == "movie" else 1))]
                if c["kind"] == "movie" and c["year"]:
                    same = [r for r in same if r.get("year") == c["year"]]
                if len(same) == 1 and same[0]["ids"].get("trakt"):
                    r = same[0]
                    links[c["key"]] = {"kind": c["kind"], "trakt": r["ids"]["trakt"], "imdb": r["ids"].get("imdb"),
                                       "title": r.get("title"), "auto": True}
                else:
                    tried.append(c["key"])
            marks = []
            for m in pending + self._trakt_backfill(watched, {**tmap, **links}):
                if mark_id(m) not in sent_before and all(mark_id(m) != mark_id(x) for x in marks):
                    marks.append(m)
            sent = []
            if hasattr(api, "add_history"):   # in batches: hundreds of Netflix episodes = a few requests
                for k in range(0, len(marks), 200):
                    api.add_history(marks[k:k + 200])
                    sent += marks[k:k + 200]
            else:
                for mark in marks:
                    if mark["kind"] == "movie":
                        api.mark_movie(mark["trakt"])
                    else:
                        api.mark_episode(mark["trakt"], mark["season"], mark["episode"])
                    sent.append(mark)
            shows = sorted(api.watched_shows(), key=lambda w: w.get("last_watched_at") or "", reverse=True)[:25]
            out = []
            for w in shows:
                sh = w.get("show") or {}
                ids = sh.get("ids") or {}
                prog = api.show_progress(ids["trakt"]) if ids.get("trakt") else {}
                nxt = prog.get("next_episode") or {}
                out.append({"trakt": ids.get("trakt"), "imdb": ids.get("imdb"), "slug": ids.get("slug"),
                            "title": sh.get("title"), "year": sh.get("year"), "status": sh.get("status"),
                            "aired": prog.get("aired"), "completed": prog.get("completed"),
                            "next": {"season": nxt.get("season"), "number": nxt.get("number"),
                                     "title": nxt.get("title")} if nxt else None,
                            "last_watched_at": w.get("last_watched_at")})
            try:
                mv = sorted(api.watched_movies(), key=lambda w: w.get("last_watched_at") or "", reverse=True)[:60]
            except trakt_api.TraktAuthExpired:
                raise
            except Exception as e:  # noqa: BLE001 - the movies list is extra
                log.info("Trakt: watched movies not read: %s", e)
                mv = []
            movies = [{"trakt": (w.get("movie") or {}).get("ids", {}).get("trakt"),
                       "slug": (w.get("movie") or {}).get("ids", {}).get("slug"),
                       "imdb": (w.get("movie") or {}).get("ids", {}).get("imdb"),
                       "title": (w.get("movie") or {}).get("title"), "year": (w.get("movie") or {}).get("year"),
                       "last_watched_at": w.get("last_watched_at"), "plays": w.get("plays")} for w in mv]
            # pictures: everything linked or watched, fetched once
            want = {(v["kind"], v["trakt"]) for v in {**tmap, **links}.values() if v.get("trakt")}
            want |= {("show", s["trakt"]) for s in out if s.get("trakt")}
            want |= {("movie", m["trakt"]) for m in movies if m.get("trakt")}
            pics = {}
            for kind, tid in want:
                if f"{kind}:{tid}" in have_pics:
                    continue
                try:
                    pics[f"{kind}:{tid}"] = api.images(kind, tid)
                except Exception as e:  # noqa: BLE001 - pictures are extra
                    log.info("Trakt: pictures not read: %s", e)
                    break
            return links, tried, sent, out, movies, pics

        def finished(result, err):
            try:
                _finished(result, err)
            finally:
                if self.trakt_state != "syncing" and getattr(self, "_trakt_again", False):
                    self.trakt_refresh()   # asked for while this one ran: now, with what it sent recorded

        def _finished(result, err):
            if isinstance(err, trakt_api.TraktAuthExpired):
                self.trakt_state = "idle"
                self.trakt_sign_out(str(err))
                return
            if err:
                self.trakt_state, self.trakt_error = "error", str(err)
                log.warning("Trakt sync: %s", err)
            else:
                links, tried, sent, shows, movies, pics = result
                for k, v in links.items():
                    self.trakt_map.setdefault(k, v)
                    log.info("Trakt: '%s' linked to %s '%s' (only match)", k, v["kind"], v["title"])
                    u = self.unmatched.get(k)
                    if u and u.get("source") == "netflix":
                        self.unmatched.pop(k, None)
                if links and self.on_trakt_linked:
                    self.on_trakt_linked()   # Netflix episodes of shows linked just now: sent at once
                now = time.time()
                for k in tried:
                    self.trakt_tried[k] = now
                self.trakt_pending = [m for m in self.trakt_pending if m not in sent]
                self.trakt_sent = list(dict.fromkeys(self.trakt_sent + [mark_id(m) for m in sent]))[-5000:]
                if sent:
                    log.info("Trakt: %d watched item(s) sent", len(sent))
                    self.listener.library_message(f"Sent {len(sent)} watched item(s) to Trakt")
                self.trakt_shows, self.trakt_movies = shows, movies
                self.trakt_images.update(pics)
                self.trakt_state, self.trakt_error = "idle", ""
            self.save()
            self.listener.library_changed()
        self._run(work, finished)

    def match_trakt(self, series: str, season: int | None, item: dict):
        """The user picked the Trakt show/movie for a page title. Waiting episodes are marked."""
        key = show_key(series, season) if item["kind"] == "show" else "movie|" + series.lower().strip()
        self.trakt_map[key] = {"kind": item["kind"], "trakt": item["ids"].get("trakt"),
                               "imdb": item["ids"].get("imdb"), "title": item.get("title")}
        u = self.unmatched.pop(key, None)
        self.save()
        if u:
            if item["kind"] == "movie":
                self._trakt_mark(key, None, None, item.get("title") or series, log_watch=False)
            else:
                for ep in sorted(u.get("episodes") or []):
                    self._trakt_mark(key, season or 1, ep, f"{series} S{season or 1:02d}E{ep:02d}", log_watch=False)
        self.listener.library_changed()
        self.trakt_refresh()   # what was already watched on this PC goes to Trakt now (each only once)

    def _trakt_mark(self, key: str, season, episode, label: str, source: str = "", log_watch: bool = True) -> str:
        t = self.trakt_map[key]
        if log_watch:
            self.watch_log.add(t["kind"], t.get("title") or label, season, episode, source, ref=t.get("trakt"))
        mark = {"kind": t["kind"], "trakt": t["trakt"], "season": season, "episode": episode}

        def as_history():
            if mark not in self.trakt_pending:
                self.trakt_pending.append(mark)
            self.save()
            if self.trakt_signed_in:
                self.trakt_refresh()  # sends it now
        if not (self.scrobbler and self.scrobbler.claim(mark, as_history)):
            as_history()
        what = t.get("title") or label
        return (f"Marked {what} S{season:02d}E{episode:02d} as watched on Trakt" if t["kind"] == "show"
                else f"Marked {what} as watched on Trakt")

    # ------------------------------------------------------------------ videos on this PC
    def set_folders(self, folders: list[str]):
        self.local_folders = list(dict.fromkeys(folders))
        self.save()
        self.rescan()

    def rescan(self):
        if self._scanning:
            return
        self._scanning = True
        folders = list(self.local_folders)

        def done(files, err):
            self._scanning = False
            if err:
                log.warning("library scan failed: %s", err)
                return
            self.local_files = files
            self.auto_link_local()
            self.save()
            self.listener.library_changed()
        self._run(lambda: local_library.scan(folders), done)

    def auto_link_local(self) -> list[str]:
        """Link shows on this PC to AniList without asking, when it is clear which show it is:
        1. another file of the same show/season was downloaded from an aniplus page (exact AniList id);
        2. the Hebrew name is one aniplus used for a page the app has read (exact AniList id);
        3. the (English) name fits exactly one franchise on the list, and that franchise has that season.
        Episodes already watched here are sent for 1 and 2 (sure), not for 3 (a name guess)."""
        linked = []
        # (normalised series, season) -> AniList id, from aniplus pages seen with the extension. Kept in
        # library.json (`urls`), so it still works after the Downloads list is cleared.
        known = {}
        for key, eps in self.urls.items():
            series, _, season = key.rpartition("|")
            for url in eps.values():
                m = aniplus.EPISODE_URL.match(url or "")
                ex = self.episode_ids.get(m.group(1)) if m else None
                if ex and series and season.isdigit():
                    known[(_norm(series), int(season))] = int(ex[0])
                    break
        keys = {}
        for f in self.local_files:
            if f.get("series") and f.get("episode") is not None:
                keys.setdefault(show_key(f["series"], f["season"]), (f["series"], f["season"], []))[2].append(f)
        for key, (series, season, files) in keys.items():
            if key in self.map or key in self.trakt_map:
                continue
            mid, sure = None, True
            ids = {self.file_episode(f["path"])[0] for f in files if self.file_episode(f["path"])}
            if len(ids) == 1:
                mid = ids.pop()
            elif (_norm(series), season) in known:
                mid = known[(_norm(series), season)]
            else:
                mid, sure = self._franchise_match(series, season), False
            if not mid:
                continue
            self.map[key] = mid
            linked.append(series)
            log.info("on this PC: '%s' season %s linked to AniList %s (%s)", series, season, mid,
                     "sure" if sure else "by name")
            if sure:
                self.send_local_watched(series, season)
        if linked:
            self.save()
        return linked

    def _franchise_match(self, series: str, season: int) -> int | None:
        """The season of the one franchise on the list whose names fit `series` (None if not exactly one)."""
        guesses = [g for g in [_norm(series)] + [_norm(x) for x in titles_he.english_guesses(series)] if len(g) >= 4]
        if not guesses:
            return None
        fits = []
        for g in self.groups():
            names = set()
            for it in g["items"]:
                m = (self.entries.get(it["id"]) or {}).get("media") or {}
                for t in list((it.get("title") or {}).values()) + list((m.get("title") or {}).values()) +                         list(m.get("synonyms") or []):
                    if t:
                        names.add(_norm(t))
            if any(n == gs or n.startswith(gs + " ") for gs in guesses for n in names):
                fits.append(g)
        if len(fits) != 1:
            return None
        line = self.season_line(fits[0]["items"][0]["id"])
        part = next((i for i in line if i.get("season") == season), None)
        return part["id"] if part else None

    def resolve_name(self, name: str, extra: list[dict] = ()) -> str | None:
        """Full path of a file name seen in a player's window title (library folders, downloads)."""
        for f in self.local_files:
            if f["name"] == name or Path(f["name"]).stem == name:
                return f["path"]
        for it in extra:
            out = (it.get("job") or {}).get("output")
            if out and (Path(out).name == name or Path(out).stem == name):
                return out
        return None

    def progress_of(self, path: str) -> dict:
        """{pos, dur, watched} for a file, combining the built-in player and other players."""
        path = ppath(path)
        p = dict(self.local_progress.get(path) or {})
        if self.resume.get(path, 0) > p.get("pos", 0):
            p["pos"] = self.resume[path]
        return p

    def local_watched(self, path: str, duration: float, player: str) -> str:
        """A file on this PC was watched (any player): remember it and update AniList / Trakt."""
        path = ppath(path)
        p = self.local_progress.setdefault(path, {})
        if p.get("watched"):
            return ""
        p.update(watched=True, pos=duration or p.get("pos", 0), dur=duration, updated=time.time(), player=player)
        self.resume.pop(path, None)
        self.save()
        info = local_library.parse_release(Path(path).name)
        exact = self.file_episode(path)
        if exact:
            msg = self._mark(exact[0], exact[1], Path(path).stem, source=player)
        else:
            msg = self._watched_by_title(Path(path).as_uri(), info["title"], duration or 0, source=player)
        self.listener.library_changed()
        return msg or f"Watched {info['title']} ({player})"

    def local_mark(self, path: str, watched: bool) -> str:
        """The user marked a file on this PC watched / unwatched by hand. Watched also goes to AniList /
        Trakt when the show is linked; unwatched takes AniList back one episode if it was the last one counted."""
        path = ppath(path)
        if watched:
            dur = (self.local_progress.get(path) or {}).get("dur") or 0
            return self.local_watched(path, dur, "marked by you")
        p = self.local_progress.setdefault(path, {})
        p.update(watched=False, pos=0, updated=time.time())
        self.resume.pop(path, None)
        msg = ""
        t = self.file_target(path)
        if t:   # counted on AniList: take it back if it is the last one counted
            mid, ep = t
            e = self.entries.get(mid) or {}
            name = title_of(e.get("media") or self.media_for(mid)) or f"#{mid}"
            if (e.get("progress") or 0) == ep:
                self.set_progress(mid, ep - 1, None, e.get("media"))
                msg = f"{name}: back to episode {ep - 1} on AniList"
            elif (e.get("progress") or 0) > ep:
                msg = (f"{name} is at episode {e['progress']} on AniList - unchanged (use Set progress… "
                       "to go back further)")
        self.save()
        self.listener.library_changed()
        return msg

    def send_local_watched(self, series: str, season) -> int:
        """After a show on this PC is linked: send the episodes already watched here to AniList / Trakt."""
        key = show_key(series, season)
        done = sorted((f for f in self.local_files if f.get("series") and show_key(f["series"], f["season"]) == key
                       and (self.local_progress.get(f["path"]) or {}).get("watched")), key=lambda f: f["episode"])
        for f in done:
            self._watched_by_title(Path(f["path"]).as_uri(), f["title"])
        return len(done)

    def linked_to(self, series: str, season) -> str:
        """Where a show's watched episodes go: "AniList: <title>", "Trakt: <title>" or "" (not linked)."""
        key = show_key(series, season)
        tk = self.trakt_key_for(series, season)
        if tk:
            return "Trakt: " + (self.trakt_map[tk].get("title") or series)
        mid = self.map.get(key)
        if mid:
            return "AniList: " + (title_of((self.entries.get(mid) or {}).get("media") or {}) or f"#{mid}")
        return ""

    def local_progress_event(self, path: str, pos: float, duration: float, player: str):
        path = ppath(path)
        p = self.local_progress.setdefault(path, {})
        if p.get("watched") and pos < (duration or 1) * 0.5:
            p["watched"] = False  # watching it again
        p.update(pos=pos, dur=duration, updated=time.time(), player=player)

    def vlc_start(self, recent: dict) -> dict:
        """What the player watcher starts from: VLC's stop positions handled before. Without them every app start
        took VLC's whole recent list for new watching, and finished movies became "not watched" again. The first
        time: nothing in the list is new, and the files that happened to are put right."""
        if self.vlc_seen is None:
            n = self._undo_vlc_replay(recent)
            self.vlc_seen = {name: pos for name, (_, pos) in recent.items()}
            self.save()
            if n:
                log.info("%d watched files were 'not watched' again because of VLC's old list: restored", n)
        return dict(self.vlc_seen)

    def vlc_handled(self, seen: dict):
        if seen != self.vlc_seen:
            self.vlc_seen = dict(seen)
            self.save()                # together with the progress just noted

    def _undo_vlc_replay(self, recent: dict) -> int:
        """Only a file standing exactly at VLC's old spot AND in the watch log as watched on this PC / the phone
        (a Netflix watch may be someone else's)."""
        done = set()
        for e in self.watch_log.events():
            if e.get("source") != "Netflix":
                done.add((str(e.get("title") or "").casefold(), e.get("s"), e.get("e")))
        n = 0
        for path, pos in recent.values():
            path = ppath(path)
            p = self.local_progress.get(path)
            if not p or p.get("watched") or not pos or abs((p.get("pos") or 0) - pos) > 1:
                continue
            info = local_library.parse_release(Path(path).name)
            key = ((info["series"], info["season"], info["episode"]) if info["series"] else (info["title"], None, None))
            if (key[0].casefold(), key[1], key[2]) in done:
                p["watched"] = True
                self.resume.pop(path, None)
                n += 1
        return n

    def continue_watching(self) -> list[str]:
        """Files started but not finished, most recent first."""
        rows = []
        for path, p in self.local_progress.items():
            dur = p.get("dur") or 0
            pos = self.progress_of(path).get("pos", 0)
            if not p.get("watched") and dur and 60 < pos < dur * 0.9 and os.path.exists(path):
                rows.append((p.get("updated", 0), path))
        for path, pos in self.resume.items():
            if path not in self.local_progress and os.path.exists(path):
                rows.append((0, path))
        return [p for _, p in sorted(rows, reverse=True)]

    def imdb_for(self, series: str, season) -> str | None:
        """IMDb id of a show/movie matched to Trakt (for intro times and subtitles)."""
        tk = self.trakt_key_for(series, season)
        t = (self.trakt_map.get(tk) if tk else None) or self.trakt_map.get("movie|" + (series or "").lower().strip())
        return (t or {}).get("imdb")

    def _watched_movie(self, page_url: str, title: str, duration: float, source: str = "") -> str:
        """A long video without an episode number (40+ min, not YouTube) - probably a movie: Trakt."""
        host = (page_url or "").lower()
        if (title or "").strip().lower() in ("netflix", ""):
            return ""  # Netflix title not readable (player controls never shown)
        if not title or duration < 40 * 60 or "youtube." in host or "youtu.be" in host:
            return ""
        key = "movie|" + title.lower().strip()
        if key in self.trakt_map:
            return self._trakt_mark(key, None, None, title, source=source)
        self.watch_log.add("movie", title, source=source)
        if not self.trakt_signed_in:
            return ""
        u = self.unmatched.setdefault(key, {"series": title, "season": None, "episodes": [], "kind": "movie"})
        self.save()
        self.listener.library_changed()
        return f"Watched '{title}' - open Library to match it to a Trakt movie once"

    def watch_link(self, media_id: int, episode: int, done, _retry: bool = True):
        """done(url, message): the exact aniplus page for an episode. Re-reads the show page when the
        episode isn't known yet (new weekly episode). Unknown shows open the aniplus search.
        One Piece: onepiece-nakama.com's page, worked out from the number (no page read)."""
        if nakama.handles(media_id):
            done(nakama.page_url(episode), "")
            return
        sh = self.shows.get(str(media_id))
        if not sh and self.relink_shows():
            self.save()
            sh = self.shows.get(str(media_id))
        guess = None if sh else self._aniplus_guess(media_id)
        if guess:  # another season of this series was opened: its page names this season's aniplus page
            def learned_guess(_info):
                rec = self.aniplus.get(str(guess)) or {}
                if rec and not rec.get("media_id"):
                    rec["media_id"] = media_id  # the franchise's season numbers say it is this entry
                    self._link(rec)
                    self.save()
                if str(media_id) in self.shows:
                    self.watch_link(media_id, episode, done, False)
                else:
                    done(self.episode_url(media_id, episode), "Opened the aniplus search.")
            self.learn_url(f"{aniplus.BASE}/anime/{guess}", learned_guess)
            return
        sib = None if sh or not _retry else self._linked_sibling(media_id)
        if sib:  # a new season: read the series again (its season list now has it), then try again
            self.learn_url(f"{aniplus.BASE}/anime/{sib}",
                           lambda _info: self.watch_link(media_id, episode, done, False))
            return
        if not sh:
            done(self.episode_url(media_id, episode),
                 "Opened the aniplus search - open the show once, and Watch next goes straight to the "
                 "right episode from then on (all seasons).")
            return
        url = sh["episodes"].get(str(episode))
        if url and time.time() - sh.get("fetched", 0) < 7 * 86400:
            done(url, "")
            return
        show_url = f"{aniplus.BASE}/anime/{sh['anime_id']}"

        def learned(_info):
            fresh = self.shows.get(str(media_id), {}).get("episodes", {}).get(str(episode))
            if fresh:
                done(fresh, "")
            else:
                done(show_url, f"Episode {episode} isn't on aniplus yet - opened the show page.")
        self.learn_url(show_url, learned)

    def _linked_sibling(self, media_id: int) -> int | None:
        """aniplus anime id of another season of media_id's franchise that is already linked."""
        ids = {i["id"] for i in self.season_line(media_id)}
        recs = [r for r in self.aniplus.values() if r.get("media_id") in ids and r.get("media_id") != media_id]
        return int(max(recs, key=lambda r: r.get("fetched", 0))["anime_id"]) if recs else None

    def _aniplus_guess(self, media_id: int) -> int | None:
        """aniplus anime id for an AniList entry whose aniplus page wasn't read yet, taken from the season
        list of another season of the same franchise that was read."""
        groups = self.groups()
        season = self._season_numbers(groups).get(media_id)
        group = next((g for g in groups if media_id in [i["id"] for i in g["items"] + g["missing"]]), None)
        if not season or not group:
            return None
        ids = {i["id"] for i in group["items"] + group["missing"]}
        for rec in self.aniplus.values():
            other = rec.get("seasons", {}).get(str(season))
            if rec.get("media_id") in ids and other and not (self.aniplus.get(str(other)) or {}).get("media_id"):
                return int(other)
        return None

    def _mark(self, media_id: int, episode: int, label: str, source: str = "", log_watch: bool = True) -> str:
        e = self.entries.get(media_id)
        if log_watch:    # (also a re-watch AniList already counts)
            name = title_of(((e or {}).get("media")) or self.media_for(media_id) or {}) or label
            self.watch_log.add("anime", name, None, episode, source, ref=media_id)
        current = (e or {}).get("progress") or 0
        if e is not None and episode <= current:
            return ""  # already counted
        total = ((e or {}).get("media") or {}).get("episodes") or (self.franchise.get(str(media_id)) or {}).get(
            "episodes")
        if total and episode > total:   # never "finish" a season from a number it doesn't have
            name = title_of(((e or {}).get("media")) or self.media_for(media_id)) or label
            log.warning("not marked: %s episode %s, but %s has %s episodes", label, episode, name, total)
            return f"Watched {label} - but {name} has only {total} episodes, so nothing was marked"
        media = (e or {}).get("media")
        if e is None:   # a show not on the list yet: never use a file name as its title
            name = re.sub(r"\s*(?:S\d+\s*E\d+|עונה|פרק|episode|ep\.?)\b.*$", "", label or "", flags=re.I).strip(" -_.")
            media = self.media_for(media_id) if str(media_id) in self.franchise else \
                {"id": media_id, "title": {"english": name or label}, "episodes": None}
        self.set_progress(media_id, episode, None, media)
        name = title_of((self.entries.get(media_id) or {}).get("media") or {}) or label
        msg = f"Marked {name} episode {episode} as watched"
        if (self.entries.get(media_id) or {}).get("status") == "COMPLETED":
            msg += "." + self._advance(media_id)
        return msg

    def match(self, series: str, season: int, media: dict):
        """The user picked the AniList entry for an aniplus show + season."""
        key = show_key(series, season)
        mid = media["id"]
        self.map[key] = mid
        if mid not in self.entries:
            self.entries[mid] = {"id": None, "mediaId": mid, "status": None, "progress": 0, "media": media}
        u = self.unmatched.pop(key, None)
        self.save()
        if u and u.get("episodes"):
            self._mark(mid, max(u["episodes"]), f"{series} S{season:02d}", log_watch=False)
        self.listener.library_changed()

    def suggestions(self, series: str, season: int) -> list[dict]:
        """Likely AniList entries from the user's own list, best first."""
        guesses = titles_he.english_guesses(series) + [series.lower()]
        scored = []
        for e in self.entries.values():
            m = e.get("media") or {}
            names = [x.lower() for x in [title_of(m), (m.get("title") or {}).get("romaji") or "",
                                         *(m.get("synonyms") or [])] if x]
            hit = any(g and any(g in n for n in names) for g in guesses)
            if not hit:
                continue
            score = 10 + _season_score(names, season)
            score += {"CURRENT": 3, "PLANNING": 2, "PAUSED": 2}.get(e.get("status"), 0)
            scored.append((score, m))
        scored.sort(key=lambda x: -x[0])
        return [m for _, m in scored]

    def _auto_match(self, series: str, season: int) -> int | None:
        """Match without asking when exactly one entry on the user's list fits name and season."""
        guesses = titles_he.english_guesses(series) or ([series.lower()] if series and not _hebrew(series) else [])
        if not guesses:   # (an English name - Netflix - is its own guess)
            return None
        fits = []
        for e in self.entries.values():
            m = e.get("media") or {}
            names = [x.lower() for x in [title_of(m), (m.get("title") or {}).get("romaji") or "",
                                         *(m.get("synonyms") or [])] if x]
            if any(g in n for g in guesses for n in names) and _season_score(names, season) >= 5 \
                    and (m.get("format") in (None, "TV", "TV_SHORT", "ONA")):
                fits.append(m)
        if len(fits) != 1:
            import id_map   # another season of it is known by this very name: the franchise says which entry
            nxt = id_map.next_season(self, series, season)
            if nxt:
                self.map[show_key(series, season)] = nxt
                self.save()
            return nxt
        self.map[show_key(series, season)] = fits[0]["id"]
        self.save()
        return fits[0]["id"]

    def _auto_match_all(self):
        for key, u in list(self.unmatched.items()):
            mid = self._auto_match(u["series"], u["season"])
            if mid:
                self.unmatched.pop(key, None)
                self._mark(mid, max(u["episodes"] or [0]), u["series"], log_watch=False)

    # ------------------------------------------------------------------ what to show
    def keys_for(self, media_id: int) -> list[str]:
        return [k for k, v in self.map.items() if v == media_id]

    def episode_url(self, media_id: int, episode: int) -> str:
        """The aniplus page for an episode: known exactly, worked out from a nearby known episode
        (aniplus numbers a season's episodes one after another), or an aniplus search.
        One Piece: its page on onepiece-nakama.com (where it is downloaded from, not aniplus)."""
        if nakama.handles(media_id):
            return nakama.page_url(episode)
        for key in self.keys_for(media_id):
            eps = {int(k): v for k, v in self.urls.get(key, {}).items()}
            if episode in eps:
                return eps[episode]
            if eps:
                near = min(eps, key=lambda k: abs(k - episode))
                m = ANIPLUS_EPISODE.match(eps[near])
                if m:
                    return f"https://aniplus.co/episode/{int(m.group(1)) + episode - near}"
        m = (self.entries.get(media_id) or {}).get("media") or {}
        return "https://aniplus.co/animePage?q=" + quote(search_name(m))

    def downloaded(self, items: list[dict]) -> dict[int, dict[int, str]]:
        """media id -> {episode: file} for finished downloads that belong to matched shows."""
        out: dict[int, dict[int, str]] = {}
        for it in items:
            out_path = (it.get("job") or {}).get("output")
            if it.get("job_state") != "done" or not out_path:
                continue
            m = aniplus.EPISODE_URL.match(it.get("pageUrl") or "")
            known = self.episode_ids.get(m.group(1)) if m else None
            op = nakama.episode_of(it.get("pageUrl"))
            if op:
                known = [nakama.ANILIST_ID, op]   # One Piece from onepiece-nakama.com: exact too
            if known:
                mid, ep = int(known[0]), int(known[1])
            else:
                p = naming.parse_title(it.get("pageTitle") or "", it.get("pageUrl") or "")
                mid = self.map.get(show_key(p["series"], p["season"])) if p["series"] else None
                ep = p["episode"]
            if mid and ep is not None and Path(out_path).exists():
                out.setdefault(mid, {})[ep] = out_path
                if known and self.file_ids.get(_fkey(out_path)) != [mid, ep]:
                    self.file_ids[_fkey(out_path)] = [mid, ep]   # exact: from the aniplus page, not the name
        for mid, eps in self.local_episodes().items():   # + video folders on this PC (Downloads may be cleared)
            for ep, path in eps.items():
                out.setdefault(mid, {}).setdefault(ep, path)
        return out

    def file_target(self, path: str, series=None, season=None, episode=None) -> tuple[int, int] | None:
        """(AniList id, episode) of a video file: exact for aniplus downloads, else by its linked show name
        (split seasons counted on: S04E14 -> Part 2 episode 2)."""
        ex = self.file_episode(path)
        if ex:
            return ex
        if series is None:
            info = local_library.parse_release(Path(path).name)
            series, season, episode = info.get("series"), info.get("season"), info.get("episode")
        mid = self.map.get(show_key(series, season)) if series and episode is not None else None
        return self.in_season(mid, episode) if mid else None

    def local_episodes(self) -> dict[int, dict[int, str]]:
        """media id -> {episode: file} for videos in the folders on this PC that belong to linked shows."""
        out: dict[int, dict[int, str]] = {}
        for f in self.local_files:
            if f.get("episode") is None or not f.get("series"):
                continue
            t = self.file_target(f["path"], f["series"], f["season"], f["episode"])
            if t and os.path.exists(f["path"]):
                out.setdefault(t[0], {}).setdefault(t[1], f["path"])
        return out

    def set_auto(self, media_id: int, on: bool):
        """Auto-download new episodes of this show (auto_download.py)."""
        (self.auto_shows.add if on else self.auto_shows.discard)(int(media_id))
        self.save()
        self.listener.library_changed()

    def file_episode(self, path: str) -> tuple[int, int] | None:
        """(AniList id, episode) of a file downloaded from an aniplus episode page - whatever its name."""
        v = self.file_ids.get(_fkey(path))
        return (int(v[0]), int(v[1])) if v else None

    def exact_numbers(self, page_url: str) -> dict | None:
        """{"season", "episode"} for an aniplus episode page linked to AniList, numbered the usual way:
        season from the franchise, episodes of a split season counted on (Part 2 episode 2 -> E14)."""
        if page_url in self._exact_cache:
            return self._exact_cache[page_url]
        m = aniplus.EPISODE_URL.match(page_url or "")
        known = self.episode_ids.get(m.group(1)) if m else None
        out = None
        if known and str(known[0]) in self.franchise:
            mid, ep = int(known[0]), int(known[1])
            line = self.season_line(mid)
            me = next((i for i in line if i["id"] == mid), None)
            if me and me.get("season"):
                before = [i for i in line if i.get("season") == me["season"] and i["order"] < me["order"]]
                if all(i.get("episodes") for i in before):
                    out = {"season": me["season"], "episode": ep + sum(i["episodes"] for i in before)}
        if known:   # unknown pages may be learned later: only remember answers for known ones
            self._exact_cache[page_url] = out
        return out


def ppath(path: str) -> str:
    """One spelling per file for positions/progress: 'C:/Users/x\\Videos\\a.mkv' (folder scan) and
    'c:\\Users\\x\\Videos\\a.mkv' (downloads) are the same file -> 'C:\\Users\\x\\Videos\\a.mkv'."""
    if not path:
        return path
    p = os.path.normpath(path)
    return p[0].upper() + p[1:] if len(p) > 1 and p[1] == ":" else p


def _merge_paths(progress: dict, resume: dict) -> tuple[dict, dict]:
    """Old library.json files keep one file under several spellings: merge them (the newest stop wins)."""
    prog: dict = {}
    for k, v in progress.items():
        n = ppath(k)
        old = prog.get(n)
        if old is None or (v.get("updated") or 0) >= (old.get("updated") or 0):
            merged = dict(v)
            if old and old.get("watched") and not v.get("watched") and (v.get("updated") or 0) == (old.get("updated") or 0):
                merged["watched"] = True
            prog[n] = merged
    res: dict = {}
    newest: dict = {}
    for k, v in resume.items():
        n = ppath(k)
        t = (progress.get(k) or {}).get("updated") or 0
        if n not in res or t > newest[n] or (t == newest[n] and v > res[n]):
            res[n], newest[n] = v, t
    return prog, res


def _fkey(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _when_text(sec: float) -> str:
    if sec < 3600:
        return f"in {max(1, int(sec // 60))} min"
    if sec < 86400:
        return f"in {int(sec // 3600)} h"
    return f"in {int(round(sec / 86400))} days" if sec < 14 * 86400 else \
        "on " + time.strftime("%d/%m/%Y", time.localtime(time.time() + sec))


def _hebrew(s: str) -> bool:
    return any("֐" <= ch <= "׿" for ch in s or "")


def _norm(s) -> str:
    """Lower case, punctuation as spaces: "Slime Datta Ken: 4th Season" -> "slime datta ken 4th season"."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", (s or "").lower())).strip()


def _season_score(names: list[str], season: int) -> int:
    """How well entry names fit a season number (5+ = fits)."""
    text = " ".join(names)
    nums = {int(x) for x in re.findall(r"(?:season|s)\s*(\d+)", text)}
    nums |= {int(x) for x in re.findall(r"(\d+)(?:st|nd|rd|th)\s+season", text)}
    roman = {"ii": 2, "iii": 3, "iv": 4, "v": 5}
    nums |= {v for k, v in roman.items() if re.search(rf"\b{k}\b", text)}
    if season in nums:
        return 6
    if season == 1 and not nums and "part" not in text and "final" not in text:
        return 5
    return 0


_SEASON_WORDS = re.compile(r"(?i)\b(\d+(st|nd|rd|th)\s+season|season\s*\d+|part\s*\d+(\s*&\s*\d+)?|"
                           r"cour\s*\d+|final\s+season|the\s+movie|movie|ova|ona|special|"
                           r"(ii|iii|iv|v|vi)|\d+)\b")


def search_name(media: dict) -> str:
    """Short base name that aniplus's search finds: "Jujutsu Kaisen: Shimetsu Kaiyuu - Zenpen" -> "Jujutsu
    Kaisen". aniplus lists shows under the romaji name, so that is tried first; the search page then
    shows every season of the series."""
    t = media.get("title") or {}
    for name in (t.get("romaji"), t.get("english")):
        if not name:
            continue
        # aniplus search ignores case but fails on punctuation ("Dr. Stone" finds nothing, "Stone" finds all),
        # so use the first punctuation-free part that is long enough
        for part in re.split(r"[:,?!.()\[\]]| - | – ", name):
            base = _SEASON_WORDS.sub(" ", part)
            base = re.sub(r"\s+", " ", base).strip(" -–&")
            if len(base) >= 4:
                return base
    return title_of(media)
