"""Scheduled export: every night (and "Back up now") the app's data goes into a dated .zip in a folder you choose
(default Documents\\Video Capture backups), the last 14 kept. Inside: the library (AniList / Trakt links, what was
watched on this PC), the watch log, Netflix history, intro times, settings, 4K job list - plus two spreadsheets
(watch_log.csv: every watch; anime_list.csv: your AniList list). Sign-in tokens and keys are never copied: a
backup can be shared or kept in the cloud without giving access to your accounts.
Restore = unzip into %LOCALAPPDATA%\\VideoCapture with the app closed."""

from __future__ import annotations

import csv
import io
import json
import os
import time
import zipfile
from pathlib import Path

FILES = ["library.json", "watch_log.jsonl", "find.json", "id_map.json", "netflix.json", "captures.json", "intros_local.json", "player.json",
         "settings.json", "upscale_jobs.json"]
NEVER = {"anilist_account.json", "trakt_account.json", "tmdb_account.json", "keys.json"}   # sign-ins / keys
KEEP = 14


def default_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Documents" / "Video Capture backups"


def _watch_csv(data_dir: Path) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["when", "kind", "title", "season", "episode", "source", "who"])
    try:
        lines = (data_dir / "watch_log.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    for e in sorted(rows, key=lambda e: e.get("t", 0)):
        w.writerow([time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("t", 0))), e.get("kind"), e.get("title"),
                    e.get("s") if e.get("s") is not None else "", e.get("e") if e.get("e") is not None else "",
                    e.get("source"), " + ".join(e.get("who") or [])])
    return out.getvalue()


def _anime_csv(data_dir: Path) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["title", "status", "progress", "episodes", "score", "anilist_id"])
    try:
        entries = json.loads((data_dir / "library.json").read_text(encoding="utf-8")).get("entries", {})
    except (OSError, ValueError):
        entries = {}
    for mid, e in sorted(entries.items(), key=lambda kv: ((kv[1].get("media") or {}).get("title") or {}).get(
            "english") or ""):
        m = e.get("media") or {}
        t = m.get("title") or {}
        w.writerow([t.get("english") or t.get("romaji") or t.get("native") or mid, e.get("status") or "",
                    e.get("progress") or 0, m.get("episodes") or "", e.get("score") or "", mid])
    return out.getvalue()


def make(data_dir: Path, dest: Path, now: float | None = None) -> Path:
    """Writes one backup zip; returns its path. Old ones beyond KEEP are removed (only this app's zips)."""
    data_dir, dest = Path(data_dir), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H%M", time.localtime(now or time.time()))
    path = dest / f"VideoCapture-backup-{stamp}.zip"
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            f = data_dir / name
            if f.is_file() and name not in NEVER:
                z.write(f, name)
        z.writestr("watch_log.csv", "﻿" + _watch_csv(data_dir))     # (BOM: Excel reads Hebrew right)
        z.writestr("anime_list.csv", "﻿" + _anime_csv(data_dir))
        z.writestr("README.txt", "Video Capture backup. To restore: close the app and unzip these files into "
                                 "%LOCALAPPDATA%\\VideoCapture (sign-ins are not in a backup: sign in again).\r\n")
    os.replace(tmp, path)
    prune(dest)
    return path


def prune(dest: Path, keep: int = KEEP):
    zips = sorted(Path(dest).glob("VideoCapture-backup-*.zip"))
    for z in zips[:-keep] if len(zips) > keep else []:
        try:
            z.unlink()
        except OSError:
            pass


def due(settings: dict, now: float | None = None) -> bool:
    """Once a day, from 03:00 on (or later that day if the PC was off)."""
    if not settings.get("backup_on", True):
        return False
    now = now or time.time()
    lt = time.localtime(now)
    last = settings.get("backup_last") or 0
    return lt.tm_hour >= 3 and time.strftime("%Y%m%d", time.localtime(last)) != time.strftime("%Y%m%d", lt)


def settings_card(dialog, settings: dict, data_dir: Path):
    """Settings → App: the Backups card; returns (card, save(settings))."""
    from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton
    from gui_dialogs import _card, _label
    card, lay = _card()
    lay.addWidget(_label("Backups", "sectionTitle"))
    on = QCheckBox("Back up the app's data every night (the last 14 are kept)")
    on.setChecked(settings.get("backup_on", True) is not False)
    lay.addWidget(on)
    row = QHBoxLayout()
    folder = QLineEdit(settings.get("backup_dir") or str(default_dir()))
    pick = QPushButton("Choose…")
    pick.clicked.connect(lambda: (lambda d: d and folder.setText(d))(
        QFileDialog.getExistingDirectory(dialog, "Backups folder", folder.text())))
    now_btn = QPushButton("Back up now")
    info = QLabel()
    info.setObjectName("muted")
    info.setWordWrap(True)

    def run_now():
        try:
            p = make(data_dir, Path(folder.text()))
            settings["backup_last"] = time.time()
            info.setText(f"Saved {p.name}")
        except OSError as e:
            info.setText(f"Couldn't back up: {e}")
    now_btn.clicked.connect(run_now)
    open_btn = QPushButton("Open folder")
    open_btn.clicked.connect(lambda: (Path(folder.text()).mkdir(parents=True, exist_ok=True),
                                      os.startfile(folder.text())))
    for w in (folder, pick, now_btn, open_btn):
        row.addWidget(w)
    lay.addLayout(row)
    lay.addWidget(_label("A dated .zip with your library, watch log (also as a spreadsheet), Netflix history, intro "
                         "times and settings. Sign-ins and keys are never in it.", "muted", True))
    last = settings.get("backup_last")
    info.setText(time.strftime("Last backup %d/%m/%Y %H:%M", time.localtime(last)) if last else "No backup yet")
    lay.addWidget(info)

    def save(s: dict):
        s["backup_on"] = on.isChecked()
        s["backup_dir"] = folder.text().strip() or str(default_dir())
    return card, save
