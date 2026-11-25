"""Hebrew subtitles for finished downloads that have none - fetched by themselves (Settings → Auto-download).

After a download finishes:
  - aniplus downloads are skipped (aniplus burns the Hebrew subtitles into the picture);
  - downloads that came with subtitle tracks (embedded) or already have a subtitle file next to them are skipped;
  - otherwise the show / movie is looked up (IMDb id: Trakt search when a Trakt key is set, else IMDb's
    suggestions), Hebrew subtitles are fetched from Wizdom (no key) - or OpenSubtitles when the user set a key -
    best match to the file name first, and saved next to the video as "<video>.he.srt" (the player picks it up).
Nothing is shown when nothing was found (one log line); a found file gives a quiet notification.
"""

import json
import subprocess
import threading
from pathlib import Path

import naming
import subtitles
from logs import log

NO_WINDOW = 0x08000000


def has_sidecar(video: Path) -> bool:
    try:
        return any(f.is_file() and f.suffix.lower() in subtitles.SUB_EXT
                   and (f.stem == video.stem or f.name.startswith(video.stem + "."))
                   for f in video.parent.iterdir())
    except OSError:
        return False


def has_sub_stream(video: Path, ffprobe: str | None) -> bool:
    """The file carries a subtitle track (ffprobe). Unknown (no ffprobe / error) counts as no."""
    if not ffprobe:
        return False
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "s", "-show_entries", "stream=index",
                            "-of", "json", str(video)], capture_output=True, text=True, timeout=60,
                           creationflags=NO_WINDOW)
        return bool((json.loads(r.stdout or "{}").get("streams") or []))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def what_is(video: Path, page_title: str = "", page_url: str = "") -> dict:
    """{series, season, episode} from the file name (organised: "Show S01E02"), else the page title."""
    p = naming.parse_title(video.stem)
    if not p.get("series"):
        q = naming.parse_title(page_title or "", page_url or "")
        if q.get("series") or q.get("title"):
            p = q
    name = (p.get("series") or p.get("title") or "").strip(" -–—|·:,.")
    return {"name": name, "season": p.get("season") or (1 if p.get("episode") else None), "episode": p.get("episode")}


def fetch(video: Path, page_title: str = "", page_url: str = "", settings: dict | None = None,
          ffprobe: str | None = None, api=subtitles) -> str:
    """Blocking. Returns the saved subtitle file ("" when none was needed / found)."""
    settings = settings or {}
    if not video.is_file() or has_sidecar(video) or has_sub_stream(video, ffprobe):
        return ""
    w = what_is(video, page_title, page_url)
    if not w["name"]:
        return ""
    kind = "series" if w["episode"] else "movie"
    try:
        found = api.imdb_search(w["name"], str(settings.get("trakt_client_id") or ""))
    except OSError as e:
        log.info("auto subtitles: IMDb lookup for %s failed: %s", w["name"], e)
        return ""
    hit = next((x for x in found if x.get("kind") == kind), None)
    if not hit:
        log.info("auto subtitles: %s - no IMDb %s found", w["name"], kind)
        return ""
    season, episode = (w["season"], w["episode"]) if kind == "series" else (None, None)
    tries = []
    try:
        tries += [("Wizdom", r) for r in api.rank(api.wizdom_search(hit["imdb"], season, episode), video.name)]
    except (OSError, ValueError) as e:
        log.info("auto subtitles: Wizdom search failed: %s", e)
    key = str(settings.get("opensubtitles_api_key") or "").strip()
    if key and not tries:
        try:
            tries += [("OpenSubtitles", r) for r in
                      api.rank(api.opensubtitles_search(key, hit["imdb"], season, episode, "he"), video.name)]
        except (OSError, ValueError) as e:
            log.info("auto subtitles: OpenSubtitles search failed: %s", e)
    for source, r in tries[:3]:
        try:
            name, data = (api.wizdom_download(r["id"]) if source == "Wizdom"
                          else api.opensubtitles_download(key, r["id"]))
        except (OSError, ValueError, KeyError) as e:
            log.info("auto subtitles: %s download failed: %s", source, e)
            continue
        if not data or len(data) < 50:
            continue
        path = api.save_next_to(video, name, data, "he")
        log.info("auto subtitles: %s → %s (%s, %s)", video.name, path.name, source, r.get("name"))
        return str(path)
    log.info("auto subtitles: no Hebrew subtitles for %s (%s)", video.name, hit["imdb"])
    return ""


class AutoSubs:
    def __init__(self, window):
        from show_page import _Bus
        self.w = window
        self.bus = _Bus()                   # thread -> UI thread
        self.history: list[str] = []

    def enabled(self) -> bool:
        v = self.w.m.settings.get("auto_subs")
        return True if v is None else bool(v)

    def wanted(self, item: dict, outcome: str) -> bool:
        if outcome != "done" or not self.enabled():
            return False
        if "aniplus.co" in (item.get("pageUrl") or ""):
            return False                       # Hebrew subtitles are burned into aniplus videos
        job = item.get("job") or {}
        return bool(job.get("output")) and not job.get("subs")   # came with subtitle tracks: nothing to do

    def download_finished(self, item: dict, outcome: str, payload):
        if not self.wanted(item, outcome):
            return
        from downloader import find_tool
        video = Path(item["job"]["output"])
        settings = dict(self.w.m.settings)
        title, page = item.get("pageTitle") or "", item.get("pageUrl") or ""

        def work():
            try:
                path = fetch(video, title, page, settings, find_tool("ffprobe"))
            except Exception:
                log.exception("auto subtitles")
                return
            if path:
                self.bus.call.emit(self._found, path)
        threading.Thread(target=work, daemon=True, name="auto-subs").start()

    def _found(self, path: str):
        self.history.insert(0, path)
        del self.history[30:]
        self.w.status(f"Hebrew subtitles added: {Path(path).name}")
        auto = getattr(self.w, "auto", None)
        if auto is not None and hasattr(auto, "_record"):
            auto._record(Path(path).name, "Hebrew subtitles added", True)
        self.w.notify("Hebrew subtitles", f"Found and saved: {Path(path).name}", False)
