"""Which server is best? When several servers of one episode page were tried (each capture = one server),
compare them without downloading: working > has sound > resolution > bitrate (HEVC/AV1 count ~1.5x, they
look as good with less). HLS/DASH playlists say resolution, bitrate and codecs; plain files and single-quality
playlists are probed with ffprobe (a few seconds, reads only the start).
"""

import json
import math
import re
import subprocess
import urllib.parse
import urllib.request

from media_info import clean_headers, codec_label, fetch_text, fmt_bitrate, has_audio_codec

EFFICIENT = ("hvc1", "hev1", "av01", "vp09")


def describe(item: dict) -> dict:
    """{ok, height, bitrate, codec, audio (True/False/None = unknown), duration, why} of a capture."""
    info = item.get("info") or {}
    if item.get("status") == "error" or info.get("role") == "error":
        return {"ok": False, "why": info.get("error") or "not working"}
    if info.get("drm"):
        return {"ok": False, "why": "protected (DRM)"}
    probe = item.get("probe") or {}
    measured = item.get("measured") or {}
    if measured.get("error"):
        return {"ok": False, "why": measured["error"]}
    qs = info.get("qualities") or []
    best = max(qs, key=lambda q: ((q.get("height") or 0), (q.get("bandwidth") or 0)), default={})
    codecs = best.get("codecs") or ""
    height = best.get("height") or probe.get("height") or 0
    bitrate = measured.get("bitrate") or best.get("bandwidth") or probe.get("bitrate") or 0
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
            "measured": bool(measured.get("bitrate")),
            "codec": codec_label(codecs) or probe.get("codec") or "",
            "efficient": codecs.split(".")[0].lower() in EFFICIENT or probe.get("codec") in ("HEVC", "AV1", "VP9")}


def score(item: dict) -> tuple:
    d = describe(item)
    if not d["ok"]:
        return (0, 0, 0, 0, 0)
    sound = {True: 2, None: 1, False: 0}[d["audio"]]
    eff = d["bitrate"] * (1.5 if d.get("efficient") else 1.0)
    # bitrates within ~3% are the same encode (often the very same file on two servers): then the faster wins
    bucket = int(math.log(eff) / math.log(1.03)) if eff > 1 else 0
    return (1, sound, d["height"], bucket, (item.get("measured") or {}).get("speed", 0))


def label(item: dict, short: bool = False) -> str:
    """short: for a narrow list - no "real", H.264 left out (most servers are H.264)."""
    d = describe(item)
    if not d["ok"]:
        return f"not working ({d['why']})"
    bits = [f"{d['height']}p" if d["height"] else "size ?"]
    if d["bitrate"]:
        bits.append(fmt_bitrate(d["bitrate"]) + (" real" if d.get("measured") and not short else ""))
    if d["codec"] and not (short and d["codec"] == "H.264"):
        bits.append(d["codec"])
    bits.append({True: "sound ✓", False: "NO SOUND", None: "sound ?"}[d["audio"]])
    speed = (item.get("measured") or {}).get("speed")
    if speed:
        bits.append(f"{speed / 1_000_000:.1f} MB/s")
    return " · ".join(bits)


def needs_probe(item: dict) -> bool:
    d = describe(item)
    return d["ok"] and "probe" not in item and (not d["height"] or d["audio"] is None)


def needs_measure(item: dict) -> bool:
    return item.get("kind") == "hls" and describe(item)["ok"] and "measured" not in item


def media_playlist(item: dict) -> str:
    info = item.get("info") or {}
    qs = info.get("qualities") or []
    best = max(qs, key=lambda q: ((q.get("height") or 0), (q.get("bandwidth") or 0)), default={})
    return best.get("uri") or item["url"]


def parse_segments(text: str, base: str) -> list[dict]:
    """[{url, duration, length (byte range, if any)}] of a media playlist."""
    out, dur, length = [], None, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            try:
                dur = float(line[8:].split(",")[0])
            except ValueError:
                dur = None
        elif line.startswith("#EXT-X-BYTERANGE:"):
            length = int(line.split(":", 1)[1].split("@")[0])
        elif line and not line.startswith("#") and dur:
            out.append({"url": urllib.parse.urljoin(base, line), "duration": dur, "length": length})
            dur, length = None, None
    return out


def measure(item: dict, pieces: int = 3, timeout: float = 30) -> dict:
    """The real average bitrate: a few pieces (start / middle / end) are downloaded and weighed. Also proves
    that the server really serves the video. {bitrate, pieces} or {error}."""
    headers = clean_headers(item.get("headers") or {})
    try:
        text, final = fetch_text(media_playlist(item), headers, attempts=2)
    except Exception as e:
        return {"error": f"playlist: {str(e)[:60]}"}
    segs = parse_segments(text, final)
    key = re.search(r'#EXT-X-KEY:[^\n]*METHOD=AES-128[^\n]*URI="([^"]+)"', text)
    key_uri = urllib.parse.urljoin(final, key.group(1)) if key else ""
    if not segs:
        return {"error": "no pieces in the playlist"}
    if all(sg["length"] for sg in segs):   # byte ranges: the sizes are in the playlist already
        return {"bitrate": int(sum(sg["length"] for sg in segs) * 8 / sum(sg["duration"] for sg in segs)),
                "pieces": len(segs), "key": key_uri}
    import time
    n = len(segs)
    pick = sorted({min(n - 1, max(0, int(n * f))) for f in (0.2, 0.5, 0.8)})[:pieces]
    size = dur = 0.0
    t0 = time.time()
    for k in pick:
        sg = segs[k]
        try:
            req = urllib.request.Request(sg["url"], headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                size += len(r.read())
        except Exception as e:
            return {"error": f"pieces don't download ({str(e)[:50]})"}
        dur += sg["duration"]
    took = max(0.05, time.time() - t0)
    if not dur:
        return {"error": "empty pieces"}
    return {"bitrate": int(size * 8 / dur), "pieces": len(pick), "speed": int(size / took), "key": key_uri}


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
