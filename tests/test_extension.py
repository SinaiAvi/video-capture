"""The real browser extension, in an invisible (headless) Edge with a throw-away profile.

1. capture filter: a video file and an HLS master are captured; a segment, a tiny clip and an image are not
2. app started AFTER the page loaded: the master playlist and key still arrive (resend)
3. key bytes taken from a player inside an iframe; the download never asks the key server
"""
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request

from helpers import MEDIA, Site, TESTS, check, drive, ensure_media, finish, fresh_dir, new_manager

import jobs

ensure_media()
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
APP_PORT, CDP = 9703, 9343
if not (MEDIA / "tiny.mp4").exists():
    (MEDIA / "tiny.mp4").write_bytes(b"\0" * 5000)
    (MEDIA / "thumb.jpg").write_bytes(b"\0" * 900000)

ext = fresh_dir("ext")
shutil.copytree(TESTS.parent / "extension", ext, dirs_exist_ok=True)
bg = ext / "background.js"
bg.write_text(bg.read_text(encoding="utf-8").replace("127.0.0.1:9614", f"127.0.0.1:{APP_PORT}"), encoding="utf-8")

FILTER_PAGE = b"""<html><head><title>Filter Page</title></head><body>
<video src="/src.mp4" autoplay muted></video>
<script>fetch('/enc/master.m3u8'); fetch('/enc/hi_000.ts'); fetch('/tiny.mp4'); fetch('/thumb.jpg');</script>
</body></html>"""
TOP = b"""<html><head><title>Strict Site Episode 21</title></head><body>
<iframe src="http://127.0.0.1:8803/player"></iframe></body></html>"""
PLAYER = b"""<html><body><script>
function xhr(url, type, auth, cb) { const x = new XMLHttpRequest(); x.open('GET', url); x.responseType = type;
  if (auth) x.setRequestHeader('Authorization', 'Bearer player-secret'); x.onload = () => cb(x.response); x.send(); }
xhr('/enc/master.m3u8', 'text', false, () =>
  xhr('/enc/hi.m3u8', 'text', false, (pl) => xhr(/URI="([^"]+)"/.exec(pl)[1], 'arraybuffer', true, () => {})));
</script></body></html>"""
site = Site(8803, key_auth=True, pages={"/filter": FILTER_PAGE, "/strict": TOP, "/player": PLAYER})


def kill_leftovers(marker: str = "vc-test-edge-"):
    """Headless Edge helpers of earlier (crashed) runs keep the extension's ports busy - 60 of them made every
    capture check fail once. Only this test's own processes (profile folder vc-test-edge-*) are stopped."""
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                    f"Where-Object {{ $_.CommandLine -like '*{marker}*' }} | "
                    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                   capture_output=True, timeout=60)


kill_leftovers()


def browser():
    profile = tempfile.mkdtemp(prefix="vc-test-edge-")
    p = subprocess.Popen([EDGE, "--headless=new", f"--user-data-dir={profile}", f"--load-extension={ext}",
                          f"--disable-extensions-except={ext}", "--no-first-run", f"--remote-debugging-port={CDP}",
                          "--autoplay-policy=no-user-gesture-required", "about:blank"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(5)  # extension service worker starts
    return p, profile


def open_tab(url):
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{CDP}/json/new?{url}", method="PUT")).read()


def close(p, profile):
    # the whole tree: killing only the main process leaves Edge's renderer/GPU/utility helpers running
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    p.kill()
    kill_leftovers(os.path.basename(profile))   # helpers that outlive the tree (headless Edge detaches some)
    time.sleep(1)
    shutil.rmtree(profile, ignore_errors=True)


print("1) capture filter")
m, rec, _ = new_manager("ext_filter", APP_PORT)
p, prof = browser()
open_tab("http://localhost:8803/filter")
drive(m, lambda: len([x for x in m.items if x.get("info")]) >= 2, 25)
time.sleep(3)
m.poll()
urls = sorted(x["url"].split("8803")[1] for x in m.items)
check("video file and master captured", "/src.mp4" in urls and "/enc/master.m3u8" in urls, str(urls))
check("segment, tiny clip, image ignored", not any(u in urls for u in ("/enc/hi_000.ts", "/tiny.mp4", "/thumb.jpg")))
check("page title recorded", all(x.get("pageTitle") == "Filter Page" for x in m.items))
close(p, prof)
m.close()

print("2+3) app starts after the page loaded; key from the player in an iframe")
p, prof = browser()
open_tab("http://localhost:8803/strict")
time.sleep(4)  # the page and its player load while the app is NOT running
m, rec, work = new_manager("ext_strict", APP_PORT)
drive(m, lambda: rec.asked and m.keys, 45)
check("master arrived although the app started later", bool(rec.asked))
check("key bytes captured from the player", any(k.get("keyHex") == (MEDIA / "enc" / "k.key").read_bytes().hex()
                                                for k in m.keys))
key_requests_before = len(site.stats["key_requests"])
if rec.asked:
    item = rec.asked[0][0]
    m.queue_download(item, jobs.make_job(item, m.settings))
    drive(m, lambda: item.get("job_state") in ("done", "failed"), 120)
    check("download finished & verified", item.get("job_state") == "done", item.get("status"))
    check("the app never asked the key server", len(site.stats["key_requests"]) == key_requests_before,
          f"key server requests: {site.stats['key_requests']}")
close(p, prof)
m.close()
site.close()
finish()
