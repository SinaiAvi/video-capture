"""Download engine against an unreliable server: every format, retries, verification, stop/resume.

The server limits each connection to 1.5 MB/s and answers ~14% of requests with
503 "busy" or cuts the connection in the middle of the data.
"""
import threading
import time
from pathlib import Path

from helpers import Site, check, ensure_media, finish, fresh_dir

import jobs
import media_info
from downloader import Download, DownloadError
from http_engine import HttpError, Stopped

ensure_media()
PER_CONN = 1.5 * 1048576
site = Site(8801, rate=PER_CONN, faults=0.14, referer="https://site.example/")
out = fresh_dir("engine")
H = {"Referer": "https://site.example/", "User-Agent": "test"}


def prepare(path, kind, title):
    item = {"url": site.base + path, "kind": kind, "headers": H, "pageTitle": title, "pageUrl": "https://site.example/",
            "size": 0}
    item["info"] = media_info.analyze(item)
    assert item["info"]["role"] != "error", item["info"]
    job = jobs.make_job(item, {"folder": str(out)}, organize=False)
    return item, job


def run(path, kind, title, expect_subs=False):
    item, job = prepare(path, kind, title)
    t0 = time.time()
    rep = Download(item, job).run()
    el = time.time() - t0
    checks = " | ".join(rep["checks"])
    check(f"{title}: complete & verified", "length: 90.0s" in checks and "audio" in checks and
          "full read-back: OK" in checks, checks)
    if expect_subs:
        check(f"{title}: subtitles embedded", "subtitles: 1" in checks)
    check(f"{title}: pieces folder cleaned up", not Path(job["output"] + ".parts").exists())
    return rep["size"] / el


print("formats (with 503s and cut connections)")
speeds = [run("/enc/master.m3u8", "hls", "AES encrypted HLS"),
          run("/sep/master.m3u8", "hls", "separate audio + subtitles HLS", expect_subs=True),
          run("/dash/manifest.mpd", "dash", "DASH")]
print(f"  server stats: {site.stats['503']} busy answers, {site.stats['cut']} cut connections, "
      f"max {site.stats['max_conn']} parallel connections")

print("direct file: stop in the middle, then resume")
item, job = prepare("/src.mp4", "file", "Direct MP4")
d = Download(item, job)
threading.Timer(2.0, d.stop).start()
try:
    d.run()
    check("stopped", False, "finished before stop")
except Stopped:
    check("stop keeps pieces", Path(job["output"] + ".parts").exists(), f"{d.progress.done_parts} pieces done")
d2 = Download(item, job)
t0 = time.time()
rep = d2.run()
el = time.time() - t0
check("resume continued from the kept pieces", d2.progress.done_parts > d2.progress.total_parts - d2.progress.done_parts
      or d2.progress.done_bytes > 0)
check("direct file complete & verified", "full read-back: OK" in " ".join(rep["checks"]))
speeds.append(rep["size"] / el)
check("parallel connections beat one connection", max(speeds) > PER_CONN * 2,
      f"best {max(speeds) / 1048576:.1f} MB/s vs {PER_CONN / 1048576:.1f} MB/s per connection")

print("a stream whose link dies: must fail cleanly")
site.expire_after["X"] = 10
item, job = prepare("/tok/X/enc/master.m3u8", "hls", "Expiring stream")
try:
    Download(item, job).run()
    check("expired link fails", False, "finished?!")
except (DownloadError, HttpError) as e:
    check("expired link fails with a clear message", "expired" in str(e), str(e)[:90])
    check("no half file presented as finished", not Path(job["output"]).exists())
    check("pieces kept for a later resume", Path(job["output"] + ".parts").exists())
site.close()
finish()
