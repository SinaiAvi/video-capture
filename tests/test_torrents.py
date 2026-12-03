"""Torrents: only titles that are free to share get through, the right file of each, the download line. No internet."""
import hashlib
import os
import shutil

from helpers import WORK, check, finish

import torrents as t
from find import FindError

DIR = WORK / "torrents"
shutil.rmtree(DIR, ignore_errors=True)
DIR.mkdir(parents=True)


def enc(v):
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode()
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(map(enc, v)) + b"e"
    return b"d" + b"".join(enc(k) + enc(v[k]) for k in sorted(v)) + b"e"


info = {"name": "Film", "piece length": 1, "pieces": "x", "files": [
    {"length": 900, "path": ["Film.avi"]}, {"length": 500, "path": ["Film.mp4"]},
    {"length": 50, "path": ["Film_512kb.mp4"]}, {"length": 5, "path": ["art", "cover.jpg"]}]}
DATA = enc({"announce": "http://x", "info": info})
HASH = hashlib.sha1(enc(info)).hexdigest()
h, files = t.read_torrent(DATA)
check("the .torrent file: hash and files", h == HASH and files[3] == {"index": 4, "path": "art/cover.jpg", "size": 5})
check("one video per film: the mp4, the biggest", [f["index"] for f in t.pick_videos(files)] == [2])
check("a magnet's hash, both ways of writing it", t.magnet_hash("magnet:?xt=urn:btih:" + HASH.upper()) == HASH and
      t.magnet_hash("magnet:?xt=urn:btih:" + __import__("base64").b32encode(bytes.fromhex(HASH)).decode()) == HASH)

GOOD = {"title": "Film", "year": "1950", "mediatype": "movies", "collection": ["feature_films", "fav-x"],
        "licenseurl": "http://creativecommons.org/publicdomain/mark/1.0/"}
meta, found, down = dict(GOOD), [{"identifier": "film1950"}], [False]


def get(url, headers=None):
    if "advancedsearch" in url:
        return {"error": "x"} if down[0] else {"response": {"docs": found}}
    return {"metadata": meta, "files": [{"name": "film1950_archive.torrent"}]}


def ask(link="magnet:?dn=Free.Film&xt=urn:btih:" + HASH, data=DATA):
    try:
        return t.resolve(link, get, lambda url: data)
    except (t.Refused, FindError) as e:
        return type(e).__name__


r = ask()
check("a public-domain film by its magnet", isinstance(r, dict) and r["title"] == "Film (1950)" and len(r["files"]) == 1, str(r))
check("... and by its page", isinstance(ask("https://archive.org/details/film1950"), dict))
for why, change in (("no license", {"licenseurl": None}), ("too new to be public domain", {"year": "2019"}),
                    ("no year", {"year": None}), ("a user's upload", {"collection": ["opensource_movies"]})):
    meta = {**GOOD, **change}
    check("refused: " + why, ask() == "Refused" and ask("https://archive.org/details/film1950") == "Refused")
meta = dict(GOOD)
check("refused: a torrent that isn't the magnet's", ask(data=enc({"info": {**info, "name": "Other"}})) == "Refused")
found = []
check("refused: a hash nobody vouches for, whatever its name says", ask() == "Refused")
down[0] = True
check("the Archive's search is down: says so, not 'refused'", ask() == "FindError")
for bad in ("https://example.com/film.torrent", "https://archive.org.evil.com/details/film1950", "http://webtorrent.io/torrents/x.torrent",
            "magnet:?xt=urn:btih:123", "https://example.com/details/film1950", "file:///C:/x.torrent"):
    check("refused: " + bad[:45], ask(bad) == "Refused")


class M:
    def __init__(self):
        self.items, self.settings, self.queued = [], {"folder": str(DIR)}, []

    def queue_download(self, item, job):
        item.update(job=job, job_state="queued")
        self.queued.append(job["output"])


m = M()
msg = t.add(m, r)
check("in the download line", m.queued == [str(DIR / "Film (1950).mkv")] and "Downloading Film (1950)" in msg, str(m.queued))
check("not twice", "already" in t.add(m, r) and len(m.items) == 1)
m.items[0]["job_state"] = "failed"
t.add(m, r)
check("a failed one goes on", len(m.items) == 1 and len(m.queued) == 2)
m.items.clear()
(DIR / "Film (1950).mkv").write_bytes(b"mine")
t.add(m, r)
check("never over another file of that name", m.queued[-1].endswith(f"Film (1950) {HASH[:6]}.mkv"))
d = t.TorrentDownload(m.items[0], m.items[0]["job"])
check("as many connections as possible", {"--bt-max-peers=0", "--max-connection-per-server=16", "--seed-time=0"} <=
      set(d.command("aria2c", DIR / "x.torrent")))
line = t._LINE.search("[#af1 262144B/129241752B(0%) CN:17 SD:3 DL:1400000B UL:5B(9B) ETA:1m]")
check("aria2's progress line", line.groups() == ("262144", "129241752", "17", "1400000"))

# ---------------------------------------------------------------- a link sent by the phone / TV
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
import phone_link  # noqa: E402


class W:
    m, lib = M(), None


W.m.settings["phone_link"] = False
W.m.save_settings = lambda: None
link = phone_link.PhoneLink(W(), port=9688)
tok = link.token
link.set_enabled(True)
t.resolve = lambda x, real=t.resolve: real(x, get, lambda url: DATA)


def call(body, token=tok):
    out = {}

    def go():
        try:
            with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:9688/api/torrent", json.dumps(body).encode(),
                                                               {"Authorization": "Bearer " + token}), timeout=20) as r:
                out.update(code=r.status, **json.load(r))
        except urllib.error.HTTPError as e:
            out.update(code=e.code, **json.load(e))
    th = threading.Thread(target=go)
    th.start()
    while th.is_alive():
        app.processEvents()
        time.sleep(0.005)
    return out


down[0], found[:] = False, [{"identifier": "film1950"}]
a = call({"link": "magnet:?xt=urn:btih:" + HASH})
check("phone: the PC downloads it", a["code"] == 200 and len(W.m.queued) == 1, str(a))
a = call({"link": "https://example.com/film.torrent"})
check("phone: a refused link says why", a["code"] == 400 and "free to share" in a["message"] and len(W.m.queued) == 1)
check("phone: not without the pairing code", call({"link": "magnet:?xt=urn:btih:" + HASH}, "wrongwrongwrong1")["code"] == 401)
link.set_enabled(False)
finish()
