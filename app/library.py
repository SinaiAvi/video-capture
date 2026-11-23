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
import franchise
import naming
import titles_he
import trakt as trakt_api
import local_library
from anilist import AniList, AniListError, AuthExpired, TokenStore, title_of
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
        d = self._read()
        self.map: dict[str, int] = d.get("map", {})                     # show key -> AniList media id
        self.urls: dict[str, dict[str, str]] = d.get("urls", {})        # show key -> {episode: aniplus url}
        self.unmatched: dict[str, dict] = d.get("unmatched", {})        # show key -> {series, season, episodes, ...}
        self.pending: dict[str, dict] = d.get("pending", {})            # media id -> {status, progress}
        self.resume: dict[str, float] = d.get("resume", {})             # file path -> seconds
        # AniList media id -> aniplus show: {anime_id, season, episodes: {n: url}, seasons, fetched}
        self.shows: dict[str, dict] = d.get("shows", {})
        self.episode_ids: dict[str, list] = d.get("episode_ids", {})    # aniplus episode id -> [media id, ep]
        self._learning: set = set()
        # Trakt (TV & movies that aren't anime)
        self.trakt_client_id = trakt_client_id
        self.trakt_factory = trakt_factory
        self.trakt_tokens = trakt_api.TraktTokens(data_dir / "trakt_account.json")
        tl = self.trakt_tokens.load()
        self.trakt_token, self.trakt_user = tl if tl else (None, None)
        self.trakt_map: dict[str, dict] = d.get("trakt_map", {})      # show key -> {kind, trakt, imdb, title}
        self.trakt_pending: list = d.get("trakt_pending", [])          # marks not sent yet
        self.trakt_shows: list = d.get("trakt_shows", [])              # shows in progress (for the Library)
        self.trakt_state, self.trakt_error = "idle", ""
        # videos on this PC (library folders) and how far each file was watched (any player)
        self.local_folders: list = d.get("local_folders", [])
        self.local_files: list = d.get("local_files", [])
        self.local_progress: dict = d.get("local_progress", {})       # path -> {pos, dur, watched, updated, player}
        self._scanning = False
        self.franchise: dict[str, dict] = d.get("franchise", {})       # AniList relation graph cache
        self._franchise_busy = False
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
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self):
        data = {"map": self.map, "urls": self.urls, "unmatched": self.unmatched, "pending": self.pending,
                "resume": self.resume, "shows": self.shows, "episode_ids": self.episode_ids,
                "franchise": self.franchise, "trakt_map": self.trakt_map, "trakt_pending": self.trakt_pending,
                "trakt_shows": self.trakt_shows, "local_folders": self.local_folders,
                "local_files": self.local_files, "local_progress": self.local_progress, "entries": {str(k): v for k, v in self.entries.items()},
                "last_sync": self.last_sync}
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)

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
                if int(mid) in fresh:
                    fresh[int(mid)].update(status=p["status"], progress=p["progress"])
            self.entries = fresh
            self.state, self.error = "idle", ""
            self.last_sync = time.time()
            self._auto_match_all()
            self.save()
            self.listener.library_changed()
            self.refresh_franchises()
        self._run(work, done)

    # ------------------------------------------------------------------ franchises (seasons, movies, sequels)
    def refresh_franchises(self, force: bool = False):
        """Read AniList's relation graph for the list (only what is missing or older than a week)."""
        if self._franchise_busy or not self.entries:
            return
        ids = list(self.entries)
        cache = {k: dict(v) for k, v in self.franchise.items()}
        if force:
            for v in cache.values():
                v["fetched"] = 0
        self._franchise_busy = True
        fetch = franchise.fetch_with(self.api_factory(None))

        def done(result, err):
            self._franchise_busy = False
            if err:
                log.warning("franchise refresh failed: %s", err)
                return
            self.franchise = result
            self.save()
            self.listener.library_changed()
        self._run(lambda: franchise.crawl(ids, cache, fetch), done)

    def groups(self) -> list[dict]:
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
        return out

    def media_for(self, media_id: int) -> dict:
        """Media info for an entry that may not be on the list yet (from the relation cache)."""
        e = self.entries.get(media_id)
        if e:
            return e.get("media") or {}
        n = self.franchise.get(str(media_id)) or {}
        return {"id": media_id, "title": n.get("title") or {}, "episodes": n.get("episodes"),
                "format": n.get("format"), "status": n.get("status"),
                "seasonYear": (n.get("startDate") or {}).get("year")}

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
        if url in self._learning and not done:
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
            if err:
                log.warning("aniplus page %s not read: %s", url, err)
                if done:
                    done(None)
                return
            info, shows = result
            for sh in shows:
                self._store_show(sh)
            self.save()
            self.listener.library_changed()
            if done:
                done(info)
        self._run(work, finished)

    def _store_show(self, sh: dict):
        if not sh.get("anilist_id"):
            return
        mid = sh["anilist_id"]
        self.shows[str(mid)] = {"anime_id": sh["anime_id"], "season": sh.get("season"), "name": sh.get("name"),
                                "episodes": {str(k): v for k, v in sh["episodes"].items()},
                                "seasons": {str(k): v for k, v in sh.get("seasons", {}).items()},
                                "fetched": time.time()}
        for n, url in sh["episodes"].items():
            self.episode_ids[url.rsplit("/", 1)[1]] = [mid, n]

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
                return self._mark(int(known[0]), int(known[1]), page_title)

            def done(info):
                if info and info.get("anilist_id") and info.get("episode"):
                    msg = self._mark(info["anilist_id"], info["episode"], info.get("name") or page_title)
                else:
                    msg = self._watched_by_title(page_url, page_title)
                if msg:
                    self.listener.library_message(msg)
            self.learn_url(page_url, done)
            return ""
        return self._watched_by_title(page_url, page_title, duration)

    def _watched_by_title(self, page_url: str, page_title: str, duration: float = 0) -> str:
        p = naming.parse_title(page_title or "", page_url or "")
        if not p["series"] or p["episode"] is None:
            return self._watched_movie(page_url, p["title"], duration)
        key = show_key(p["series"], p["season"])
        label = f"{p['series']} S{p['season']:02d}E{p['episode']:02d}"
        if key in self.trakt_map:  # matched to a Trakt show (not anime)
            return self._trakt_mark(key, p["season"], p["episode"], label)
        mid = self.map.get(key) or self._auto_match(p["series"], p["season"])
        if not mid:
            u = self.unmatched.setdefault(key, {"series": p["series"], "season": p["season"], "episodes": []})
            if p["episode"] not in u["episodes"]:
                u["episodes"].append(p["episode"])
            self.save()
            self.listener.library_changed()
            where = "AniList or Trakt" if self.trakt_signed_in else "AniList"
            return f"Watched {label} - open Library to match it to {where} once"
        return self._mark(mid, p["episode"], label)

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

    def trakt_refresh(self):
        """Send queued marks, then read the shows in progress (most recent 25) with their next episode."""
        if not self.trakt_signed_in:
            return
        api, pending = self._trakt(), list(self.trakt_pending)
        self.trakt_state = "syncing"

        def work():
            sent = []
            for mark in pending:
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
            return sent, out

        def finished(result, err):
            if isinstance(err, trakt_api.TraktAuthExpired):
                self.trakt_sign_out(str(err))
                return
            if err:
                self.trakt_state, self.trakt_error = "error", str(err)
            else:
                sent, shows = result
                self.trakt_pending = [m for m in self.trakt_pending if m not in sent]
                self.trakt_shows = shows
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
                self._trakt_mark(key, None, None, item.get("title") or series)
            else:
                for ep in sorted(u.get("episodes") or []):
                    self._trakt_mark(key, season or 1, ep, f"{series} S{season or 1:02d}E{ep:02d}")
        self.listener.library_changed()

    def _trakt_mark(self, key: str, season, episode, label: str) -> str:
        t = self.trakt_map[key]
        mark = {"kind": t["kind"], "trakt": t["trakt"], "season": season, "episode": episode}
        if mark not in self.trakt_pending:
            self.trakt_pending.append(mark)
        self.save()
        if self.trakt_signed_in:
            self.trakt_refresh()  # sends it now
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
            self.save()
            self.listener.library_changed()
        self._run(lambda: local_library.scan(folders), done)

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
        p = dict(self.local_progress.get(path) or {})
        if self.resume.get(path, 0) > p.get("pos", 0):
            p["pos"] = self.resume[path]
        return p

    def local_watched(self, path: str, duration: float, player: str) -> str:
        """A file on this PC was watched (any player): remember it and update AniList / Trakt."""
        p = self.local_progress.setdefault(path, {})
        if p.get("watched"):
            return ""
        p.update(watched=True, pos=duration or p.get("pos", 0), dur=duration, updated=time.time(), player=player)
        self.resume.pop(path, None)
        self.save()
        info = local_library.parse_release(Path(path).name)
        msg = self._watched_by_title(Path(path).as_uri(), info["title"], duration or 0)
        self.listener.library_changed()
        return msg or f"Watched {info['title']} ({player})"

    def local_progress_event(self, path: str, pos: float, duration: float, player: str):
        p = self.local_progress.setdefault(path, {})
        if p.get("watched") and pos < (duration or 1) * 0.5:
            p["watched"] = False  # watching it again
        p.update(pos=pos, dur=duration, updated=time.time(), player=player)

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
        t = self.trakt_map.get(show_key(series, season)) or self.trakt_map.get("movie|" + (series or "").lower().strip())
        return (t or {}).get("imdb")

    def _watched_movie(self, page_url: str, title: str, duration: float) -> str:
        """A long video without an episode number (40+ min, not YouTube) - probably a movie: Trakt."""
        host = (page_url or "").lower()
        if (title or "").strip().lower() in ("netflix", ""):
            return ""  # Netflix title not readable (player controls never shown)
        if not title or duration < 40 * 60 or "youtube." in host or "youtu.be" in host:
            return ""
        key = "movie|" + title.lower().strip()
        if key in self.trakt_map:
            return self._trakt_mark(key, None, None, title)
        if not self.trakt_signed_in:
            return ""
        u = self.unmatched.setdefault(key, {"series": title, "season": None, "episodes": [], "kind": "movie"})
        self.save()
        self.listener.library_changed()
        return f"Watched '{title}' - open Library to match it to a Trakt movie once"

    def watch_link(self, media_id: int, episode: int, done):
        """done(url, message): the exact aniplus page for an episode. Re-reads the show page when the
        episode isn't known yet (new weekly episode). Unknown shows open the aniplus search."""
        sh = self.shows.get(str(media_id))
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

    def _mark(self, media_id: int, episode: int, label: str) -> str:
        e = self.entries.get(media_id)
        current = (e or {}).get("progress") or 0
        if e is not None and episode <= current:
            return ""  # already counted
        media = (e or {}).get("media")
        if e is None:
            media = {"id": media_id, "title": {"english": label}, "episodes": None}
        self.set_progress(media_id, episode, None, media)
        name = title_of((self.entries.get(media_id) or {}).get("media") or {}) or label
        return f"Marked {name} episode {episode} as watched"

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
            self._mark(mid, max(u["episodes"]), f"{series} S{season:02d}")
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
        guesses = titles_he.english_guesses(series)
        if not guesses:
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
            return None
        self.map[show_key(series, season)] = fits[0]["id"]
        self.save()
        return fits[0]["id"]

    def _auto_match_all(self):
        for key, u in list(self.unmatched.items()):
            mid = self._auto_match(u["series"], u["season"])
            if mid:
                self.unmatched.pop(key, None)
                self._mark(mid, max(u["episodes"] or [0]), u["series"])

    # ------------------------------------------------------------------ what to show
    def keys_for(self, media_id: int) -> list[str]:
        return [k for k, v in self.map.items() if v == media_id]

    def episode_url(self, media_id: int, episode: int) -> str:
        """The aniplus page for an episode: known exactly, worked out from a nearby known episode
        (aniplus numbers a season's episodes one after another), or an aniplus search."""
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
            if known:
                mid, ep = int(known[0]), int(known[1])
            else:
                p = naming.parse_title(it.get("pageTitle") or "", it.get("pageUrl") or "")
                mid = self.map.get(show_key(p["series"], p["season"])) if p["series"] else None
                ep = p["episode"]
            if mid and ep is not None and Path(out_path).exists():
                out.setdefault(mid, {})[ep] = out_path
        return out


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
