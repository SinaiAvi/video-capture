"""Built-in player + automatic subtitle sync. Offline: a generated test video whose audio has 'speech' bursts
exactly where the right subtitle lines are; the subtitle files are shifted / wrong speed / cut on purpose.
Runs off-screen (QT_QPA_PLATFORM=offscreen) in tests/_work/player."""
import os
import subprocess
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from helpers import WORK, check, find_tool, finish, fresh_dir  # noqa: E402

D = fresh_dir("player")
os.environ["VC_DATA_DIR"] = str(D / "data")

import numpy as np  # noqa: E402

import player_memory  # noqa: E402
import subsync as S  # noqa: E402

rng = np.random.default_rng(7)


def make_lines(dur: float):
    cues, t = [], 4.0
    while t < dur - 8:
        d = float(rng.uniform(1.0, 3.5))
        cues.append((round(t, 3), round(t + d, 3), f"line {len(cues) + 1}"))
        t += d + float(rng.uniform(0.4, 5.0))
    return cues


def make_audio(cues, dur: float):
    """Noise floor + music that comes and goes + voice-like bursts (4 Hz syllables) under every line."""
    n = int(dur * S.RATE)
    tt = np.arange(n) / S.RATE
    x = rng.normal(0, 300, n) + 1500 * np.sin(2 * np.pi * 440 * tt) * (np.sin(2 * np.pi * tt / 50) > 0.4)
    for s, e, _ in cues:
        i, j = int(s * S.RATE), min(n, int(e * S.RATE))
        k = np.arange(j - i) / S.RATE
        x[i:j] += rng.normal(0, 1, j - i) * 3000 * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * k))
    return np.clip(x, -32000, 32000).astype(np.int16)


def max_err(got, truth):
    return max(abs(g[0] - t[0]) for g, t in zip(got, truth))


print("\n--- subtitle files")
truth = make_lines(600)
srt = D / "t.srt"
S.write_srt(truth[:3], srt)
check("srt written and read back", S.parse_file(srt) == [(s, e, t) for s, e, t in truth[:3]])
check("synced file name from a file", S.synced_name(D / "Show S01E02.mkv", "Show S01E02.he.srt").name ==
      "Show S01E02.he.synced.srt")
check("re-syncing a synced file keeps one name",
      S.synced_name(D / "Show S01E02.mkv", "Show S01E02.he.synced.srt").name == "Show S01E02.he.synced.srt")
check("synced file name from an embedded track", S.synced_name(D / "Show S01E02.mkv", "emb:1").name ==
      "Show S01E02.track2.synced.srt")
a, b = S.fit_points([(100.0, 102.0)])
check("manual sync, one line = shift", (a, round(b, 3)) == (1.0, 2.0))
a, b = S.fit_points([(100.0, 100 * 25 / 23.976 + 1), (1200.0, 1200 * 25 / 23.976 + 1)])
check("manual sync, two lines = speed + shift", abs(a - 25 / 23.976) < 1e-6 and abs(b - 1) < 1e-6, f"{a} {b}")
check("show key from release names", player_memory.show_key(D / "Show.Name.S01E02.1080p.mkv") == "show name" and
      player_memory.show_key(D / "[Grp] Kusuriya - 05 [1080p].mkv") == "kusuriya")
check("subtitle language tag", player_memory.sub_lang("Show S01E02.he.synced.srt", D / "Show S01E02.mkv") == "he")

print("\n--- automatic sync (synthetic speech, 10 min)")
speech = S.speech_curve(make_audio(truth, 600))
cases = [("shifted +2.5 s", lambda t: t - 2.5, None),
         ("shifted -7.2 s", lambda t: t + 7.2, None),
         ("25 fps subtitles on a 23.976 fps video (+drift)", lambda t: (t + 1.3) * 23.976 / 25, "25→23.976"),
         ("23.976 fps subtitles on a 25 fps video", lambda t: t * 25 / 23.976 - 0.8, "23.976→25")]
for name, wrong, fps in cases:
    sub = [(wrong(s), wrong(e), x) for s, e, x in truth]
    t0 = time.time()
    r = S.align(sub, speech)
    err = max_err(r["cues"], truth)
    check(f"{name}: fixed", err < 0.12, f"{r['text']}, max error {err:.3f} s, {time.time() - t0:.1f} s")
    if fps:
        check(f"{name}: speed found", fps in r["text"], r["text"])
    check(f"{name}: sure about it", r["confidence"] > 0.5 and r["after"] > r["before"])
r = S.align(truth, speech)
check("already right: nothing moved", max_err(r["cues"], truth) < 0.05 and r["splits"] == 0, r["text"])

# a version with a 30 s scene/ad more: lines after 300 s are 30 s later in the video than in the file
video_lines = [(s + (30 if s > 300 else 0), e + (30 if s > 300 else 0), x) for s, e, x in truth]
speech_cut = S.speech_curve(make_audio(video_lines, 640))
r = S.align([(s + 1.0, e + 1.0, x) for s, e, x in truth], speech_cut)
check("ad / extra scene in the middle: split fixed", max_err(r["cues"], video_lines) < 0.12 and r["splits"] == 1,
      f"{r['text']}, max error {max_err(r['cues'], video_lines):.3f}")
# subtitles with 25 s that the video does not have (a cut scene)
video_lines2 = [(s - (25 if s > 200 else 0), e - (25 if s > 200 else 0), x) for s, e, x in truth if not 200 < s < 226]
speech_cut2 = S.speech_curve(make_audio(video_lines2, 600))
file_lines2 = [(s, e, x) for s, e, x in truth if not 200 < s < 226]
r = S.align(file_lines2, speech_cut2)
check("cut scene: split fixed", max_err(r["cues"], video_lines2) < 0.12, r["text"])
try:
    S.align(truth, speech[:1000])
    check("too little audio refused", False)
except ValueError:
    check("too little audio refused", True)

print("\n--- real video file (ffmpeg): audio, embedded text track")
ffmpeg = find_tool("ffmpeg")
DUR = 240
lines = make_lines(DUR)
wav = D / "speech.wav"
import wave  # noqa: E402
with wave.open(str(wav), "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(S.RATE)
    w.writeframes(make_audio(lines, DUR).tobytes())
emb = D / "emb.srt"
S.write_srt(lines, emb)
SHOW = D / "Show"
SHOW.mkdir()
video = SHOW / "Test Show S01E01.mkv"
subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=gray:s=160x90:r=10:d={DUR}",
                "-i", str(wav), "-i", str(emb), "-map", "0", "-map", "1", "-map", "2", "-c:v", "mpeg4",
                "-c:a", "aac", "-c:s", "srt", "-metadata:s:s:0", "language=eng", "-shortest", str(video)],
               check=True)
ep2 = SHOW / "Test Show S01E02.mkv"
ep2.write_bytes(video.read_bytes())
got = S.extract_track(video, 0)
check("embedded text track read with ffmpeg", len(got) == len(lines) and max_err(got, lines) < 0.01)
wrong = [((s + 1.5) * 23.976 / 25, (e + 1.5) * 23.976 / 25, x) for s, e, x in lines]
S.write_srt(wrong, SHOW / "Test Show S01E01.he.srt")
steps = []
r = S.sync_file(video, wrong, 0, DUR, lambda f, t: steps.append(f))
check("whole job on a real file", max_err(r["cues"], lines) < 0.15 and steps and steps[-1] >= 0.99,
      f"{r['text']}, max error {max_err(r['cues'], lines):.3f}")

print("\n--- player window")
from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
app = QApplication.instance() or QApplication(sys.argv)
from player import PlayerWindow, find_subtitle_files  # noqa: E402

MEM = D / "data" / "player.json"
settings = {}


def pump(until, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if until():
            return True
        time.sleep(0.03)
    return False


def open_player(path):
    w = PlayerWindow(str(path), "test", settings=settings, memory_file=MEM)
    w.show()
    pump(lambda: w.player.duration() > 0 and len(w.player.subtitleTracks()) > 0, 30)
    w.player.pause()
    return w


rw = PlayerWindow(str(video), "test", resume=100.0, settings=settings, memory_file=MEM)
rw.show()
check("Resume really starts where you stopped (seek repeated until the file is ready)",
      pump(lambda: rw.player.position() > 95_000 and rw._resume == 0, 20), str(rw.player.position()))
rw.close()
pump(lambda: False, 0.3)
w = open_player(video)
check("video opens, embedded track listed", len(w.player.subtitleTracks()) == 1, str(w.player.duration()))
check("subtitle file next to the video chosen", w._sub_choice == "file:Test Show S01E01.he.srt", str(w._sub_choice))
check("its lines are shown by our renderer", len(w.base_cues) == len(lines))
w.nudge_delay(0.1)
w.nudge_delay(0.1)
check("[ ] buttons move the subtitles", abs(w.delay.value() - 0.2) < 1e-9 and abs(w.sub_delay - 0.2) < 1e-9)
c = w.base_cues[3]
check("delay applies to what is shown", w._text_at(w.base_cues, w._starts, c[0] + 0.25 - w.sub_delay) == c[2])
w.delay.setValue(0)

w.auto_sync()
ok = pump(lambda: w._sync_stop is None and "synced" in (w._sub_choice or ""), 90)
synced = SHOW / "Test Show S01E01.he.synced.srt"
check("auto-sync ran in the background and switched to the synced copy", ok and synced.exists(),
      w.toast_label.text())
check("result shown with speed and shift", "23.976" in w.toast_label.text() and "Undo" in
      [b.text() for b in w.toast_btns if b.isVisible()], w.toast_label.text())
check("synced lines match the voices", max_err(S.parse_file(synced), lines) < 0.15)
w.undo_sync()
check("undo: back to the original file, synced copy removed",
      w._sub_choice == "file:Test Show S01E01.he.srt" and not synced.exists())
w.auto_sync()
pump(lambda: w._sync_stop is None and "synced" in (w._sub_choice or ""), 90)
w.nudge_delay(0.3)
w.close()
pump(lambda: False, 0.3)
check("synced copy is listed first next time", find_subtitle_files(video)[0].name == synced.name)

w = open_player(video)
check("reopened: synced subtitles and delay remembered",
      w._sub_choice == f"file:{synced.name}" and abs(w.sub_delay - 0.3) < 1e-9, f"{w._sub_choice} {w.sub_delay}")
# embedded track: read with ffmpeg so delay/sync work on it too
w._apply_choice("emb:0")
pump(lambda: 0 in w._emb_cues, 30)
check("embedded track switched to our renderer (delay works)", w.base_cues and max_err(w.base_cues, lines) < 0.01)
w.set_second(f"file:{synced.name}")
check("second subtitles (top line)", len(w.cues2) == len(lines))
# manual sync with two marked lines
w._apply_choice("file:Test Show S01E01.he.srt")
w.delay.setValue(0)
w.player.position = lambda: int(lines[2][0] * 1000 + 300)  # J pressed 0.3 s after the line starts
w.mark_line(pick=lambda cues, t: cues[2])
check("manual sync, 1 line: delay set", abs(w.sub_delay - (lines[2][0] - wrong[2][0])) < 0.02, f"{w.sub_delay}")
w.player.position = lambda: int(lines[-3][0] * 1000 + 300)
w.mark_line(pick=lambda cues, t: cues[-3])
check("manual sync, 2 lines: speed + shift, saved", "synced" in w._sub_choice and
      max_err(w.base_cues, lines) < 0.05, w.toast_label.text())
del w.player.position

print("\n--- fullscreen: controls float over the video")
w.toggle_fullscreen()
pump(lambda: w.isFullScreen(), 5)
pump(lambda: False, 0.3)
check("fullscreen: controls out of the layout and hidden", w.layout().indexOf(w.controls) == -1
      and not w.controls.isVisible())
check("video uses the whole screen", w.view.height() == w.height())
now = time.monotonic()
w._mouse_tick(w.mapToGlobal(QPoint(w.width() // 2, w.height() // 3)), now)
check("mouse moved in the middle: pointer shown, controls stay hidden", not w._cursor_hidden
      and not w.controls.isVisible())
w._mouse_tick(w.mapToGlobal(QPoint(w.width() // 2, w.height() - 10)), now + 0.2)
check("mouse at the bottom: controls appear over the video",
      w.controls.isVisible() and w.controls.geometry().bottom() == w.height() - 1)
check("skip button / subtitles stay above the controls",
      w.sub.pos().y() + w.sub.boundingRect().height() <= w.controls.geometry().top() + 1)
w._mouse_tick(w.mapToGlobal(QPoint(w.width() // 2, w.height() - 10)), now + 0.2 + 2.6)
check("no movement: controls and pointer disappear", not w.controls.isVisible() and w._cursor_hidden)
w._mouse_tick(w.mapToGlobal(QPoint(w.width() // 2, w.height() - 12)), now + 3.0)
check("moving again brings them back", w.controls.isVisible() and not w._cursor_hidden)
w.escape()
pump(lambda: not w.isFullScreen(), 5)
check("Esc: back to a window with the controls below the video",
      w.layout().indexOf(w.controls) >= 0 and w.controls.isVisible() and not w._cursor_hidden)

print("\n--- extras")
w.sub_size(+4)
check("subtitle size saved in settings", settings["player_sub_style"]["size"] == 30)
w._set_style(box=True, color="#ffe14d")
w._shown = None
w._update_sub(lines[1][0] + 0.2)
check("subtitle style used (colour, box)", "ffe14d" in w.sub.toHtml().lower())
w._set_style(**{"size": 26, "color": "#ffffff", "box": False, "pos": 6})
w.toggle_help()
check("keyboard help shows", w.help.isVisible())
w.toggle_help()
w.player.position = lambda: 10_000
w.ab_repeat()
w.player.position = lambda: 20_000
w.ab_repeat()
check("A-B repeat points", w._ab == [10_000, 20_000])
w.ab_repeat()
del w.player.position
w.close()
pump(lambda: False, 0.3)

print("\n--- next episode of the same show")
w = open_player(video)
w.delay.setValue(1.5)
w.close()
pump(lambda: False, 0.3)
w2 = open_player(ep2)
check("next episode offers the last delay", w2.toast.isVisible() and "+1.50" in w2.toast_label.text(),
      w2.toast_label.text())
w2._toast_actions[0]()
check("one click applies it", abs(w2.sub_delay - 1.5) < 1e-9)
check("subtitle language of the show remembered (he file preferred)",
      player_memory.PlayerMemory(MEM).show(ep2).get("sub_lang") == "he")
nexts = []
w2.on_next = lambda: nexts.append(1)
w2.start_countdown(2)
pump(lambda: nexts, 5)
check("next-episode countdown plays the next one", nexts == [1])

print("\n--- smarter matching")
ass_text = ("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Hello there\n"
            "Dialogue: 0,0:00:04.00,0:00:06.00,OP_Romaji,,0,0,0,,{\\k20}Sora {\\k30}no\n"
            "Dialogue: 0,0:00:05.00,0:00:07.00,Default,,0,0,0,,{\\pos(320,50)}SCHOOL GATE\n"
            "Dialogue: 0,0:00:08.00,0:00:09.00,Default,,0,0,0,,♪ la la ♪\n"
            "Dialogue: 0,0:00:10.00,0:00:12.00,Default,,0,0,0,,[door slams]\n")
meta = []
c = S.parse_text(ass_text, True, meta)
check("songs, karaoke, signs and sound notes don't count for the voice fit",
      S.dialogue_weights(c, meta) == [1.0, 0.0, 0.0, 0.0, 0.0], str(S.dialogue_weights(c, meta)))
# 25 % of the lines are a song over music: they must not pull the fit
song = [(s0, e0, "♪ " + x) for s0, e0, x in truth[::4]]
mixed = sorted([(s0 - 3.0, e0 - 3.0, x) for s0, e0, x in truth] + [(s0 + 40, e0 + 40, x) for s0, e0, x in song])
r = S.align(mixed, speech, weights=S.dialogue_weights(mixed))
real = [(a0, b0) for a0, b0 in zip(r["cues"], mixed) if "♪" not in b0[2]]
check("fit ignores song lines", max(abs(a0[0] - (b0[0] + 3.0)) for a0, b0 in real) < 0.12, r["text"])
samples = make_audio(truth, 600)
curves = S.speech_curves(samples)
check("independent hearings of the audio (neural one when onnxruntime is there)",
      {"loudness", "voice model"} <= set(curves) and ("neural voice" in curves) == S.silero_available()
      and all(len(c) == len(curves["loudness"]) for c in curves.values()), str(list(curves)))
r = S.align_best([(s0 + 6, e0 + 6, x) for s0, e0, x in truth], curves)
check("best hearing chosen, both agree -> sure", r["agree"] and r["confidence"] >= 0.9 and
      max_err(r["cues"], truth) < 0.12, f"{r['hearing']} {r['all']}")
r = S.align([(s0 * 1.002, e0 * 1.002, x) for s0, e0, x in truth], speech)
check("odd speed (not a frame-rate pair) found", max_err(r["cues"], truth) < 0.15, r["text"])
other = [(s0 + 0.1, e0 - 0.1, "eng") for s0, e0, _ in truth]
r = S.align_to_reference([((s0 - 2) * 23.976 / 25, (e0 - 2) * 23.976 / 25, x) for s0, e0, x in truth], other, 600)
check("timing copied from another subtitle track", max_err(r["cues"], truth) < 0.15, r["text"])

print("\n--- real (synthesised) speech: neural speech detector")
SENT = ["Where are you going? I told you to wait for me at the gate.", "We don't have much time left.",
        "Is that really the demon king's castle?", "Thank you. I will never forget this.",
        "Stay behind me and don't make a sound.", "Fifty years passed in the blink of an eye.",
        "You should eat something before we leave.", "That spell is older than this whole kingdom."]
TTS = D / "tts"
TTS.mkdir()
ps = "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; " + \
     "".join(f"$s.SetOutputToWaveFile('{TTS / f'{i}.wav'}'); $s.Speak(\"{t}\"); " for i, t in enumerate(SENT)) + \
     "$s.Dispose()"
tts_ok = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True).returncode == 0
if not (tts_ok and S.silero_available()):
    print("  (skipped: Windows speech synthesis or onnxruntime not available)")
else:
    voices = [np.frombuffer(subprocess.run([ffmpeg, "-v", "error", "-i", str(TTS / f"{i}.wav"), "-ac", "1", "-ar",
                                            str(S.RATE), "-f", "s16le", "pipe:1"], capture_output=True).stdout,
                            np.int16) for i in range(len(SENT))]
    def trim(v):  # the synthesiser adds silence before/after: the line is the speech itself
        loud = np.flatnonzero(np.abs(v.astype(np.int32)) > 600)
        return v[loud[0]:loud[-1] + 1]
    voices = [trim(v) for v in voices]
    DUR2 = 300
    n = DUR2 * S.RATE
    tt = np.arange(n) / S.RATE
    # quiet room noise + music under everything (chords that come and go), voices on top
    mix = rng.normal(0, 200, n) + 1200 * (np.sin(2 * np.pi * 220 * tt) + 0.6 * np.sin(2 * np.pi * 277 * tt)) * \
        (np.sin(2 * np.pi * tt / 40) > -0.2)
    spoken, t = [], 3.0
    k = 0
    while t < DUR2 - 8:
        v = voices[k % len(voices)].astype(np.float64)
        i = int(t * S.RATE)
        mix[i:i + len(v)] += v * 1.2
        spoken.append((round(t, 3), round(t + len(v) / S.RATE, 3), SENT[k % len(SENT)]))
        t += len(v) / S.RATE + float(rng.uniform(0.5, 6.0))
        k += 1
    mix = np.clip(mix, -32000, 32000).astype(np.int16)
    neural = S.silero_curve(mix)
    inside = S.cue_curve(spoken, len(neural)) > 0
    check("neural detector hears the voices over music", neural[inside].mean() > 0.6 and
          neural[~inside].mean() < 0.25, f"in {neural[inside].mean():.2f} / out {neural[~inside].mean():.2f}")
    curves2 = S.speech_curves(mix)
    for name, f in [("shift +5 s", lambda x: x - 5), ("25 fps", lambda x: (x + 2) * 23.976 / 25)]:
        r = S.align_best([(f(s0), f(e0), x) for s0, e0, x in spoken], curves2)
        err = max_err(r["cues"], spoken)
        check(f"real speech, {name}: fixed, all three hearings agree", err < 0.2 and r["votes"] == 3,
              f"{r['text']}, max error {err:.2f} s, {r['all']}")

print("\n--- learning from correctly timed subtitles (sync_train)")
import json  # noqa: E402
import sync_train  # noqa: E402
TR = D / "train"
TR.mkdir()
for k in range(3):
    ln = make_lines(150)
    wv = TR / f"a{k}.wav"
    with wave.open(str(wv), "wb") as w_:
        w_.setnchannels(1)
        w_.setsampwidth(2)
        w_.setframerate(S.RATE)
        w_.writeframes(make_audio(ln, 150).tobytes())
    subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(wv), "-c:a", "aac", str(TR / f"Train S01E0{k + 1}.mka")],
                   check=True)
    S.write_srt(ln, TR / f"Train S01E0{k + 1}.en.srt")
sync_train.VIDEO_EXT += (".mka",)
code = sync_train.main([str(TR), "--save", "--report", str(D / "report.json")])
model_file = D / "data" / "sync_model.json"
rep = json.loads((D / "report.json").read_text(encoding="utf-8"))
check("training ran and tested on unseen files", code == 0 and rep["test"]["after"]["total"] == 18,
      str(rep["test"]))
check("learned model saved and used by the sync", model_file.exists() and S.load_model()["source"] == "trained")
check("learned model fixes the broken copies", rep["test"]["after"]["right"] >= 17, str(rep["test"]["after"]))

print("\n--- player: reference track, preview pictures, volume, next file")
w = open_player(video)
w._apply_choice("file:Test Show S01E01.he.srt")
w.delay.setValue(0)
w.auto_sync(reference="emb:0")
ok = pump(lambda: w._sync_stop is None and "synced" in (w._sub_choice or ""), 60)
check("Sync > match to the embedded track", ok and max_err(w.base_cues, lines) < 0.05 and
      "copied from" in w.toast_label.text(), w.toast_label.text())
w.undo_sync()
w._hover_seek(60_000, w.slider.mapToGlobal(QPoint(w.slider.width() // 3, 5)))
check("seek-bar preview shows the time", w.preview.isVisible() and w.preview_time.text() == "1:00")
check("preview picture made by ffmpeg", pump(lambda: w.preview_img.pixmap() is not None and
                                              not w.preview_img.pixmap().isNull(), 20))
w._hide_preview()
import audio_boost  # noqa: E402
lv = audio_boost.Leveler()
quiet = (np.sin(np.arange(4800) / 7) * 0.05).astype(np.float32)
for _ in range(30):
    f_quiet = lv.feed(quiet)
for _ in range(10):
    f_loud = lv.feed(np.full(4800, 0.6, np.float32))
check("evening out: talking stays at full volume", f_quiet > 0.97, f"{f_quiet:.2f}")
check("evening out: loud part turned down", f_loud < 0.4, f"{f_loud:.2f}")
import wave  # noqa: E402
_wav = str(video.parent / "loud.wav")
with wave.open(_wav, "wb") as _w:       # 4 s of talking, 4 s of noise
    _w.setnchannels(1), _w.setsampwidth(2), _w.setframerate(16000)
    _t = np.arange(16000 * 8) / 16000
    _w.writeframes((np.sin(_t * 1900) * np.where(_t < 4, 0.08, 0.9) * 32000).astype("<i2").tobytes())
_ld = audio_boost.Loudness(_wav, 0, 0, S._ffmpeg())
pump(lambda: _ld.done, 20)
check("loudness read from a file: talking full, the loud part down, past the end nothing",
      _ld.at(3) > 0.97 and _ld.at(6) < 0.4 and _ld.at(20) is None, f"{_ld.at(3)} {_ld.at(6)}")
os.unlink(_wav)
w.toggle_mute()                       # no noise from the test
check("volume stops at 100%", w.vol.maximum() == 100)
w.vol.setValue(80)
w.norm_action.setChecked(True)
check("evening out listens, Qt output stays the player", w.booster.active and w.audio.isMuted())
w.player.play()
check("audio measured while playing", pump(lambda: w.booster.blocks > 3, 10), str(w.booster.blocks))
w.player.pause()
check("volume never above what the user set", w.audio.volume() <= 0.8001, f"{w.audio.volume():.2f}")
pump(lambda: w.booster.blocks > 100, 10)
_at = w.player.position() / 1000
check("the loudness of what plays now is known", w.booster.loud.at(_at) is not None, f"{_at:.1f} {w.booster.blocks}")
w.norm_action.setChecked(False)
check("evening out off: plain volume", not w.booster.active and abs(w.audio.volume() - 0.8) < 0.01)
w.toggle_mute()
check("volume remembered", settings["player_volume"] == 80)
w.player.setPosition(90_000)
pump(lambda: abs(w.player.position() - 90_000) < 2000, 5)
reported = []
w.on_position = lambda pos, dur: reported.append(pos)
w.close()
pump(lambda: False, 0.5)
check("closing reports where you stopped, never the jump back to 0:00",
      reported and min(reported) > 80, str(reported))
pump(lambda: False, 0.3)
check("next episode file found on disk", player_memory.next_episode_file(video) == ep2)
season2 = D / "Show2" / "Season 02"
season1 = D / "Show2" / "Season 01"
season1.mkdir(parents=True)
season2.mkdir(parents=True)
for f in (season1 / "Show2 S01E12.mkv", season2 / "Show2 S02E01.mkv", season2 / "Show2 S02E02.mkv"):
    f.write_bytes(b"x")
check("…also in the next season's folder", player_memory.next_episode_file(season1 / "Show2 S01E12.mkv")
      == season2 / "Show2 S02E01.mkv")
check("last episode: none", player_memory.next_episode_file(season2 / "Show2 S02E02.mkv") is None)
finish()
