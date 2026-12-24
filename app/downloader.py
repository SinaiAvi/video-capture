"""Downloads one job (HLS / DASH / direct file) into a verified MKV.

Flow: plan pieces -> download all pieces in parallel (verified byte counts,
retries, resumable) -> merge with ffmpeg without re-encoding -> verify the
result (all streams present, full duration, audio decodes without errors).
Pieces are kept in "<name>.parts" until the final file passes verification,
so Stop / crash / failed checks never lose downloaded data.
"""

import glob
import json
import math
import os
import re
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import time

from http_engine import Http, HttpError, Progress, Stopped, Task, replace_busy, run_tasks
from logs import log, mask

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CHUNK = 4 * 1024 * 1024  # direct files are split into 4 MB pieces
HLS_EXTS = {"ts", "aac", "ac3", "eac3", "mp3", "mp4", "m4s", "m4a", "m4v", "vtt", "webvtt", "cmfv", "cmfa", "fmp4"}


class DownloadError(Exception):
    pass


# ====================================================================== ffmpeg
def find_tool(name: str) -> str | None:
    from paths import PROGRAM_DIR
    bundled = PROGRAM_DIR / "ffmpeg" / f"{name}.exe"  # shipped inside the .exe folder
    if bundled.exists():
        return str(bundled)
    found = shutil.which(name)
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    hits = glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", name + ".exe"))
    hits += glob.glob(os.path.join(os.path.dirname(__file__), "bin", name + ".exe"))
    return sorted(hits)[-1] if hits else None


def run(cmd: list[str], stop: threading.Event | None = None) -> tuple[int, str]:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    while True:
        try:
            out, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if stop is not None and stop.is_set():
                p.kill()
                p.communicate()
                raise Stopped()
    return p.returncode, (err or b"").decode("utf-8", "replace") + (out or b"").decode("utf-8", "replace")


def get_retry(http: Http, url: str, attempts: int = 5) -> bytes:
    """Fetch a small file (playlist / manifest) with retries on temporary errors."""
    for i in range(attempts):
        try:
            return http.get(url)[2]
        except HttpError as e:
            if e.status in (401, 403, 404, 410) or i == attempts - 1:
                raise
            threading.Event().wait(min(8, 2 ** i))


# ====================================================================== HLS
_URI = re.compile(r'URI="([^"]*)"')


def _byterange(spec: str, prev_end: int) -> tuple[int, int]:
    """'n[@o]' -> (start, end inclusive)."""
    n, _, o = spec.partition("@")
    start = int(o) if o else prev_end
    return start, start + int(n) - 1


KEY_AUTH_MESSAGE = ("the site requires the player's authorization to give the decryption key. Make sure the "
                    "extension is updated (reload it in chrome://extensions), play the video in the browser for a "
                    "few seconds, then press Resume - already downloaded pieces are kept")


def plan_hls_track(http: Http, url: str, prefix: str, parts_dir: Path, optional=False, key_lookup=None):
    """Fetch a media playlist; return (tasks, local_playlist_path, duration)."""
    body = get_retry(http, url)
    text = body.decode("utf-8-sig", "replace")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].startswith("#EXTM3U"):
        raise DownloadError(f"{prefix}: not an HLS playlist")
    if "#EXT-X-ENDLIST" not in lines:
        raise DownloadError("live streams can't be downloaded as a whole file (no end in playlist)")

    is_fmp4 = any(l.startswith("#EXT-X-MAP") for l in lines)
    tasks, out_lines, local_of = [], [], {}
    duration, pending_range, last_end = 0.0, None, {}

    def local(res_url, rng, kind):
        key = (res_url, rng)
        if key not in local_of:
            ext = urlsplit(res_url).path.rsplit(".", 1)[-1].lower()
            if kind == "key":
                ext = "key"
            elif ext not in HLS_EXTS:
                ext = "m4s" if is_fmp4 else "ts"
            name = f"{prefix}_{len(local_of):05d}.{ext}"
            local_of[key] = name
            start, end = rng if rng else (None, None)
            if kind == "key":
                known = key_lookup(res_url) if key_lookup else {}
                if known.get("keyHex"):
                    # the exact key the browser's player received - no request needed
                    (parts_dir / name).write_bytes(bytes.fromhex(known["keyHex"]))
                    log.info("%s: key from the browser's player (%s)", prefix, mask(res_url))
                else:
                    log.info("%s: no captured key bytes - will request key %s (%s)", prefix, mask(res_url),
                             "with player headers" if known.get("headers") else "without player headers")
                    tasks.append(Task(url=res_url, path=str(parts_dir / name), name=f"{prefix} decryption key",
                                      optional=optional, expected_size=16, fail_message=KEY_AUTH_MESSAGE,
                                      headers=known.get("headers")))
            else:
                tasks.append(Task(url=res_url, start=start, end=end, path=str(parts_dir / name),
                                  name=f"{prefix} piece {len(local_of)}", optional=optional))
        return local_of[key]

    for l in lines:
        if l.startswith("#EXTINF:"):
            try:
                duration += float(l[8:].split(",")[0])
            except ValueError:
                pass
            out_lines.append(l)
        elif l.startswith("#EXT-X-BYTERANGE:"):
            pending_range = l.split(":", 1)[1]  # applies to the next segment line; dropped from output
        elif l.startswith("#EXT-X-KEY:"):
            m = _URI.search(l)
            if m and "METHOD=NONE" not in l:
                if "METHOD=AES-128" not in l:
                    raise DownloadError("this stream uses DRM encryption and cannot be downloaded")
                name = local(urljoin(url, m.group(1)), None, "key")
                l = _URI.sub(f'URI="{name}"', l)
            out_lines.append(l)
        elif l.startswith("#EXT-X-MAP:"):
            m = _URI.search(l)
            if m:
                map_url = urljoin(url, m.group(1))
                br = re.search(r'BYTERANGE="([^"]*)"', l)
                rng = _byterange(br.group(1), 0) if br else None
                name = local(map_url, rng, "map")
                l = re.sub(r',?BYTERANGE="[^"]*"', "", _URI.sub(f'URI="{name}"', l))
            out_lines.append(l)
        elif l.startswith("#"):
            out_lines.append(l)
        else:
            seg_url = urljoin(url, l)
            rng = None
            if pending_range:
                rng = _byterange(pending_range, last_end.get(seg_url, 0))
                last_end[seg_url] = rng[1] + 1
                pending_range = None
            out_lines.append(local(seg_url, rng, "seg"))

    if not any(not t.path.endswith(".key") for t in tasks):
        raise DownloadError(f"{prefix}: playlist has no segments")
    playlist = parts_dir / f"{prefix}.m3u8"
    playlist.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return tasks, playlist, duration


# ====================================================================== DASH
def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def _child(el, name):
    return next((c for c in el if _tag(c) == name), None)


def _fill(template: str, rep_id: str, bandwidth: str, number: int | None = None, time: int | None = None) -> str:
    def sub(m):
        name, fmt = m.group(1), m.group(2)
        val = {"RepresentationID": rep_id, "Bandwidth": bandwidth, "Number": number, "Time": time}.get(name)
        if name == "":
            return "$"
        if val is None:
            return m.group(0)
        return (fmt % int(val)) if fmt else str(val)
    return re.sub(r"\$(RepresentationID|Bandwidth|Number|Time|)(%0\d+d)?\$", sub, template)


def _iso_seconds(s: str) -> float:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?", s or "")
    if not m:
        return 0.0
    d, h, mi, sec = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)


def plan_dash_track(http: Http, mpd_url: str, rep_id: str, prefix: str, parts_dir: Path):
    """Return (tasks, ordered_piece_paths_or_None, single_file_url_or_None, duration)."""
    body = get_retry(http, mpd_url)
    root = ET.fromstring(body.decode("utf-8-sig", "replace"))
    if root.get("type") == "dynamic":
        raise DownloadError("live streams can't be downloaded as a whole file")
    period = next(e for e in root if _tag(e) == "Period")
    period_dur = _iso_seconds(period.get("duration") or root.get("mediaPresentationDuration", ""))

    def base(el, cur):
        b = _child(el, "BaseURL")
        return urljoin(cur, b.text.strip()) if b is not None and b.text else cur

    for aset in (e for e in period if _tag(e) == "AdaptationSet"):
        for rep in (e for e in aset if _tag(e) == "Representation"):
            if rep.get("id") != rep_id:
                continue
            url = base(rep, base(aset, base(period, base(root, mpd_url))))
            bw = rep.get("bandwidth", "")
            # (explicit None checks: an XML element with no children is "falsy")
            st = _child(rep, "SegmentTemplate")
            st = st if st is not None else _child(aset, "SegmentTemplate")
            sl = _child(rep, "SegmentList")
            sl = sl if sl is not None else _child(aset, "SegmentList")
            urls: list[tuple[str, tuple[int, int] | None]] = []

            if st is not None:
                # merge attributes: Representation-level template overrides AdaptationSet-level
                outer, inner = _child(aset, "SegmentTemplate"), _child(rep, "SegmentTemplate")
                a = dict(outer.attrib if outer is not None else {})
                a.update(inner.attrib if inner is not None else {})
                timeline = _child(inner if inner is not None and _child(inner, "SegmentTimeline") is not None
                                  else (outer if outer is not None else inner), "SegmentTimeline")
                start_no = int(a.get("startNumber", 1))
                if a.get("initialization"):
                    urls.append((urljoin(url, _fill(a["initialization"], rep_id, bw)), None))
                media = a["media"]
                if timeline is not None:
                    t, n = 0, start_no
                    for s in (e for e in timeline if _tag(e) == "S"):
                        t = int(s.get("t", t))
                        d, r = int(s.get("d")), int(s.get("r", 0))
                        for _ in range(r + 1):
                            urls.append((urljoin(url, _fill(media, rep_id, bw, n, t)), None))
                            t += d
                            n += 1
                else:
                    scale, seg_d = int(a.get("timescale", 1)), int(a["duration"])
                    count = math.ceil(period_dur * scale / seg_d)
                    for n in range(start_no, start_no + count):
                        urls.append((urljoin(url, _fill(media, rep_id, bw, n, (n - start_no) * seg_d)), None))
            elif sl is not None:
                init = _child(sl, "Initialization")
                if init is not None:
                    rng = init.get("range")
                    urls.append((urljoin(url, init.get("sourceURL") or ""),
                                 tuple(map(int, rng.split("-"))) if rng else None))
                for s in (e for e in sl if _tag(e) == "SegmentURL"):
                    rng = s.get("mediaRange")
                    urls.append((urljoin(url, s.get("media") or ""), tuple(map(int, rng.split("-"))) if rng else None))
            else:
                return [], None, url, period_dur  # whole track is one file (SegmentBase / BaseURL)

            tasks, paths = [], []
            for i, (u, rng) in enumerate(urls):
                p = str(parts_dir / f"{prefix}_{i:05d}.m4s")
                tasks.append(Task(url=u, start=rng[0] if rng else None, end=rng[1] if rng else None,
                                  path=p, name=f"{prefix} piece {i + 1}"))
                paths.append(p)
            return tasks, paths, None, period_dur
    raise DownloadError(f"quality {rep_id} not found in the DASH manifest")


# ====================================================================== direct files
def chunk_size(size: int) -> int:
    """~128 pieces so every connection stays busy; 1-16 MB each."""
    return max(1024 * 1024, min(16 * 1024 * 1024, size // 128))


def plan_file(http: Http, url: str, target: Path):
    """Probe size / range support. Returns (tasks, total_size)."""
    for i in range(5):
        try:
            status, h, _ = http.get(url, 0, 0)
            break
        except HttpError as e:
            if e.status in (401, 403, 404, 410) or i == 4:
                raise
            threading.Event().wait(min(8, 2 ** i))
    m = re.match(r"bytes 0-0/(\d+)", h.get("content-range", ""))
    if status == 206 and m:
        size = int(m.group(1))
        if not target.exists() or target.stat().st_size != size:
            with open(target, "wb") as f:
                f.truncate(size)  # pre-allocate; pieces are written at their offsets
        chunk = chunk_size(size)
        tasks = [Task(url=url, start=o, end=min(o + chunk, size) - 1, offset=o, name=f"piece {i + 1}")
                 for i, o in enumerate(range(0, size, chunk))]
        return tasks, size
    # Server can't do ranges: one connection, still verified against Content-Length.
    open(target, "wb").close()
    return [Task(url=url, offset=0, name="file")], int(h.get("content-length") or 0)


# ====================================================================== the job
def estimate_size(item: dict, job: dict) -> int:
    """Expected size of the finished video in bytes (0 if unknown)."""
    info = item.get("info") or {}
    q = job.get("quality") or {}
    if q.get("bandwidth") and info.get("duration"):
        return int(q["bandwidth"] * info["duration"] / 8)
    return int(item.get("size") or 0)


class Download:
    def __init__(self, item: dict, job: dict, key_lookup=None):
        self.item, self.job = item, job
        self.key_lookup = key_lookup  # url -> headers the player used for that AES key, or None
        self.output = Path(job["output"])
        self.parts = self.output.with_name(self.output.name + ".parts")
        self.progress = Progress()
        self.stop_event = threading.Event()
        self.warnings: list[str] = []
        self.report: dict = {}

    def stop(self):
        self.stop_event.set()

    # --- resume bookkeeping ------------------------------------------------
    def _state_path(self):
        return self.parts / "state.json"

    def _load_state(self) -> dict:
        try:
            return json.loads(self._state_path().read_text())
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict):
        tmp = self._state_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(self._state_path())

    def _check_fingerprint(self, fp: dict):
        """Pieces left from an earlier attempt are reused only if they belong to the same
        stream (same quality/audio, same number and length of segments) - even when the
        site gave a new link. Otherwise they are deleted, so streams are never mixed."""
        path = self.parts / "source.json"
        try:
            old = json.loads(path.read_text())
        except (OSError, ValueError):
            old = None
        if old is not None and not self._same_stream(old, fp):
            for f in self.parts.iterdir():
                if f.suffix != ".m3u8" and f.name != "source.json":
                    f.unlink()
            self.warnings.append("earlier pieces belonged to a different stream/quality - started fresh")
            log.warning("pieces deleted: stream changed %s -> %s", old, fp)
        elif old is not None:
            log.info("reusing pieces on disk (same stream)")
        path.write_text(json.dumps(fp))

    @staticmethod
    def _same_stream(old: dict, new: dict) -> bool:
        """Deleting pieces is irreversible, so only do it when the streams clearly differ."""
        if {k: v for k, v in old.items() if k != "tracks"} != {k: v for k, v in new.items() if k != "tracks"}:
            return False
        for name, n in new.get("tracks", {}).items():
            o = old.get("tracks", {}).get(name)
            if o is None:
                continue  # no pieces of this track were kept
            if isinstance(o, list):  # older format [pieces incl. keys, length]: compare length only
                if abs(o[1] - n["length"]) > 0.5:
                    return False
            elif o.get("segments") != n["segments"] or abs(o.get("length", 0) - n["length"]) > 0.5:
                return False
        return True

    def _check_disk_space(self):
        """Pieces + the merged file exist at the same moment: need ~2x the video size free."""
        total = estimate_size(self.item, self.job)
        if not total:
            return
        have = sum(f.stat().st_size for f in self.parts.iterdir() if f.is_file())
        need = max(0, total - have) + int(total * 1.05)
        free = shutil.disk_usage(self.parts).free
        if free < need:
            raise DownloadError(f"not enough disk space: needs about {need / 1073741824:.1f} GB free, "
                                f"the drive has {free / 1073741824:.1f} GB")

    def _todo(self, tasks: list[Task]) -> list[Task]:
        """Skip segment files that were already fully downloaded."""
        todo = []
        for t in tasks:
            if t.path and os.path.exists(t.path) and os.path.getsize(t.path) > 0:
                self.progress.done_bytes += os.path.getsize(t.path)
                self.progress.done_parts += 1
                self.progress.total_parts += 1
            else:
                todo.append(t)
        return todo

    # --- main ----------------------------------------------------------------
    def run(self) -> dict:
        ffmpeg, ffprobe = find_tool("ffmpeg"), find_tool("ffprobe")
        if not ffmpeg or not ffprobe:
            raise DownloadError("ffmpeg is not installed (run: winget install Gyan.FFmpeg)")
        self.parts.mkdir(parents=True, exist_ok=True)
        http = Http(self.item["headers"])
        info, q = self.item["info"], self.job["quality"]
        self._check_disk_space()

        self.progress.phase = "Preparing"
        log.info("download start: %s | %s | %s | quality %s | audio %s", self.output.name, self.item["kind"],
                 mask(self.item["url"]), q.get("label"), (self.job.get("audio") or {}).get("label", "in video"))
        t0 = time.monotonic()
        if self.item["kind"] == "dash":
            inputs, expected = self._dash(http, q)
        elif self.item["kind"] == "hls":
            inputs, expected = self._hls(http, q)
        else:
            inputs, expected = self._file(http)
        has_source_audio = bool(self.job.get("audio")) or info.get("role") == "file" or \
            not q.get("codecs") or any(c in q.get("codecs", "") for c in ("mp4a", "ac-3", "ec-3", "opus", "mp3"))
        log.info("pieces done: %d, %.1f MB in %.0fs", self.progress.done_parts, self.progress.done_bytes / 1048576,
                 time.monotonic() - t0)

        self.progress.phase = "Merging"
        tmp_out = self.output.with_name(self.output.stem + ".merging.mkv")
        self._merge(ffmpeg, inputs, tmp_out)

        self.progress.phase = "Verifying"
        self.report = self._verify(ffmpeg, ffprobe, tmp_out, expected, has_source_audio)
        replace_busy(tmp_out, self.output)
        shutil.rmtree(self.parts, ignore_errors=True)
        self.progress.phase = "Done"
        self.report["warnings"] = self.warnings
        log.info("verified: %s | %s | notes: %s", self.output.name, "; ".join(self.report["checks"]),
                 self.warnings or "none")
        return self.report

    def _download(self, http, tasks, shared_file=None, on_done=None):
        self.progress.phase = "Downloading"
        self.warnings += run_tasks(tasks, http, self.progress, self.stop_event, shared_file, on_done)

    # --- HLS -----------------------------------------------------------------
    def _hls(self, http, q):
        tracks = [("video", q["uri"], False)]
        if self.job.get("audio"):
            tracks.append(("audio", self.job["audio"]["uri"], False))
        subs = [s for s in self.job.get("subs", []) if s.get("uri")]
        for i, s in enumerate(subs):
            tracks.append((f"sub{i}", s["uri"], True))

        all_tasks, playlists, expected, shape = [], {}, 0.0, {}
        for prefix, url, optional in tracks:
            try:
                tasks, pl, dur = plan_hls_track(http, url, prefix, self.parts, optional, self.key_lookup)
            except (HttpError, DownloadError) as e:
                if optional:
                    self.warnings.append(f"subtitles skipped: {e}")
                    continue
                raise DownloadError(f"{prefix}: {e}") from None
            all_tasks += tasks
            playlists[prefix] = pl
            # count media segments only - NOT keys, which may or may not need downloading
            shape[prefix] = {"segments": len(self._segment_names(pl)), "length": round(dur, 1)}
            if prefix == "video":
                expected = dur
        self._check_fingerprint({"quality": q.get("label"), "audio": (self.job.get("audio") or {}).get("label"),
                                 "tracks": shape})
        # Keys first: if the key can't be fetched, fail in a second - not after 1 GB.
        todo = self._todo(all_tasks)
        keys = [t for t in todo if t.expected_size == 16]
        if keys:
            self._download(http, keys)
        self._download(http, [t for t in todo if t.expected_size != 16])

        # subtitles whose pieces failed are dropped rather than breaking the merge
        for i, s in enumerate(subs):
            pl = playlists.get(f"sub{i}")
            if pl and any(not os.path.exists(self.parts / n) for n in self._segment_names(pl)):
                playlists.pop(f"sub{i}")
                self.warnings.append(f"subtitles '{s['label']}' incomplete - skipped")

        hls_opts = ["-allowed_extensions", "ALL", "-extension_picky", "0",
                    "-protocol_whitelist", "file,crypto,data"]
        inputs = [{"args": hls_opts, "path": str(playlists["video"]), "map": "v" if self.job.get("audio") else "va"}]
        if "audio" in playlists:
            a = self.job["audio"]
            inputs.append({"args": hls_opts, "path": str(playlists["audio"]), "map": "a", "lang": a.get("lang"),
                           "title": a.get("name")})
        for i, s in enumerate(subs):
            if f"sub{i}" in playlists:
                inputs.append({"args": hls_opts, "path": str(playlists[f"sub{i}"]), "map": "s",
                               "lang": s.get("lang"), "title": s.get("name")})
        return inputs, expected

    @staticmethod
    def _segment_names(playlist: Path):
        return [l for l in playlist.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]

    # --- DASH ----------------------------------------------------------------
    def _dash(self, http, q):
        tracks = [("video", q["uri"])]
        if self.job.get("audio"):
            tracks.append(("audio", self.job["audio"]["uri"]))
        inputs, expected, all_tasks, joins = [], 0.0, [], []
        self._check_fingerprint({"quality": q.get("label"), "audio": (self.job.get("audio") or {}).get("label"),
                                 "manifest": self.item["url"].split("?")[0]})
        for prefix, rep_id in tracks:
            tasks, paths, single, dur = plan_dash_track(http, self.item["url"], rep_id, prefix, self.parts)
            expected = expected or dur
            if single:
                target = self.parts / f"{prefix}.mp4"
                ftasks, size = plan_file(http, single, target)
                self.progress.total_bytes += size
                all_tasks += ftasks
                joins.append((None, target, ftasks))
            else:
                all_tasks += tasks
                joins.append((paths, self.parts / f"{prefix}.mp4", None))
            inputs.append({"args": [], "path": str(self.parts / f"{prefix}.mp4"),
                           "map": "v" if prefix == "video" and len(tracks) > 1 else ("a" if prefix == "audio" else "va"),
                           "lang": self.job["audio"].get("lang") if prefix == "audio" else None})

        seg_tasks = [t for t in all_tasks if t.offset is None]
        file_tasks = [t for t in all_tasks if t.offset is not None]
        self._download(http, self._todo(seg_tasks))
        for paths, target, ftasks in joins:
            if ftasks:
                self._download(http, ftasks, shared_file=str(target))
            else:  # init + media segments joined in order = one valid fMP4 track
                with open(target, "wb") as out:
                    for p in paths:
                        with open(p, "rb") as f:
                            shutil.copyfileobj(f, out, 1024 * 1024)
        return inputs, expected

    # --- direct file ----------------------------------------------------------
    def _file(self, http, url: str | None = None):
        url = url or self.item["url"]        # (MEGA: a fresh address each run, not the page's link)
        ext = urlsplit(url).path.rsplit(".", 1)[-1].lower()
        target = self.parts / f"source.{ext if ext.isalnum() and len(ext) <= 4 else 'bin'}"
        state = self._load_state()
        tasks, size = plan_file(http, url, target)
        if state.get("size") != size:
            state = {"size": size, "done": []}
        done = set(state["done"])
        todo = [t for t in tasks if t.offset not in done or len(tasks) == 1]
        self.progress.total_bytes = size
        self.progress.done_bytes = sum(min(chunk_size(size), size - o) for o in done) if len(tasks) > 1 else 0
        self.progress.done_parts = len(tasks) - len(todo)
        self.progress.total_parts = len(tasks) - len(todo)
        lock = threading.Lock()

        def mark(t):
            with lock:
                state["done"].append(t.offset)
                self._save_state(state)

        self._download(http, todo, shared_file=str(target), on_done=mark)
        actual = target.stat().st_size
        if size and actual != size:
            raise DownloadError(f"file size mismatch: expected {size:,} bytes, have {actual:,}")
        return [{"args": [], "path": str(target), "map": "all"}], 0.0

    # --- merge -----------------------------------------------------------------
    def _merge(self, ffmpeg, inputs, out: Path):
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error"]
        for inp in inputs:
            cmd += inp["args"] + ["-i", inp["path"]]
        a_idx = s_idx = 0
        meta = []
        for i, inp in enumerate(inputs):
            if inp["map"] == "all":
                cmd += ["-map", f"{i}"]
                continue
            if "v" in inp["map"]:
                cmd += ["-map", f"{i}:v"]
            if "a" in inp["map"]:
                cmd += ["-map", f"{i}:a?" if inp["map"] == "va" else f"{i}:a"]
                if inp.get("lang"):
                    meta += [f"-metadata:s:a:{a_idx}", f"language={inp['lang']}"]
                if inp.get("title"):
                    meta += [f"-metadata:s:a:{a_idx}", f"title={inp['title']}"]
                a_idx += 1
            if inp["map"] == "s":
                cmd += ["-map", f"{i}:s"]
                if inp.get("lang"):
                    meta += [f"-metadata:s:s:{s_idx}", f"language={inp['lang']}"]
                if inp.get("title"):
                    meta += [f"-metadata:s:s:{s_idx}", f"title={inp['title']}"]
                s_idx += 1
        cmd += ["-c", "copy", "-c:s", "srt"] + meta
        cmd += ["-metadata", f"title={self.item.get('pageTitle', '')}", "-f", "matroska", str(out)]
        code, log = run(cmd, self.stop_event)
        if code != 0 or not out.exists():
            raise DownloadError("merging failed: " + (log.strip().splitlines() or ["unknown ffmpeg error"])[-1])
        if log.strip():
            self.warnings.append("ffmpeg reported while merging: " + log.strip().splitlines()[0][:200])

    # --- verify ---------------------------------------------------------------
    def _verify(self, ffmpeg, ffprobe, path: Path, expected: float, expect_audio: bool) -> dict:
        code, out = run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
        try:
            probe = json.loads(out[out.index("{"):])
        except ValueError:
            raise DownloadError("verification failed: the merged file cannot be read") from None
        streams = probe.get("streams", [])
        video = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        duration = float(probe.get("format", {}).get("duration") or 0)
        checks = []

        if not video:
            raise DownloadError("verification failed: no video in the result")
        checks.append(f"video: {video[0].get('codec_name', '?').upper()} {video[0].get('width')}x{video[0].get('height')}")
        if expect_audio and not audio:
            raise DownloadError("verification failed: the result has NO SOUND")
        if audio:
            checks.append("audio: " + ", ".join(f"{a.get('codec_name', '?').upper()} {a.get('channels', '?')}ch" for a in audio))
        if subs:
            checks.append(f"subtitles: {len(subs)} track(s)")

        if expected:
            diff = abs(duration - expected)
            if diff > max(2.0, expected * 0.01):
                raise DownloadError(f"verification failed: length is {duration:.1f}s but the stream is "
                                    f"{expected:.1f}s - the video is incomplete")
            checks.append(f"length: {duration:.1f}s of {expected:.1f}s ✓")
        elif duration:
            checks.append(f"length: {duration:.1f}s")

        # Read every packet of the file and fully decode the audio: catches corrupt
        # or cut data anywhere in the file (fast - video is copied, not decoded).
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c:v", "copy"]
        if audio:
            cmd += ["-map", "0:a"]
        code, log = run(cmd + ["-f", "null", "-"], self.stop_event)
        errors = [l for l in log.splitlines() if l.strip()]
        if code != 0:
            raise DownloadError("verification failed: the file is damaged - " + (errors[-1] if errors else "?"))
        if errors:
            self.warnings.append(f"{len(errors)} minor stream error(s) while reading back: {errors[0][:150]}")
        checks.append("full read-back: OK" + (" (audio decoded completely)" if audio else ""))

        return {"ok": True, "size": path.stat().st_size, "duration": duration, "expected": expected,
                "checks": checks}
