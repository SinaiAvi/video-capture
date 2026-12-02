"""Scheduled export: the zip has the data files and the two spreadsheets, never the sign-ins / keys; the last 14
kept; once a day from 03:00."""
import json
import shutil
import time
import zipfile

from helpers import WORK, check, finish

import backup

DATA, DEST = WORK / "backup_data", WORK / "backup_dest"
for d in (DATA, DEST):
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
(DATA / "library.json").write_text(json.dumps({"entries": {"1": {"status": "CURRENT", "progress": 3, "media": {
    "title": {"english": "Frieren"}, "episodes": 28}}}}), encoding="utf-8")
(DATA / "watch_log.jsonl").write_text(json.dumps({"t": 1790000000, "kind": "show", "title": "וונסדיי", "s": 1, "e": 2,
                                                  "source": "Netflix", "who": ["אבי", "דנה"]}, ensure_ascii=False)
                                      + "\n", encoding="utf-8")
for secret in ("anilist_account.json", "trakt_account.json", "keys.json"):
    (DATA / secret).write_text('{"access_token": "SECRET"}', encoding="utf-8")
(DATA / "settings.json").write_text("{}", encoding="utf-8")

p = backup.make(DATA, DEST)
z = zipfile.ZipFile(p)
names = set(z.namelist())
print(" ", sorted(names))
check("data files in it", {"library.json", "watch_log.jsonl", "settings.json"} <= names)
check("sign-ins and keys never", not names & backup.NEVER and b"SECRET" not in b"".join(z.read(n) for n in names))
wcsv = z.read("watch_log.csv").decode("utf-8-sig")
check("watch log spreadsheet (Hebrew kept, who joined)", "וונסדיי" in wcsv and "אבי + דנה" in wcsv, wcsv)
check("anime list spreadsheet", "Frieren,CURRENT,3,28" in z.read("anime_list.csv").decode("utf-8-sig"))
z.close()

for k in range(16):
    (DEST / f"VideoCapture-backup-2026-01-{k + 1:02d}_0300.zip").write_bytes(b"old")
backup.prune(DEST)
left = sorted(x.name for x in DEST.glob("VideoCapture-backup-*.zip"))
check("the last 14 kept (the newest included)", len(left) == 14 and p.name in left, str(left[-3:]))

day = time.mktime((2026, 12, 3, 2, 0, 0, 0, 0, -1))
check("before 03:00: not yet", not backup.due({}, day))
check("03:00 on: due", backup.due({}, day + 3600 * 2))
check("done today: not again", not backup.due({"backup_last": day + 3600 * 2}, day + 3600 * 5))
check("switched off: never", not backup.due({"backup_on": False}, day + 3600 * 5))
finish()
