"""Run every test:   python tests\\run_all.py      (about 4-5 minutes)

Uses its own ports and the folder tests/_work - your real list, settings and videos are not touched.
Needs ffmpeg and Microsoft Edge (for the browser-extension test).
"""
import subprocess
import sys
import time
from pathlib import Path

here = Path(__file__).parent
TESTS = ["test_naming.py", "test_engine.py", "test_manager.py", "test_extension.py", "test_gui.py", "test_library.py", "test_franchise.py", "test_trakt.py", "test_local.py", "test_player.py", "test_player_extras.py", "test_upscale.py", "test_show.py", "test_home.py", "test_stats.py", "test_servers.py", "test_auto.py", "test_disk.py", "test_phone.py", "test_windows.py", "test_smooth.py",
         "test_trakt_pc.py", "test_order.py", "test_browser.py", "test_netflix.py", "test_netflix_sync.py",
         "test_netflix_review.py", "test_intro_detect.py", "test_tray.py", "test_watch_log.py", "test_dups.py",
         "test_backup.py", "test_id_map.py", "test_where.py", "test_subs_time.py",
         "test_awake.py", "test_vlc_replay.py", "test_find.py", "test_clean.py", "test_torrents.py"]
if (here.parent / "dist" / "Video Capture" / "VideoCapture.exe").exists():
    TESTS.append("test_exe.py")  # the built program (after: python build.py)
results = []
for t in TESTS:
    print(f"\n=== {t} ===", flush=True)
    t0 = time.time()
    code = subprocess.call([sys.executable, "-X", "utf8", str(here / t)], cwd=here)
    results.append((t, code == 0, time.time() - t0))
print("\n=== summary ===")
for t, ok, s in results:
    print(f"  {'PASS' if ok else 'FAIL'}  {t:22} {s:5.0f}s")
sys.exit(0 if all(ok for _, ok, _ in results) else 1)
