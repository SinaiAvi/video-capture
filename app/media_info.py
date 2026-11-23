"""Reads a captured stream (HLS master/media playlist, DASH manifest or plain file)
and describes it: available qualities, audio tracks, subtitles, duration, DRM.

All requests reuse the exact headers the browser sent (Cookie, Referer, ...),
so sites that check them answer us the same way they answered the browser.
"""

import gzip
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from urllib.parse import urljoin

TIMEOUT = 20
MAX_PLAYLIST = 20 * 1024 * 1024
SKIP_HEADERS = {"accept-encoding", "range", "host", "content-length", "if-range"}
AUDIO_CODECS = ("mp4a", "ac-3", "ec-3", "opus", "flac", "mp3", "vorbis", "alac", "dts")
VIDEO_CODEC_NAMES = {"avc1": "H.264", "avc3": "H.264", "hvc1": "H.265", "hev1": "H.265",
                     "av01": "AV1", "vp09": "VP9", "vp9": "VP9", "vp8": "VP8"}
DRM_KEYFORMATS = ("widevine", "playready", "fairplay", "com.apple.streamingkeydelivery", "urn:uuid:")


class FetchError(Exception):
    pass


def clean_headers(headers: dict) -> dict:
    return {k: v for k, v in (headers or {}).items() if k.lower() not in SKIP_HEADERS}


def fetch_text(url: str, headers: dict, attempts: int = 4) -> tuple[str, str]:
    """Returns (text, final_url_after_redirects). Retries temporary errors."""
    for i in range(attempts):
        try:
            return _fetch_text_once(url, headers)
        except FetchError as e:
            if i == attempts - 1 or "HTTP 4" in str(e):
                raise
            time.sleep(2 ** i)


def _fetch_text_once(url: str, headers: dict) -> tuple[str, str]:
    req = urllib.request.Request(url, headers=clean_headers(headers))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read(MAX_PLAYLIST + 1)
            encoding = (r.headers.get("Content-Encoding") or "").lower()
            final = r.geturl()
    except urllib.error.HTTPError as e:
        msg = {403: "access denied (link expired? replay the video)", 404: "not found (link expired?)"}
        raise FetchError(f"HTTP {e.code}: {msg.get(e.code, e.reason)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"network error: {getattr(e, 'reason', e)}") from None
    if len(data) > MAX_PLAYLIST:
        raise FetchError("playlist too large")
    if encoding == "gzip":
        data = gzip.decompress(data)
    elif encoding == "deflate":
        data = zlib.decompress(data)
    return data.decode("utf-8-sig", errors="replace"), final


# ---------------------------------------------------------------- helpers
def codec_label(codecs: str) -> str:
    for c in codecs.split(","):
        name = VIDEO_CODEC_NAMES.get(c.strip().split(".")[0].lower())
        if name:
            return name
    return ""


def has_audio_codec(codecs: str) -> bool:
    return any(c.strip().lower().startswith(AUDIO_CODECS) for c in codecs.split(","))


def fmt_bitrate(bps: int) -> str:
    return f"{bps / 1_000_000:.1f} Mbps" if bps >= 1_000_000 else f"{bps // 1000} kbps"


def quality_label(q: dict) -> str:
    parts = [f"{q['height']}p" if q.get("height") else "Unknown resolution"]
    if q.get("fps") and q["fps"] > 31:
        parts[0] += f"{round(q['fps'])}"
    if q.get("bandwidth"):
        parts.append(fmt_bitrate(q["bandwidth"]))
    if codec_label(q.get("codecs", "")):
        parts.append(codec_label(q["codecs"]))
    return " · ".join(parts)


def track_label(t: dict) -> str:
    name = t.get("name") or t.get("lang") or "Track"
    if t.get("lang") and t["lang"].lower() not in name.lower():
        name += f" ({t['lang']})"
    if t.get("channels"):
        name += f" · {t['channels']}ch"
    return name


# ---------------------------------------------------------------- HLS
_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def _attrs(s: str) -> dict:
    return {k: v[1:-1] if v.startswith('"') else v for k, v in _ATTR.findall(s)}


def parse_hls(text: str, base: str) -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].startswith("#EXTM3U"):
        raise FetchError("not an HLS playlist")

    if not any(l.startswith("#EXT-X-STREAM-INF") for l in lines):
        # Media playlist: a list of segments for ONE quality.
        duration, segments, drm, encrypted = 0.0, 0, False, False
        for l in lines:
            if l.startswith("#EXTINF:"):
                try:
                    duration += float(l[8:].split(",")[0])
                except ValueError:
                    pass
                segments += 1
            elif l.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")):
                a = _attrs(l.split(":", 1)[1])
                method = a.get("METHOD", "NONE")
                if method != "NONE":
                    encrypted = True
                    keyformat = a.get("KEYFORMAT", "identity").lower()
                    if method != "AES-128" or keyformat.startswith(DRM_KEYFORMATS):
                        drm = True
        return {"type": "media", "duration": duration, "segments": segments,
                "live": "#EXT-X-ENDLIST" not in lines, "drm": drm, "encrypted": encrypted}

    variants, media, drm = [], [], False
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF:"):
            a = _attrs(l.split(":", 1)[1])
            uri = lines[i + 1] if i + 1 < len(lines) and not lines[i + 1].startswith("#") else None
            if not uri:
                continue
            w = h = 0
            if "x" in a.get("RESOLUTION", ""):
                try:
                    w, h = (int(x) for x in a["RESOLUTION"].split("x"))
                except ValueError:
                    pass
            variants.append({
                "uri": urljoin(base, uri),
                "width": w, "height": h,
                "bandwidth": int(a.get("AVERAGE-BANDWIDTH") or a.get("BANDWIDTH") or 0),
                "peak_bandwidth": int(a.get("BANDWIDTH") or 0),
                "codecs": a.get("CODECS", ""),
                "fps": float(a.get("FRAME-RATE") or 0),
                "audio_group": a.get("AUDIO"),
                "subs_group": a.get("SUBTITLES"),
            })
        elif l.startswith("#EXT-X-MEDIA:"):
            a = _attrs(l.split(":", 1)[1])
            media.append({
                "type": a.get("TYPE", ""),
                "group": a.get("GROUP-ID"),
                "name": a.get("NAME", ""),
                "lang": a.get("LANGUAGE", ""),
                "default": a.get("DEFAULT") == "YES",
                "forced": a.get("FORCED") == "YES",
                "channels": a.get("CHANNELS", "").split("/")[0],
                "uri": urljoin(base, a["URI"]) if a.get("URI") else None,
            })
        elif l.startswith("#EXT-X-SESSION-KEY:"):
            a = _attrs(l.split(":", 1)[1])
            if a.get("METHOD", "NONE") not in ("NONE", "AES-128") or \
                    a.get("KEYFORMAT", "identity").lower().startswith(DRM_KEYFORMATS):
                drm = True
    return {"type": "master", "variants": variants, "media": media, "drm": drm}


def analyze_hls(item: dict) -> dict:
    text, final = fetch_text(item["url"], item["headers"])
    p = parse_hls(text, final)

    if p["type"] == "media":
        return {"role": "variant", "duration": p["duration"], "live": p["live"], "drm": p["drm"],
                "qualities": [{"label": "Single quality (as captured)", "uri": item["url"], "bandwidth": 0,
                               "height": 0, "audio": None, "subs": None}],
                "audio": [], "subs": [], "children": [],
                "warnings": ["Only one quality was found (no master playlist). Sound is not guaranteed."]}

    seen, qualities = set(), []
    for v in sorted(p["variants"], key=lambda v: (v["height"], v["bandwidth"]), reverse=True):
        key = (v["height"], v["bandwidth"], v["audio_group"])
        if key in seen:
            continue
        seen.add(key)
        v["label"] = quality_label(v)
        v["audio"], v["subs"] = v.pop("audio_group"), v.pop("subs_group")
        qualities.append(v)
    if not qualities:
        raise FetchError("master playlist lists no qualities")

    audio = [m for m in p["media"] if m["type"] == "AUDIO"]
    subs = [m for m in p["media"] if m["type"] == "SUBTITLES" and m["uri"]]
    for t in audio + subs:
        t["label"] = track_label(t)

    warnings = []
    best = qualities[0]
    group_audio = [a for a in audio if a["group"] == best["audio"] and a["uri"]]
    if best["codecs"] and not has_audio_codec(best["codecs"]) and not group_audio:
        warnings.append("This stream seems to have no audio track.")

    # Read the best quality's playlist for duration / live / DRM.
    duration, live, drm = 0.0, False, p["drm"]
    try:
        vtext, vfinal = fetch_text(best["uri"], item["headers"])
        vp = parse_hls(vtext, vfinal)
        if vp["type"] == "media":
            duration, live, drm = vp["duration"], vp["live"], drm or vp["drm"]
    except FetchError as e:
        warnings.append(f"Could not read quality playlist: {e}")

    children = [q["uri"] for q in qualities] + [v["uri"] for v in p["variants"]] + \
               [m["uri"] for m in p["media"] if m["uri"]]
    return {"role": "master", "qualities": qualities, "audio": audio, "subs": subs,
            "duration": duration, "live": live, "drm": drm, "children": children, "warnings": warnings}


# ---------------------------------------------------------------- DASH
_ISO_DUR = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?")


def _iso_seconds(s: str) -> float:
    m = _ISO_DUR.fullmatch(s or "")
    if not m:
        return 0.0
    d, h, mi, sec = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1]


def analyze_dash(item: dict) -> dict:
    text, final = fetch_text(item["url"], item["headers"])
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise FetchError("not a valid DASH manifest") from None
    if _tag(root) != "MPD":
        raise FetchError("not a DASH manifest")

    live = root.get("type") == "dynamic"
    duration = _iso_seconds(root.get("mediaPresentationDuration", ""))
    drm = any(_tag(e) == "ContentProtection" for e in root.iter())
    period = next((e for e in root if _tag(e) == "Period"), None)
    if period is None:
        raise FetchError("DASH manifest has no content")

    qualities, audio, subs = [], [], []
    for aset in (e for e in period if _tag(e) == "AdaptationSet"):
        reps = [e for e in aset if _tag(e) == "Representation"]
        mime = aset.get("mimeType") or (reps[0].get("mimeType") if reps else "") or ""
        ctype = aset.get("contentType") or mime.split("/")[0]
        role = next((r.get("value") for r in aset if _tag(r) == "Role"), "")
        lang = aset.get("lang", "")
        if ctype == "video":
            for r in reps:
                q = {"uri": r.get("id"), "width": int(r.get("width") or aset.get("width") or 0),
                     "height": int(r.get("height") or aset.get("height") or 0),
                     "bandwidth": int(r.get("bandwidth") or 0),
                     "codecs": r.get("codecs") or aset.get("codecs") or "", "fps": 0, "audio": None, "subs": None}
                fr = r.get("frameRate") or aset.get("frameRate") or ""
                try:
                    q["fps"] = eval_fraction(fr)
                except ValueError:
                    pass
                q["label"] = quality_label(q)
                qualities.append(q)
        elif ctype == "audio" and reps:
            best = max(reps, key=lambda r: int(r.get("bandwidth") or 0))
            ch = next((c.get("value") for c in list(best) + list(aset) if _tag(c) == "AudioChannelConfiguration"), "")
            t = {"uri": best.get("id"), "name": aset.get("label") or lang or f"Audio {len(audio) + 1}",
                 "lang": lang, "default": role == "main", "channels": ch or "", "group": None}
            t["label"] = track_label(t)
            audio.append(t)
        elif ctype == "text" or "vtt" in mime or "ttml" in mime:
            t = {"uri": reps[0].get("id") if reps else None, "name": aset.get("label") or lang,
                 "lang": lang, "default": False, "forced": role == "forced-subtitle", "group": None}
            t["label"] = track_label(t)
            subs.append(t)

    qualities.sort(key=lambda q: (q["height"], q["bandwidth"]), reverse=True)
    if not qualities:
        raise FetchError("DASH manifest has no video")
    if audio and not any(a["default"] for a in audio):
        audio[0]["default"] = True
    warnings = [] if audio else ["This stream seems to have no audio track."]
    return {"role": "master", "qualities": qualities, "audio": audio, "subs": subs, "duration": duration,
            "live": live, "drm": drm, "children": [], "warnings": warnings}


def eval_fraction(s: str) -> float:
    if not s:
        return 0.0
    if "/" in s:
        a, b = s.split("/", 1)
        return float(a) / float(b)
    return float(s)


# ---------------------------------------------------------------- entry point
def analyze(item: dict) -> dict:
    """Never raises: errors are returned as {'role': 'error', 'error': msg}."""
    try:
        if item["kind"] == "hls":
            return analyze_hls(item)
        if item["kind"] == "dash":
            return analyze_dash(item)
        return {"role": "file", "duration": 0, "live": False, "drm": False, "audio": [], "subs": [],
                "children": [], "warnings": [],
                "qualities": [{"label": "Original file", "uri": item["url"], "bandwidth": 0, "height": 0,
                               "audio": None, "subs": None}]}
    except FetchError as e:
        return {"role": "error", "error": str(e)}
    except Exception as e:  # malformed data from a site must never crash the app
        return {"role": "error", "error": f"could not read stream: {e}"}
