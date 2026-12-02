"""Chrome on demand (browser.py): started for the extension's work, closed after - only a Chrome the app started,
only when no window of the user's is open. Fake Chrome (nothing is started or closed here); plus a real look-up
of chrome.exe and the profile with the extension on this PC."""
from helpers import check, finish

import browser

calls = []
pids = {"now": []}
browser.chrome_main_pids = lambda: list(pids["now"])


class FakePopen:
    def __init__(self, cmd, **k):
        calls.append(("start", cmd))
        pids["now"] = [111]


real_popen = browser.subprocess.Popen
browser.subprocess.Popen = FakePopen
real_run = browser.subprocess.run
browser.subprocess.run = lambda cmd, **k: calls.append(("kill", cmd))
browser.ours_running = lambda: False   # (no Chrome of an earlier app run, unless a test says so)
browser.chrome_exe = lambda: r"C:\Chrome\chrome.exe"
browser.extension_profile = lambda: "Profile 4"

k = browser.ChromeKeeper()
T = 1_000_000.0

print("--- start")
k.tick(False, 0, None, T)
check("no work: nothing started", not calls)
k.tick(True, T - 10, 0, T)
check("work, and the extension answers: nothing started", not calls)
k.tick(True, T - 200, None, T)
check("work, the extension silent: Chrome started in the background with the extension's profile",
      calls and calls[0][1][:2] == [r"C:\Chrome\chrome.exe", "--profile-directory=Profile 4"]
      and calls[0][1][-3:] == ["--start-minimized", "--new-window", browser.KEEPALIVE]
      and "--disable-backgrounding-occluded-windows" in calls[0][1],
      str(calls))
check("... noted as started by the app (it wasn't running)", k.started_at)
k.tick(True, T - 200, None, T + 30)
check("not started again right away", len(calls) == 1)

print("\n--- close")
k.tick(False, T + 60, 0, T + 100)
check("work done: not closed at once (3 min idle first)", len(calls) == 1)
k.tick(False, T + 60, 1, T + 100 + 200)
check("the user opened a window meanwhile: left open, and it's theirs now", len(calls) == 1 and not k.started_at)

calls.clear()
pids["now"] = []
k = browser.ChromeKeeper()
k.tick(True, 0, None, T)
k.tick(False, T + 10, 0, T + 20)
k.tick(False, T + 10, None, T + 300)
check("the extension hasn't said: waits", not any(c[0] == "kill" for c in calls))
k.tick(False, T + 10, 0, T + 400)
check("idle, no window of the user's: closed gracefully", ("kill", ["taskkill", "/PID", "111"]) in calls, str(calls))
k.tick(False, T + 10, 0, T + 410)
check("... not forced at once", not any("/F" in c[1] for c in calls if c[0] == "kill"))
k.tick(False, T + 10, 0, T + 430)
check("still there 20 s later, still unused: ended firmly", any("/F" in c[1] for c in calls if c[0] == "kill"),
      str(calls))

calls.clear()
pids["now"] = [999]          # the user's own Chrome is running
k = browser.ChromeKeeper()
k.tick(True, 0, None, T)
check("Chrome already running (the user's): only asked to load the profile - no window, not 'ours'",
      calls and calls[0][1][-1] == "--no-startup-window" and not k.started_at)
k.tick(False, T + 10, 0, T + 1000)
check("... and never closed", not any(c[0] == "kill" for c in calls), str(calls))

calls.clear()
pids["now"] = [555]
browser.ours_running = lambda: True    # the app was restarted; a Chrome it started earlier is still open
k = browser.ChromeKeeper()
k.tick(False, T + 10, 0, T + 1)
k.tick(False, T + 10, 0, T + 400)
check("after an app restart: the Chrome it started earlier is still its own - closed when idle",
      ("kill", ["taskkill", "/PID", "555"]) in calls, str(calls))
calls.clear()
browser.ours_running = lambda: False   # the user's own Chrome
k = browser.ChromeKeeper()
k.tick(False, T + 10, 0, T + 1)
k.tick(False, T + 10, 0, T + 400)
check("... a Chrome the user opened is never adopted", not calls, str(calls))

k = browser.ChromeKeeper(enabled=lambda: False)
calls.clear()
k.tick(True, 0, None, T)
check("switched off in Settings: nothing", not calls)

print("\n--- this PC")
browser.subprocess.run = real_run
browser.subprocess.Popen = real_popen
import importlib  # noqa: E402
real = importlib.reload(browser)
exe, prof = real.chrome_exe(), real.extension_profile()
check("chrome.exe found", bool(exe), str(exe))
check("the profile with the Video Capture extension found", bool(prof), str(prof))
print("  (Chrome running now:", bool(real.chrome_main_pids()), ")")
finish()
