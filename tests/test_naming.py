"""Fast unit tests: title parsing / file names, key matching, schedule rule, header scrubbing."""
from datetime import datetime

from helpers import check, finish

import naming
from config import in_schedule
from manager import key_info, scrub_headers

print("titles -> file names / folders")
cases = [
    ("תלתן שחור עונה 2 פרק 8 – AniPlus", "https://aniplus.co/episode/1", "תלתן שחור S02E08.mkv", "תלתן שחור\\Season 02"),
    ("האביר הכבד המגורש שולט במשחק פרק 21 – AniPlus", "https://aniplus.co/x",
     "האביר הכבד המגורש שולט במשחק S01E21.mkv", "האביר הכבד המגורש שולט במשחק\\Season 01"),
    ("Black Clover Season 2 Episode 8 | Crunchyroll", "https://www.crunchyroll.com/x", "Black Clover S02E08.mkv",
     "Black Clover\\Season 02"),
    ("Frieren S01E12 - Watch online", "https://site.tv/x", "Frieren S01E12.mkv", "Frieren\\Season 01"),
    ("Episode 5 - Naruto", "https://x.com", "Naruto S01E05.mkv", "Naruto\\Season 01"),
    ("My holiday video", "https://youtube.com/x", "My holiday video.mkv", "None"),
    ('bad:name*?"<>|', "https://x.com", "bad name.mkv", "None"),
    ("ריי:זירו - להתחיל מחדש בעולם אחר: העונה הרביעית פרק 12 – AniPlus", "https://aniplus.co/e",
     "ריי זירו - להתחיל מחדש בעולם אחר S04E12.mkv", "ריי זירו - להתחיל מחדש בעולם אחר\\Season 04"),
    ("Attack on Titan Final Season Part 2 Episode 3", "https://x.com", "Attack on Titan Final Season Part 2 S01E03.mkv",
     "Attack on Titan Final Season Part 2\\Season 01"),
    ("Mushoku Tensei Second Season Episode 4", "https://x.com", "Mushoku Tensei S02E04.mkv",
     "Mushoku Tensei\\Season 02"),
]
for title, page, name, folder in cases:
    got_name, got_folder = naming.default_name(title, page), str(naming.sub_folder(title, page))
    check(f"{title[:40]}", got_name == name and got_folder == folder, f"{got_name} | {got_folder}")

print("key matching")
keys = [{"url": "https://cdn.x/api/key/free/166353ad8f4d635e/5bb0b4016e022101", "keyHex": "aa" * 16,
         "headers": {}, "time": 2},
        {"url": "https://cdn.x/api/key/free/99999999aaaa/77777777bbbb", "keyHex": "bb" * 16, "headers": {}, "time": 3}]
check("player link with /free/ matches playlist link",
      key_info(keys, "https://cdn.x/api/key/166353ad8f4d635e/5bb0b4016e022101")["keyHex"] == "aa" * 16)
check("unrelated video gets no key", key_info(keys, "https://cdn.x/api/key/cccccccccccc/dddddddddddd")["keyHex"] is None)
check("other server gets no key", key_info(keys, "https://other.y/api/key/free/166353ad8f4d635e/5bb0b4016e022101")
      ["keyHex"] is None)

print("schedule")
s = {"schedule_enabled": True, "schedule_from": "23:00", "schedule_to": "06:00"}
check("window across midnight: 01:30 inside", in_schedule(s, datetime(2026, 1, 1, 1, 30)))
check("window across midnight: 12:00 outside", not in_schedule(s, datetime(2026, 1, 1, 12, 0)))
check("schedule off: always allowed", in_schedule({"schedule_enabled": False}, datetime(2026, 1, 1, 12, 0)))

print("privacy")
h = scrub_headers({"Cookie": "a=1", "Authorization": "Bearer x", "X-Playback-Token": "t", "Referer": "https://r/",
                   "User-Agent": "UA"})
check("cookies/tokens removed, others kept", h["Cookie"] == h["Authorization"] == h["X-Playback-Token"] ==
      "(removed after download)" and h["Referer"] == "https://r/" and h["User-Agent"] == "UA")
finish()
