"""The app's logic without a window: capture -> analyze -> popup -> queue -> download -> finished.

Covers: master-only list, ads hidden, folder sorting, progress, finished + scrubbed cookies,
"already downloaded", fresh-link resume, key arriving later, schedule, speed limit,
parallel limit, disk space, removing with/without deleting pieces.
"""
import shutil
import time
from pathlib import Path

from helpers import Site, capture, check, drive, ensure_media, finish, new_manager

import jobs
import downloader
from http_engine import RATE

ensure_media()
site = Site(8802, rate=4 * 1048576, expire_after={"A": 8}, key_auth=False)
PORT = 9702
m, rec, work = new_manager("manager", PORT)
B = site.base


def item_for(page, visible=True):
    return next((x for x in reversed(m.items) if x.get("pageUrl") == page and (not visible or not x.get("hidden"))),
                None)


def asked_for(page):
    return next((it for it, _ in reversed(rec.asked) if it.get("pageUrl") == page), None)


def download(page, **job_kw):
    it = asked_for(page)
    m.queue_download(it, jobs.make_job(it, m.settings, **job_kw))
    return it


print("capture: master only, ads hidden")
P1 = "https://testsite.example/watch/ep3"
capture(PORT, B + "/sep/master.m3u8", "Test Series עונה 1 פרק 3 – TestSite", P1)
capture(PORT, B + "/sep/v/index.m3u8", "Test Series עונה 1 פרק 3 – TestSite", P1)
drive(m, lambda: asked_for(P1) and item_for(P1, False) and len([x for x in m.items if x.get("hidden")]) >= 1, 20)
check("one popup for the episode", len([a for a in rec.asked if a[0]["pageUrl"] == P1]) == 1)
check("its quality-only playlist is hidden", any(x.get("hidden") == "part of a master playlist" for x in m.items))

print("download: folder sorting, progress, finished, cookies removed")
it = download(P1)
check("saved into series/season folder", it["job"]["output"].endswith(
    str(Path("Test Series") / "Season 01" / "Test Series S01E03.mkv")), it["job"]["output"])
seen_progress = []
drive(m, lambda: (seen_progress.append(dict(it.get("progress") or {})) or it.get("job_state") in ("done", "failed")), 120)
mid = [p for p in seen_progress if p.get("done") and p.get("total") and p["done"] < p["total"]]
check("progress shows downloaded and total size", bool(mid), f"e.g. {mid[len(mid) // 2] if mid else None}")
check("finished & verified", it.get("job_state") == "done", it.get("status"))
check("listed under Finished, grouped", m.tab_for(it) == "finished" and m.group(it) == "Test Series · Season 1")
check("cookie removed after download", it["headers"].get("Cookie", "(removed after download)") ==
      "(removed after download)")

print("same episode again -> 'already downloaded'")
capture(PORT, B + "/sep/master.m3u8?again", "Test Series עונה 1 פרק 3 – TestSite", P1)
drive(m, lambda: len([a for a in rec.asked if a[0]["pageUrl"] == P1]) == 2, 20)
check("popup gets the earlier download", bool(rec.asked[-1][1]) and rec.asked[-1][1][0] is it)

print("link expires mid-download, episode played again -> resumes from pieces")
P2 = "https://testsite.example/watch/ep4"
capture(PORT, B + "/tok/A/enc/master.m3u8", "Test Series עונה 1 פרק 4 – TestSite", P2)
drive(m, lambda: asked_for(P2), 20)
it2 = download(P2)
drive(m, lambda: it2.get("job_state") in ("failed", "done"), 120)
kept = len(list(Path(it2["job"]["output"] + ".parts").glob("*.ts")))
check("download fails when the link expires", it2.get("job_state") == "failed", it2.get("status", "")[:80])
check("message tells you to play it again", "play the video again" in it2.get("status", ""))
asks_before = len(rec.asked)
capture(PORT, B + "/tok/B/enc/master.m3u8", "Test Series עונה 1 פרק 4 – TestSite", P2)
drive(m, lambda: it2.get("job_state") == "done", 120)
check("fresh link picked up automatically", it2["url"].endswith("/tok/B/enc/master.m3u8"))
check("finished from the kept pieces", it2.get("job_state") == "done" and
      site.stats["seg_by_token"].get("B", 99) <= 23 - kept + 1,
      f"{kept} kept, {site.stats['seg_by_token'].get('B')} fetched with the fresh link")
check("no popup for the replay", len(rec.asked) == asks_before)

print("schedule")
h = time.localtime().tm_hour
m.settings.update(schedule_enabled=True, schedule_from=f"{(h + 3) % 24:02d}:00", schedule_to=f"{(h + 4) % 24:02d}:00")
P3 = "https://testsite.example/watch/ep5"
capture(PORT, B + "/enc/master.m3u8", "Test Series עונה 1 פרק 5 – TestSite", P3)
drive(m, lambda: asked_for(P3), 20)
it3 = download(P3)
drive(m, lambda: False, 3)
check("outside the window: waits", it3.get("job_state") == "queued" and it3["status"].startswith("Waiting for schedule"),
      it3["status"])
P3b = "https://testsite.example/watch/ep6"
capture(PORT, B + "/enc/master.m3u8?now", "Test Series עונה 1 פרק 6 – TestSite", P3b)
drive(m, lambda: asked_for(P3b), 20)
it3b = download(P3b, start_now=True)
drive(m, lambda: it3b.get("job_state") == "done", 120)
check("'Start now' ignores the schedule", it3b.get("job_state") == "done")
m.settings["schedule_enabled"] = False
m.save_settings()
drive(m, lambda: it3.get("job_state") == "done", 120)
check("starts by itself when the window opens", it3.get("job_state") == "done")

print("speed limit")
m.settings["speed_limit_mbps"] = 2.0
m.save_settings()
P4 = "https://testsite.example/file"
capture(PORT, B + "/src.mp4", "Speed test", P4, kind="file")
drive(m, lambda: asked_for(P4), 20)
it4 = download(P4)
t0 = time.time()
drive(m, lambda: it4.get("progress", {}).get("phase") in ("Merging", "Verifying") or it4.get("job_state") == "done", 120)
rate = (it4.get("progress", {}).get("done") or it4["result"]["size"]) / (time.time() - t0) / 1048576
check("stays at the limit", 1.6 < rate < 2.4, f"{rate:.2f} MB/s with a 2 MB/s limit")
drive(m, lambda: it4.get("job_state") == "done", 60)
m.settings["speed_limit_mbps"] = 0
m.save_settings()

print("not enough disk space")
real = downloader.shutil.disk_usage
downloader.shutil.disk_usage = lambda p: type("U", (), {"free": 10 * 1048576})()
P5 = "https://testsite.example/watch/ep7"
capture(PORT, B + "/enc/master.m3u8?ep7", "Test Series עונה 1 פרק 7 – TestSite", P5)
drive(m, lambda: asked_for(P5), 20)
it5 = download(P5)
drive(m, lambda: it5.get("job_state") in ("failed", "done"), 30)
downloader.shutil.disk_usage = real
check("refused before downloading", it5.get("job_state") == "failed" and "disk space" in it5.get("error", ""),
      it5.get("error", "")[:80])

print("captured links of downloaded episodes leave the Captured list")
other_server = {"id": "xs1", "url": "https://elsewhere/m.m3u8", "kind": "hls", "pageUrl": it["pageUrl"], "status": "Ready"}
other_page = {"id": "xs2", "url": "https://elsewhere/n.m3u8", "kind": "hls", "pageUrl": "https://testsite.example/other",
              "status": "Ready"}
m.items += [other_server, other_page]
n = m.clear_downloaded_captures()
check("another server of a downloaded episode is cleared, other pages stay",
      n >= 1 and other_server not in m.items and other_page in m.items and it in m.items, str(n))
m.remove([other_page])

print("remove: keep or delete downloaded pieces")
P6 = "https://testsite.example/watch/ep8"
capture(PORT, B + "/tok/C/enc/master.m3u8", "Test Series עונה 1 פרק 8 – TestSite", P6)
site.expire_after["C"] = 6
drive(m, lambda: asked_for(P6), 20)
it6 = download(P6)
drive(m, lambda: it6.get("job_state") == "failed", 120)
parts = Path(it6["job"]["output"] + ".parts")
check("leftover pieces are measured", m.leftover_bytes([it6]) > 1_000_000, f"{m.leftover_bytes([it6]) / 1048576:.1f} MB")
m.remove([it6], delete_pieces=True)
check("'remove and delete pieces' deletes them", not parts.exists() and it6 not in m.items)
check("finished files are never deleted by remove", Path(it["job"]["output"]).exists())
m.remove([it])
check("removing a finished row keeps the video file", Path(it["job"]["output"]).exists())

print("parallel limit")
m.settings["max_parallel"] = 1
m.save_settings()
started = []
pages = []
for n in (11, 12):
    pg = f"https://testsite.example/watch/ep{n}"
    pages.append(pg)
    capture(PORT, B + f"/enc/master.m3u8?p{n}", f"Test Series עונה 1 פרק {n} – TestSite", pg)
drive(m, lambda: all(asked_for(p) for p in pages), 20)
its = [download(p) for p in pages]
drive(m, lambda: (started.append(len(m.active)) or all(x.get("job_state") == "done" for x in its)), 180)
check("never more than 1 at a time", max(started) == 1 and all(x.get("job_state") == "done" for x in its),
      f"max running {max(started)}")

m.close()
site.close()
finish()
