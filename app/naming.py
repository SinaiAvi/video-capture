"""Turns a page title into series / season / episode, clean file names and folders.

"תלתן שחור עונה 2 פרק 8 – AniPlus"  ->  series "תלתן שחור", season 2, episode 8
    file:   תלתן שחור S02E08.mkv
    folder: <base>/תלתן שחור/Season 02/
"""

import re
from pathlib import Path
from urllib.parse import urlparse

INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

SEASON_PATTERNS = [r"עונה\s*(\d{1,2})", r"\bseason\s*(\d{1,2})", r"\bS(\d{1,2})\s*E\d{1,4}\b",
                   r"\b(\d{1,2})(?:st|nd|rd|th)\s+season\b"]
EPISODE_PATTERNS = [r"פרק\s*(\d{1,4})", r"\bepisode\s*(\d{1,4})", r"\bS\d{1,2}\s*E(\d{1,4})\b",
                    r"\bep\.?\s*(\d{1,4})\b", r"\bE(\d{1,4})\b"]
SEPARATORS = re.compile(r"\s+[–—|·-]\s+")


# Optional exact numbers for a page (set by the app's Library): exact(page_url) -> {"season", "episode"} or None.
# aniplus says "season 4 part 2 episode 2"; AniList knows part 1 had 12 episodes -> S04E14 (the usual numbering,
# the same one TV databases, subtitle sites and other players use).
EXACT = None


def safe_filename(name: str) -> str:
    # Hebrew abbreviations: ד"ר -> ד״ר (gershayim; '"' isn't allowed in Windows file names)
    name = re.sub(r'(?<=[֐-׿])"(?=[֐-׿])', "״", name)
    name = INVALID_CHARS.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ")
    if name.upper() in RESERVED:
        name = "_" + name
    return name[:150] or "video"


def strip_site(title: str, page_url: str = "") -> str:
    """Drop a trailing ' – SiteName' when SiteName matches the page's domain."""
    parts = SEPARATORS.split(title.strip())
    host = urlparse(page_url).netloc.lower().replace("www.", "")
    host_word = re.sub(r"[^a-z0-9]", "", host.split(".")[0]) if host else ""
    while len(parts) > 1:
        last = re.sub(r"[^a-z0-9]", "", parts[-1].lower())
        if last and host_word and (last in host_word or host_word in last):
            parts.pop()
        else:
            break
    return " - ".join(parts).strip()


ORDINALS = {  # "העונה הרביעית" / "Fourth Season" = season 4
    "ראשונה": 1, "שנייה": 2, "שניה": 2, "שלישית": 3, "רביעית": 4, "חמישית": 5, "שישית": 6, "שביעית": 7,
    "שמינית": 8, "תשיעית": 9, "עשירית": 10,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10,
}
_ORD = "|".join(sorted(ORDINALS, key=len, reverse=True))
ORDINAL_PATTERNS = [rf"(?:ה)?עונה\s+ה?({_ORD})", rf"\b({_ORD})\s+season\b", rf"\bseason\s+({_ORD})\b"]


def _first(patterns, text):
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            return int(m.group(1)), m
    if patterns is SEASON_PATTERNS:
        for p in ORDINAL_PATTERNS:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                return ORDINALS[m.group(1).lower()], m
    return None, None


def parse_title(title: str, page_url: str = "") -> dict:
    """{'title': clean title, 'series': str|None, 'season': int|None, 'episode': int|None}"""
    clean = strip_site(title or "", page_url)
    episode, em = _first(EPISODE_PATTERNS, clean)
    season, sm = _first(SEASON_PATTERNS, clean)
    series = None
    if episode is not None:
        # The series name comes before the season/episode markers ("Frieren S01E12 - Watch online");
        # if the title starts with a marker, use what remains after removing them.
        start = min(m.start() for m in (sm, em) if m)
        series = clean[:start]
        if not series.strip(" -–—|·:,."):
            series = clean
            for m in (sm, em):
                if m:
                    series = series.replace(m.group(0), " ")
        series = re.sub(r"\s+", " ", series).strip(" -–—|·:,.")
        series = series or None
        season = season or 1
        if EXACT and page_url:
            try:
                ex = EXACT(page_url)
            except Exception:  # never let a lookup break naming
                ex = None
            if ex:
                season, episode = ex["season"], ex["episode"]
    return {"title": clean or "video", "series": series, "season": season, "episode": episode}


def default_name(title: str, page_url: str = "") -> str:
    """File name (no folder) for a page title."""
    p = parse_title(title, page_url)
    if p["series"] and p["episode"] is not None:
        return safe_filename(f"{p['series']} S{p['season']:02d}E{p['episode']:02d}") + ".mkv"
    return safe_filename(p["title"]) + ".mkv"


def sub_folder(title: str, page_url: str = "") -> Path | None:
    """<series>/Season NN for episodes, None for anything else."""
    p = parse_title(title, page_url)
    if p["series"] and p["episode"] is not None:
        return Path(safe_filename(p["series"])) / f"Season {p['season']:02d}"
    return None


def group_label(title: str, page_url: str = "") -> str:
    """Label of the group a download is listed under in the app."""
    p = parse_title(title, page_url)
    if p["series"] and p["episode"] is not None:
        return f"{p['series']} · Season {p['season']}"
    return "Other videos"
