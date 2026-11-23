"""Checks the BUILT program (dist\\Video Capture\\VideoCapture.exe), not the source:
starts it off-screen in self-test mode with a temporary data folder and test port, and lets it
capture -> download -> merge -> verify a test stream with its bundled ffmpeg.   (python build.py first)"""
import json
import os
import subprocess
from pathlib import Path

from helpers import Site, TESTS, check, ensure_media, finish, fresh_dir

EXE = TESTS.parent / "dist" / "Video Capture" / "VideoCapture.exe"
ensure_media()
if not EXE.exists():
    check("built program exists (run: python build.py)", False, str(EXE))
    finish()

work = fresh_dir("exe")
shots = work / "shots"
shots.mkdir()
site = Site(8805, rate=4 * 1048576)
env = dict(os.environ, VC_DATA_DIR=str(work / "data"), VC_PORT="9711", QT_QPA_PLATFORM="offscreen",
           QT_QPA_FONTDIR=r"C:\Windows\Fonts", VC_NO_TRAY="1")  # off-screen mode needs the font folder
(work / "data").mkdir()
(work / "data" / "settings.json").write_text(json.dumps({"notify": False, "folder": str(work / "out")}))
report = work / "report.json"
code = subprocess.run([str(EXE), "--self-test", str(report), site.base + "/sep/master.m3u8", "--shots", str(shots)],
                      env=env, timeout=300).returncode
r = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {"ok": False, "error": "no report"}
site.close()

check("program ran its self-test", r.get("ok"), (r.get("error") or "")[-300:])
check("runs as the built program", r.get("frozen") is True)
check("uses its own bundled ffmpeg", str(EXE.parent / "ffmpeg") in (r.get("ffmpeg") or ""), r.get("ffmpeg_version"))
check("uses its own bundled ffprobe", str(EXE.parent / "ffmpeg") in (r.get("ffprobe") or ""))
check("data folder is writable", r.get("data_dir_writable") is True, r.get("data_dir"))
check("receives captures", "Listening" in (r.get("server") or ""), r.get("server"))
check("download popup opened", r.get("popup_opened") is True)
res = r.get("result") or {}
checks = " | ".join(res.get("checks", [])) if isinstance(res, dict) else str(res)
check("download finished & verified (video + audio + subtitles, full length)",
      r.get("download_state") == "done" and "subtitles: 1" in checks and "length: 90.0s" in checks, checks)
check("saved into series/season folder", "Self Test" in (r.get("output") or "") and "Season 01" in (r.get("output") or ""),
      r.get("output"))
check("screenshots taken", len(list(shots.glob("*.png"))) >= 3, ", ".join(p.name for p in shots.glob("*.png")))
finish()
