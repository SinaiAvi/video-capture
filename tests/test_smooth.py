"""4K 144 files (upscale.py engine "smooth": RIFE in-between frames + Anime4K), Auto 4K for a series
(auto_download.auto_4k, upscale_menu.queue) and the screen's refresh rate (display_hz.py)."""
import os
import subprocess
import time
from pathlib import Path

from helpers import check, find_tool, finish, fresh_dir

D = fresh_dir("smooth")
os.environ["VC_DATA_DIR"] = str(D / "data")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
import display_hz  # noqa: E402
import upscale  # noqa: E402
import upscale_menu  # noqa: E402

FF = find_tool("ffmpeg")

# ---------------------------------------------------------------- the plan (which frame shows when)
# drawn on twos: new pictures at 0, 2, 4 -> each pair moves over 2 frames (12 outputs, each RIFE frame twice)
p = upscale.smooth_plan(7, 6, {0, 2, 4}, set(), 6)
check("twos: new pictures + look-ahead go to RIFE", p["keys"] == [0, 2, 4, 6], p["keys"])
check("twos: the motion is spread over both frames (each in-between shown 2x at 144)",
      p["slots"][:12] == [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5] and len(p["slots"]) == 36, p["slots"][:12])
p = upscale.smooth_plan(4, 3, {0}, set(), 6)
check("threes: spread over 3 frames", p["slots"][:18] == [s // 3 for s in range(18)], p["slots"])
p = upscale.smooth_plan(9, 8, {0, 8}, set(), 6)
check("a long hold stays still, then moves in the last frame",
      p["slots"][:42] == [0] * 42 and p["slots"][42:48] == [0, 1, 2, 3, 4, 5], p["slots"])
p = upscale.smooth_plan(5, 4, {0, 1, 2, 3}, {2}, 6)
check("a scene cut is never blended", p["slots"][6:12] == [6] * 6 and p["slots"][12] == 12, p["slots"][:18])
p = upscale.smooth_plan(4, 4, {0, 1, 2, 3}, set(), 5)
check("last piece (nothing after): the last picture is held, 120 Hz = 5 per frame",
      len(p["slots"]) == 20 and p["slots"][-5:] == [15] * 5, p["slots"])
kept, cuts = upscale.smooth_marks("[showinfo@dup @ 0000020] n:   2 pts:     17 pts_time:0.70\n"
                                  "[metadata@cut @ 0000021] frame:8    pts:8       pts_time:0.33\n"
                                  "[metadata@cut @ 0000021] lavfi.scene_score=0.012000\n"
                                  "[metadata@cut @ 0000021] frame:9    pts:9       pts_time:0.37\n"
                                  "[metadata@cut @ 0000021] lavfi.scene_score=0.640000\n"
                                  "[Parsed_null_1 @ 1] n: 4 pts: 3")
check("frames pass read (new pictures, cuts)", kept == {17} and cuts == {9}, (kept, cuts))
import display_hz  # noqa: E402
_saved = display_hz.saved_hz
check("120 Hz setting = 5 frames each, 144 = 6", upscale.smooth_mult({"smooth_hz": 120}) == 5
      and upscale.smooth_mult({"smooth_hz": 144}) == 6)
_got = []
for _hz in (120, 119, 144, 60, 0):
    display_hz.saved_hz = lambda dev=None, hz=_hz: hz
    _got.append(upscale.smooth_mult({}))
check("no setting: as the screen is set in Windows", _got == [5, 5, 6, 6, 6], str(_got))
display_hz.saved_hz = _saved
check("file name", upscale.out_path(r"C:\x\Show S01E01.mkv", "smooth").name == "Show S01E01 [4K 144].mkv"
      and upscale.out_path(r"C:\x\Show S01E01.mkv", "smooth_best", 5).name == "Show S01E01 [4K 120 Best].mkv")
check("one name everywhere, with the real rate", upscale.full_name("smooth_best", {"smooth_hz": 120})
      == "4K 120 Best (smooth motion + Real-ESRGAN)" and upscale.short_name("smooth", 144) == "4K 144"
      and upscale.copy_hz("a/4K/Show S01E01 [4K 120 Best].mkv") == 120 and upscale.copy_hz("Show [4K Anime4K].mkv") == 0)
(D / "old").mkdir(parents=True, exist_ok=True)
(D / "old" / upscale.JOBS_FILE).write_text(__import__("json").dumps([
    {"id": "a", "src": r"C:\x\Show S01E02.mkv", "out": r"C:\x\4K\Show S01E02 [4K 144 Best].mkv",
     "engine": "smooth_best", "mult": 5, "status": "running"}]), encoding="utf-8")
_j = upscale.Jobs(data_dir=D / "old", settings={}).jobs[0]
check("a 120 copy started before this: its file gets the right name",
      _j["out"].endswith("Show S01E02 [4K 120 Best].mkv") and _j["status"] == "queued", _j["out"])
_f = D / "old" / "4K"
_f.mkdir()
for _x in (".mkv", ".he.srt"):
    (_f / f"Show S01E03 [4K 144 Best]{_x}").write_bytes(b"x")
(D / "old" / upscale.JOBS_FILE).write_text(__import__("json").dumps([
    {"id": "b", "src": str(D / "old" / "Show S01E03.mkv"), "out": str(_f / "Show S01E03 [4K 144 Best].mkv"),
     "engine": "smooth_best", "mult": 5, "status": "done"}]), encoding="utf-8")
_j = upscale.Jobs(data_dir=D / "old", settings={}).jobs[0]
check("... a finished one is renamed, with its subtitles", sorted(p.name for p in _f.iterdir())
      == ["Show S01E03 [4K 120 Best].he.srt", "Show S01E03 [4K 120 Best].mkv"] and "4K 120" in _j["out"], _j["out"])
_t = [upscale.estimate("smooth", 1080, 1440, settings={"smooth_hz": h, "upscale_speed": {"smooth_1080": 1.0}})["seconds"]
      for h in (120, 144)]
check("120 takes 5/6 of the time of 144", abs(_t[0] / _t[1] - 5 / 6) < 0.001, _t)

# ---------------------------------------------------------------- which file plays: the 4K copy first
pk = D / "pick" / "Show S01E05.mp4"
(pk.parent / "4K").mkdir(parents=True)
pk.write_bytes(b"x")
check("no copy -> None", upscale.pick_copy(str(pk), 144) is None)
fast_c = upscale.out_path(str(pk), "fast")
fast_c.write_bytes(b"x")
check("only Fast -> Fast", upscale.pick_copy(str(pk), 60) == fast_c)
best_c = upscale.out_path(str(pk), "best")
best_c.write_bytes(b"x")
sm_c = upscale.out_path(str(pk), "smooth")
sm_c.write_bytes(b"x")
check("60 Hz screen: Best before Fast, 144 last", upscale.pick_copy(str(pk), 60) == best_c)
check("120/144 Hz screen: the smooth 4K 144 copy", upscale.pick_copy(str(pk), 120) == sm_c
      and upscale.pick_copy(str(pk), 144) == sm_c)
check("copy -> the episode's own file (any extension)", upscale.original_of(str(sm_c)) == pk
      and upscale.original_of(str(fast_c)) == pk)
check("not a copy -> None", upscale.original_of(str(pk)) is None
      and upscale.original_of(str(pk.parent / "4K" / "Other [4K Anime4K].mkv")) is None)

# ---------------------------------------------------------------- estimates for THIS PC's graphics chip
f, known = upscale.gpu_factor({"name": "NVIDIA GeForce RTX 2080 Ti", "kind": "discrete"})
check("RTX 2080 Ti: known, ~3.9x the laptop's Arc 140T", known and 3.5 < f < 4.3, f)
check("Arc 140T itself = 1x", abs(upscale.gpu_factor({"name": "Intel(R) Arc(TM) 140T GPU (16GB)",
                                                       "kind": "integrated"})[0] - 1) < 0.01)
check("unknown card ~2x, unknown built-in ~0.8x (rough)",
      upscale.gpu_factor({"name": "Mystery GPU", "kind": "discrete"}) == (2.0, False)
      and upscale.gpu_factor({"name": "Mystery iGPU", "kind": "integrated"}) == (0.8, False))
real_chosen = upscale.chosen_gpu
upscale.chosen_gpu = lambda s=None: {"name": "NVIDIA GeForce RTX 2080 Ti", "kind": "discrete", "index": 0}
e = upscale.estimate("best", 1080, 1440, settings={})
check("estimate on the 2080 Ti: scaled + says so", abs(e["fps"] - 0.53 * f) < 0.01 and not e["measured"]
      and "2080 Ti" in e["basis"], e)
e = upscale.estimate("best", 1080, 1440, settings={"upscale_speed": {"best_1080": 0.4},
                                                   "upscale_speed_gpu": "Intel(R) Arc(TM) 140T GPU (16GB)"})
check("speeds measured on another chip aren't used", not e["measured"] and e["fps"] > 1, e)
e = upscale.estimate("best", 1080, 1440, settings={"upscale_speed": {"best_1080": 2.5},
                                                   "upscale_speed_gpu": "NVIDIA GeForce RTX 2080 Ti"})
check("speeds measured on this chip are used", e["measured"] and e["fps"] == 2.5 and "measured" in e["basis"], e)
check("every engine has estimates (720 / 1080)", all((k, n) in upscale.DEFAULT_FPS for k in upscale.ENGINES
                                                     for n in (720, 1080)))
check("4K 144 Best is the slowest", upscale.DEFAULT_FPS[("smooth_best", 1080)] < upscale.DEFAULT_FPS[("best", 1080)]
      and upscale.DEFAULT_FPS[("smooth_best", 1080)] < upscale.DEFAULT_FPS[("smooth", 1080)])
upscale.chosen_gpu = real_chosen

# ---------------------------------------------------------------- RIFE / Real-ESRGAN losing frames
import sys  # noqa: E402
fake = D / "fake_ncnn.py"   # writes 3 of 5 frames with several threads, all 5 one frame at a time (like RIFE did)
fake.write_text("import sys, pathlib\nout = pathlib.Path(sys.argv[1])\nn = 5 if '1:1:1' in sys.argv else 3\n"
                "for i in range(n):\n    (out / f'{i:08d}.png').write_bytes(b'x')\n", encoding="utf-8")
fo = D / "fake_out"
fo.mkdir()
Jc = upscale.Jobs(data_dir=D / "data_chk", settings={})
(fo / "a.png").write_bytes(b"x")
for i in range(2):
    (fo / f"{i:08d}.png").write_bytes(b"x")
Jc._check_frames([sys.executable, str(fake), str(fo)], fo, 5, "RIFE", str(D))
check("frames missing after RIFE -> done again one frame at a time, all there",
      sorted(p.name for p in fo.iterdir()) == [f"{i:08d}.png" for i in range(5)], sorted(p.name for p in fo.iterdir()))
try:
    Jc._check_frames([sys.executable, str(fake), str(fo), "-j", "1:2:2"], fo, 7, "RIFE", str(D))
    ok = False
except RuntimeError as e:
    ok = "only 5 of 7" in str(e)
check("still missing -> the job fails (no broken file)", ok)
check("built-in graphics: one frame at a time; a graphics card: the default",
      upscale.ncnn_threads({"kind": "integrated"}) == ["-j", "1:1:1"] and upscale.ncnn_threads({"kind": "discrete"}) == [])

# ---------------------------------------------------------------- the screen's refresh rate
check("24 fps fits 144 / 120 / 48 Hz evenly, not 60", display_hz.evenly(144, 23.976) and display_hz.evenly(120, 23.976)
      and display_hz.evenly(48, 23.976) and not display_hz.evenly(60, 23.976))
check("119 Hz (= 119.88) fits 23.976 fps", display_hz.evenly(119, 23.976))
check("pick: the highest even rate", display_hz.pick_for(23.976, [60, 120, 144, 165]) == 144
      and display_hz.pick_for(23.976, [60, 120]) == 120 and display_hz.pick_for(29.97, [60, 75]) == 60)
check("pick: none even -> the highest", display_hz.pick_for(23.976, [60, 75]) == 75)
d = display_hz.describe(None, 23.976)
check("this screen read (Hz now, its best, rates)", d["hz"] > 0 and d["best"] >= d["hz"] and d["hz"] in d["rates"], d)

# ---------------------------------------------------------------- a real 4K 144 file (tiny, drawn on twos)
tools_ok = bool(upscale.rife_exe() and upscale.placebo_ffmpeg())
check("RIFE + ffmpeg with libplacebo here", tools_ok, (upscale.rife_exe(), upscale.placebo_ffmpeg()))
src = D / "lib" / "Show" / "Show S01E01.mkv"
src.parent.mkdir(parents=True)
subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12,fps=24000/1001",
                "-f", "lavfi", "-i", "sine=f=440", "-t", "2.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(src)], check=True)
if tools_ok:
    upscale.CHUNK_S = 1.0                     # 3 pieces: look-ahead between pieces, resumable
    settings = {"smooth_hz": 144}
    J = upscale.Jobs(data_dir=D / "data", settings=settings)
    j = J.add(str(src), "smooth", "fast", mult=upscale.smooth_mult(settings))
    t0 = time.time()
    while j["status"] in ("queued", "running") and time.time() - t0 < 900:
        app.processEvents()
        time.sleep(0.2)
    out = Path(j["out"])
    check("4K 144 file made", j["status"] == "done" and out.exists(), j.get("error"))
    if out.exists():
        r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-count_frames", "-show_entries",
                            "stream=codec_type,width,height,avg_frame_rate,nb_read_frames", "-of", "compact", str(out)],
                           capture_output=True, text=True)
        txt = r.stdout
        rate = next(x.split("avg_frame_rate=")[1].split("|")[0] for x in txt.splitlines() if "video" in x)
        num, den = (int(v) for v in rate.split("/"))
        check("4K, 143.86 fps, sound kept", "width=3840|height=2160" in txt and abs(num / den - 143.856) < 0.3
              and "codec_type=audio" in txt, txt)
        frames = int(next(x.split("nb_read_frames=")[1].split("|")[0] for x in txt.splitlines() if "video" in x))
        check("6 frames for every source frame", abs(frames - 60 * 6) <= 6, frames)
        u = subprocess.run([FF, "-v", "error", "-i", str(out), "-vf", "scale=320:-2,mpdecimate", "-f", "null", "-",
                            "-stats"], capture_output=True, text=True)
        uniq = [x for x in u.stderr.replace("\r", "\n").split("\n") if x.startswith("frame=")]
        n = int(uniq[-1].split("=")[1].split()[0]) if uniq else 0
        check("motion really smoother: far more different pictures than the 30 drawn ones", n >= 120, n)
    check("no pieces left behind", not any((D / "data" / "upscale").glob("*/seg_*")))
    check("speed remembered", "smooth_720" in (settings.get("upscale_speed") or {}), settings.get("upscale_speed"))
    check("speed remembered for this graphics chip", settings.get("upscale_speed_gpu")
          == (upscale.chosen_gpu(settings) or {}).get("name"), settings.get("upscale_speed_gpu"))

    # ---- 4K 144 Best: RIFE, then Real-ESRGAN on the pictures shown
    if upscale.esrgan_exe():
        j = J.add(str(src), "smooth_best", "fast", mult=upscale.smooth_mult(settings))
        t0 = time.time()
        while j["status"] in ("queued", "running") and time.time() - t0 < 1500:
            app.processEvents()
            time.sleep(0.2)
        outb = Path(j["out"])
        check("4K 144 Best file made", j["status"] == "done" and outb.exists()
              and outb.name == "Show S01E01 [4K 144 Best].mkv", (j.get("error"), outb.name))
        if outb.exists():
            r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-count_frames", "-show_entries",
                                "stream=codec_type,width,height,avg_frame_rate,nb_read_frames", "-of", "compact",
                                str(outb)], capture_output=True, text=True)
            vline = next(x for x in r.stdout.splitlines() if "video" in x)
            num, den = (int(v) for v in vline.split("avg_frame_rate=")[1].split("|")[0].split("/"))
            check("4K 144 Best: 3840x2160, 143.86 fps, 6 frames per source frame, sound kept",
                  "width=3840|height=2160" in vline and abs(num / den - 143.856) < 0.3
                  and abs(int(vline.split("nb_read_frames=")[1].split("|")[0]) - 360) <= 6
                  and "codec_type=audio" in r.stdout, r.stdout)
        check("4K 144 Best: its speed remembered too", "smooth_best_720" in (settings.get("upscale_speed") or {}),
              settings.get("upscale_speed"))
        check("both 144 copies listed; a 120 Hz+ screen plays the Best one first",
              set(upscale.copies(str(src))) >= {"smooth", "smooth_best"}
              and upscale.pick_copy(str(src), 144).name.endswith("[4K 144 Best].mkv"), upscale.copies(str(src)))
        check("a copy maps back to its episode", upscale.original_of(str(outb)) == src)

# ---------------------------------------------------------------- 60 fps files (24 fps anime with repeated frames)
if tools_ok and upscale.esrgan_exe():
    s60 = D / "lib" / "Show60" / "Show60 S01E01.mkv"
    s60.parent.mkdir(parents=True)
    # 2.0 s of video, 2.1 s of sound: the length says 126 frames, there are 120 -> the last piece is empty
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12,fps=60", "-f", "lavfi",
                    "-i", "sine=f=440", "-t:v", "2.0", "-t:a", "2.1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(s60)], check=True)
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12,fps=60", "-f", "lavfi",
                    "-i", "sine=f=440", "-map", "0:v", "-map", "1:a", "-t", "2.0", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(s60.with_name("tmp.mkv"))], check=True)
    subprocess.run([FF, "-v", "error", "-y", "-i", str(s60.with_name("tmp.mkv")), "-f", "lavfi", "-i",
                    "anullsrc=r=48000:cl=stereo", "-map", "0:v", "-filter_complex",
                    "[0:a][1:a]concat=n=2:v=0:a=1,atrim=end=2.1[a]", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
                    str(s60)], check=True)
    i60 = upscale.probe(str(s60))
    check("test file: 60 fps, the length promises more frames than there are", i60["fps"] == 60
          and i60["frames"] > 120, i60)
    for eng in ("best", "smooth"):
        j = J.add(str(s60), eng, "fast", mult=6)
        t0 = time.time()
        while j["status"] in ("queued", "running") and time.time() - t0 < 900:
            app.processEvents()
            time.sleep(0.2)
        check(f"60 fps file, {eng}: done although the last piece is empty", j["status"] == "done", j.get("error"))
        if Path(j["out"]).exists():
            r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v:0",
                                "-show_entries", "stream=avg_frame_rate,nb_read_frames", "-of", "compact",
                                j["out"]], capture_output=True, text=True).stdout
            n = int(r.split("nb_read_frames=")[1].split("|")[0].strip())
            num, den = (int(v) for v in r.split("avg_frame_rate=")[1].split("|")[0].strip().split("/"))
            if eng == "best":
                check("60 fps Best: all 120 frames, 60 fps", n == 120 and num / den == 60, r)
            else:
                check("60 fps 4K 144: back to 24 first -> 143.86 fps (not 360), 6 x 48 frames",
                      abs(num / den - 143.856) < 0.3 and abs(n - 288) <= 12, r)

# ---------------------------------------------------------------- Auto 4K for a series
import auto_download  # noqa: E402

queued = []


class FakeJobs:
    def add(self, src, engine, level="balanced", mult=6, limit=0):
        queued.append((Path(src).name, engine, mult))


upscale._jobs = FakeJobs()
upscale.rife_exe = lambda: "x"


class M:
    settings = {"auto_4k": {"21": "smooth"}, "smooth_hz": 120}

    def save_settings(self):
        pass


class Lib:
    def file_episode(self, path):
        return (21, 3) if "Show" in path else (99, 1)


class W:
    m = M()
    lib = Lib()


class Fake:
    w = W()
    lib = W.lib
    records = []

    def _record(self, *a):
        self.records.append(a)


f = Fake()
ep2 = D / "lib" / "Show" / "Show S01E02.mkv"
ep2.write_bytes(b"x")
other = D / "lib" / "Other S01E01.mkv"
other.write_bytes(b"x")
auto_download.AutoDownloader.auto_4k(f, {"job": {"output": str(ep2)}})
auto_download.AutoDownloader.auto_4k(f, {"job": {"output": str(other)}})
check("Auto 4K: a finished episode of that series goes into the list (4K 120 here), others don't",
      queued == [("Show S01E02.mkv", "smooth", 5)], queued)
check("Auto 4K: shown on the Auto-download page", f.records and "4K 120" in f.records[0][1], f.records)
queued.clear()
four = D / "lib" / "Show" / "4K" / "Show S01E01 [4K Anime4K].mkv"
four.parent.mkdir(exist_ok=True)
four.write_bytes(b"x")
added = upscale_menu.queue(M.settings, lambda: None, [str(four), str(src)], "smooth")
check("queue: skips 4K files themselves and ones that have that copy", added == ([] if tools_ok else [str(src)]),
      added)

# ---------------------------------------------------------------- the PC's player opens the 4K copy
import gui  # noqa: E402
import player  # noqa: E402
opened = []


class FakePlayer:
    def __init__(self, path, title, *a, source="", **k):
        opened.append((Path(path), title, Path(source)))

        class Sig:
            def connect(self, f):
                pass
        self.destroyed = Sig()

    def take_state(self, st):
        pass


class PM:
    settings = {}

    def save_settings(self):
        pass


class PL:
    entries, resume = {}, {}

    def progress_of(self, path):
        return {}

    def save(self):
        pass


class PW:
    m, lib, colors, players = PM(), PL(), {}, []


player.PlayerWindow = FakePlayer
gui.MainWindow.play_file(PW(), str(pk))
check("PC player: the 4K copy plays, the episode's own file keeps watched/resume", opened
      and opened[-1][0].parent.name == "4K" and opened[-1][2] == pk, opened)
gui.MainWindow.play_file(PW(), str(pk), original=True)
check("'Play the original' plays the original", opened[-1][0] == pk, opened[-1])
gui.MainWindow.play_file(PW(), str(fast_c))
check("a copy asked for by name plays that copy, bookkeeping on the episode", opened[-1][0] == fast_c
      and opened[-1][2] == pk and "4K Anime4K" in opened[-1][1], opened[-1])
PM.settings = {"play_4k": False}
gui.MainWindow.play_file(PW(), str(pk))
check("setting off -> the original", opened[-1][0] == pk)
finish()
