"""Duplicate videos: same AniList episode / same show+season+episode / same movie / same bytes are grouped, 4K
copies never count, the biggest is kept; the Recycle Bin move (one small test file of this run)."""
import os
import shutil

from helpers import WORK, check, finish

import dup_scan

D = WORK / "dups"
shutil.rmtree(D, ignore_errors=True)
(D / "a" / "4K").mkdir(parents=True)
(D / "b").mkdir(parents=True)


def make(rel, size, content=b"x"):
    p = D / rel
    p.write_bytes((content * (size // len(content) + 1))[:size])
    return {"path": str(p), "size": size, "mtime": os.path.getmtime(p)}


files = [
    make("a/Smallville.S01E02.720p.mkv", 3000),
    make("b/Smallville - S01E02 [1080p].mkv", 5000),          # same episode, bigger: kept
    make("a/4K/Smallville S01E02 [4K Anime4K].mkv", 9000),    # a 4K copy: never a duplicate
    make("a/Iron.Man.2008.mkv", 4000),
    make("b/Iron Man (2008).mp4", 4100),
    make("a/Iron.Man.2.2010.mkv", 4000),                      # another movie
    make("a/frieren_dl_1.mkv", 2000), make("b/פרירן פרק 3.mkv", 2500),   # same AniList episode, different names
    make("a/Recording 1.mp4", 1500, b"ab"), make("b/Recording copy.mp4", 1500, b"ab"),   # the same bytes
    make("a/Other clip.mp4", 1500, b"cd"),                    # same size, other bytes
]
exact = {str(D / "a/frieren_dl_1.mkv"): (154587, 3), str(D / "b/פרירן פרק 3.mkv"): (154587, 3)}
groups = dup_scan.find(files, lambda p: exact.get(p), lambda mid: "Frieren")
labels = sorted(g["label"] for g in groups)
print(" ", labels)
check("four groups: Smallville ep, Iron Man, Frieren ep 3, the recording", len(groups) == 4, str(labels))
sv = next(g for g in groups if "Smallville" in g["label"])
check("4K copy not in the group", len(sv["files"]) == 2 and not any("4K" in x["path"] for x in sv["files"]))
check("the bigger file kept", sv["files"][0]["keep"] and sv["files"][0]["size"] == 5000 and not sv["files"][1]["keep"])
check("Iron Man 2 isn't Iron Man", not any("Iron.Man.2.2010" in x["path"] for g in groups for x in g["files"]))
check("AniList episode by its id, whatever the names", any(g["label"] == "Frieren - episode 3" for g in groups))
check("same size, other bytes: not a duplicate", not any("Other clip" in x["path"] for g in groups for x in g["files"]))

victim = groups[-1]["files"][-1]["path"]
failed = dup_scan.to_recycle_bin([victim])
check("moved to the Recycle Bin", not failed and not os.path.exists(victim), str(failed))
finish()
