"""Which server is best? When several servers of one episode page were tried (each capture = one server),
compare them without downloading: working > has sound > resolution > bitrate (HEVC/AV1 count ~1.5x, they
look as good with less). HLS/DASH playlists say resolution, bitrate and codecs; plain files and single-quality
playlists are probed with ffprobe (a few seconds, reads only the start).
"""

import json
import subprocess

from media_info import codec_label, fmt_bitrate, has_audio_codec

EFFICIENT = ("hvc1", "hev1", "av01", "vp09")


def describe(item: dict) -> dict:
    """{ok, height, bitrate, codec, audio (True/False/None = unknown), duration, why} of a capture."""
    info = item.get("info") or {}
    if item.get("status") == "error" or info.get("role") == "error":
        return {"ok": False, "why": info.get("error") or "not working"}
    if info.get("drm"):
        return {"ok": False, "why": "protected (DRM)"}
    probe = item.get("probe") or {}
    qs = info.get("qualities") or []
    best = max(qs, key=lambda q: ((q.get("height") or 0), (q.get("bandwidth") or 0)), default={})
    codecs = best.get("codecs") or ""
    height = best.get("height") or probe.get("height") or 0
    bitrate = best.get("bandwidth") or probe.get("bitrate") or 0
    dur = info.get("duration") or probe.get("duration") or 0
    if not bitrate and item.get("size") and dur:
        bitrate = int(item["size"] * 8 / dur)
    if codecs:
        audio = has_audio_codec(codecs) or bool(info.get("audio"))
    elif info.get("audio"):
        audio = True
    else:
        audio = probe.get("audio")   # None until probed
    if probe.get("error") and not height:
        return {"ok": False, "why": probe["error"]}
    return {"ok": True, "height": height, "bitrate": bitrate, "audio": audio, "duration": dur,
            "codec": codec_label(codecs) or probe.get("codec") or "",
            "efficient": codecs.split(".")[0].lower() in EFFICIENT or probe.get("codec") in ("HEVC", "AV1", "VP9")}


def score(item: dict) -> tuple:
    d = describe(item)
    if not d["ok"]:
        return (0, 0, 0, 0)
    sound = {True: 2, None: 1, False: 0}[d["audio"]]
    eff = d["bitrate"] * (1.5 if d.get("efficient") else 1.0)
    return (1, sound, d["height"], eff)


def label(item: dict) -> str:
    d = describe(item)
    if not d["ok"]:
        return f"not working ({d['why']})"
    bits = [f"{d['height']}p" if d["height"] else "size ?"]
    if d["bitrate"]:
        bits.append(fmt_bitrate(d["bitrate"]))
    if d["codec"]:
        bits.append(d["codec"])
    bits.append({True: "sound ✓", False: "NO SOUND", None: "sound ?"}[d["audio"]])
    return " · ".join(bits)


def needs_probe(item: dict) -> bool:
    d = describe(item)
    return d["ok"] and "probe" not in item and (not d["height"] or d["audio"] is None)


def probe(item: dict, ffprobe: str | None, timeout: float = 25) -> dict:
    """Reads the start of the stream: {height, bitrate, codec, audio, duration} or {error}."""
    if not ffprobe:
        return {"error": "ffprobe missing"}
    info = item.get("info") or {}
    url = ((info.get("qualities") or [{}])[0].get("uri")) or item["url"]
    headers = "".join(f"{k}: {v}\r\n" for k, v in (item.get("headers") or {}).items()
                      if k.lower() in ("referer", "user-agent", "origin", "cookie"))
    cmd = [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams"]
    if headers:
        cmd += ["-headers", headers]
    cmd += ["-rw_timeout", str(int(timeout * 1_000_000)), url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        d = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return {"error": f"no answer ({type(e).__name__})"}
    streams = d.get("streams") or []
    if not streams:
        return {"error": (r.stderr or "no video").strip().splitlines()[-1][:80] if r.stderr else "no video"}
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    fmt = d.get("format") or {}
    names = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1", "vp9": "VP9"}
    return {"height": v.get("height") or 0, "codec": names.get(v.get("codec_name"), (v.get("codec_name") or "").upper()),
            "audio": any(s.get("codec_type") == "audio" for s in streams),
            "bitrate": int(fmt.get("bit_rate") or v.get("bit_rate") or 0),
            "duration": float(fmt.get("duration") or 0)}


def rank(items: list[dict]) -> list[dict]:
    """Best first."""
    return sorted(items, key=score, reverse=True)
