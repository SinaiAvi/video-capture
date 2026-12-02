"""Openings / endings found in the files themselves (intro_detect.py): made-up episodes share a 60 s "song" at
different places and a 40 s "ending"; everything else differs. Plus how its times combine with AniSkip's."""
import shutil
import subprocess
import time

import numpy as np

from helpers import WORK, check, finish

import intro_detect as d
from downloader import find_tool

FF, FP = find_tool("ffmpeg"), find_tool("ffprobe")
DIR = WORK / "intro_detect" / "Show" / "Season 01"
shutil.rmtree(DIR.parent.parent, ignore_errors=True)
DIR.mkdir(parents=True)
SR = 8000
LENGTH = 9 * 60


def tune(seconds: float, seed: int) -> np.ndarray:
    """A synth melody: chords of three notes, each rich in harmonics (like real instruments, they fill the bands
    with clear loud / quiet differences), a new chord every 0.3-0.6 s, with attack and decay. The same for the
    same seed. (Pure tones or shaped noise gave fingerprints of background hiss - unlike real music.)"""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    out = np.zeros(n)
    k = 0
    while k < n:
        step = int(rng.uniform(0.3, 0.6) * SR)
        t = np.arange(min(step, n - k)) / SR
        env = np.minimum(1, t / 0.02) * np.exp(-t * 2.5)
        block = np.zeros_like(t)
        for f0 in 110 * 2 ** (rng.integers(0, 36, 3) / 12):          # three notes of a chromatic scale
            for h in range(1, 20):
                if f0 * h < SR / 2:
                    block += np.sin(2 * np.pi * f0 * h * t) / h
        out[k:k + len(t)] = block * env
        k += step
    return out / (np.abs(out).max() + 1e-9) * 0.5


def episode(n: int, song_at: float) -> str:
    rng = np.random.default_rng(100 + n)
    x = tune(LENGTH, 1000 + n) * 0.7 + rng.normal(0, 0.05, LENGTH * SR)   # this episode's own sound
    s = tune(60, 7)                                                        # the opening song: the same everywhere
    a = int(song_at * SR)
    x[a:a + len(s)] = s + rng.normal(0, 0.02, len(s))
    e = tune(40, 9)                                                        # the ending
    b = int((LENGTH - 70) * SR)
    x[b:b + len(e)] = e + rng.normal(0, 0.02, len(e))
    wav = DIR / f"ep{n}.wav"
    import wave
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32000).astype("<i2").tobytes())
    out = DIR / f"Show S01E0{n}.mkv"
    subprocess.run([FF, "-v", "error", "-y", "-i", str(wav), "-c:a", "aac", "-b:a", "96k", str(out)], check=True)
    wav.unlink()
    return str(out)


print("--- made-up season (3 episodes)")
eps = [episode(1, 30), episode(2, 45), episode(3, 60)]
store = d.Store(WORK / "intro_detect")
t0 = time.time()
segs = d.detect(eps[1], store, FF, FP)
took = time.time() - t0
intro = next((s for s in segs if s["type"] == "intro"), None)
credits = next((s for s in segs if s["type"] == "credits"), None)
check("the opening found where it is in THIS file (45-105 s)", intro and abs(intro["start"] - 45) < 3
      and abs(intro["end"] - 105) < 3, str(segs))
check("the ending found (470-510 s)", credits and abs(credits["start"] - 470) < 3 and abs(credits["end"] - 510) < 3,
      str(segs))
check("a few seconds per episode", took < 30, f"{took:.1f} s")
check("kept: asked again, answered at once", d.detect(eps[1], store, FF, FP) == segs)
check("kept after a restart", d.Store(WORK / "intro_detect").get(eps[1]) == segs)
alone = WORK / "intro_detect" / "Alone"
alone.mkdir()
shutil.copy(eps[0], alone / "Alone S01E01.mkv")
check("an episode alone in its folder: nothing to compare - nothing found (no guess)",
      d.detect(str(alone / "Alone S01E01.mkv"), store, FF, FP) == [])

print("\n--- with AniSkip's times")
local = [{"type": "intro", "start": 93.0, "end": 183.0, "source": "this PC"}]
online = [{"type": "intro", "start": 72.5, "end": 162.5}, {"type": "credits", "start": 1300.0, "end": 1390.0}]
m = d.merge(online, local)
check("the opening found in the file wins (aniplus files start ~20 s later)",
      [s for s in m if s["type"] == "intro"] == local, str(m))
check("... AniSkip's ending moved by the same 20.5 s", any(s["type"] == "credits" and s["start"] == 1320.5 for s in m),
      str(m))
two = [{"type": "intro", "start": 1.4, "end": 91.4}, {"type": "intro", "start": 71.6, "end": 158.9},
       {"type": "recap", "start": 0.0, "end": 60.0}]
m = d.merge(two, [{"type": "intro", "start": 71.2, "end": 160.7}])
check("AniSkip disagrees with itself (two openings): moved by the nearest one",
      any(s["type"] == "recap" and abs(s["start"] - (-0.4)) < 0.05 for s in m), str(m))
check("nothing found here: AniSkip's times as they are", d.merge(online, []) == online)
check("no AniSkip: this PC's times", d.merge([], local) == local)
finish()
