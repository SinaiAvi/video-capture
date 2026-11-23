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


def parse_text(text: str, ass: bool = False, meta: list | None = None) -> list[Cue]:
    """[(start, end, text)] from the text of an .srt/.vtt (or .ass/.ssa when ass=True); styling dropped.
    `meta` (a list) receives {style, sign} per returned line, same order (for dialogue_weights)."""
    cues, info = [], []
    if ass:
        fmt = None
        for line in text.splitlines():
            if line.startswith("Format:") and fmt is None and "Start" in line:
                fmt = [x.strip().lower() for x in line[7:].split(",")]
            elif line.startswith("Dialogue:") and fmt:
                vals = line[9:].split(",", len(fmt) - 1)
                d = dict(zip(fmt, vals))
                raw = d.get("text", "")
                t = re.sub(r"\{[^}]*\}", "", raw).replace("\\N", "\n").replace("\\n", "\n")
                if t.strip():
                    cues.append((_ts(d["start"]), _ts(d["end"]), t.strip()))
                    info.append({"style": f"{d.get('style', '').strip()} {d.get('name', '').strip()}",
                                 "sign": bool(re.search(r"\\(pos|move)\(|\\[kK][fo]?\d", raw))})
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
                info.append({})
    order = sorted(range(len(cues)), key=lambda k: cues[k])
    if meta is not None:
        meta[:] = [info[k] for k in order]
    return [cues[k] for k in order]


def parse_file(path: Path, meta: list | None = None) -> list[Cue]:
    return parse_text(decode(Path(path).read_bytes()), Path(path).suffix.lower() in (".ass", ".ssa"), meta)


SONG = re.compile(r"[♪♫]|^\s*[\[(（【][^\])）】]*[\])）】]\s*$")
NON_DIALOGUE_STYLE = re.compile(r"\b(op|ed|opening|ending|song|songs|karaoke|kara|sign|signs|title|insert|lyrics?|"
                                r"romaji|kanji|notes?|credits?|typeset|ts)\b", re.I)


def dialogue_weights(cues: list[Cue], meta: list | None = None) -> list[float]:
    """How much each line counts when fitting to voices: songs (♪), [sound notes], signs and karaoke / OP /
    ED styles of .ass files count 0; very short or very long lines count less."""
    out = []
    for k, (s, e, t) in enumerate(cues):
        m = meta[k] if meta and k < len(meta) else {}
        if SONG.search(t) or m.get("sign") or NON_DIALOGUE_STYLE.search(m.get("style", "").replace("_", " ")):
            out.append(0.0)
        else:
            out.append(0.4 if (e - s) < 0.4 or (e - s) > 12 else 1.0)
    return out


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


def extract_track(video: Path, index: int, stop: threading.Event | None = None,
                  meta: list | None = None) -> list[Cue]:
    """Text of embedded subtitle track number `index` (0-based among subtitle streams) as cues. Read as .ass
    so styles (signs, songs) survive for dialogue_weights. Picture subtitles (PGS/VobSub) -> RuntimeError."""
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:s:{index}", "-f", "ass", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    out, err = _communicate(p, stop)
    if p.returncode != 0 or not out:
        raise RuntimeError((err.decode("utf-8", "replace").strip().splitlines() or ["no text in this track"])[-1])
    return parse_text(out.decode("utf-8", "replace"), True, meta)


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
    """Mono 8 kHz samples (numpy int16) of audio track `audio_index`."""
    import numpy as np
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:a:{max(0, audio_index)}?",
           "-vn", "-sn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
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
# ----------------------------------------------------------------------------- hearing speech
# Spectrum every 10 ms (32 ms window). Bins are 31.25 Hz wide at 8 kHz.
WIN = 256
VOICE = (10, 109)        # 300 - 3400 Hz
FORMANT1 = (10, 32)      # 300 - 1000 Hz
FEATURES = ["voice", "voice_contrast", "pitch", "pitch_contrast", "syllables", "flux", "flatness", "bass",
            "treble", "formant1"]
# Hand-set starting weights (standardised features). `sync_train.py` learns better ones from correctly
# timed subtitle files and saves them to the data folder (sync_model.json), which wins over these.
DEFAULT_MODEL = {"w": [0.4, 1.2, 0.5, 0.5, 0.7, 0.3, -0.4, -0.3, -0.1, 0.2], "b": 0.0, "source": "default"}


def _spectrum_features(samples, rate: int = RATE):
    """Raw per-frame measurements -> dict name -> float32 array (one value per 10 ms)."""
    import numpy as np
    hop = rate // FPS
    x = np.concatenate([np.zeros(WIN // 2, np.float32), samples.astype(np.float32) / 32768.0])  # centred frames
    n = max(0, (len(x) - WIN) // hop + 1)
    win = np.hanning(WIN).astype(np.float32)
    out = {k: np.zeros(n, dtype=np.float32) for k in ("voice", "pitch", "flux", "flatness", "bass", "treble",
                                                       "formant1")}
    prev = None
    lo, hi = VOICE
    for c0 in range(0, n, 20000):  # chunks: keeps memory small (~20 MB)
        c1 = min(n, c0 + 20000)
        idx = (np.arange(c0, c1) * hop)[:, None] + np.arange(WIN)[None, :]
        P = np.abs(np.fft.rfft(x[idx] * win, axis=1)) ** 2 + 1e-10
        logP = np.log(P)
        v = P[:, lo:hi].sum(1)
        out["voice"][c0:c1] = np.log(v)
        out["bass"][c0:c1] = np.log(P[:, 1:lo].sum(1)) - np.log(v)
        out["treble"][c0:c1] = np.log(P[:, hi:].sum(1)) - np.log(v)
        out["formant1"][c0:c1] = np.log(P[:, FORMANT1[0]:FORMANT1[1]].sum(1)) - np.log(v)
        lv = logP[:, lo:hi]
        out["flatness"][c0:c1] = lv.mean(1) - np.log(P[:, lo:hi].mean(1))
        d = np.abs(np.diff(lv, axis=0, prepend=lv[:1] if prev is None else prev[None, :]))
        out["flux"][c0:c1] = d.mean(1)
        prev = lv[-1]
        # voicing: cepstrum peak at a speaking pitch (80-400 Hz = quefrency 20-100 samples)
        cep = np.fft.irfft(logP, axis=1)
        out["pitch"][c0:c1] = cep[:, 20:100].max(1)
    return out


def _smooth(x, k: int):
    import numpy as np
    return np.convolve(x, np.ones(k, dtype=np.float32) / k, mode="same") if k > 1 else x


def features(samples, rate: int = RATE, raw: dict | None = None):
    """(frames, len(FEATURES)) standardised per file (median / spread), so episodes with different loudness
    look alike to the model."""
    import numpy as np
    raw = raw or _spectrum_features(samples, rate)
    e = _smooth(raw["voice"], 3)
    # syllable rhythm: talking goes up and down 3-8 times a second, music and noise much less
    syl = _smooth(np.abs(_smooth(e, 5) - _smooth(e, 25)), 50)
    cols = {"voice": e, "voice_contrast": e - _smooth(e, 4 * FPS), "pitch": _smooth(raw["pitch"], 5),
            "syllables": syl, "flux": _smooth(raw["flux"], 5), "flatness": _smooth(raw["flatness"], 5),
            "bass": _smooth(raw["bass"], 5), "treble": _smooth(raw["treble"], 5),
            "formant1": _smooth(raw["formant1"], 5)}
    cols["pitch_contrast"] = cols["pitch"] - _smooth(cols["pitch"], 4 * FPS)
    F = np.stack([cols[k] for k in FEATURES], axis=1).astype(np.float32)
    med = np.median(F, axis=0)
    spread = np.percentile(F, 90, axis=0) - np.percentile(F, 10, axis=0)
    return (F - med) / np.maximum(spread, 1e-6)


def load_model() -> dict:
    """Learned weights from the data folder (sync_train.py), else the defaults."""
    import json
    try:
        from paths import DATA_DIR
        m = json.loads((DATA_DIR / "sync_model.json").read_text(encoding="utf-8"))
        if m.get("features") == FEATURES and len(m.get("w", [])) == len(FEATURES):
            return m
    except (OSError, ValueError, ImportError):
        pass
    return DEFAULT_MODEL


def speech_prob(F, model: dict | None = None):
    """0..1 per 10 ms: how likely someone is talking (logistic model over the features)."""
    import numpy as np
    m = model or load_model()
    z = F @ np.asarray(m["w"], dtype=np.float32) + float(m["b"])
    return _smooth(1.0 / (1.0 + np.exp(-np.clip(z, -30, 30))), 5).astype(np.float32)


def speech_curve(samples, rate: int = RATE):
    """Per 10 ms: 0..1 voice-band loudness between the episode's quiet floor and its loud parts."""
    import numpy as np
    raw = _spectrum_features(samples, rate)["voice"]
    lo, hi = np.percentile(raw, 15), np.percentile(raw, 97)
    s = np.clip((raw - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    return _smooth(s, 5).astype(np.float32)


def speech_curves(samples, model: dict | None = None) -> dict:
    """Several independent 'hearings' of the same audio; align_best() keeps the one that fits clearest."""
    import numpy as np
    raw = _spectrum_features(samples)  # computed once, shared
    lo, hi = np.percentile(raw["voice"], 15), np.percentile(raw["voice"], 97)
    loud = _smooth(np.clip((raw["voice"] - lo) / max(hi - lo, 1e-6), 0.0, 1.0), 5).astype(np.float32)
    out = {"loudness": loud, "voice model": speech_prob(features(samples, raw=raw), model)}
    neural = silero_curve(samples, len(loud))
    if neural is not None:
        out["neural voice"] = neural
    return out


# ----------------------------------------------------------------------------- neural speech detector
# Silero VAD (MIT licence, github.com/snakers4/silero-vad), run with onnxruntime. Trained on thousands of
# hours of speech in many languages; hears talking under music and effects far better than loudness.
# Optional: without onnxruntime or the model file the other two hearings are used.
SILERO_CHUNK, SILERO_CONTEXT = 256, 32    # at 8 kHz: 32 ms per decision, plus 4 ms of the previous chunk
_silero = None


def silero_path() -> Path | None:
    try:
        from paths import PROGRAM_DIR, SOURCE_DIR
        dirs = (PROGRAM_DIR / "models", SOURCE_DIR / "models")
    except ImportError:
        dirs = (Path(__file__).parent / "models",)
    return next((d / "silero_vad.onnx" for d in dirs if (d / "silero_vad.onnx").exists()), None)


def _silero_session():
    global _silero
    if _silero is None:
        _silero = False
        path = silero_path()
        if path:
            try:
                import onnxruntime as ort
                opt = ort.SessionOptions()
                opt.intra_op_num_threads = 2          # leave the CPU to video playback
                opt.inter_op_num_threads = 1
                opt.log_severity_level = 3
                _silero = ort.InferenceSession(str(path), opt, providers=["CPUExecutionProvider"])
            except Exception:  # onnxruntime missing / broken: fall back quietly
                _silero = False
    return _silero or None


def silero_available() -> bool:
    return _silero_session() is not None


def silero_curve(samples, frames: int | None = None, streams: int = 32):
    """Speech probability per 10 ms from Silero VAD, or None when it is not available. The audio is cut
    into `streams` parts that run side by side as one batch (each keeps its own memory), ~1-2 s per episode."""
    import numpy as np
    sess = _silero_session()
    if sess is None or len(samples) < SILERO_CHUNK * streams:
        return None
    x = samples.astype(np.float32) / 32768.0
    per = -(-len(x) // (SILERO_CHUNK * streams)) * SILERO_CHUNK          # samples per stream, whole chunks
    x = np.concatenate([x, np.zeros(per * streams - len(x), np.float32)]).reshape(streams, per)
    steps = per // SILERO_CHUNK
    state = np.zeros((2, streams, 128), np.float32)
    ctx = np.zeros((streams, SILERO_CONTEXT), np.float32)
    sr = np.array(RATE, dtype=np.int64)
    probs = np.zeros((streams, steps), np.float32)
    for k in range(steps):
        chunk = x[:, k * SILERO_CHUNK:(k + 1) * SILERO_CHUNK]
        out, state = sess.run(None, {"input": np.concatenate([ctx, chunk], axis=1), "state": state, "sr": sr})
        probs[:, k] = out[:, 0]
        ctx = chunk[:, -SILERO_CONTEXT:]
    p = probs.reshape(-1)                                                    # one value per 32 ms, in order
    n = frames or int(len(samples) / RATE * FPS)
    idx = np.minimum((np.arange(n) / FPS * RATE / SILERO_CHUNK).astype(np.int64), len(p) - 1)
    return _smooth(p[idx], 3).astype(np.float32)


def cue_curve(cues: list[Cue], length: int, a: float = 1.0, b: float = 0.0, weights=None):
    """On/off curve of the lines (or their weight, see dialogue_weights), per 10 ms."""
    import numpy as np
    on = np.zeros(length, dtype=np.float32)
    for k, (s, e, _) in enumerate(cues):
        i, j = int(round((a * s + b) * FPS)), int(round((a * e + b) * FPS))
        i, j = max(0, i), min(length, j)
        if j > i:
            w = 1.0 if weights is None else weights[k]
            on[i:j] = np.maximum(on[i:j], w)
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


def fine_speeds() -> list[float]:
    """Speeds near 1 that are no frame-rate pair (badly converted releases) - tried too."""
    return [round(1 + k * 0.001, 4) for k in range(-4, 5) if k]


def _contrast(speech):
    """Local contrast: above the 4 s around it. Whole loud scenes (action, music) then don't attract every
    line; the starts and ends of talking do. (Plain loudness failed on real anime audio; this works.)"""
    import numpy as np
    speech = np.asarray(speech, dtype=np.float32)
    return speech - _smooth(speech, 4 * FPS)


def align(cues: list[Cue], speech, max_shift: float = 600.0, split: bool = True, progress=None,
          weights=None) -> dict:
    """Fit `cues` to a speech curve (0..1 per 10 ms); `weights` per line from dialogue_weights. Returns
    {cues, a, b, splits, confidence (0..1), z, before, after (match scores), text}."""
    import numpy as np
    n = len(speech)
    if not cues or n < FPS * 30:
        raise ValueError("too little audio or no subtitle lines")
    if weights is not None and sum(weights) < 3:
        weights = None  # (almost) nothing looks like dialogue: use every line
    v = _contrast(speech)
    on_count = lambda c: max(1.0, float(c.sum()))  # noqa: E731
    before = _score_cues(cues, v, weights)
    best = normal = None
    max_lag = int(max_shift * FPS)
    cands = speed_candidates() + fine_speeds()
    size = 1 << int(np.ceil(np.log2(n + (cues[-1][1] * 1.1 + 2) * FPS + 1)))
    V = np.fft.rfft(v, size)
    m = min(max_lag, size // 2)
    lags = np.concatenate([np.arange(0, m), np.arange(-m, 0)])  # lag L>=0 at corr[L], negative at the end
    for k, a in enumerate(cands):
        sub = cue_curve(cues, int(cues[-1][1] * a * FPS) + 2, a, 0.0, weights)
        corr = np.fft.irfft(V * np.conj(np.fft.rfft(sub, size)), size)
        vals = corr[lags]
        i = int(np.argmax(vals))
        z = (vals[i] - np.median(vals)) / (vals.std() + 1e-9)
        cand = (float(vals[i]) / on_count(sub), a, lags[i] / FPS, float(z))
        if a == 1.0:
            normal = cand
        if best is None or cand[0] > best[0] + 1e-4:
            best = cand
        if progress:
            progress((k + 1) / len(cands) * (0.7 if split else 1.0), "Finding speed and shift…")
    # normal speed unless another speed is clearly better after the split fit too (a cut/ad in the middle
    # can look like a slight speed change)
    tries = [normal] + ([best] if best is not normal else [])
    results = []
    for _, a, b, z in tries:
        new = shift(cues, a, b)
        splits = 0
        if split and len(cues) >= 8:
            new, splits = _split_fit(new, v, weights=weights)
        results.append((_score_cues(new, v, weights), a, b, z, new, splits))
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
    if abs(b) >= 0.05 or not parts:
        parts.insert(0, f"shifted {b:+.2f} s")
    if splits:
        parts.append(f"{splits} split{'s' if splits > 1 else ''} (cut/ad) fixed")
    return {"cues": new, "a": a, "b": b, "splits": splits, "confidence": conf, "z": z, "before": before,
            "after": after, "mean_shift": sum(moved) / len(moved), "text": ", ".join(parts)}


def _agree(c1: list[Cue], c2: list[Cue]) -> float:
    """Median distance (s) between two fits of the same lines."""
    d = sorted(abs(x[0] - y[0]) for x, y in zip(c1, c2))
    return d[len(d) // 2] if d else 99.0


def align_best(cues: list[Cue], curves: dict, weights=None, progress=None) -> dict:
    """Fit with every 'hearing' of the audio (loudness, voice model, neural voice) and vote: the fit that
    most other hearings land on wins, the clearest one (highest z) among equals. Independent hearings
    agreeing is strong evidence: confidence goes up ('agree', 'votes')."""
    results = {}
    names = list(curves)
    for k, name in enumerate(names):
        p = (lambda f, t, k=k: progress((k + f) / len(names), t)) if progress else None
        results[name] = align(cues, curves[name], progress=p, weights=weights)
    votes = {x: sum(_agree(results[x]["cues"], results[y]["cues"]) < 0.25 for y in results if y != x)
             for x in results}
    name = max(results, key=lambda x: (votes[x], results[x]["z"]))
    r = dict(results[name])
    r["hearing"], r["votes"] = name, votes[name] + 1
    r["agree"] = votes[name] >= 1
    if r["agree"]:
        r["confidence"] = min(1.0, r["confidence"] + 0.35 * votes[name])
    r["all"] = {x: {"z": round(results[x]["z"], 1), "text": results[x]["text"]} for x in results}
    r["fits"] = {x: results[x]["cues"] for x in results}
    return r


def align_to_reference(cues: list[Cue], ref: list[Cue], duration: float = 0.0, weights=None,
                       progress=None) -> dict:
    """Fit subtitles to another subtitle track that is in sync (e.g. the English track inside the video):
    its lines play the role of the voices. Very reliable when the two tracks are translations of the same
    dialogue."""
    import numpy as np
    end = max(duration, ref[-1][1] if ref else 0.0, cues[-1][1] if cues else 0.0) + 30
    curve = _smooth(cue_curve(ref, int(end * FPS)), 9).astype(np.float32)
    r = align(cues, curve, progress=progress, weights=weights)
    r["hearing"], r["agree"] = "reference subtitles", False
    return r


def _score_cues(cues, v, weights=None) -> float:
    c = cue_curve(cues, len(v), weights=weights)
    return float((c * v).sum() / max(1.0, float(c.sum())))


def _split_fit(cues: list[Cue], v, window: float = 90.0, step: float = 0.1, jump_penalty: float = 150.0,
               drift_penalty: float = 2.0, min_part: int = 4, min_z: float = 4.0, weights=None):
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
    if weights is not None:  # songs / signs don't vote; they follow their neighbours
        S = S * np.asarray(weights, dtype=np.float64)[:, None]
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
              stop: threading.Event | None = None, weights=None, model: dict | None = None) -> dict:
    """Whole job: audio -> several speech curves -> align_best(). progress(fraction 0..1, text)."""
    p = progress or (lambda f, t: None)
    samples = extract_audio(video, audio_index, duration, lambda f, t: p(f * 0.6, t), stop)
    p(0.62, "Listening for voices…")
    curves = speech_curves(samples, model)
    if stop is not None and stop.is_set():
        raise InterruptedError("cancelled")
    return align_best(cues, curves, weights, progress=lambda f, t: p(0.7 + f * 0.3, t))
