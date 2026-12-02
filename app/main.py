"""Video Capture - start the app:  python main.py   (or VideoCapture.exe)

Hidden test mode (used to verify the built .exe without clicking anything):
    VideoCapture.exe --self-test <report.json> [<test stream url>] [--shots <folder>]
"""

import ctypes
import faulthandler
import json
import sys
import time
from pathlib import Path

import logs
from paths import DATA_DIR, FROZEN, PROGRAM_DIR, prepare_data_dir


def self_test(argv: list[str]):
    """Checks the installed program: ffmpeg found, data folder writable, and (with a URL)
    a full capture -> download -> merge -> verify through the real app logic."""
    from PySide6.QtWidgets import QApplication
    report_path = Path(argv[argv.index("--self-test") + 1])
    url = next((a for a in argv[argv.index("--self-test") + 2:] if a.startswith("http")), None)
    shots = Path(argv[argv.index("--shots") + 1]) if "--shots" in argv else None
    r = {"frozen": FROZEN, "program_dir": str(PROGRAM_DIR), "data_dir": str(DATA_DIR)}
    try:
        import subprocess
        from downloader import find_tool
        for tool in ("ffmpeg", "ffprobe"):
            path = find_tool(tool)
            r[tool] = path
            r[tool + "_version"] = subprocess.run([path, "-version"], capture_output=True, text=True,
                                                  creationflags=0x08000000).stdout.split("\n")[0] if path else None
        probe = DATA_DIR / "write_test.tmp"
        probe.write_text("ok")
        probe.unlink()
        r["data_dir_writable"] = True
        app = QApplication.instance() or QApplication(sys.argv)
        import gui
        import jobs
        import urllib.request
        w = gui.MainWindow()
        w.show()
        r["server"] = w.m.server_status
        if url:
            item = {"url": url, "kind": "hls", "size": 0, "pageUrl": "https://selftest.example/ep1",
                    "pageTitle": "Self Test עונה 1 פרק 1 – Example", "time": time.time() * 1000, "headers": {}}
            from capture_server import PORT
            urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{PORT}/capture", data=json.dumps(item).encode(),
                headers={"Origin": "chrome-extension://selftest", "Content-Type": "application/json"})).read()
            t0 = time.time()
            while time.time() - t0 < 30 and not w.open_dialogs():
                app.processEvents()
                time.sleep(0.05)
            r["popup_opened"] = bool(w.open_dialogs())
            if shots and w.open_dialogs():
                w.open_dialogs()[0].grab().save(str(shots / "exe_popup.png"))
            if w.open_dialogs():
                w.open_dialogs()[0]._download()
            it = next((x for x in w.m.items if x["url"] == url), None)
            w.show_page("downloads")
            t0 = time.time()
            grabbed = False
            while time.time() - t0 < 180 and it and it.get("job_state") not in ("done", "failed"):
                app.processEvents()
                if shots and not grabbed and (it.get("progress") or {}).get("done", 0) > 5_000_000:
                    w.grab().save(str(shots / "exe_downloads.png"))
                    grabbed = True
                time.sleep(0.05)
            r["download_state"] = it.get("job_state") if it else None
            r["result"] = (it or {}).get("result") or (it or {}).get("error")
            r["output"] = (it or {}).get("job", {}).get("output")
        if shots:
            for page in ("finished", "captured"):
                w.show_page(page)
                app.processEvents()
                w.grab().save(str(shots / f"exe_{page}.png"))
        w.close()
        r["ok"] = True
    except Exception as e:  # report instead of crashing
        import traceback
        r["ok"] = False
        r["error"] = traceback.format_exc()
    report_path.write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")


def _hand_over_link(argv: list[str]) -> bool:
    """Windows opened animetracker://anilist-auth#access_token=... with this program (AniList sign-in).
    If the app is already running, give it the link and exit. Returns True when handed over."""
    link = next((a for a in argv[1:] if a.startswith("animetracker://")), None)
    if not link:
        return False
    import urllib.request
    from capture_server import PORT
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{PORT}/anilist-auth", data=json.dumps({"url": link}).encode(),
            headers={"Content-Type": "application/json"}), timeout=5).read()
        return True
    except OSError as e:
        try:
            prepare_data_dir()
            logs.setup(DATA_DIR / "logs")
            logs.log.info("sign-in link: app not reachable (%s) - starting it", e)
        except Exception:
            pass
        return False  # not running: this process starts the app and signs in itself


def _already_running() -> bool:
    """Another copy is running (it owns the extension's port): ask it to show its window and exit.
    Two copies would each save library.json and undo each other's changes."""
    import urllib.request
    from capture_server import PORT
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{PORT}/show", data=b"{}", headers={"Content-Type": "application/json"}),
            timeout=3).read()
        return True
    except OSError:
        return False


def _port_open() -> bool:
    import socket
    from capture_server import PORT
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=2):
            return True
    except OSError:
        return False


def main():
    wake = "--wake" in sys.argv   # the Task Scheduler woke the PC for the night downloads (disk_care.py)
    if wake and _port_open():
        return                    # the app is running: it carries on by itself, no window
    if _hand_over_link(sys.argv):
        return
    if "--self-test" not in sys.argv and not wake and _already_running():
        return
    prepare_data_dir()
    logs.setup(DATA_DIR / "logs")
    # a hard crash (inside Qt / a DLL) leaves nothing in the normal log: Python then writes every thread's
    # stack to logs\crash.log (2026-12-02: a Qt6Core access violation with no clue where)
    global _crash_file
    _crash_file = open(DATA_DIR / "logs" / "crash.log", "a", encoding="utf-8")
    _crash_file.write(f"\n=== start {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    _crash_file.flush()
    faulthandler.enable(_crash_file, all_threads=True)
    logs.log.info("program: %s (frozen=%s), data: %s", PROGRAM_DIR, FROZEN, DATA_DIR)
    try:  # own taskbar icon/group instead of "python.exe"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VideoCapture.App")
    except (AttributeError, OSError):
        pass
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    app.setApplicationName("Video Capture")
    app.setFont(QFont("Segoe UI", 10))
    app.setStyle("Fusion")
    import theme
    app.setWindowIcon(theme.app_icon())
    import window_fit
    window_fit.install(app)   # every window <= 3/4 of the screen, resizable, with a maximize button
    if "--self-test" in sys.argv:
        self_test(sys.argv)
        return
    from gui import MainWindow  # after QApplication exists
    w = MainWindow()
    if not wake:
        w.show()                  # (woken at night: start quietly in the tray)
    link = next((a for a in sys.argv[1:] if a.startswith("animetracker://")), None)
    if link:  # started by the AniList sign-in link while the app was closed
        import anilist
        token = anilist.token_from_redirect(link)
        if token:
            w.show_page("library")
            w.lib.sign_in_with_token(token)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
