"""4K copies of episodes, made on this PC (offline). Two engines:

  fast  Anime4K (the same neural-net shaders as the player's live mode, anime4k.py) run by ffmpeg's libplacebo
        filter on the GPU (Vulkan), encoded with the GPU's HEVC encoder (Intel Quick Sync / NVENC / AMF) when
        there is one. Measured here (Arc 140T): 1080p -> 4K about 42 fps = an episode in ~14 min, ~15 MB/min.
        Needs an ffmpeg with libplacebo (the full build, `winget install Gyan.FFmpeg`; the app's own bundled
        ffmpeg is the smaller "essentials" build).
  best  Real-ESRGAN (realesr-animevideov3, a GAN trained on anime video; realesrgan-ncnn-vulkan, BSD-3,
        app/tools/realesrgan): redraws detail and removes compression damage more than Anime4K, but slow:
        ~1 fps for 720p, ~0.5 fps for 1080p here = 10-18 hours per episode. Works in chunks of a few seconds
        (frames -> PNG -> Real-ESRGAN -> encoded piece), so it can be paused / survives closing the app and
        goes on from the last finished piece.

The copy goes to "<episode folder>/4K/<name> [4K Anime4K].mkv" (or [4K Real-ESRGAN]) (the library scan skips "4K" folders so it isn't a
second copy of the episode), with all audio / subtitle / font streams of the original and its sidecar
subtitle files. Jobs are kept in <data>/upscale_jobs.json; one runs at a time, in a background thread.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from fractions import Fraction
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from downloader import find_tool
from paths import DATA_DIR, PROGRAM_DIR, SOURCE_DIR

NO_WINDOW, BELOW_NORMAL = 0x08000000, 0x00004000
TARGET_H = 2160
CHUNK_S = 5.0          # Real-ESRGAN piece length (5 s at 24 fps = 120 frames, ~1.2 GB of 4K PNGs at most)
JOBS_FILE = "upscale_jobs.json"
SUB_EXT = (".srt", ".ass", ".ssa", ".vtt")
ENGINES = {"fast": "Fast 4K file (Anime4K)", "best": "Best 4K file (Real-ESRGAN)"}
# speeds measured on this PC (Intel Arc 140T) - replaced by real job speeds as they come in (settings)
DEFAULT_FPS = {("fast", 720): 60.0, ("fast", 1080): 42.0, ("best", 720): 1.0, ("best", 1080): 0.53}
MB_PER_MIN = 15.0      # 4K HEVC at the quality used here, about the same for both engines


def _run(cmd, timeout=60, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW, **kw)


# ---------------------------------------------------------------------------------------------- tools
_cache: dict[str, object] = {}


def placebo_ffmpeg() -> str | None:
    """An ffmpeg that has the libplacebo filter (bundled one first, then installed full builds)."""
    if "placebo" in _cache:
        return _cache["placebo"]
    cands = [find_tool("ffmpeg"), shutil.which("ffmpeg")]
    local = os.environ.get("LOCALAPPDATA", "")
    cands += sorted(glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin",
                                           "ffmpeg.exe")), reverse=True)
    found = None
    for c in dict.fromkeys(x for x in cands if x):
        try:
            if " libplacebo " in _run([c, "-hide_banner", "-filters"], 20).stdout.decode("utf-8", "replace"):
                found = c
                break
        except (OSError, subprocess.SubprocessError):
            continue
    _cache["placebo"] = found
    return found


def esrgan_exe() -> str | None:
    for d in (PROGRAM_DIR / "tools" / "realesrgan", SOURCE_DIR / "tools" / "realesrgan"):
        exe = d / "realesrgan-ncnn-vulkan.exe"
        if exe.exists():
            return str(exe)
    return None


def gpus() -> list[dict]:
    """Vulkan graphics chips as ffmpeg sees them: [{index, name, kind: "discrete" / "integrated" / ...}].
    Same order as Real-ESRGAN's -g numbers (both list them from Vulkan)."""
    if "gpus" in _cache:
        return _cache["gpus"]
    found: list[dict] = []
    ff = placebo_ffmpeg()
    if ff:
        import re
        try:
            r = _run([ff, "-hide_banner", "-v", "verbose", "-init_hw_device", "vulkan", "-f", "lavfi", "-i",
                      "nullsrc=s=16x16:d=0.04", "-f", "null", "-"], 30)
            for line in r.stderr.decode("utf-8", "replace").splitlines():
                m = re.search(r"\]\s+(\d+): (.+?) \((discrete|integrated|virtual|cpu|other)\)", line)
                if m and "selected" not in line:
                    found.append({"index": int(m.group(1)), "name": m.group(2).strip(), "kind": m.group(3)})
        except (OSError, subprocess.SubprocessError):
            pass
    _cache["gpus"] = found
    return found


def chosen_gpu(settings: dict | None = None) -> dict | None:
    """The graphics chip 4K files are made on: the one picked in the 4K window, else a separate graphics card
    (discrete) before the one built into the processor (integrated). None = no Vulkan GPU found."""
    gs = gpus()
    want = (settings or {}).get("upscale_gpu")
    pick = next((g for g in gs if g["name"] == want), None)
    if pick is None:
        order = {"discrete": 0, "integrated": 1, "virtual": 2, "other": 3, "cpu": 4}
        pick = min(gs, key=lambda g: (order.get(g["kind"], 5), g["index"])) if gs else None
    return pick


def gpu_text(g: dict | None) -> str:
    if not g:
        return "no Vulkan graphics chip found - 4K files can't be made here"
    kind = {"discrete": "graphics card", "integrated": "graphics built into the processor"}.get(g["kind"], g["kind"])
    return f"{g['name']} ({kind})" + (" - runs on the CPU, very slow" if g["kind"] == "cpu" else "")


def video_encoder(ffmpeg: str, gpu: dict | None = None) -> list[str]:
    """The GPU's HEVC encoder if it works here (the chosen chip's maker first), else x264 (tested once with a
    tiny clip)."""
    name = ((gpu or {}).get("name") or "").lower()
    key = "enc:" + ffmpeg + ":" + name
    if key in _cache:
        return _cache[key]
    tries = [["-c:v", "hevc_qsv", "-global_quality", "22", "-preset", "medium"],
             ["-c:v", "hevc_nvenc", "-cq", "22", "-preset", "p5"],
             ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]]
    first = 1 if ("nvidia" in name or "geforce" in name or "rtx" in name) else \
        2 if ("amd" in name or "radeon" in name) else 0
    tries.insert(0, tries.pop(first))
    pick = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"]
    for t in tries:
        try:
            r = _run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=0.2",
                      "-pix_fmt", "nv12", *t, "-f", "null", "-"], 30)
            if r.returncode == 0:
                pick = t
                break
        except (OSError, subprocess.SubprocessError):
            continue
    _cache[key] = pick
    return pick


def encoder_name(args: list[str]) -> str:
    c = args[1]
    return {"hevc_qsv": "Intel Quick Sync (HEVC)", "hevc_nvenc": "NVIDIA NVENC (HEVC)",
            "hevc_amf": "AMD (HEVC)"}.get(c, "x264 on the CPU")


def probe(path: str) -> dict:
    """{w, h, fps (Fraction), duration, frames, subs: [codec]}"""
    ffprobe = find_tool("ffprobe")
    r = _run([ffprobe, "-v", "error", "-show_entries",
              "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames:format=duration",
              "-of", "json", path], 30)
    d = json.loads(r.stdout or b"{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    fps = Fraction(v.get("avg_frame_rate") or v.get("r_frame_rate") or "24000/1001")
    if fps <= 0 or fps > 240:
        fps = Fraction(v.get("r_frame_rate") or "24000/1001")
    dur = float(d.get("format", {}).get("duration") or 0)
    return {"w": int(v.get("width") or 0), "h": int(v.get("height") or 0), "fps": fps, "duration": dur,
            "frames": int(round(dur * fps)), "subs": [s.get("codec_name") for s in d.get("streams", [])
                                                     if s.get("codec_type") == "subtitle"]}


def out_size(w: int, h: int) -> tuple[int, int]:
    return int(round(w * TARGET_H / h / 2)) * 2, TARGET_H


def out_path(src: str, engine: str = "fast") -> Path:
    p = Path(src)
    return p.parent / "4K" / f"{p.stem} [4K {'Anime4K' if engine == 'fast' else 'Real-ESRGAN'}].mkv"


def estimate(engine: str, height: int, duration: float, speeds: dict | None = None) -> dict:
    """{fps, seconds, mb, measured} for a video of that height and length."""
    near = 720 if height <= 800 else 1080
    key = f"{engine}_{near}"
    fps = (speeds or {}).get(key)
    measured = fps is not None
    fps = fps or DEFAULT_FPS[(engine, near)]
    frames = duration * 23.976
    return {"fps": fps, "seconds": frames / fps if fps else 0, "mb": duration / 60 * MB_PER_MIN,
            "measured": measured}


def nice_time(sec: float) -> str:
    if sec < 90:
        return f"{max(1, round(sec))} s"
    if sec < 5400:
        return f"{round(sec / 60)} min"
    return f"{sec / 3600:.1f} h"


# ---------------------------------------------------------------------------------------------- jobs
class Job(dict):
    """id, src, out, engine, level, status (queued/running/paused/done/failed/cancelled), done, total,
    fps, error, added, finished."""


class Stopped(Exception):
    pass


class Jobs(QObject):
    changed = Signal()               # list or a job's progress changed (any thread -> queued to the UI)
    finished = Signal(str)           # path of a finished 4K file

    def __init__(self, data_dir: Path = DATA_DIR, settings: dict | None = None, save_settings=None):
        super().__init__()
        self.file = Path(data_dir) / JOBS_FILE
        self.work = Path(data_dir) / "upscale"
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        self.lock = threading.RLock()
        self.jobs: list[Job] = []
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        try:
            self.jobs = [Job(j) for j in json.loads(self.file.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            self.jobs = []
        for j in self.jobs:
            if j["status"] == "running":       # the app was closed while it ran: go on from where it was
                j["status"] = "queued"

    # ------------------------------------------------------------------ list
    def save(self):
        with self.lock:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.jobs, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.file)

    def add(self, src: str, engine: str, level: str = "balanced") -> Job:
        with self.lock:
            for j in self.jobs:
                if j["src"] == src and j["engine"] == engine and j["status"] in ("queued", "running", "paused"):
                    return j
            j = Job(id=uuid.uuid4().hex[:10], src=src, out=str(out_path(src, engine)), engine=engine, level=level,
                    status="queued", done=0, total=0, fps=0.0, error="", added=time.time(), finished=0)
            self.jobs.append(j)
            self.save()
        self.changed.emit()
        self.kick()
        return j

    def get(self, jid: str) -> Job | None:
        return next((j for j in self.jobs if j["id"] == jid), None)

    def pause(self, jid: str):
        with self.lock:
            j = self.get(jid)
            if j and j["status"] in ("queued", "running"):
                running = j["status"] == "running"
                j["status"] = "paused"
                self.save()
                if running:
                    self._interrupt()
        self.changed.emit()

    def resume(self, jid: str):
        with self.lock:
            j = self.get(jid)
            if j and j["status"] in ("paused", "failed"):
                j["status"], j["error"] = "queued", ""
                self.save()
        self.changed.emit()
        self.kick()

    def cancel(self, jid: str):
        """Stop and forget it (the unfinished pieces are deleted; a finished 4K file is kept)."""
        with self.lock:
            j = self.get(jid)
            if not j:
                return
            running = j["status"] == "running"
            j["status"] = "cancelled"
            if running:
                self._interrupt()
            self.jobs.remove(j)
            self.save()
        shutil.rmtree(self.work / j["id"], ignore_errors=True)
        Path(j["out"] + ".part.mkv").unlink(missing_ok=True)
        self.changed.emit()

    def clear_finished(self):
        with self.lock:
            self.jobs = [j for j in self.jobs if j["status"] not in ("done", "cancelled")]
            self.save()
        self.changed.emit()

    def _interrupt(self):
        self.stop.set()
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def shutdown(self):
        """App closing: stop the running piece; it goes on next time."""
        self._interrupt()
        if self.thread is not None:
            self.thread.join(5)

    # ------------------------------------------------------------------ worker
    def kick(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            if not any(j["status"] == "queued" for j in self.jobs):
                return
            self.stop.clear()
            self.thread = threading.Thread(target=self._loop, name="upscale", daemon=True)
            self.thread.start()

    def _loop(self):
        while True:
            with self.lock:
                j = next((x for x in self.jobs if x["status"] == "queued"), None)
                if j is None:
                    return
                j["status"] = "running"
                self.stop.clear()
                self.save()
            self.changed.emit()
            try:
                if j["engine"] == "fast":
                    self._fast(j)
                else:
                    self._best(j)
                with self.lock:
                    j["status"], j["finished"] = "done", time.time()
                    self._remember_speed(j)
                self.finished.emit(j["out"])
            except Stopped:
                pass                                   # paused / cancelled / app closing
            except Exception as e:  # noqa: BLE001 - shown in the list, the next job goes on
                with self.lock:
                    j["status"], j["error"] = "failed", (str(e) or type(e).__name__)[-400:]
            with self.lock:
                if j in self.jobs:
                    self.save()
            self.changed.emit()
            if self.stop.is_set() and j.get("status") == "running":
                return

    def _remember_speed(self, j: Job):
        if j.get("fps"):
            near = 720 if j.get("h", 1080) <= 800 else 1080
            sp = dict(self.settings.get("upscale_speed") or {})
            sp[f"{j['engine']}_{near}"] = round(j["fps"], 2)
            self.settings["upscale_speed"] = sp
            try:
                self.save_settings()
            except Exception:  # noqa: BLE001
                pass

    def _popen(self, cmd, cwd=None, low=False) -> subprocess.Popen:
        if self.stop.is_set():
            raise Stopped()
        flags = NO_WINDOW | (BELOW_NORMAL if low else 0)
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=flags)
        return self.proc

    def _wait(self, p: subprocess.Popen, what: str, progress=None) -> str:
        err: list[bytes] = []
        t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
        t.start()
        for line in iter(p.stdout.readline, b""):
            if progress is not None:
                progress(line.decode("utf-8", "replace").strip())
        p.wait()
        t.join(5)
        self.proc = None
        if self.stop.is_set():
            raise Stopped()
        text = b"".join(err).decode("utf-8", "replace")
        if p.returncode != 0:
            raise RuntimeError(f"{what} failed ({p.returncode}): {text.strip()[-300:]}")
        return text

    def _streams(self, info: dict) -> list[str]:
        subs = ["-c:s", "srt"] if any(c == "mov_text" for c in info["subs"]) else ["-c:s", "copy"]
        return ["-c:a", "copy", *subs]

    def _finish(self, j: Job, part: Path):
        out = Path(j["out"])
        if out.exists():
            out.unlink()
        os.replace(part, out)
        src = Path(j["src"])
        for f in src.parent.glob(glob.escape(src.stem) + ".*"):    # sidecar subtitles, renamed like the copy
            if f.suffix.lower() in SUB_EXT and f.is_file():
                shutil.copy2(f, out.parent / (out.stem + f.name[len(src.stem):]))

    # ------------------------------------------------------------------ fast: Anime4K via libplacebo
    def _fast(self, j: Job):
        import anime4k
        ff = placebo_ffmpeg()
        if not ff:
            raise RuntimeError("no ffmpeg with libplacebo here - install the full build: winget install Gyan.FFmpeg")
        info = probe(j["src"])
        if not info["h"]:
            raise RuntimeError("can't read the video")
        w, h = out_size(info["w"], info["h"])
        j.update(total=info["frames"], done=0, h=info["h"])
        work = self.work / j["id"]
        work.mkdir(parents=True, exist_ok=True)
        (work / "anime4k.glsl").write_text(anime4k.mode_source(j.get("level") or "balanced"), encoding="utf-8")
        out = Path(j["out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(out) + ".part.mkv")
        gpu = chosen_gpu(self.settings)
        j["gpu"] = gpu_text(gpu)
        enc = video_encoder(ff, gpu)
        dev = "vulkan" + (f"=vk:{gpu['index']}" if gpu else "")
        cmd = [ff, "-y", "-hide_banner", "-nostats", "-init_hw_device", dev, "-filter_hw_device", "vk",
               "-i", j["src"],
               "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?",
               "-vf", f"libplacebo=w={w}:h={h}:custom_shader_path=anime4k.glsl:format=nv12",
               *enc, *self._streams(info), "-progress", "pipe:1", str(part)]
        t0 = time.time()

        def progress(line: str):
            if line.startswith("frame="):
                try:
                    j["done"] = int(line[6:])
                except ValueError:
                    return
                el = time.time() - t0
                j["fps"] = j["done"] / el if el > 2 else 0.0
                self.changed.emit()

        try:
            self._wait(self._popen(cmd, cwd=str(work)), "ffmpeg (Anime4K)", progress)
        except Stopped:
            part.unlink(missing_ok=True)          # fast enough to start again
            raise
        self._finish(j, part)
        shutil.rmtree(work, ignore_errors=True)

    # ------------------------------------------------------------------ best: Real-ESRGAN in pieces
    def _best(self, j: Job):
        exe = esrgan_exe()
        if not exe:
            raise RuntimeError("Real-ESRGAN is missing (tools/realesrgan)")
        ff = find_tool("ffmpeg")
        info = probe(j["src"])
        if not info["h"]:
            raise RuntimeError("can't read the video")
        fps = info["fps"]
        total = info["frames"]
        scale = next((s for s in (2, 3, 4) if info["h"] * s >= TARGET_H), 4)
        w, h = out_size(info["w"], info["h"])
        per = max(1, int(round(CHUNK_S * fps)))
        n_chunks = (total + per - 1) // per
        work = self.work / j["id"]
        work.mkdir(parents=True, exist_ok=True)
        gpu = chosen_gpu(self.settings)
        j["gpu"] = gpu_text(gpu)
        enc = video_encoder(ff, gpu)
        ff_enc = ff
        j.update(total=total, h=info["h"])
        done_frames = sum(min(per, total - i * per) for i in range(n_chunks) if (work / f"seg_{i:05d}.mkv").exists())
        j["done"] = done_frames
        self.changed.emit()
        t0, start_done = time.time(), done_frames
        for i in range(n_chunks):
            seg = work / f"seg_{i:05d}.mkv"
            if seg.exists():
                continue
            first = i * per
            count = min(per, total - first)
            fin, fout = work / "in", work / "out"
            for d in (fin, fout):
                shutil.rmtree(d, ignore_errors=True)
                d.mkdir()
            seek = [] if first == 0 else ["-ss", f"{(first - 0.5) / fps:.4f}"]
            self._wait(self._popen([ff, "-v", "error", "-y", *seek, "-i", j["src"], "-map", "0:v:0",
                                    "-frames:v", str(count), "-fps_mode", "passthrough", str(fin / "%06d.png")]),
                       "ffmpeg (frames)")
            p = self._popen([exe, "-i", str(fin), "-o", str(fout), "-n", "realesr-animevideov3", "-s", str(scale),
                             "-f", "png", *(["-g", str(gpu["index"])] if gpu else [])],
                            cwd=str(Path(exe).parent), low=True)
            watch = threading.Event()

            def count_out(base=j["done"]):
                while not watch.wait(2):
                    try:
                        j["done"] = base + sum(1 for _ in os.scandir(fout))
                    except OSError:
                        continue
                    el = time.time() - t0
                    j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
                    self.changed.emit()

            threading.Thread(target=count_out, daemon=True).start()
            try:
                self._wait(p, "Real-ESRGAN")
            finally:
                watch.set()
            scale_vf = [] if info["h"] * scale == h else ["-vf", f"scale={w}:{h}:flags=lanczos"]
            tmp = seg.with_suffix(".tmp.mkv")
            self._wait(self._popen([ff_enc, "-v", "error", "-y", "-framerate", str(fps), "-start_number", "1",
                                    "-i", str(fout / "%06d.png"), *scale_vf, "-pix_fmt", "nv12", *enc,
                                    str(tmp)]), "ffmpeg (encode piece)")
            os.replace(tmp, seg)
            j["done"] = sum(min(per, total - k * per) for k in range(i + 1) if (work / f"seg_{k:05d}.mkv").exists())
            el = time.time() - t0
            j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
            with self.lock:
                self.save()
            self.changed.emit()
        for d in ("in", "out"):
            shutil.rmtree(work / d, ignore_errors=True)
        lst = work / "list.txt"
        lst.write_text("".join(f"file 'seg_{i:05d}.mkv'\n" for i in range(n_chunks)), encoding="utf-8")
        out = Path(j["out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(out) + ".part.mkv")
        self._wait(self._popen([ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt",
                                "-i", j["src"], "-map", "0:v", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
                                "-c:v", "copy", *self._streams(info), str(part)], cwd=str(work)), "ffmpeg (join)")
        self._finish(j, part)
        shutil.rmtree(work, ignore_errors=True)


_jobs: Jobs | None = None
on_finished: list = []       # callbacks(path) on the UI thread (the main window's status line)


def jobs(settings: dict | None = None, save_settings=None) -> Jobs:
    """The app's one job list (made on first use; resumes jobs that were running when the app closed)."""
    global _jobs
    if _jobs is None:
        _jobs = Jobs(settings=settings, save_settings=save_settings)
        for cb in on_finished:
            _jobs.finished.connect(cb)
        _jobs.kick()
    return _jobs


def resume_pending(settings: dict, save_settings) -> bool:
    """At app start: go on with 4K files that were being made when the app closed (none = nothing loaded)."""
    try:
        pending = any(j.get("status") in ("queued", "running")
                      for j in json.loads((DATA_DIR / JOBS_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False
    if pending:
        jobs(settings, save_settings)
    return pending


# ---------------------------------------------------------------------------------------------- preview
def preview(src: str, at: float, out_dir: Path, level: str = "balanced") -> dict:
    """One frame three ways at 4K, for the comparison: {"original", "anime4k", "esrgan"} -> PNG path (or error)."""
    import anime4k
    out_dir.mkdir(parents=True, exist_ok=True)
    ff = find_tool("ffmpeg")
    info = probe(src)
    w, h = out_size(info["w"], info["h"])
    res: dict[str, str] = {}
    frame = out_dir / "frame.png"
    _run([ff, "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", src, "-frames:v", "1", str(frame)], 60)
    orig = out_dir / "original.png"
    _run([ff, "-v", "error", "-y", "-i", str(frame), "-vf", f"scale={w}:{h}:flags=bicubic", str(orig)], 60)
    res["original"] = str(orig) if orig.exists() else "error: no frame"
    pf = placebo_ffmpeg()
    if pf:
        (out_dir / "anime4k.glsl").write_text(anime4k.mode_source(level), encoding="utf-8")
        a = out_dir / "anime4k.png"
        r = _run([pf, "-v", "error", "-y", "-init_hw_device", "vulkan", "-i", "frame.png", "-vf",
                  f"libplacebo=w={w}:h={h}:custom_shader_path=anime4k.glsl:format=rgba", "anime4k.png"], 120,
                 cwd=str(out_dir))
        res["anime4k"] = str(a) if a.exists() else "error: " + r.stderr.decode("utf-8", "replace")[-200:]
    else:
        res["anime4k"] = "error: needs the full ffmpeg (winget install Gyan.FFmpeg)"
    exe = esrgan_exe()
    if exe:
        e = out_dir / "esrgan_raw.png"
        scale = next((s for s in (2, 3, 4) if info["h"] * s >= TARGET_H), 4)
        _run([exe, "-i", str(frame), "-o", str(e), "-n", "realesr-animevideov3", "-s", str(scale)], 180,
             cwd=str(Path(exe).parent))
        ef = out_dir / "esrgan.png"
        if e.exists():
            _run([ff, "-v", "error", "-y", "-i", str(e), "-vf", f"scale={w}:{h}:flags=lanczos", str(ef)], 60)
        res["esrgan"] = str(ef) if ef.exists() else "error: Real-ESRGAN didn't run"
    else:
        res["esrgan"] = "error: Real-ESRGAN is missing"
    return res
