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
check("a better server arriving is chosen by itself", d.item is fast and d.server.currentText().startswith("★ Best"),
      d.server.currentText())
check("its quality is the one offered", "7.0 Mbps" in d.quality.currentText(), d.quality.currentText())
d._server_picked(d._ranked.index(slow))
Parent.m.items.append(mute)
d.add_server(mute)
check("picked by hand: kept even when another server arrives", d.item is slow)
d.close()
finish()
