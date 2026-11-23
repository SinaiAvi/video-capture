"""Subtitle files and automatic subtitle sync ("fit the subtitles to the voices in the video").

How the automatic sync works (no AI service, all local, about 5-20 s per episode):
1. The bundled ffmpeg decodes the video's audio (mono, 8 kHz, voice band 250-3400 Hz).
2. Speech activity: the loudness of every 10 ms of audio, scaled between the quiet and loud parts of the
   episode -> a "someone talks here" curve (`speech_curve`).
3. The subtitle file becomes an on/off curve (a line is shown / no line).
4. Whole-file fit: for every speed (frame-rate pairs 23.976/24/25/29.97/30: a subtitle made for a 25 fps
   release drifts ~2.5 s per minute on a 23.976 fps video) the best shift is found with one FFT
   cross-correlation -> t' = a*t + b.
5. Split fit (like alass): every line may move a little further, found by dynamic programming over all
   lines; a jump costs a penalty, so the lines only split into parts where the evidence is strong (ads or
   scenes cut from one version, a recap that is longer in the other release).
The result says how sure it is (`confidence`) and what changed; nothing is changed when it is not better.

Also here: reading .srt/.vtt/.ass/.ssa (and embedded text tracks via ffmpeg), writing .srt, the 2-point
manual fit. No Qt; blocking calls, run from a worker thread.
"""

import re
import subprocess
import threading
from pathlib import Path

SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")
FPS = 100                     # speech curve frames per second (10 ms)
RATE = 8000                   # audio samples per second used for the analysis
FRAME_RATES = (23.976, 24.0, 25.0, 29.97, 30.0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

Cue = tuple[float, float, str]


# ----------------------------------------------------------------------------- subtitle files
def _ts(s: str) -> float:
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    sec = float(parts[-1])
    if len(parts) >= 2:
        sec += int(parts[-2]) * 60
    if len(parts) >= 3:
        sec += int(parts[-3]) * 3600
    return sec


def decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1255", "latin-1"):  # cp1255 = old Hebrew subtitle files
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


def parse_text(text: str, ass: bool = False) -> list[Cue]:
    """[(start, end, text)] from the text of an .srt/.vtt (or .ass/.ssa when ass=True); styling dropped."""
    cues = []
    if ass:
        fmt = None
        for line in text.splitlines():
            if line.startswith("Format:") and fmt is None and "Start" in line:
                fmt = [x.strip().lower() for x in line[7:].split(",")]
            elif line.startswith("Dialogue:") and fmt:
                vals = line[9:].split(",", len(fmt) - 1)
                d = dict(zip(fmt, vals))
                t = re.sub(r"\{[^}]*\}", "", d.get("text", "")).replace("\\N", "\n").replace("\\n", "\n")
                if t.strip():
                    cues.append((_ts(d["start"]), _ts(d["end"]), t.strip()))
    else:
        for block in re.split(r"\n\s*\n", text.replace("\r", "")):
            m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", block)
            if not m:
                continue
            body = block[m.end():].split("\n", 1)
            t = body[1] if len(body) > 1 else ""
            t = re.sub(r"\{\\[^}]*\}", "", re.sub(r"<[^>]+>", "", t)).strip()
            if t:
                cues.append((_ts(m.group(1)), _ts(m.group(2)), t))
    cues.sort()
    return cues


def parse_file(path: Path) -> list[Cue]:
    return parse_text(decode(Path(path).read_bytes()), Path(path).suffix.lower() in (".ass", ".ssa"))


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(cues: list[Cue]) -> str:
    return "".join(f"{i}\n{_srt_time(s)} --> {_srt_time(e)}\n{t}\n\n" for i, (s, e, t) in enumerate(cues, 1))


def write_srt(cues: list[Cue], path: Path) -> Path:
    Path(path).write_text(to_srt(cues), encoding="utf-8-sig")  # BOM: old Windows players read Hebrew right
    return Path(path)


def synced_name(video: Path, source: str) -> Path:
    """'<video>.he.srt' -> '<video>.he.synced.srt'; an embedded track 'emb:2' -> '<video>.track3.synced.srt'."""
    video = Path(video)
    if source.startswith("emb:"):
        tag = f"track{int(source[4:]) + 1}"
    else:
        name = Path(source).name
        stem = Path(name).stem
        if stem.lower().startswith(video.stem.lower()):
            stem = stem[len(video.stem):].strip(". ")
        stem = re.sub(r"(\.?synced)+$", "", stem, flags=re.I).strip(". ")
        tag = stem or "sub"
    return video.with_name(f"{video.stem}.{tag}.synced.srt")


def shift(cues: list[Cue], a: float = 1.0, b: float = 0.0) -> list[Cue]:
    return [(a * s + b, a * e + b, t) for s, e, t in cues]


def fit_points(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Manual sync: [(time in the subtitle file, time it is really spoken)] -> (a, b) with t' = a*t + b.
    One point = shift only; two or more = least-squares line (speed + shift)."""
    if not points:
        return 1.0, 0.0
    if len(points) == 1 or max(p[0] for p in points) - min(p[0] for p in points) < 20:
        return 1.0, sum(v - s for s, v in points) / len(points)
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    a = sum((x - mx) * (y - my) for x, y in points) / sum((x - mx) ** 2 for x, _ in points)
    return a, my - a * mx


# ----------------------------------------------------------------------------- ffmpeg
def _ffmpeg() -> str:
    import downloader
    exe = downloader.find_tool("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found")
    return exe


def extract_track(video: Path, index: int, stop: threading.Event | None = None) -> list[Cue]:
    """Text of embedded subtitle track number `index` (0-based among subtitle streams) as cues.
    Picture subtitles (PGS/VobSub) cannot be read -> RuntimeError."""
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:s:{index}", "-f", "srt", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    out, err = _communicate(p, stop)
    if p.returncode != 0 or not out:
        raise RuntimeError((err.decode("utf-8", "replace").strip().splitlines() or ["no text in this track"])[-1])
    return parse_text(out.decode("utf-8", "replace"))


def _communicate(p, stop):
    if stop is None:
        return p.communicate()
    t = threading.Thread(target=lambda: stop.wait() and p.poll() is None and p.kill(), daemon=True)
    t.start()
    out, err = p.communicate()
    if stop.is_set():
        raise InterruptedError("cancelled")
    return out, err


def extract_audio(video: Path, audio_index: int = 0, duration: float = 0.0, progress=None,
                  stop: threading.Event | None = None):
    """Mono 8 kHz voice-band samples (numpy int16) of audio track `audio_index`."""
    import numpy as np
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:a:{max(0, audio_index)}?",
           "-vn", "-sn", "-ac", "1", "-ar", str(RATE), "-af", "highpass=f=250,lowpass=f=3400",
           "-f", "s16le", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    err_buf = []
    threading.Thread(target=lambda: err_buf.append(p.stderr.read()), daemon=True).start()
    chunks, got, total = [], 0, max(1.0, duration) * RATE * 2
    while True:
        if stop is not None and stop.is_set():
            p.kill()
            raise InterruptedError("cancelled")
        b = p.stdout.read(1 << 20)
        if not b:
            break
        chunks.append(b)
        got += len(b)
        if progress and duration:
            progress(min(0.99, got / total), "Listening to the audio…")
    p.wait()
    raw = b"".join(chunks)
    if len(raw) < RATE * 2 * 10:
        msg = (err_buf[0] if err_buf else b"").decode("utf-8", "replace").strip()
        raise RuntimeError("could not read the audio" + (f": {msg.splitlines()[-1]}" if msg else ""))
    return np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16)


# ----------------------------------------------------------------------------- the alignment
def speech_curve(samples, rate: int = RATE):
    """Per 10 ms: 0..1, how much it sounds like talking (voice-band loudness between the episode's quiet
    floor and its loud parts), smoothed over ~50 ms."""
    import numpy as np
    hop = rate // FPS
    n = len(samples) // hop
    x = samples[: n * hop].astype(np.float32).reshape(n, hop)
    loud = np.log10((x * x).mean(axis=1) + 1.0)
    lo, hi = np.percentile(loud, 15), np.percentile(loud, 97)
    s = np.clip((loud - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    k = np.ones(5, dtype=np.float32) / 5
    return np.convolve(s, k, mode="same")


def cue_curve(cues: list[Cue], length: int, a: float = 1.0, b: float = 0.0):
    import numpy as np
    on = np.zeros(length, dtype=np.float32)
    for s, e, _ in cues:
        i, j = int(round((a * s + b) * FPS)), int(round((a * e + b) * FPS))
        i, j = max(0, i), min(length, j)
        if j > i:
            on[i:j] = 1.0
    return on


def speed_candidates() -> list[float]:
    out = {1.0}
    for x in FRAME_RATES:
        for y in FRAME_RATES:
            if x != y and 0.9 < x / y < 1.1:
                out.add(round(x / y, 6))
    return sorted(out, key=lambda a: (a != 1.0, a))


def _fps_text(a: float) -> str:
    best = min(((x, y) for x in FRAME_RATES for y in FRAME_RATES if x != y),
               key=lambda p: abs(p[0] / p[1] - a))
    if abs(best[0] / best[1] - a) < 1e-4:
        f = lambda v: f"{v:g}"  # noqa: E731
        return f"speed {f(best[0])}→{f(best[1])} fps"
    return f"speed ×{a:.4f}"


def align(cues: list[Cue], speech, max_shift: float = 600.0, split: bool = True, progress=None) -> dict:
    """Fit `cues` to the speech curve. Returns
    {cues, a, b, splits, confidence (0..1), before, after (match scores), text}."""
    import numpy as np
    speech = np.asarray(speech, dtype=np.float32)
    n = len(speech)
    if not cues or n < FPS * 30:
        raise ValueError("too little audio or no subtitle lines")
    # local contrast: louder than the 4 s around it. Whole loud scenes (action, music) then don't attract
    # every line; the starts and ends of talking do.
    k = 4 * FPS
    v = speech - np.convolve(speech, np.ones(k, dtype=np.float32) / k, mode="same")
    on_count = lambda c: max(1.0, float(c.sum()))  # noqa: E731

    def score(a, b):
        c = cue_curve(cues, n, a, b)
        return float((c * v).sum() / on_count(c))

    before = score(1.0, 0.0)
    best = None
    max_lag = int(max_shift * FPS)
    cands = speed_candidates()
    for k, a in enumerate(cands):
        sub = cue_curve(cues, int(cues[-1][1] * a * FPS) + 2, a, 0.0)
        size = 1 << int(np.ceil(np.log2(n + len(sub) + 1)))
        corr = np.fft.irfft(np.fft.rfft(v, size) * np.conj(np.fft.rfft(sub, size)), size)
        # lag L>=0 at corr[L], negative lags at the end
        lags = np.concatenate([np.arange(0, min(max_lag, size // 2)), np.arange(-min(max_lag, size // 2), 0)])
        vals = corr[lags]
        i = int(np.argmax(vals))
        z = (vals[i] - np.median(vals)) / (vals.std() + 1e-9)
        cand = (float(vals[i]) / on_count(sub), a, lags[i] / FPS, float(z))
        if a == 1.0:
            normal = cand
        if best is None or cand[0] > best[0] + 1e-4:
            best = cand
        if progress:
            progress((k + 1) / len(cands) * (0.6 if split else 1.0), "Finding speed and shift…")
    # normal speed unless another speed is clearly better after the split fit too (a cut/ad in the middle
    # can look like a slight speed change)
    tries = [normal] + ([best] if best is not normal else [])
    results = []
    for _, a, b, z in tries:
        new = shift(cues, a, b)
        splits = 0
        if split and len(cues) >= 8:
            new, splits = _split_fit(new, v)
        results.append((_score_cues(new, v), a, b, z, new, splits))
    pick = results[0]
    if len(results) > 1 and results[1][0] > results[0][0] * 1.02 + 1e-4:
        pick = results[1]
    after, a, b, z, new, splits = pick
    if progress:
        progress(1.0, "Done")
    conf = float(np.clip((z - 4.0) / 8.0, 0.0, 1.0))  # z of the best lag among all lags: >12 is very clear
    moved = [ns - s for (s, _, _), (ns, _, _) in zip(cues, new)]
    parts = []
    if abs(a - 1.0) > 1e-6:
        parts.append(_fps_text(a))
    mean_shift = sum(moved) / len(moved)
    if abs(b) >= 0.05 or not parts:
        parts.insert(0, f"shifted {b:+.2f} s")
    if splits:
        parts.append(f"{splits} split{'s' if splits > 1 else ''} (cut/ad) fixed")
    return {"cues": new, "a": a, "b": b, "splits": splits, "confidence": conf, "before": before, "after": after,
            "mean_shift": mean_shift, "text": ", ".join(parts)}


def _score_cues(cues, v) -> float:
    c = cue_curve(cues, len(v))
    return float((c * v).sum() / max(1.0, float(c.sum())))


def _split_fit(cues: list[Cue], v, window: float = 90.0, step: float = 0.1, jump_penalty: float = 150.0,
               drift_penalty: float = 2.0, min_part: int = 4, min_z: float = 4.0):
    """Every line gets an extra offset from a grid (+-window s, step s). Dynamic programming maximises
    'talking under the lines' minus a penalty per jump (big) or per small step (small, follows slow drift).
    Lines keep their order: a line may only move back as far as the pause before it (a cut scene), so a
    group of lines cannot hop onto some other talking part of the episode. Parts with fewer than
    `min_part` lines are not trusted and follow their neighbours. Returns (cues, number of jumps > 0.5 s)."""
    import numpy as np
    n = len(v)
    csum = np.concatenate([[0.0], np.cumsum(v, dtype=np.float64)])
    st = int(round(step * FPS))
    offs = np.arange(-int(window / step), int(window / step) + 1) * st          # in frames
    s = np.array([int(round(c[0] * FPS)) for c in cues])
    e = np.array([max(int(round(c[1] * FPS)), int(round(c[0] * FPS)) + 1) for c in cues])
    S = (csum[np.clip(e[:, None] + offs[None, :], 0, n)] - csum[np.clip(s[:, None] + offs[None, :], 0, n)])
    # a line pushed outside the audio scores nothing - and must not win that way
    S0 = S
    S = np.where((s[:, None] + offs[None, :] < 0) | (e[:, None] + offs[None, :] > n), -1e6, S)
    m = len(offs)
    idx = np.arange(m)
    dp = S[0].astype(np.float64)
    dp[m // 2] += 1e-3
    back = np.zeros((len(cues), m), dtype=np.int32)
    for i in range(1, len(cues)):
        left = np.concatenate([[-np.inf], dp[:-1]]) - drift_penalty   # from offset k-1
        right = np.concatenate([dp[1:], [-np.inf]]) - drift_penalty   # from offset k+1
        # jump from any previous offset k' with offs[k'] <= offs[k] + pause before this line (order kept)
        pm = np.maximum.accumulate(dp)
        arg = np.maximum.accumulate(np.where(dp >= pm, idx, 0))
        lim = np.clip(idx + (s[i] - s[i - 1] + 20) // st, 0, m - 1)
        jump = pm[lim] - jump_penalty
        choices = np.vstack([dp, left, right, jump])
        w = np.argmax(choices, axis=0)
        back[i] = np.choose(w, [idx, idx - 1, idx + 1, arg[lim]])
        dp = choices[w, idx] + S[i]
    k = int(np.argmax(dp))
    path = np.zeros(len(cues), dtype=np.int64)
    for i in range(len(cues) - 1, -1, -1):
        path[i] = k
        k = back[i][k]
    off = offs[path] / FPS
    # short parts between jumps: not enough evidence -> take the offset of the part before (or after)
    cut = [0] + [i + 1 for i in range(len(off) - 1) if abs(off[i + 1] - off[i]) > 0.5] + [len(off)]
    parts = [(cut[x], cut[x + 1]) for x in range(len(cut) - 1)]
    for x, (a, b) in enumerate(parts):
        if b - a < min_part and len(parts) > 1:
            ref = off[a - 1] if a > 0 else off[b]
            off[a:b] = ref
    # each remaining part must stand out clearly from all other places it could go (dense talking scenes
    # fit "somewhere" by chance); otherwise it follows its neighbour
    while True:
        cut = [0] + [i + 1 for i in range(len(off) - 1) if abs(off[i + 1] - off[i]) > 0.5] + [len(off)]
        parts = [(cut[x], cut[x + 1]) for x in range(len(cut) - 1)]
        if len(parts) == 1:
            break
        weakest = None
        for a, b in parts:
            T = S0[a:b].sum(axis=0)
            k = int(np.argmin(np.abs(offs - off[a] * FPS)))
            z = float((T[k] - np.median(T)) / (T.std() + 1e-9))
            if weakest is None or z < weakest[0]:
                weakest = (z, a, b)
        z, a, b = weakest
        if z >= min_z:
            break
        off[a:b] = off[a - 1] if a > 0 else off[b]
    jumps = int(np.sum(np.abs(np.diff(off)) > 0.5))
    return [(cs + o, ce + o, t) for (cs, ce, t), o in zip(cues, off.tolist())], jumps


def sync_file(video: Path, cues: list[Cue], audio_index: int = 0, duration: float = 0.0, progress=None,
              stop: threading.Event | None = None) -> dict:
    """Whole job: audio -> speech curve -> align(). progress(fraction 0..1, text)."""
    p = progress or (lambda f, t: None)
    samples = extract_audio(video, audio_index, duration, lambda f, t: p(f * 0.8, t), stop)
    speech = speech_curve(samples)
    if stop is not None and stop.is_set():
        raise InterruptedError("cancelled")
    return align(cues, speech, progress=lambda f, t: p(0.8 + f * 0.2, t))
