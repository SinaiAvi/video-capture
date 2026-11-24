"""Best server of an episode: ranking + the download window comparing servers (offline)."""
from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication, QWidget

app = QApplication([])

import servers  # noqa: E402
from gui_dialogs import DownloadDialog  # noqa: E402

PAGE = "https://aniplus.co/episode/24856"


def cap(n, height, bw, codecs, t, status="Ready", role="master"):
    return {"id": f"s{n}", "url": f"https://cdn{n}/master.m3u8", "kind": "hls", "pageUrl": PAGE, "time": t,
            "pageTitle": "ריזירו עונה 4 פרק 19 – AniPlus", "status": status, "headers": {},
            "info": ({"role": "error", "error": "403"} if status == "error" else
                     {"role": role, "duration": 2470, "live": False, "drm": False, "audio": [], "subs": [],
                      "warnings": [], "children": [],
                      "qualities": [{"uri": f"https://cdn{n}/1080.m3u8", "height": height, "bandwidth": bw,
                                     "codecs": codecs, "label": f"{height}p · {bw / 1e6:.1f} Mbps"}]})}


slow = cap(1, 1080, 2_500_000, "avc1.640029,mp4a.40.2", 1)
fast = cap(2, 1080, 7_000_000, "avc1.640029,mp4a.40.2", 2)
mute = cap(3, 1080, 9_000_000, "avc1.640029", 3)          # video only: no sound
broken = cap(4, 0, 0, "", 4, status="error")
hevc = cap(5, 1080, 5_000_000, "hvc1.1.6.L120,mp4a.40.2", 5)
small = cap(6, 720, 9_000_000, "avc1.640029,mp4a.40.2", 6)

print("\n--- ranking")
order = [x["id"] for x in servers.rank([slow, fast, mute, broken, hevc, small])]
check("working > sound > resolution > bitrate (HEVC 5M ~ 7.5M H.264)",
      order == ["s5", "s2", "s1", "s6", "s3", "s4"], str(order))
check("labels say what matters", servers.label(mute).endswith("NO SOUND") and "sound ✓" in servers.label(fast)
      and servers.label(broken).startswith("not working"), servers.label(mute))
check("plain files get probed, playlists with codecs don't",
      servers.needs_probe({"status": "Ready", "info": {"role": "file", "qualities": [{"height": 0}]}})
      and not servers.needs_probe(fast))

print("\n--- real bitrate: a few pieces downloaded and weighed")
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

PL = "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"/api/key/abc\",IV=0x1\n" + "".join(f"#EXTINF:6.0,\nseg{i}.ts\n" for i in range(10)) + "#EXT-X-ENDLIST\n"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/bad"):
            self.send_response(403)
            self.end_headers()
            return
        body = PL.encode() if self.path.endswith(".m3u8") else b"x" * 1_500_000   # 1.5 MB per 6 s = 2 Mbps
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
segs = servers.parse_segments(PL, base + "/v/index.m3u8")
check("pieces read from the playlist", len(segs) == 10 and segs[3]["url"] == base + "/v/seg3.ts")
m = servers.measure({"kind": "hls", "url": base + "/v/index.m3u8", "headers": {}, "info": {}})
check("real bitrate measured from 3 pieces (the claim isn't trusted)",
      m.get("pieces") == 3 and abs(m["bitrate"] - 2_000_000) < 1000 and m.get("speed"), str(m))
bad = servers.measure({"kind": "hls", "url": base + "/bad/index.m3u8", "headers": {}, "info": {}})
check("a server whose playlist doesn't load = not working", "error" in bad, str(bad))
check("the stream's key address is noted (the key must come from the player)", m.get("key") == base + "/api/key/abc", str(m))
same_a = dict(slow, measured={"bitrate": 1_920_933, "speed": 2_000_000})
same_b = dict(fast, measured={"bitrate": 1_921_951, "speed": 800_000})
check("same real bitrate (same file on two servers): the faster one wins",
      servers.rank([same_b, same_a])[0] is same_a and "real" in servers.label(same_a))
srv.shutdown()
for x in (slow, fast, mute, hevc, small):   # no network in the window test below
    x["measured"] = {"bitrate": x["info"]["qualities"][0]["bandwidth"], "speed": 1}

print("\n--- download window: one window for all servers of the episode")


class Parent(QWidget):
    class m:
        items = [slow, broken]


parent = Parent()
d = DownloadDialog(parent, slow, {"folder": str(WORK)}, lambda *a: None, [])
check("broken server listed too, the working one stays chosen", d.item is slow and d.server.count() == 2,
      str([d.server.itemText(i) for i in range(d.server.count())]))
Parent.m.items.append(fast)
d.add_server(fast)
check("a better server arriving is chosen by itself", d.item is fast and d.server.currentText().startswith("★ "),
      d.server.currentText())
check("its quality is the one offered", "7.0 Mbps" in d.quality.currentText(), d.quality.currentText())
fast["server"] = "שרת 4"
d._fill_servers()
check("aniplus button name shown", "שרת 4" in d.server.currentText(), d.server.currentText())
d._server_picked(d._ranked.index(slow))
Parent.m.items.append(mute)
d.add_server(mute)
check("picked by hand: kept even when another server arrives", d.item is slow)
d.close()
finish()
