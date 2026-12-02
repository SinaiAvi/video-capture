"""App settings: defaults and the schedule rule (no window code)."""

import re
from datetime import datetime

DEFAULTS = {
    "speed_limit_mbps": 0.0,      # MB/s for all downloads together, 0 = unlimited
    "max_parallel": 2,
    "schedule_enabled": False,
    "schedule_from": "01:00",
    "schedule_to": "07:00",
    "organize": True,             # <series>/Season NN/<series> SxxEyy.mkv
    "minimize_to_tray": True,
    "notify": True,
    "theme": "dark",              # dark | light
    "netflix_sync": True,         # read every Netflix profile's history each night (through the browser extension)
    "netflix_hour": 4,            # ... at this hour (or later that day, if the PC was off then)
    "netflix_from": "2026-01-01", # history before this day isn't kept or read
    "netflix_push": "auto",       # Netflix watches -> AniList / Trakt: auto | review (ask first) | off
    "trakt_scrobble": True,       # the PC player tells Trakt live what is playing (not anime)
    "chrome_on_demand": True,     # start Chrome (in the background) for the extension's work, close it after
}
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def get(settings: dict, key: str):
    return settings.get(key, DEFAULTS[key])


def in_schedule(settings: dict, now: datetime | None = None) -> bool:
    """True if downloads may run now (always True when the schedule is off)."""
    if not get(settings, "schedule_enabled"):
        return True
    now = now or datetime.now()
    m = now.hour * 60 + now.minute

    def minutes(s):
        h, mi = s.split(":")
        return int(h) * 60 + int(mi)

    a, b = minutes(get(settings, "schedule_from")), minutes(get(settings, "schedule_to"))
    if a == b:
        return True
    return a <= m < b if a < b else (m >= a or m < b)  # the window may cross midnight
