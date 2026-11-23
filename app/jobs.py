"""Builds a download job (what to download, where to save it) from a captured video.

Used by the download popup and by the tests, so both follow exactly the same rules.
"""

from pathlib import Path

import naming
from config import get as setting


def audio_choices(info: dict, quality: dict) -> list[dict]:
    """Audio tracks that go with a given quality."""
    if quality.get("audio"):  # HLS: tracks of this quality's audio group
        return [a for a in info["audio"] if a["group"] == quality["audio"]]
    if info["role"] == "master" and info["audio"] and info["audio"][0].get("group") is None:
        return info["audio"]  # DASH: every audio set works with every video
    return []


def default_audio_index(tracks: list[dict]) -> int:
    return next((i for i, t in enumerate(tracks) if t.get("default")), 0)


def estimate(item: dict, quality: dict) -> int:
    """Expected file size in bytes (0 if unknown)."""
    dur = (item.get("info") or {}).get("duration") or 0
    if dur and quality.get("bandwidth"):
        return int(quality["bandwidth"] * dur / 8)
    return int(item.get("size") or 0)


def default_folder(settings: dict) -> str:
    return settings.get("folder") or str(Path.home() / "Downloads")


def output_path(item: dict, folder: str, organize: bool, name: str | None = None) -> Path:
    title, page = item.get("pageTitle") or "video", item.get("pageUrl", "")
    base = Path(folder.strip() or Path.home() / "Downloads")
    sub = naming.sub_folder(title, page)
    if organize and sub:
        base = base / sub
    name = name or naming.default_name(title, page)
    return base / (naming.safe_filename(Path(name).stem) + ".mkv")


def make_job(item: dict, settings: dict, quality_index: int = 0, audio_index: int | None = None,
             folder: str | None = None, organize: bool | None = None, name: str | None = None,
             start_now: bool = False, output: Path | None = None) -> dict:
    info = item["info"]
    q = info["qualities"][quality_index]
    tracks = audio_choices(info, q)
    audio = None
    if tracks:
        audio = tracks[default_audio_index(tracks) if audio_index is None else audio_index]
    title, page = item.get("pageTitle") or "video", item.get("pageUrl", "")
    if organize is None:
        organize = setting(settings, "organize")
    out = output or output_path(item, folder or default_folder(settings), organize, name)
    return {
        "quality": q,
        "audio": audio if audio and audio.get("uri") else None,  # None = audio is inside the video
        "subs": info["subs"],                                    # embed all subtitle tracks
        "output": str(out),
        "group": naming.group_label(title, page),
        "ignore_schedule": bool(start_now),
        "estimate": estimate(item, q),
    }
