"""Teach and test the automatic subtitle sync with videos whose subtitles are known to be right.

    python app\\sync_train.py <folder or video> [...] [--save] [--track N] [--report out.json]

For every video it uses the subtitle file next to it with the same name ("Show S01E02.he.srt"), or with
--track N the embedded text track N (0 = first). Steps:
1. Each subtitle file is first fitted to its own video; if it was not quite in sync, the fitted timing is
   used as the truth (only when both hearings agree), so slightly-off training files don't teach wrong.
2. Learn the voice model (logistic regression over subsync.FEATURES): 'is someone talking in these 10 ms?',
   labelled by the dialogue lines.
3. Test: every file is broken on purpose (shifts, 25<->23.976 fps, an extra and a missing scene) and fixed
   again with the old and the new model (the new one is tested on files it did not learn from when there are
   3+ files). A fix counts as right when 90% of the lines are within 0.3 s.
4. --save writes the model to the data folder (sync_model.json) when it is at least as good as before;
   the player uses it from then on.
No Qt. Takes ~5 s per episode.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import subsync as S  # noqa: E402

VIDEO_EXT = (".mkv", ".mp4", ".avi", ".webm", ".m4v", ".mov", ".ts")


def find_pairs(items: list[str], track: int | None) -> list[tuple[Path, Path | None]]:
    from player import find_subtitle_files
    vids = []
    for it in items:
        p = Path(it)
        if p.is_dir():
            vids += sorted(x for x in p.rglob("*") if x.suffix.lower() in VIDEO_EXT)
        elif p.suffix.lower() in VIDEO_EXT:
            vids.append(p)
    pairs = []
    for v in vids:
        if track is not None:
            pairs.append((v, None))
            continue
        subs = [s for s in find_subtitle_files(v) if ".synced." not in s.name.lower()]
        if subs:
            pairs.append((v, subs[0]))
    return pairs


def load_example(video: Path, sub: Path | None, track: int | None, log=print) -> dict | None:
    meta: list = []
    try:
        cues = S.parse_file(sub, meta) if sub else S.extract_track(video, track or 0, meta=meta)
    except Exception as e:
        log(f"  skip {video.name}: subtitles unreadable ({e})")
        return None
    w = S.dialogue_weights(cues, meta)
    t0 = time.time()
    samples = S.extract_audio(video)
    raw = S._spectrum_features(samples)
    F = S.features(samples, raw=raw)
    curves = S.speech_curves(samples, S.DEFAULT_MODEL)
    r = S.align_best(cues, curves, w)
    moved = S._agree(r["cues"], cues)
    truth = cues
    note = "in sync"
    if moved > 0.15:
        if r["agree"] and r["confidence"] > 0.6:
            truth, note = r["cues"], f"was off ({r['text']}) - fitted copy used as truth"
        else:
            log(f"  skip {video.name}: subtitles look out of sync and the fit is unsure ({r['text']})")
            return None
    log(f"  {video.name}: {len(cues)} lines, {sum(1 for x in w if x > 0)} dialogue, {note} "
        f"({time.time() - t0:.1f} s)")
    return {"name": video.name, "cues": truth, "weights": w, "F": F, "loud": curves["loudness"],
            "neural": curves.get("neural voice")}


def labels(ex: dict):
    """1 = under a dialogue line, 0 = no line; 0.3 s around line edges and non-dialogue lines are left out."""
    import numpy as np
    n = len(ex["F"])
    y = np.zeros(n, dtype=np.float32)
    use = np.ones(n, dtype=bool)
    for (s, e, _), w in zip(ex["cues"], ex["weights"]):
        i, j = int(s * S.FPS), int(e * S.FPS)
        if w > 0:
            y[max(0, i):max(0, j)] = 1
        else:
            use[max(0, i):max(0, j)] = False
        for edge in (i, j):
            use[max(0, edge - 30):max(0, edge + 30)] = False
    return y, use


def train(examples: list[dict], l2: float = 1e-3, steps: int = 400) -> dict:
    """Logistic regression, classes balanced, plain gradient descent (no extra packages)."""
    import numpy as np
    X, Y = [], []
    for ex in examples:
        y, use = labels(ex)
        X.append(ex["F"][use][::3])
        Y.append(y[use][::3])
    X, Y = np.concatenate(X).astype(np.float64), np.concatenate(Y).astype(np.float64)
    pos = max(1.0, Y.sum())
    sw = np.where(Y > 0, len(Y) / (2 * pos), len(Y) / (2 * max(1.0, len(Y) - pos)))
    w = np.asarray(S.DEFAULT_MODEL["w"], dtype=np.float64).copy()
    b = 0.0
    lr = 0.5
    for _ in range(steps):
        p = 1 / (1 + np.exp(-np.clip(X @ w + b, -30, 30)))
        g = (p - Y) * sw
        w -= lr * (X.T @ g / len(Y) + l2 * w)
        b -= lr * g.mean()
    p = 1 / (1 + np.exp(-np.clip(X @ w + b, -30, 30)))
    acc = float((((p > 0.5) == (Y > 0.5)) * sw).sum() / sw.sum())
    return {"features": S.FEATURES, "w": [round(float(x), 4) for x in w], "b": round(float(b), 4),
            "source": "trained", "frame_accuracy": round(acc, 3), "files": [e["name"] for e in examples],
            "date": time.strftime("%Y-%m-%d %H:%M")}


DISTORTIONS = [("shift +4 s", lambda t: t + 4.0, None), ("shift -17 s", lambda t: t - 17.0, None),
               ("25→23.976 fps", lambda t: (t - 1.0) * 23.976 / 25, None),
               ("23.976→25 fps", lambda t: (t + 2.0) * 25 / 23.976, None),
               ("subtitles have a 30 s scene more", None, ("extra", 30.0)),
               ("video has a 20 s scene more", None, ("missing", 20.0))]
FAKE = "⁣"  # invisible mark on invented lines (not scored)


def distort(cues, kind):
    """(broken subtitles, the right time for each broken line; invented lines carry FAKE in their text)."""
    name, f, cut = kind
    if f:
        return [(f(s), f(e), t) for s, e, t in cues], cues
    mid = cues[len(cues) // 2][0]
    what, sec = cut
    if what == "extra":  # the subtitles' version has a scene the video lacks: lines after it come later
        later = [(s + sec, e + sec, t) for s, e, t in cues if s >= mid]
        fake = [(mid + k * sec / 6, mid + k * sec / 6 + 2, f"{FAKE}invented {k}") for k in range(6)]
        broken = [c for c in cues if c[0] < mid] + fake + later
        right = [c for c in cues if c[0] < mid] + fake + [c for c in cues if c[0] >= mid]
        return broken, right
    # the video has a scene the subtitles lack: those lines are missing and the later ones come too early
    keep = [c for c in cues if not (mid - sec <= c[0] < mid)]
    broken = [(s - (sec if s >= mid else 0), e - (sec if s >= mid else 0), t) for s, e, t in keep]
    return broken, keep


def evaluate(examples: list[dict], model: dict, label: str, log=print) -> dict:
    """Break every file in every way, fix it again; count fixes where 90% of lines are within 0.3 s."""
    import numpy as np
    ok = total = 0
    errs = []
    alone: dict = {}   # how often each hearing on its own would have been right
    for ex in examples:
        curves = {"loudness": ex["loud"], "voice model": S.speech_prob(ex["F"], model)}
        if ex.get("neural") is not None:
            curves["neural voice"] = ex["neural"]
        for kind in DISTORTIONS:
            broken, right = distort(ex["cues"], kind)
            w = S.dialogue_weights(broken)
            r = S.align_best(broken, curves, w)
            d = np.array([abs(a[0] - b[0]) for a, b, x in zip(r["cues"], right, w)
                          if x > 0 and FAKE not in b[2]] or [99.0])
            good = float(np.percentile(d, 90)) < 0.3
            for h, fit in r["fits"].items():
                dh = [abs(a[0] - b[0]) for a, b, x in zip(fit, right, w) if x > 0 and FAKE not in b[2]] or [99.0]
                alone[h] = alone.get(h, 0) + (float(np.percentile(dh, 90)) < 0.3)
            ok += good
            total += 1
            errs.append(float(np.median(d)))
            if not good:
                log(f"    {label}: {ex['name']} / {kind[0]}: missed (median error {np.median(d):.2f} s, {r['text']})")
    return {"right": ok, "total": total, "median_error": round(float(np.median(errs)), 3) if errs else None,
            "each_hearing": alone}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("items", nargs="+")
    ap.add_argument("--save", action="store_true", help="save the learned model for the player")
    ap.add_argument("--track", type=int, default=None, help="use embedded subtitle track N instead of files")
    ap.add_argument("--report", default=None, help="write the results as JSON")
    a = ap.parse_args(argv)
    pairs = find_pairs(a.items, a.track)
    print(f"{len(pairs)} video(s) with subtitles")
    examples = [x for x in (load_example(v, s, a.track) for v, s in pairs) if x]
    if not examples:
        print("nothing to learn from")
        return 1
    old = S.load_model()
    print(f"\ntesting the current model ({old.get('source', 'default')})")
    before = evaluate(examples, old, "current")
    model = train(examples)
    print(f"\nlearned: frame accuracy {model['frame_accuracy']:.0%}")
    if len(examples) >= 3:  # fair test: each file fixed by a model that did not learn from it
        right = total = 0
        med = []
        for i, ex in enumerate(examples):
            m = train(examples[:i] + examples[i + 1:])
            r = evaluate([ex], m, "new")
            right, total = right + r["right"], total + r["total"]
            med.append(r["median_error"])
        after = {"right": right, "total": total, "median_error": sorted(med)[len(med) // 2], "each_hearing": {}}
    else:
        after = evaluate(examples, model, "new")
    print(f"\ncurrent model: {before['right']}/{before['total']} fixed right, median error {before['median_error']} s")
    print(f"new model:     {after['right']}/{after['total']} fixed right, median error {after['median_error']} s")
    print("each hearing alone (current model):", ", ".join(f"{k} {v}/{before['total']}"
                                                         for k, v in before["each_hearing"].items()))
    model["test"] = {"before": before, "after": after}
    if a.report:
        Path(a.report).write_text(json.dumps(model, indent=1), encoding="utf-8")
    if a.save:
        if after["right"] >= before["right"]:
            from paths import DATA_DIR
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "sync_model.json").write_text(json.dumps(model, indent=1), encoding="utf-8")
            print(f"saved {DATA_DIR / 'sync_model.json'}")
        else:
            print("not saved: the new model is worse than the current one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
