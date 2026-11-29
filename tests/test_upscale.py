"""Better picture: Anime4K live in the player (anime4k.py), 4K files (upscale.py: fast = Anime4K via ffmpeg's
libplacebo, best = Real-ESRGAN in pieces), the comparison window (upscale_dialog.py).
Runs on the real screen (OpenGL); generated media, silent (volume 0)."""
import subprocess
from pathlib import Path
import time

from helpers import WORK, check, find_tool, finish, fresh_dir

D = fresh_dir("upscale")
import os  # noqa: E402

os.environ["VC_DATA_DIR"] = str(D / "data")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext  # noqa: E402
from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLTexture  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
import anime4k  # noqa: E402
import local_library  # noqa: E402
import sharpen  # noqa: E402
import theme  # noqa: E402
import upscale  # noqa: E402

FF = find_tool("ffmpeg")


def pump(until, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if until():
            return True
        time.sleep(0.003)   # short: frames arrive every 41 ms and a long nap would drop some itself
    return False


# ---------------------------------------------------------------- shader files
passes = anime4k.load_mode("balanced")
check("Anime4K balanced: all passes read", len(passes) == 27 and all(p.body.strip() for p in passes), len(passes))
check("hooks: MAIN + one PREKERNEL (de-ring clamp)",
      sum(p.hook == "PREKERNEL" for p in passes) == 1 and all(p.hook in ("MAIN", "PREKERNEL") for p in passes))
sizes = {"OUTPUT": (2880, 1620), "MAIN": (1280, 720), "NATIVE": (1280, 720)}
check("size rules (reverse Polish)", anime4k.rpn("OUTPUT.w MAIN.w / 1.200 > OUTPUT.h MAIN.h / 1.200 > *", sizes) == 1
      and anime4k.rpn("OUTPUT.w 2 /", sizes) == 1440 and anime4k.rpn("MAIN.w MAIN.h <", sizes) == 0)

# ---------------------------------------------------------------- the GL runner = ffmpeg's libplacebo result
frame = D / "frame.png"
subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720", "-frames:v", "1", str(frame)],
               check=True)
surf = QOffscreenSurface()
surf.create()
ctx = QOpenGLContext()
ctx.create()
ctx.makeCurrent(surf)
f = ctx.functions()
img = QImage(str(frame)).convertToFormat(QImage.Format_RGBA8888)
tex = QOpenGLTexture(img)
tex.setMinMagFilters(QOpenGLTexture.Linear, QOpenGLTexture.Linear)
tex.setWrapMode(QOpenGLTexture.ClampToEdge)
speed = {}
for mode in anime4k.MODES:
    pipe = anime4k.Pipeline(f, mode)
    check(f"{mode}: shaders compile", not pipe.error, pipe.error)
    speed[mode] = anime4k.benchmark(f, pipe, tex.textureId(), 1280, 720, 2560, 1440, 6)
    tid, w, h = pipe.run(tex.textureId(), 1280, 720, 2560, 1440)
    check(f"{mode}: 720p -> 1440p", (w, h) == (2560, 1440), f"{w}x{h}, {pipe.ran} passes")
    out = QOpenGLFramebufferObject(2560, 1440)
    out.bind()
    pipe.draw(tid, 0, 0, 2560, 1440)
    out.toImage().convertToFormat(QImage.Format_RGB888).save(str(D / f"gl_{mode}.png"))
    out.release()
print("   GPU ms per 720p frame:", {k: round(v, 1) for k, v in speed.items()})
check("balanced is fast enough for 24 fps here", speed["balanced"] < 30, f"{speed['balanced']:.1f} ms")

pf = upscale.placebo_ffmpeg()
if pf:
    (D / "a.glsl").write_text(anime4k.mode_source("balanced"), encoding="utf-8")
    subprocess.run([pf, "-v", "error", "-y", "-init_hw_device", "vulkan", "-i", "frame.png", "-vf",
                    "libplacebo=w=2560:h=1440:custom_shader_path=a.glsl:format=rgba", "placebo.png"], cwd=str(D),
                   check=True)
    from PIL import Image, ImageChops, ImageStat
    a = Image.open(D / "gl_balanced.png").convert("RGB")
    b = Image.open(D / "placebo.png").convert("RGB")
    diff = sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3
    bil = sum(ImageStat.Stat(ImageChops.difference(Image.open(frame).convert("RGB").resize((2560, 1440),
                                                                                       Image.BILINEAR), b)).mean) / 3
    check("same picture as mpv/libplacebo's Anime4K (avg difference < 1.5 of 255)", diff < 1.5,
          f"{diff:.2f} (plain bilinear differs {bil:.2f})")
else:
    print("   (no ffmpeg with libplacebo here - skipped the reference comparison)")
ctx.doneCurrent()

# ---------------------------------------------------------------- 4K files
clip = D / "videos" / "Show" / "Clip S01E01.mkv"
clip.parent.mkdir(parents=True)
subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24000/1001:d=12",
                "-f", "lavfi", "-i", "sine=f=440:d=12", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt",
                "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True)
(clip.parent / "Clip S01E01.he.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nשלום\n", encoding="utf-8")
info = upscale.probe(str(clip))
check("probe", info["h"] == 720 and abs(info["duration"] - 12) < 0.2 and info["frames"] in (287, 288), info)
# ---------------------------------------------------------------- player: live Anime4K
from player import PlayerWindow  # noqa: E402
psettings = {"player_volume": 0}
w = PlayerWindow(str(clip), "Clip", settings=psettings, segments_loader=lambda d: [],
                 memory_file=D / "data" / "player.json")
w.audio.setVolume(0)
w.audio.setMuted(True)
w.resize(1100, 650)
w.show()
check("video plays", pump(lambda: w.player.position() > 500))
w.set_picture("anime4k")
check("Anime4K on: frames drawn", pump(lambda: w.sharp is not None and w.sharp.anime == "balanced"
                                       and w.sharp.frames > 20, 10),
      f"{w.sharp and w.sharp.frames} {w.sharp and w.sharp.failed}")
check("Anime4K: no GL error", w.sharp is not None and not w.sharp.failed, w.sharp.failed if w.sharp else "")
pump(lambda: w.sharp is not None and len(w.sharp.gpu) >= 3, 6)
check("Anime4K: frames uploaded as YUV planes (no CPU colour conversion)", w.sharp is not None and w.sharp.path == "yuv",
      w.sharp.path if w.sharp else "")
r0, s0 = w.sharp.received, w.sharp.shown
pump(lambda: False, 4)
got, shown = w.sharp.received - r0, w.sharp.shown - s0
check("Anime4K: smooth - every decoded frame shown", got >= 60 and shown >= got * 0.95,
      f"{shown}/{got} frames, GPU {w.sharp.gpu_ms():.1f} ms, upload {w.sharp.average_ms():.1f} ms")
check("settings remembered", psettings.get("player_picture") == "anime4k" and w.picture_name() == "Anime4K Balanced")
w.toggle_stats()
pump(lambda: False, 3)
st = w.stats_numbers()
check("stats (I): frames upscaled live, counted", st["recent"][1] >= 48 and st["recent"][0] >= st["recent"][1] * 0.9
      and st["total"][0] > 0, str(st))
check("stats: video size -> drawn size", st["out"] and st["out"][1] > st["src"][1] and st["scale"] > 1,
      f"{st['src']} -> {st['out']}")
check("stats: GPU time per frame and the frame budget", st["gpu_ms"] > 0 and 30 < st["budget_ms"] < 50,
      f"{st['gpu_ms']:.1f} / {st['budget_ms']:.1f} ms")
check("stats panel shown with the numbers", w.stats.isVisible() and "Upscaled, last 10 s" in w.stats.text())
check("stats: the screen's Hz and the video's frame rate", "Screen" in w.stats.text() and " Hz" in w.stats.text()
      and "fps" in w.stats.text(), w.stats.text()[-300:])
w._gpu_line()
check("Picture menu: the screen's Hz, switch to its best, match the video", w.hz_action.text().startswith("Screen: ")
      and w.hz_best_action.text() and "Hz" in w.hz_auto_action.text(), (w.hz_action.text(), w.hz_best_action.text()))
w.toggle_stats()
check("I again: hidden", not w.stats.isVisible())
w.player.pause()
pump(lambda: False, 0.5)
w.sharp.want_grab = True
w.sharp.update()
check("picture read back", pump(lambda: w.sharp.grabbed is not None, 5))
w.sharp.grabbed.save(str(WORK / "player_anime4k.png"))   # (screen capture can't see the OpenGL picture)
from PIL import Image, ImageStat  # noqa: E402
w.sharp.grabbed.convertToFormat(QImage.Format_RGB888).save(str(D / "drawn.png"))
w.video.videoSink().videoFrame().toImage().convertToFormat(QImage.Format_RGB888).save(str(D / "decoded.png"))
m1 = ImageStat.Stat(Image.open(D / "drawn.png").convert("RGB")).mean
m2 = ImageStat.Stat(Image.open(D / "decoded.png").convert("RGB")).mean
check("colours right (GPU YUV->RGB = Qt's own conversion, avg within 3 of 255)",
      max(abs(x - y) for x, y in zip(m1, m2)) < 3, f"{[round(x) for x in m1]} vs {[round(x) for x in m2]}")
w.player.play()
w.toggle_picture()
check("E: off", w.sharp is None and psettings["player_picture"] == "normal")
w.toggle_picture()
check("E: back on with the last mode", w.sharp is not None and w.sharp.anime == "balanced")
import time as _t  # noqa: E402


def pretend_slow(slow_before=2, jump_ms=0):
    """As if the last 3 s of playing dropped frames (and slow_before 3-s checks before that were slow too)."""
    s = w.sharp
    s._slow = slow_before
    s._seen = (s.received - 100, s.shown - 10, True, _t.monotonic() - 3, w.player.position() - 3000 - jump_ms)
    w._resized_at = 0.0


pretend_slow(slow_before=0)
w._sharpen_check()
check("one slow moment (3 s) doesn't step down", w.sharp is not None and w.sharp.anime == "balanced",
      w.picture_name())
pretend_slow(slow_before=2, jump_ms=60_000)
w._sharpen_check()
check("a seek / jump isn't counted as slow", w.sharp is not None and w.sharp.anime == "balanced"
      and w.sharp._slow == 0, w.picture_name())
pretend_slow(slow_before=2)
w._resized_at = _t.monotonic()
w._sharpen_check()
check("a resize / full-screen switch isn't counted as slow", w.sharp.anime == "balanced", w.picture_name())
pretend_slow(slow_before=2)                 # 9 s slow in a row
w._sharpen_check()
check("too slow: steps down a level", w.sharp is not None and w.sharp.anime == "fast", w.picture_name())
check("the next episode starts at the level that ran well", w.window_state().get("a4k_now") == "fast",
      str(w.window_state().get("a4k_now")))
pump(lambda: w.sharp is not None and w.sharp.frames > 5, 5)
pretend_slow(slow_before=2)
w._sharpen_check()
check("too slow at Fast: Sharpen instead", w.sharp is not None and not w.sharp.anime, w.picture_name())
check("the choice stays Anime4K (it's per video)", psettings["player_picture"] == "anime4k"
      and psettings.get("player_anime4k", "balanced") == "balanced")
w.set_picture("normal")
w.close()
pump(lambda: False, 0.3)

# ---------------------------------------------------------------- 4K jobs (after the live checks: minutes of
# Real-ESRGAN heat the GPU and slow it down for a while)
settings = {}
J = upscale.Jobs(D / "data", settings)
upscale.CHUNK_S = 4.0
done_files = []
J.finished.connect(done_files.append)
if pf:
    fast = J.add(str(clip), "fast")
    pump(lambda: fast["status"] not in ("queued", "running"), 180)
    check("fast 4K file made", fast["status"] == "done", fast.get("error"))
best = J.add(str(clip), "best")
check("best: past its first piece", pump(lambda: best["status"] == "running" and best["done"] > 110, 400),
      best["done"])
J.pause(best["id"])
pump(lambda: J.thread is None or not J.thread.is_alive(), 30)
pieces = sorted((J.work / best["id"]).glob("seg_*.mkv"))
check("best: paused, finished pieces kept", best["status"] == "paused" and len(pieces) >= 1, f"{len(pieces)} pieces")
J2 = upscale.Jobs(D / "data", settings)               # as after closing and opening the app
best2 = J2.get(best["id"])
J2.finished.connect(done_files.append)
J2.resume(best["id"])
check("best: goes on from the last piece", pump(lambda: best2["done"] >= len(pieces) * 96, 20), best2)
pump(lambda: best2["status"] not in ("queued", "running"), 600)
check("best 4K file made", best2["status"] == "done", best2.get("error"))
check("finished signal", len(done_files) == (2 if pf else 1), done_files)
for j in ([fast] if pf else []) + [best2]:
    out = upscale.probe(j["out"])
    streams = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type", "-of",
                              "csv=p=0", j["out"]], capture_output=True, text=True).stdout.split()
    check(f"{j['engine']}: 3840x2160, same length and frames, sound kept",
          (out["w"], out["h"]) == (3840, 2160) and abs(out["duration"] - info["duration"]) < 0.3
          and abs(out["frames"] - info["frames"]) <= 1 and "audio" in streams, f"{out} {streams}")
    check(f"{j['engine']}: in a 4K folder with its subtitles",
          Path(j["out"]).parent.name == "4K" and Path(j["out"]).with_name(Path(j["out"]).stem + ".he.srt").exists(),
          j["out"])
check("no pieces left behind", not any((D / "data" / "upscale").glob("*/seg_*")))
check("speed remembered for the estimates", "best_720" in (settings.get("upscale_speed") or {}), settings)
lib = D / "lib" / "Show"
(lib / "4K").mkdir(parents=True)
for p in (lib / "Show S01E01.mkv", lib / "4K" / "Show S01E01 [4K Anime4K].mkv"):
    with open(p, "wb") as fh:
        fh.truncate(21 * 1024 * 1024)        # the scan skips files under 20 MB
scan = local_library.scan([str(D / "lib")])
check("library doesn't count the 4K copies as episodes", [x["name"] for x in scan] == ["Show S01E01.mkv"],
      [x["name"] for x in scan])
est = upscale.estimate("best", 1080, 1440)
check("estimate: a 1080p episode on Real-ESRGAN takes hours", est["seconds"] > 3600 * 5, est)
J.cancel(best["id"]) if J.get(best["id"]) else None

# ---------------------------------------------------------------- the comparison window
from upscale_dialog import UpscaleDialog  # noqa: E402
upscale._jobs = J
dsettings = {"upscale_speed": {"fast_720": 50.0}}
dlg = UpscaleDialog(None, source=str(clip), settings=dsettings, colors=theme.DARK, at=5)
dlg.show()
pump(lambda: False, 0.5)
check("three options with this video's numbers", all(k in dlg.buttons for k in ("live", "fast", "best"))
      and dlg._values("fast")["wait"].startswith("About") and "measured" in dlg._values("fast")["wait"])
dlg.make_preview()
check("frame made three ways", pump(lambda: dlg.prev_btn.isEnabled() and len(dlg.images) == (3 if pf else 2), 120),
      dlg.prev_note.text())
dlg.choose("live")
check("'Use in the player' sets the picture", dsettings.get("player_picture") == "anime4k")
pump(lambda: False, 0.5)
dlg.grab().save(str(WORK / "upscale_dialog.png"))
dlg.close()
finish()
