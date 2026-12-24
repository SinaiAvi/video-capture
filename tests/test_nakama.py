"""One Piece from onepiece-nakama.com: its episode pages, the servers on them, a MEGA file downloaded + decrypted,
the download line, the library. No internet: a local server stands in for MEGA."""
import base64
import os
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from helpers import MEDIA, check, finish, fresh_dir

D = fresh_dir("nakama")
os.environ["VC_DATA_DIR"] = str(D / "data")

import nakama  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

# ---------------------------------------------------------------- the episode page (as the site has it, Dec 2026)
PAGE = """<main class="opv-single"><div data-opv-current
    data-id="20020"
    data-number="812"
    data-title="פרק 812" hidden></div><h1 class="opv-single__title">פרק 812</h1>
<button type="button" role="tab" aria-selected="true"
    data-src="https://mega.nz/embed/xtA2DZgK#H4AffB09LdbBa9ODhoDlqKxMhh5-x0sqeVwX2wkRwkU"
    data-dl="https://mega.nz/file/xtA2DZgK#H4AffB09LdbBa9ODhoDlqKxMhh5-x0sqeVwX2wkRwkU"
    data-label="MEGA 1">MEGA 1</button>
<button type="button" role="tab"
    data-src="https://mega.nz/embed/az5T2CLY#pgpcjx87QOXylGDLfIqyMfZ4_zA-FIoX0kgQ-IENh_s"
    data-dl="https://mega.nz/file/az5T2CLY#pgpcjx87QOXylGDLfIqyMfZ4_zA-FIoX0kgQ-IENh_s"
    data-label="MEGA 2">MEGA 2</button>
<button type="button" role="tab"
    data-src="https://drive.google.com/file/d/0ByLah3Gi_OQdeWdvbTcyZ3ZjVE0/preview"
    data-dl="https://drive.google.com/uc?export=download&#038;id=0ByLah3Gi_OQdeWdvbTcyZ3ZjVE0"
    data-label="Google Drive">Google Drive</button>
<a class="opv-player__dl-btn" data-opv-download href="https://mega.nz/file/xtA2DZgK#H4Af">הורדה</a>"""

s = nakama.parse_servers(PAGE, 812)
check("its three servers, Google Drive first (no per-PC allowance), then MEGA 1, 2",
      [(x["label"], x["kind"]) for x in s] == [("Google Drive", "gdrive"), ("MEGA 1", "mega"), ("MEGA 2", "mega")], s)
check("the Drive link's &#038; read as &", nakama.drive_id(s[0]["url"]) == "0ByLah3Gi_OQdeWdvbTcyZ3ZjVE0")
try:
    nakama.parse_servers(PAGE, 813)
    check("a page of another episode is refused", False)
except nakama.NotOut:
    check("a page of another episode is refused", True)
u = nakama.page_url(812)
check("episode page address from its number, and back",
      u == "https://onepiece-nakama.com/episode/%d7%a4%d7%a8%d7%a7-812/" and nakama.episode_of(u) == 812
      and nakama.episode_of("https://onepiece-nakama.com/episode/פרק-1170/") == 1170
      and nakama.episode_of("https://aniplus.co/episode/812") is None)
check("only One Piece (AniList 21) goes there", nakama.handles(21) and not nakama.handles(1) and not nakama.handles(None))
check("quality from the file name", nakama.quality_of("[Nakama] One Piece - 812 [1080p].mp4") == "1080p"
      and nakama.quality_of("[Nakama] One Piece - 1170.mp4") == "MP4")

# ---------------------------------------------------------------- choosing the best file of the servers
def _pick(files):
    """files: label -> (height, MB, error) as the servers' files really are; Drive listed first like the site."""
    old = (nakama.servers, nakama.drive_direct, nakama.mega_direct, nakama.video_height)
    nakama.servers = lambda n: [{"label": k, "url": k, "kind": "gdrive" if k == "Google Drive" else "mega"}
                                for k in files]

    def direct(url):
        h, mb, err = files[url]
        if err:
            raise nakama.DownloadError(err)
        return {"url": url, "size": mb * 1048576, "name": "x.mp4", "h": h}
    nakama.drive_direct = nakama.mega_direct = direct
    nakama.video_height = lambda d: d["h"]
    try:
        s, d, notes = nakama.pick(1)
        return s["label"], notes
    finally:
        nakama.servers, nakama.drive_direct, nakama.mega_direct, nakama.video_height = old


check("highest resolution wins (720p Drive vs 1080p MEGA)",
      _pick({"Google Drive": (720, 900, ""), "MEGA 1": (1080, 500, "")})[0] == "MEGA 1")
check("same resolution: the bigger file (episode 1155: MEGA 2 674 MB vs 399 MB)",
      _pick({"Google Drive": (1080, 399, ""), "MEGA 1": (1080, 399, ""), "MEGA 2": (1080, 674, "")})[0] == "MEGA 2")
check("the same file everywhere: Google Drive (no per-PC allowance)",
      _pick({"Google Drive": (1080, 1385, ""), "MEGA 1": (1080, 1385, ""), "MEGA 2": (1080, 1380, "")})[0]
      == "Google Drive")
lab, notes = _pick({"Google Drive": (0, 0, "the file is gone (404)"), "MEGA 1": (1080, 534, ""),
                    "MEGA 2": (1080, 317, "")})
check("a dead server is skipped, and the others are noted", lab == "MEGA 1" and len(notes) == 2, notes)

# ---------------------------------------------------------------- MEGA's key + decryption
raw = os.urandom(32)
link = "https://mega.nz/file/AbC-123_x#" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
handle, key, iv = nakama.mega_parts(link)
k = struct.unpack(">8I", raw)
check("MEGA link: handle, key (two halves XORed) and counter start",
      handle == "AbC-123_x" and key == struct.pack(">4I", k[0] ^ k[4], k[1] ^ k[5], k[2] ^ k[6], k[3] ^ k[7])
      and iv == struct.pack(">2I", k[4], k[5]) + b"\0" * 8)
plain = (MEDIA / "src.mp4").read_bytes()
secret = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor().update(plain)


class Mega(BaseHTTPRequestHandler):
    over = False

    def do_GET(self):
        if Mega.over:
            self.send_response(509)
            self.end_headers()
            return
        a, b = 0, len(secret) - 1
        rng = self.headers.get("Range")
        if rng:
            x, y = rng.split("=")[1].split("-")
            a, b = int(x), min(int(y or b), b)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(secret)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(b - a + 1))
        self.end_headers()
        self.wfile.write(secret[a:b + 1])

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Mega)
threading.Thread(target=srv.serve_forever, daemon=True).start()
local = f"http://127.0.0.1:{srv.server_address[1]}/dl/xyz"
nakama.mega_direct = lambda _link: {"url": local, "size": len(secret), "name": "[Nakama] One Piece - 812 [1080p].mp4",
                                    "key": key, "iv": iv}


class Manager:
    def __init__(self):
        self.items, self.settings, self.queued = [], {"folder": str(D / "videos"), "organize": True}, []

    def queue_download(self, item, job):
        item["job"], item["job_state"] = job, "queued"
        self.queued.append(item)
        return True


m = Manager()
item = nakama.add(m, 812, {"label": "MEGA 1", "url": link, "kind": "mega"}, nakama.mega_direct(link))
check("into the download line: וואן פיס S01E812.mkv (your videos folder), from MEGA 1",
      item and item["kind"] == "mega" and item["url"] == link and m.queued == [item]
      and item["job"]["output"] == str(D / "videos" / "וואן פיס" / "Season 01" / "וואן פיס S01E812.mkv"),
      item and item["job"]["output"])
check("the same episode again: not twice", nakama.add(m, 812, {"label": "MEGA 2", "url": link, "kind": "mega"},
                                                      nakama.mega_direct(link)) is None)

d = nakama.MegaDownload(item, item["job"])
report = d.run()
out = item["job"]["output"]
check("MEGA file downloaded in pieces, decrypted, checked", os.path.exists(out) and report.get("checks"), report)
import subprocess  # noqa: E402
from downloader import find_tool  # noqa: E402
probe = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                       capture_output=True, text=True)
check("…and it is the video (plays: has a length)", float(probe.stdout.strip() or 0) > 0.5, probe.stdout)

Mega.over = True
item2 = dict(item, id="x2", job=dict(item["job"], output=str(D / "again.mkv")))
try:
    nakama.MegaDownload(item2, item2["job"]).run()
    check("MEGA's allowance used up (HTTP 509): said plainly", False)
except nakama.DownloadError as e:
    check("MEGA's allowance used up (HTTP 509): said plainly", "allowance" in str(e), str(e))
    check("…as something to wait for, not a failure", isinstance(e, nakama.MegaLimit) and 3500 < nakama.mega_wait() <= 3600)

# the real download list: the episode waits, MEGA isn't asked meanwhile, and it goes on by itself
import time  # noqa: E402
import manager as mg  # noqa: E402


class Quiet:
    failed = []

    def notify(self, title, text="", bad=False):
        if bad:
            self.failed.append((title, text))

    def __getattr__(self, n):
        return lambda *a, **k: None


FILES = dict(data_file=D / "q_items.json", settings_file=D / "q_settings.json", keys_file=D / "q_keys.json")
mm = mg.Manager(port=9688, **FILES)
mm.listener = Quiet()
mm.settings.update(folder=str(D / "queue"), organize=True, schedule_enabled=False)


def until(cond, secs=60):
    end = time.time() + secs
    while time.time() < end and not cond():
        mm.poll()
        time.sleep(0.05)
    return cond()


asked = []
_md = nakama.mega_direct
nakama.mega_direct = lambda x: asked.append(x) or _md(x)
srvr = {"label": "MEGA 1", "url": link, "kind": "mega"}
nakama._mega_until = 0
wait1 = nakama.add(mm, 840, srvr, _md(link), start_now=True)
check("allowance used up: the download waits in the list and says until when",
      until(lambda: "allowance" in wait1["status"]) and wait1["job_state"] == "queued"
      and nakama.mega_until_text() in wait1["status"], wait1["status"])
wait2 = nakama.add(mm, 841, srvr, _md(link), start_now=True)
n = len(asked)
until(lambda: False, 5)
check("meanwhile MEGA is left alone, and nothing counts as failed",
      len(asked) == n == 1 and wait2["job_state"] == "queued" and not Quiet.failed, (len(asked), Quiet.failed))
mm._save()
again = mg.Manager(port=9689, **FILES)
again.start()
kept = [it["job_state"] for it in again.items]
check("the app restarted meanwhile: still waiting in the list, not paused", kept == ["queued", "queued"], kept)
_real = (nakama.servers, nakama.video_height)
nakama.servers = lambda n: [srvr]
nakama.video_height = lambda d: 1 / 0
s, d, _ = nakama.pick(842)
check("another episode meanwhile: chosen by name and size, nothing fetched", s is srvr and d["height"] == 1080)
nakama.servers, nakama.video_height = _real
Mega.over = False
nakama._mega_until = time.time() - 1          # the hour is over
check("the allowance is back: both go on by themselves and finish",
      until(lambda: wait1["job_state"] == wait2["job_state"] == "done", 120), (wait1["status"], wait2["status"]))
srv.shutdown()

# ---------------------------------------------------------------- a finished file another program holds for a moment
import http_engine  # noqa: E402
a, b = D / "a.mkv", D / "b.mkv"
a.write_bytes(b"x")
held = open(a, "rb")                          # Windows: can't be renamed while open
threading.Timer(1.2, held.close).start()
t0 = time.time()
http_engine.replace_busy(a, b, 10)
check("a file in use: waits for it instead of failing", b.exists() and not a.exists() and time.time() - t0 > 1)

# ---------------------------------------------------------------- the library: One Piece links go to the site
import library  # noqa: E402
lib = library.Library(D / "data")
got = []
lib.watch_link(21, 813, lambda url, msg: got.append(url))
check("Watch next / auto-download: One Piece's page on onepiece-nakama.com, at once (no aniplus read)",
      got == [nakama.page_url(813)] and lib.episode_url(21, 813) == nakama.page_url(813))
item["job_state"] = "done"
check("a finished download counts as One Piece episode 812", lib.downloaded([item]).get(21, {}).get(812) == out)
finish()
