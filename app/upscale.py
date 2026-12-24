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

  smooth  "4K 120" / "4K 144": smooth motion + Anime4K in one file, for a screen of that rate (smooth_hz). RIFE (rife-v4.6,
        rife-ncnn-vulkan, MIT, app/tools/rife) makes the in-between frames at the video's own size, then
        Anime4K (libplacebo) makes it 4K, then the GPU encoder. Anime is drawn "on twos / threes" (here 55-65 %
        of the frames are new pictures), so repeated frames are dropped first (mpdecimate) and the motion is
        spread over the real time between new pictures - interpolating between two identical frames would do
        nothing and then jump. A picture held longer than 3 frames is a pause (still, then the motion of one
        frame); a scene cut is never blended (ffmpeg scene score). Pieces of 5 s like Real-ESRGAN (resumable).
        Arc 140T: ~2 RIFE frames/s at 1080p = many hours per episode; a big graphics card is far faster.
"""

from __future__ import annotations

import glob
import json
import os
import re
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
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".webm", ".m4v", ".mov", ".ts", ".wmv")
ENGINES = {"fast": "Anime4K", "best": "Real-ESRGAN", "smooth": "smooth motion + Anime4K",
           "smooth_best": "smooth motion + Real-ESRGAN"}
TAGS = {"fast": ("4K Anime4K",), "best": ("4K Real-ESRGAN",), "smooth": ("4K 120", "4K 144"),   # in the file names
        "smooth_best": ("4K 120 Best", "4K 144 Best")}
ALL_TAGS = tuple(t for ts in TAGS.values() for t in ts)
SMOOTH = ("smooth", "smooth_best")      # the 144 / 120 fps engines (RIFE in-between frames)
# speeds (source frames a second) measured on the development laptop (Intel Arc 140T, BASE_GPU below); on other
# graphics chips scaled by gpu_factor(); replaced by real job speeds once a job ran on this PC's chip.
# smooth_best: RIFE, then Real-ESRGAN on the ~3.6 different pictures a source frame becomes (60 % new x 6).
DEFAULT_FPS = {("fast", 720): 60.0, ("fast", 1080): 42.0, ("best", 720): 1.0, ("best", 1080): 0.53,
               ("smooth", 720): 1.2, ("smooth", 1080): 0.5, ("smooth_best", 720): 0.22, ("smooth_best", 1080): 0.11}
# graphics chips: (name contains, FP32 TFLOPS, memory GB/s). Speed ~ sqrt(compute x memory) next to BASE_GPU.
BASE_GPU = (4.6, 120.0)                 # Intel Arc 140T (Core Ultra 200H), shared LPDDR5x
GPU_SPECS = [
    ("RTX 5090", 104.8, 1792), ("RTX 5080", 56.3, 960), ("RTX 5070 Ti", 43.9, 896), ("RTX 5070", 30.9, 672),
    ("RTX 5060", 19.2, 448), ("RTX 4090", 82.6, 1008), ("RTX 4080", 48.7, 717), ("RTX 4070 Ti", 40.1, 504),
    ("RTX 4070", 29.1, 504), ("RTX 4060 Ti", 22.1, 288), ("RTX 4060", 15.1, 272), ("RTX 3090", 35.6, 936),
    ("RTX 3080", 29.8, 760), ("RTX 3070", 20.3, 448), ("RTX 3060 Ti", 16.2, 448), ("RTX 3060", 12.7, 360),
    ("RTX 3050", 9.1, 224), ("RTX 2080 Ti", 13.4, 616), ("RTX 2080 SUPER", 11.2, 496), ("RTX 2080", 10.1, 448),
    ("RTX 2070", 7.5, 448), ("RTX 2060", 6.5, 336), ("GTX 1080 Ti", 11.3, 484), ("GTX 1080", 8.9, 320),
    ("GTX 1070", 6.5, 256), ("GTX 1660", 5.0, 192), ("GTX 1650", 3.0, 128), ("RX 7900 XTX", 61.4, 960),
    ("RX 7900", 51.5, 800), ("RX 7800", 37.3, 624), ("RX 7700", 35.2, 432), ("RX 7600", 21.8, 288),
    ("RX 6900", 23.0, 512), ("RX 6800", 16.2, 512), ("RX 6700", 13.2, 384), ("RX 6600", 8.9, 224),
    ("Radeon 890M", 11.9, 120), ("Radeon 880M", 9.4, 120), ("Radeon 780M", 8.9, 120), ("Radeon 760M", 6.5, 120),
    ("Arc B580", 13.7, 456), ("Arc B570", 11.0, 380), ("Arc A770", 19.7, 560), ("Arc A750", 17.2, 512),
    ("Arc A380", 4.2, 186), ("Arc(TM) 140T", 4.6, 120), ("Arc 140T", 4.6, 120), ("Arc(TM) 130T", 4.0, 120),
    ("Arc(TM) 140V", 4.0, 136), ("Arc(TM) 130V", 3.4, 136), ("Arc(TM) Graphics", 4.5, 120),
    ("Iris(R) Xe", 2.2, 68), ("UHD Graphics", 0.8, 50),
]
MB_PER_MIN = 43.0      # 4K HEVC 10-bit CQ 27 on NVENC (measured 2026-12-02: ~1 GB per 24-min episode); about
#                       the same for both engines (the laptop's Quick Sync made smaller files: an estimate only)
SMOOTH_MB_PER_MIN = 130.0
MAX_GAP = 3            # smooth: a picture held longer than this many frames is a pause, not slow motion
SCENE_CUT = 0.3        # smooth: ffmpeg scene score above this = a cut (never blended)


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


def rife_exe() -> str | None:
    for d in (PROGRAM_DIR / "tools" / "rife", SOURCE_DIR / "tools" / "rife"):
        exe = d / "rife-ncnn-vulkan.exe"
        if exe.exists() and (d / "rife-v4.6").is_dir():
            return str(exe)
    return None


def smooth_mult(settings: dict | None = None) -> int:
    """Frames per source frame for smooth copies: 6 (24 -> 144 fps) or 5 (24 -> 120 fps): setting smooth_hz, else
    the rate the main screen is set to in Windows."""
    import display_hz
    return 5 if int((settings or {}).get("smooth_hz") or display_hz.saved_hz()) in (119, 120) else 6


def mult_hz(mult) -> int:
    """The screen a smooth copy is made for: 120 (5 frames per source frame) or 144 (6)."""
    return 120 if int(mult or 6) == 5 else 144


def short_name(engine: str, hz: int = 0) -> str:
    """What a kind of copy is called, the same everywhere: 4K Fast, 4K Best, 4K 120, 4K 120 Best."""
    return {"fast": "4K Fast", "best": "4K Best", "smooth": f"4K {hz}", "smooth_best": f"4K {hz} Best"}.get(engine, engine)


def full_name(engine: str, settings: dict | None = None, hz: int = 0) -> str:
    """4K 120 Best (smooth motion + Real-ESRGAN); hz = an existing copy's, else as new ones are made."""
    hz = hz or (mult_hz(smooth_mult(settings)) if engine in SMOOTH else 0)
    return f"{short_name(engine, hz)} ({ENGINES.get(engine, engine)})"


def missing(engine: str) -> str:
    """Why this kind of copy can't be made here ("" = it can)."""
    if engine in SMOOTH and not rife_exe():
        return "RIFE is missing (tools\\rife)."
    if engine in ("best", "smooth_best") and not esrgan_exe():
        return "Real-ESRGAN is missing (tools\\realesrgan)."
    if engine in ("fast", "smooth") and not placebo_ffmpeg():
        return "Needs the full ffmpeg: winget install Gyan.FFmpeg"
    return ""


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


def ncnn_threads(g: dict | None) -> list[str]:
    """RIFE / Real-ESRGAN threads (load:process:save). Built-in graphics: one frame at a time - the default
    1:2:2 can lose frames there (Vulkan errors), and it isn't faster on a small chip."""
    return [] if g and g.get("kind") == "discrete" else ["-j", "1:1:1"]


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
    # NVENC: 10-bit, CQ 27 with its quality tools (slowest preset, HQ tune, look-ahead, adaptive quantisation, B-frames
    # as references). Measured on Re:Zero S3E02 against a lossless 4K master (2026-12-02): 44 % smaller than the old
    # 8-bit CQ 22 / p5 (12.6 -> 7.1 Mbps) at VMAF 98.2 vs 98.6 (strict model; ~6 points = just noticeable), and 10-bit
    # gradients don't band. The encoder is far faster than the upscalers, so the slow preset costs nothing.
    nvenc_hq = ["-c:v", "hevc_nvenc", "-pix_fmt", "p010le", "-profile:v", "main10", "-cq", "27", "-preset", "p7",
                "-tune", "hq", "-rc", "vbr", "-b:v", "0", "-rc-lookahead", "32", "-spatial-aq", "1", "-temporal-aq",
                "1", "-bf", "4", "-b_ref_mode", "middle"]
    tries = [["-c:v", "hevc_qsv", "-global_quality", "22", "-preset", "medium"],
             nvenc_hq,
             ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]]
    first = 1 if ("nvidia" in name or "geforce" in name or "rtx" in name) else \
        2 if ("amd" in name or "radeon" in name) else 0
    tries.insert(0, tries.pop(first))
    # an older NVIDIA card without some of those tools: plain 10-bit NVENC right after
    tries.insert(tries.index(nvenc_hq) + 1, ["-c:v", "hevc_nvenc", "-pix_fmt", "p010le", "-profile:v", "main10",
                                             "-cq", "27", "-preset", "p5"])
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
    return {"hevc_qsv": "Intel Quick Sync (HEVC)", "hevc_nvenc": "NVIDIA NVENC (HEVC 10-bit)",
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


def out_path(src: str, engine: str = "fast", mult: int = 6) -> Path:
    p, tags = Path(src), TAGS.get(engine, TAGS["best"])
    return p.parent / "4K" / f"{p.stem} [{tags[-1] if mult_hz(mult) == 144 else tags[0]}].mkv"


def copy_hz(path) -> int:
    """120 / 144 for a smooth copy (by its name), else 0."""
    m = re.search(r" \[4K (120|144)( Best)?\]$", Path(path).stem)
    return int(m.group(1)) if m else 0


def copies(src: str) -> dict[str, Path]:
    """The 4K copies that exist of this episode: {engine: path}."""
    out = {}
    for e in ENGINES:
        f = next((p for p in (out_path(src, e, m) for m in (5, 6)) if p.exists()), None)
        if f:
            out[e] = f
    return out


def pick_copy(src: str, hz: float = 0, skip: tuple = ()) -> Path | None:
    """The 4K copy to play instead of `src` (None = none made yet). A screen of 100 Hz or more gets the
    smooth 4K 144 copies first (Best, then Anime4K); otherwise Best (Real-ESRGAN) before Fast (Anime4K), 144 last."""
    have = copies(src)
    order = ["smooth_best", "smooth", "best", "fast"] if hz >= 100 else ["best", "fast", "smooth_best", "smooth"]
    return next((have[e] for e in order if e in have and e not in skip), None)


def original_of(path: str) -> Path | None:
    """`Show\\4K\\Show S01E01 [4K Anime4K].mkv` -> `Show\\Show S01E01.<ext>` if it's there, else None."""
    p = Path(path)
    if p.parent.name != "4K":
        return None
    stem = p.stem
    tag = next((t for t in ALL_TAGS if stem.endswith(f" [{t}]")), None)
    if not tag:
        return None
    stem = stem[:-len(f" [{tag}]")]
    for f in sorted(p.parent.parent.glob(glob.escape(stem) + ".*")):
        if f.is_file() and f.suffix.lower() in VIDEO_EXT:
            return f
    return None


def gpu_factor(g: dict | None) -> tuple[float, bool]:
    """How fast this graphics chip makes 4K files next to the development laptop's Arc 140T (DEFAULT_FPS):
    (factor, known chip). Unknown: a graphics card ~2x, built-in graphics ~0.8x, CPU ~0.03x."""
    import math
    if not g:
        return 0.03, False
    name = g.get("name") or ""
    spec = next(((tf, bw) for key, tf, bw in GPU_SPECS if key.lower() in name.lower()), None)
    if spec is None:
        return {"discrete": 2.0, "integrated": 0.8, "cpu": 0.03}.get(g.get("kind"), 1.0), False
    return math.sqrt(spec[0] / BASE_GPU[0] * spec[1] / BASE_GPU[1]), True


def speeds_for(settings: dict | None) -> dict:
    """Speeds measured by real jobs - only if they were measured on the graphics chip used now."""
    s = settings or {}
    sp = s.get("upscale_speed") or {}
    on = s.get("upscale_speed_gpu")
    g = chosen_gpu(s)
    if on and g and on != g["name"]:
        return {}
    return sp


def as_144(engine: str, mult) -> float:
    """Speeds of smooth copies are kept as for 144 Hz ones (6 frames made per source frame); 120 is 5/6 of the work."""
    return int(mult or 6) / 6 if engine in SMOOTH else 1.0


def _speed_now(engine: str, near: int) -> float | None:
    """The speed of a copy of that kind being made right now."""
    for j in (_jobs.jobs if _jobs is not None else []):
        if j["engine"] == engine and j["status"] == "running" and j.get("fps") and \
                (720 if j.get("h", 1080) <= 800 else 1080) == near:
            return j["fps"] * as_144(engine, j.get("mult"))
    return None


def estimate(engine: str, height: int, duration: float, speeds: dict | None = None,
             settings: dict | None = None) -> dict:
    """{fps, seconds, mb, measured, basis} for a video of that height and length. With [settings]: real job speeds
    on this PC's graphics chip if any, else the laptop's speeds scaled to this chip (gpu_factor)."""
    near = 720 if height <= 800 else 1080
    key = f"{engine}_{near}"
    if settings is not None:
        speeds = speeds_for(settings)
    fps = (speeds or {}).get(key) or (_speed_now(engine, near) if settings is not None else None)
    measured = fps is not None
    basis = "measured on this PC"
    if not measured:
        fps = DEFAULT_FPS[(engine, near)]
        if settings is not None:
            g = chosen_gpu(settings)
            f, known = gpu_factor(g)
            fps *= f
            basis = (f"estimate for {g['name'] if g else 'this PC'}" +
                     ("" if known else " (unknown chip - rough)") + " - exact after the first job")
        else:
            basis = "estimate"
    if settings is not None:
        fps /= as_144(engine, smooth_mult(settings))
    frames = duration * 23.976
    mb = SMOOTH_MB_PER_MIN if engine in SMOOTH else MB_PER_MIN
    return {"fps": fps, "seconds": frames / fps if fps else 0, "mb": duration / 60 * mb, "measured": measured,
            "basis": basis}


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
        self.procs: set[subprocess.Popen] = set()   # every running tool (Best overlaps up to 3) - Pause stops all
        self.thread: threading.Thread | None = None
        try:
            self.jobs = [Job(j) for j in json.loads(self.file.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            self.jobs = []
        for j in self.jobs:
            if j["status"] == "running":       # the app was closed while it ran: go on from where it was
                j["status"] = "queued"
            if j["engine"] in SMOOTH and j["status"] != "cancelled":
                self._right_name(j)

    @staticmethod
    def _right_name(j: Job):
        """Copies made for 120 Hz were named 144 until 2026-12-04: the job's file (and its subtitles) get the right name."""
        old, new = Path(j["out"]), out_path(j["src"], j["engine"], j.get("mult") or 6)
        if old == new:
            return
        if j["status"] == "done" and old.exists():
            if new.exists():
                return
            try:
                os.rename(old, new)
            except OSError:                        # playing right now: next time
                return
            for f in old.parent.glob(glob.escape(old.stem) + ".*"):
                try:
                    os.rename(f, f.with_name(new.stem + f.name[len(old.stem):]))
                except OSError:
                    pass
        j["out"] = str(new)

    # ------------------------------------------------------------------ list
    def save(self):
        with self.lock:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.jobs, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.file)

    def add(self, src: str, engine: str, level: str = "balanced", mult: int = 6, limit: int = 0) -> Job:
        with self.lock:
            for j in self.jobs:
                if j["src"] == src and j["engine"] == engine and j["status"] in ("queued", "running", "paused"):
                    return j
            j = Job(id=uuid.uuid4().hex[:10], src=src, out=str(out_path(src, engine, mult)), engine=engine, level=level,
                    status="queued", done=0, total=0, fps=0.0, error="", added=time.time(), finished=0)
            if engine in SMOOTH:
                j["mult"] = mult
            if limit:
                j["limit"] = limit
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

    def move(self, jid: str, step: int):
        """Earlier (step -1) / later (+1) among the unfinished jobs; the first waiting one is made next. When a
        waiting job ends up above the one being made, it takes over now: that one goes back to waiting (its
        finished pieces stay; at most the piece in progress is made again)."""
        with self.lock:
            j = self.get(jid)
            live = [x for x in self.jobs if x["status"] not in ("done", "cancelled")]
            if not j or j not in live:
                return
            t = live.index(j) + step
            if not 0 <= t < len(live):
                return
            a, b = self.jobs.index(j), self.jobs.index(live[t])
            self.jobs[a], self.jobs[b] = self.jobs[b], self.jobs[a]
            run = next((x for x in self.jobs if x["status"] == "running"), None)
            first = next((x for x in self.jobs if x["status"] in ("queued", "running")), None)
            if run is not None and first is not run:
                run["status"] = "queued"
                self._interrupt()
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
        for p in list(self.procs) + [self.proc]:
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
                elif j["engine"] in SMOOTH:
                    self._smooth(j)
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
            g = chosen_gpu(self.settings)
            if g and self.settings.get("upscale_speed_gpu") not in (None, g["name"]):
                sp = {}                             # another graphics chip now: its own speeds
            sp[f"{j['engine']}_{near}"] = round(j["fps"] * as_144(j["engine"], j.get("mult")), 2)
            self.settings["upscale_speed"] = sp
            if g:
                self.settings["upscale_speed_gpu"] = g["name"]
            try:
                self.save_settings()
            except Exception:  # noqa: BLE001
                pass

    def _check_frames(self, cmd: list, out: Path, want: int, what: str, cwd: str):
        """RIFE / Real-ESRGAN can end "successfully" with frames missing (Vulkan errors like vkCreateFence -4 when
        they work on several frames at once - seen on Intel Arc after a driver hiccup). Count what they wrote; if
        short, do it again one frame at a time (-j 1:1:1); still short = the job fails instead of a broken file."""
        def count():
            try:
                return sum(1 for _ in os.scandir(out))
            except OSError:
                return 0
        if count() >= want:
            return
        got = count()
        for f in list(os.scandir(out)):
            os.unlink(f.path)
        retry = [a for a in cmd]
        if "-j" in retry:
            retry[retry.index("-j") + 1] = "1:1:1"
        else:
            retry += ["-j", "1:1:1"]
        self._wait(self._popen(retry, cwd=cwd, low=True), what + " (again, one frame at a time)")
        if count() < want:
            raise RuntimeError(f"{what} wrote only {count()} of {want} frames (first try {got}) - "
                               "the graphics driver may need a restart (Win+Ctrl+Shift+B)")

    def _popen(self, cmd, cwd=None, low=False) -> subprocess.Popen:
        if self.stop.is_set():
            raise Stopped()
        flags = NO_WINDOW | (BELOW_NORMAL if low else 0)
        p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
        self.proc = p
        self.procs.add(p)
        if self.stop.is_set():   # (Pause pressed while it was starting: _interrupt may have missed it)
            p.kill()
        return p

    def _wait(self, p: subprocess.Popen, what: str, progress=None) -> str:
        err: list[bytes] = []
        t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
        t.start()
        for line in iter(p.stdout.readline, b""):
            if progress is not None:
                progress(line.decode("utf-8", "replace").strip())
        p.wait()
        t.join(5)
        self.procs.discard(p)
        if self.proc is p:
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
        # The three steps of a piece overlap: while the GPU upscales piece N, ffmpeg already reads piece N+1's
        # frames and encodes piece N-1 (one after the other, the GPU sat idle ~8 s of every ~38 s piece on the
        # 2080 Ti). Same frames, same model, same encoder settings: the file is identical, only made sooner.
        # Each piece has its own folders (in_N / out_N), removed once its piece is encoded.
        for d in work.iterdir():   # (folders of an earlier run: "in" / "out" before 2026-12-02, in_N / out_N)
            if d.is_dir() and (d.name in ("in", "out") or d.name.startswith(("in_", "out_"))):
                shutil.rmtree(d, ignore_errors=True)
        todo = [i for i in range(n_chunks) if not (work / f"seg_{i:05d}.mkv").exists()]
        scale_vf = [] if info["h"] * scale == h else ["-vf", f"scale={w}:{h}:flags=lanczos"]

        def frames(i):
            """Piece i's frames as PNGs; False = none (the last piece's count was an estimate)."""
            first = i * per
            fin = work / f"in_{i}"
            shutil.rmtree(fin, ignore_errors=True)
            fin.mkdir()
            seek = [] if first == 0 else ["-ss", f"{(first - 0.5) / fps:.4f}"]
            self._wait(self._popen([ff, "-v", "error", "-y", *seek, "-i", j["src"], "-map", "0:v:0",
                                    "-frames:v", str(min(per, total - first)), "-fps_mode", "passthrough",
                                    str(fin / "%06d.png")]), "ffmpeg (frames)")
            if any(fin.iterdir()):
                return True
            if i == n_chunks - 1:
                return False
            raise RuntimeError(f"no frames read at {first / fps:.0f} s")

        def encode(i):
            seg, fout = work / f"seg_{i:05d}.mkv", work / f"out_{i}"
            tmp = seg.with_suffix(".tmp.mkv")
            self._wait(self._popen([ff_enc, "-v", "error", "-y", "-framerate", str(fps), "-start_number", "1",
                                    "-i", str(fout / "%06d.png"), *scale_vf, "-pix_fmt", "nv12", *enc,
                                    str(tmp)]), "ffmpeg (encode piece)")
            os.replace(tmp, seg)
            shutil.rmtree(fout, ignore_errors=True)
            with self.lock:
                self.save()

        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(2, thread_name_prefix="upscale-io")
        reading = pool.submit(frames, todo[0]) if todo else None
        encoding = None
        try:
            for k, i in enumerate(todo):
                has_frames = reading.result()
                reading = pool.submit(frames, todo[k + 1]) if k + 1 < len(todo) and has_frames else None
                fin, fout = work / f"in_{i}", work / f"out_{i}"
                if not has_frames:
                    shutil.rmtree(fin, ignore_errors=True)
                    break
                shutil.rmtree(fout, ignore_errors=True)
                fout.mkdir()
                ecmd = [exe, "-i", str(fin), "-o", str(fout), "-n", "realesr-animevideov3", "-s", str(scale),
                        "-f", "png", *(["-g", str(gpu["index"])] if gpu else []), *ncnn_threads(gpu)]
                base = j["done"]
                p = self._popen(ecmd, cwd=str(Path(exe).parent), low=True)
                watch = threading.Event()

                def count_out(base=base, fout=fout):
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
                want = sum(1 for _ in os.scandir(fin))
                self._check_frames(ecmd, fout, want, "Real-ESRGAN", str(Path(exe).parent))
                shutil.rmtree(fin, ignore_errors=True)
                if encoding is not None:
                    encoding.result()      # piece N-1 encoded (an error there stops the job here)
                encoding = pool.submit(encode, i)
                j["done"] = base + want   # (count_out may lag 2 s)
                el = time.time() - t0
                j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
                self.changed.emit()
            if encoding is not None:
                encoding.result()
        finally:
            # a failure / Pause: wait for the other steps (Pause has killed their tools: seconds at most)
            for f in (reading, encoding):
                if f is not None:
                    try:
                        f.result()
                    except Exception:
                        pass
            pool.shutdown(wait=True)
        j["done"] = sum(min(per, total - k * per) for k in range(n_chunks) if (work / f"seg_{k:05d}.mkv").exists())
        for d in work.iterdir():
            if d.is_dir() and d.name.startswith(("in_", "out_")):
                shutil.rmtree(d, ignore_errors=True)
        lst = work / "list.txt"
        lst.write_text("".join(f"file 'seg_{i:05d}.mkv'\n" for i in range(n_chunks)
                               if (work / f"seg_{i:05d}.mkv").exists()), encoding="utf-8")
        out = Path(j["out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(out) + ".part.mkv")
        self._wait(self._popen([ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt",
                                "-i", j["src"], "-map", "0:v", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
                                "-c:v", "copy", *self._streams(info), str(part)], cwd=str(work)), "ffmpeg (join)")
        self._finish(j, part)
        shutil.rmtree(work, ignore_errors=True)


    # ------------------------------------------------------------------ smooth: RIFE + Anime4K in pieces
    def _smooth(self, j: Job):
        import anime4k
        exe = rife_exe()
        if not exe:
            raise RuntimeError("RIFE is missing (tools/rife)")
        best = j["engine"] == "smooth_best"        # Real-ESRGAN on the pictures shown instead of Anime4K
        esr = esrgan_exe() if best else None
        if best and not esr:
            raise RuntimeError("Real-ESRGAN is missing (tools/realesrgan)")
        ff = placebo_ffmpeg() or (find_tool("ffmpeg") if best else None)
        if not ff:
            raise RuntimeError("no ffmpeg with libplacebo here - install the full build: winget install Gyan.FFmpeg")
        info = probe(j["src"])
        if not info["h"]:
            raise RuntimeError("can't read the video")
        fps, total, mult = info["fps"], info["frames"], int(j.get("mult") or 6)
        # a 60 (or 50 / 30) fps file of 24 fps anime (repeated frames): back to 23.976 first, else 6x = 360 fps
        resample = ""
        if fps > 31:
            fps = Fraction(24000, 1001)
            total = int(info["duration"] * fps)
            resample = f"fps={fps.numerator}/{fps.denominator},"
        if j.get("limit"):                                   # (tests / samples: only the first N frames)
            total = min(total, int(j["limit"]))
        w, h = out_size(info["w"], info["h"])
        per = max(1, int(round(CHUNK_S * fps)))
        n_chunks = (total + per - 1) // per
        work = self.work / j["id"]
        work.mkdir(parents=True, exist_ok=True)
        (work / "anime4k.glsl").write_text(anime4k.mode_source(j.get("level") or "balanced"), encoding="utf-8")
        gpu = chosen_gpu(self.settings)
        j["gpu"] = gpu_text(gpu)
        enc = video_encoder(ff, gpu)
        dev = "vulkan" + (f"=vk:{gpu['index']}" if gpu else "")
        model = str(Path(exe).parent / "rife-v4.6")
        esr_scale = next((s for s in (2, 3, 4) if info["h"] * s >= TARGET_H), 4)
        rife_share = 0.25 if best else 0.95        # progress: RIFE, then (Best) Real-ESRGAN
        j.update(total=total, h=info["h"], out_fps=float(fps * mult))
        j["done"] = sum(min(per, total - i * per) for i in range(n_chunks) if (work / f"seg_{i:05d}.mkv").exists())
        self.changed.emit()
        t0, start_done = time.time(), j["done"]
        for i in range(n_chunks):
            seg = work / f"seg_{i:05d}.mkv"
            if seg.exists():
                continue
            first = i * per
            count = min(per, total - first)
            ahead = 1 if first + count < info["frames"] else 0   # the next piece's first frame ends the last motion
            fin, kin, kout, seq, kref, kup = (work / d for d in ("in", "kin", "kout", "seq", "kref", "kup"))
            for d in (fin, kin, kout, seq, kref, kup):
                shutil.rmtree(d, ignore_errors=True)
                d.mkdir()
            seek = [] if first == 0 else ["-ss", f"{(first - 0.5) / fps:.4f}"]
            graph = (f"[0:v]{resample}trim=end_frame={count + ahead},setpts=N,split=3[a][b][c];"
                     f"[b]mpdecimate,showinfo@dup[bo];[c]select='gte(scene\\,0)',metadata@cut=print:key=lavfi.scene_score[co]")
            log = self._wait(self._popen([ff, "-hide_banner", "-v", "info", "-y", *seek, "-i", j["src"],
                                          "-filter_complex", graph, "-map", "[a]", "-fps_mode", "passthrough",
                                          str(fin / "%06d.png"), "-map", "[bo]", "-f", "null", "-",
                                          "-map", "[co]", "-f", "null", "-"]), "ffmpeg (frames)")
            have = len(os.listdir(fin))
            if not have:
                if i == n_chunks - 1:   # the count was an estimate: the video ended a few frames earlier
                    break
                raise RuntimeError(f"no frames read at {first / fps:.0f} s")
            kept, cuts = smooth_marks(log)
            plan = smooth_plan(have, min(count, have), kept, cuts, mult)
            for n, k in enumerate(plan["keys"]):
                os.replace(fin / f"{k + 1:06d}.png", kin / f"{n + 1:08d}.png")
            nk = len(plan["keys"])
            j["new_pictures"] = j.get("new_pictures", 0) + len(kept)
            j["frames_seen"] = j.get("frames_seen", 0) + min(count, have)
            if nk > 1:
                rcmd = [exe, "-i", str(kin), "-o", str(kout), "-m", model, "-n", str(nk * mult),
                        *(["-g", str(gpu["index"])] if gpu else []), *ncnn_threads(gpu)]
                p = self._popen(rcmd, cwd=str(Path(exe).parent), low=True)
                watch = threading.Event()

                def count_out(base=j["done"], want=nk * mult):
                    while not watch.wait(2):
                        try:
                            got = sum(1 for _ in os.scandir(kout))
                        except OSError:
                            continue
                        j["done"] = base + int(count * rife_share * got / want)
                        el = time.time() - t0
                        j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
                        self.changed.emit()

                threading.Thread(target=count_out, daemon=True).start()
                try:
                    self._wait(p, "RIFE")
                finally:
                    watch.set()
                self._check_frames(rcmd, kout, nk * mult, "RIFE", str(Path(exe).parent))
                name = lambda o: kout / f"{o + 1:08d}.png"      # noqa: E731
            else:
                name = lambda o: kin / "00000001.png"            # noqa: E731
            if best:   # Real-ESRGAN only on the pictures the 144 fps file shows (not on held repeats)
                used = sorted(set(plan["slots"]))
                for o in used:
                    try:
                        os.link(name(o), kref / f"{o + 1:08d}.png")
                    except OSError:
                        shutil.copyfile(name(o), kref / f"{o + 1:08d}.png")
                ucmd = [esr, "-i", str(kref), "-o", str(kup), "-n", "realesr-animevideov3",
                        "-s", str(esr_scale), "-f", "png", *(["-g", str(gpu["index"])] if gpu else []),
                        *ncnn_threads(gpu)]
                p = self._popen(ucmd, cwd=str(Path(esr).parent), low=True)
                watch = threading.Event()

                def count_up(base=j["done"] - int(count * rife_share) if nk > 1 else j["done"], want=len(used)):
                    while not watch.wait(2):
                        try:
                            got = sum(1 for _ in os.scandir(kup))
                        except OSError:
                            continue
                        j["done"] = base + int(count * (rife_share + (0.95 - rife_share) * got / max(1, want)))
                        el = time.time() - t0
                        j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
                        self.changed.emit()

                threading.Thread(target=count_up, daemon=True).start()
                try:
                    self._wait(p, "Real-ESRGAN")
                finally:
                    watch.set()
                self._check_frames(ucmd, kup, len(used), "Real-ESRGAN", str(Path(esr).parent))
                name = lambda o: kup / f"{o + 1:08d}.png"          # noqa: E731
            for s_, o in enumerate(plan["slots"]):
                try:
                    os.link(name(o), seq / f"{s_ + 1:07d}.png")
                except OSError:
                    shutil.copyfile(name(o), seq / f"{s_ + 1:07d}.png")
            tmp = seg.with_suffix(".tmp.mkv")
            if best:
                scale_vf = [] if info["h"] * esr_scale == h else ["-vf", f"scale={w}:{h}:flags=lanczos"]
                self._wait(self._popen([ff, "-v", "error", "-y", "-framerate", str(fps * mult), "-start_number", "1",
                                        "-i", str(seq / "%07d.png"), *scale_vf, "-pix_fmt", "nv12", *enc, str(tmp)],
                                       cwd=str(work)), "ffmpeg (encode piece)")
            else:
                self._wait(self._popen([ff, "-v", "error", "-y", "-init_hw_device", dev, "-filter_hw_device", "vk",
                                        "-framerate", str(fps * mult), "-start_number", "1",
                                        "-i", str(seq / "%07d.png"),
                                        "-vf", f"libplacebo=w={w}:h={h}:custom_shader_path=anime4k.glsl:format=nv12",
                                        *enc, str(tmp)], cwd=str(work)), "ffmpeg (Anime4K + encode piece)")
            os.replace(tmp, seg)
            j["done"] = sum(min(per, total - k * per) for k in range(i + 1) if (work / f"seg_{k:05d}.mkv").exists())
            el = time.time() - t0
            j["fps"] = (j["done"] - start_done) / el if el > 5 else 0.0
            with self.lock:
                self.save()
            self.changed.emit()
        for d in ("in", "kin", "kout", "seq", "kref", "kup"):
            shutil.rmtree(work / d, ignore_errors=True)
        lst = work / "list.txt"
        lst.write_text("".join(f"file 'seg_{i:05d}.mkv'\n" for i in range(n_chunks)
                               if (work / f"seg_{i:05d}.mkv").exists()), encoding="utf-8")
        out = Path(j["out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(out) + ".part.mkv")
        cut = ["-t", f"{total / fps:.3f}"] if total < info["frames"] else []
        self._wait(self._popen([ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt",
                                "-i", j["src"], "-map", "0:v", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
                                "-c:v", "copy", *self._streams(info), *cut, str(part)], cwd=str(work)), "ffmpeg (join)")
        self._finish(j, part)
        shutil.rmtree(work, ignore_errors=True)


def smooth_marks(log: str) -> tuple[set, set]:
    """From the frames pass: (frames that are new pictures, frames that start a new scene), 0-based in the piece."""
    import re
    kept, cuts, pts = set(), set(), None
    for line in log.splitlines():
        m = re.search(r"\[showinfo@dup @[^\]]*\]\s*n:\s*\d+\s+pts:\s*(\d+)", line)
        if m:
            kept.add(int(m.group(1)))
            continue
        m = re.search(r"\[metadata@cut @[^\]]*\]\s*frame:\s*\d+\s+pts:\s*(\d+)", line)
        if m:
            pts = int(m.group(1))
            continue
        m = re.search(r"\[metadata@cut @[^\]]*\]\s*lavfi\.scene_score=([\d.]+)", line)
        if m and pts is not None and float(m.group(1)) > SCENE_CUT:
            cuts.add(pts)
    return kept, cuts


def smooth_plan(have: int, count: int, kept: set, cuts: set, mult: int) -> dict:
    """Which frames go to RIFE and which RIFE output fills each of the piece's count*mult output frames.

    keys: source frames (0-based) given to RIFE, in order (the new pictures + the first frame + the look-ahead
    frame). RIFE's output o is at position o/mult between keys[o // mult] and the next key. Each key pair is
    placed in real time: a picture held g frames (g <= MAX_GAP) moves over all g frames; held longer = still,
    then the motion of one frame; ending in a scene cut = still (no blend). slots: the RIFE output (index)
    shown in each output frame - the latest one that has started by then."""
    keys = sorted({0} | {k for k in (kept | cuts) if 0 <= k < min(have, count)})
    if have > count:
        keys.append(count)                     # the look-ahead frame (next piece's first) closes the last gap
    events = []                                 # (time in source frames, RIFE output)
    for p, ka in enumerate(keys):
        base = p * mult
        if p + 1 >= len(keys):
            events.append((ka, base))
            break
        kb = keys[p + 1]
        g = kb - ka
        if kb in cuts:
            events.append((ka, base))
        elif g <= MAX_GAP:
            events += [(ka + g * s / mult, base + s) for s in range(mult)]
        else:
            events.append((ka, base))
            events += [(kb - 1 + s / mult, base + s) for s in range(1, mult)]
    slots, e = [], 0
    for s in range(count * mult):
        t = s / mult + 1e-6
        while e + 1 < len(events) and events[e + 1][0] <= t:
            e += 1
        slots.append(events[e][1])
    return {"keys": keys, "slots": slots}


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
