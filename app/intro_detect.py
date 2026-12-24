"""Find an episode's opening and ending by itself, when AniSkip / IntroDB have no times (intros.py asks them first).

The opening song (and the ending) is the same sound in every episode of a season. So: the first 6 minutes and the
last 4 minutes of an episode are turned into an audio fingerprint - per 32 ms of sound, 32 bits saying whether each
frequency band got louder or quieter than its neighbour band, compared with the moment before (the Haitsma-Kalker
idea behind Chromaprint / Shazam-like matching; it survives re-encoding and volume changes). The same is done for the
episode next to it in the folder, and the longest stretch where the two fingerprints agree is the opening (in the
first part) / the ending (in the last part).

Speed: first the time shifts where short parts of the fingerprints are exactly equal are counted (a vote), then only
the few best shifts are checked frame by frame - a few seconds per episode. Only ffmpeg + numpy.
Results are kept in <data>/intros_local.json (per file: path + size), also "nothing found" (tried again after a week).
No Qt; blocking: call from a worker thread.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path

from logs import log


class _Numpy:
    """numpy, loaded when a file is first looked at: 0.3 s the app's start doesn't have to wait for."""

    def __getattr__(self, name):
        import numpy
        return getattr(numpy, name)


np = _Numpy()

SR = 8000                  # Hz: enough for music shape, small to decode
WIN, HOP = 2048, 256       # 256 ms windows every 32 ms (a 64 ms step missed half a song: off-grid offsets)
FPS = SR / HOP
HEAD, TAIL = 360, 240      # s: where openings / endings are looked for
MIN_LEN, MAX_LEN = 15, 190  # s: shorter = not a song; longer = not an opening (a repeated scene...)
VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ts", ".mov"}
NO_WINDOW = 0x08000000
_lock = threading.Lock()
_pop = None                 # number of set bits of 0..65535 (made at first use)


# ------------------------------------------------------------------ fingerprints
def _audio(path: str, start: float, dur: float, ffmpeg: str) -> np.ndarray:
    cmd = [ffmpeg, "-v", "error", "-nostdin", *(["-ss", f"{start:.2f}"] if start > 0 else []), "-t", f"{dur:.2f}",
           "-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=120, creationflags=NO_WINDOW).stdout
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def fingerprint(samples: np.ndarray) -> np.ndarray:
    """uint32 per 64 ms of sound (see the module notes)."""
    if len(samples) < WIN * 2:
        return np.zeros(0, dtype=np.uint32)
    n = 1 + (len(samples) - WIN) // HOP
    idx = np.arange(WIN)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(samples[idx] * np.hanning(WIN), axis=1)) ** 2
    freqs = np.fft.rfftfreq(WIN, 1 / SR)
    edges = np.geomspace(300, 3000, 34)                       # 33 bands, log-spaced, where music lives
    bands = np.stack([spec[:, (freqs >= lo) & (freqs < hi)].sum(axis=1) for lo, hi in zip(edges[:-1], edges[1:])],
                     axis=1) + 1e-9
    e = np.log(bands)
    # a bit per band pair: is this band louder than the next one? (Steady during a held note - comparing with the
    # moment before, Haitsma-Kalker style, gave near-random bits there; on real episodes both found the same.)
    bits = (e[:, :-1] - e[:, 1:]) > 0
    weights = (1 << np.arange(32, dtype=np.uint64)).astype(np.uint64)
    return (bits.astype(np.uint64) * weights).sum(axis=1).astype(np.uint32)


def _popcount(x: np.ndarray) -> np.ndarray:
    global _pop
    if _pop is None:
        _pop = np.array([bin(i).count("1") for i in range(1 << 16)], dtype=np.uint8)
    return _pop[x & 0xFFFF] + _pop[x >> 16]


def common_part(fa: np.ndarray, fb: np.ndarray) -> tuple[float, float, float, float] | None:
    """The longest stretch of the same sound in both: (a_start, a_end, b_start, b_end) in seconds, or None."""
    if len(fa) < FPS * MIN_LEN or len(fb) < FPS * MIN_LEN:
        return None
    where: dict[int, list[int]] = {}
    for i, v in enumerate((fa >> 12).tolist()):               # vote with the top 20 bits (exact matches)
        where.setdefault(v, []).append(i)
    votes: Counter = Counter()
    for j, v in enumerate((fb >> 12).tolist()):
        for i in where.get(v, ())[:8]:
            votes[i - j] += 1
    best = None
    tried = set()
    for off, _ in votes.most_common(12):
        for o in (off - 1, off, off + 1):
            if o in tried:
                continue
            tried.add(o)
            a0, b0 = max(0, o), max(0, -o)
            n = min(len(fa) - a0, len(fb) - b0)
            if n < FPS * MIN_LEN:
                continue
            err = _popcount(fa[a0:a0 + n] ^ fb[b0:b0 + n])
            # (tuned on Re:Zero S3 from aniplus: stricter values found only half the opening)
            good = np.convolve((err <= 11).astype(np.float32), np.ones(48) / 48, mode="same") > 0.45
            run = _longest_run(good)
            if run and (best is None or run[1] - run[0] > best[1] - best[0]):
                best = (run[0], run[1], a0, b0)
    if not best:
        return None
    s, e, a0, b0 = best
    length = (e - s) / FPS
    if not MIN_LEN <= length <= MAX_LEN:
        return None
    return (a0 + s) / FPS, (a0 + e) / FPS, (b0 + s) / FPS, (b0 + e) / FPS


def _longest_run(mask: np.ndarray) -> tuple[int, int] | None:
    if not mask.any():
        return None
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    starts, ends = np.where(d == 1)[0], np.where(d == -1)[0]
    k = int(np.argmax(ends - starts))
    return int(starts[k]), int(ends[k])


# ------------------------------------------------------------------ episodes
def duration(path: str, ffprobe: str) -> float:
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW).stdout
        return float(out.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def neighbours(path: str) -> list[str]:
    """Other episodes of the same season: video files in the same folder, the nearest ones by name first
    (not 4K copies - "4K" folders - and not the file itself)."""
    p = Path(path)
    try:
        files = sorted(f for f in p.parent.iterdir() if f.suffix.lower() in VIDEO and f.is_file() and f != p)
    except OSError:
        return []
    allf = sorted(files + [p])
    i = allf.index(p)
    order = sorted(range(len(allf)), key=lambda k: (abs(k - i), k < i))
    return [str(allf[k]) for k in order if allf[k] != p][:3]


class Store:
    """<data>/intros_local.json: file key -> {"segs": [...], "at": time} ("segs": [] = looked, nothing found)."""

    def __init__(self, data_dir: Path):
        self.file = Path(data_dir) / "intros_local.json"
        try:
            self.d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}

    @staticmethod
    def key(path: str) -> str:
        try:
            return f"{os.path.normcase(os.path.abspath(path))}|{os.path.getsize(path)}"
        except OSError:
            return os.path.normcase(os.path.abspath(path))

    def get(self, path: str) -> list[dict] | None:
        r = self.d.get(self.key(path))
        if r is None or (not r["segs"] and time.time() - r.get("at", 0) > 7 * 86400):
            return None
        return r["segs"]

    def put(self, path: str, segs: list[dict]):
        self.d[self.key(path)] = {"segs": segs, "at": time.time()}
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)


def detect(path: str, store: Store, ffmpeg: str, ffprobe: str) -> list[dict]:
    """[{"type": "intro"|"credits", "start", "end", "source": "this PC"}] for one episode (cached)."""
    with _lock:   # one at a time (it decodes audio; never two heavy runs together)
        known = store.get(path)
        if known is not None:
            return known
        segs = _detect(path, ffmpeg, ffprobe)
        store.put(path, segs)
        return segs


def _detect(path: str, ffmpeg: str, ffprobe: str) -> list[dict]:
    t0 = time.time()
    dur = duration(path, ffprobe)
    if dur < 8 * 60:   # a short clip / movie part: no season pattern to find
        return []
    head = fingerprint(_audio(path, 0, min(HEAD, dur / 2), ffmpeg))
    tail_at = max(dur / 2, dur - TAIL)
    tail = fingerprint(_audio(path, tail_at, dur - tail_at, ffmpeg))
    found: dict[str, tuple] = {}
    for other in neighbours(path):
        od = duration(other, ffprobe)
        if od < 8 * 60:
            continue
        if "intro" not in found:
            m = common_part(head, fingerprint(_audio(other, 0, min(HEAD, od / 2), ffmpeg)))
            if m:
                found["intro"] = (m[0], m[1])
        if "credits" not in found:
            ot = max(od / 2, od - TAIL)
            m = common_part(tail, fingerprint(_audio(other, ot, od - ot, ffmpeg)))
            if m:
                found["credits"] = (tail_at + m[0], tail_at + m[1])
        if len(found) == 2:
            break
    segs = [{"type": t, "start": round(a, 1), "end": round(b, 1), "source": "this PC"}
            for t, (a, b) in sorted(found.items(), key=lambda kv: kv[1][0])]
    log.info("intro detection: %s - %s (%.1f s)", Path(path).name,
             ", ".join(f"{s['type']} {s['start']:.0f}-{s['end']:.0f} s" for s in segs) or "nothing found",
             time.time() - t0)
    return segs


def merge(online: list[dict], local: list[dict]) -> list[dict]:
    """AniSkip / IntroDB times together with the ones found on this PC.

    The opening found in THIS file wins: aniplus files start ~20 s later than the ones AniSkip's times were taken
    from (Re:Zero S3E02: AniSkip 72-162 s, the file 93-183 s), so AniSkip's skipped the wrong part. When AniSkip has
    the same opening (same length within 8 s), its other times (ending, recap) are moved by the same amount.
    Kinds only one side has are kept."""
    li = next((s for s in local if s["type"] == "intro"), None)
    shift = 0.0
    if li:   # (AniSkip may have several openings for one episode - submissions that disagree: the nearest)
        same = [s for s in online if s["type"] == "intro"
                and abs((li["end"] - li["start"]) - (s["end"] - s["start"])) <= 8]
        if same:
            oi = min(same, key=lambda s: abs(li["start"] - s["start"]))
            shift = li["start"] - oi["start"]
    out = [dict(s, start=round(s["start"] + shift, 1), end=round(s["end"] + shift, 1))
           for s in online if not (li and s["type"] == "intro")]
    have = {s["type"] for s in out}
    out += [s for s in local if s["type"] == "intro" or s["type"] not in have]
    return sorted(out, key=lambda s: s["start"])


