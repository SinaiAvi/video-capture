"""“Make a 4K copy” right in the right-click menus (show page episodes, On this PC, Downloads → Finished), without
going through the comparison window. Several files at once = one job each, made one after another.

  Play 4K Best / Play the original      (only the copies that exist)
  Make a 4K copy  ▸  the kinds this episode doesn't have yet, with the time each takes on this PC
                     Compare / 4K options…   (the Better picture window)
Smooth copies are made for one rate, 120 or 144 Hz (Settings → App → 4K copies).
"""

from __future__ import annotations

from pathlib import Path

import upscale


def _times(paths: list[str], settings: dict) -> dict[str, str]:
    """{engine: "2.7 h"}; "about" when no copy of that kind was made on this PC yet."""
    try:
        info = upscale.probe(paths[0])
        out = {}
        for e in upscale.ENGINES:
            x = upscale.estimate(e, info["h"] or 1080, info["duration"] or 1440, settings=settings)
            out[e] = ("" if x["measured"] else "about ") + upscale.nice_time(x["seconds"]) + \
                     (" each" if len(paths) > 1 else "")
        return out
    except Exception:  # noqa: BLE001 - only a hint
        return {}


def queue(settings: dict, save, paths: list[str], engine: str) -> list[str]:
    """Add 4K copies of these files to the list (not 4K files themselves, not ones that have that copy already).
    Returns the files added."""
    todo = [p for p in paths if p and "4K" not in Path(p).parent.name and engine not in upscale.copies(p)]
    if todo:
        jobs = upscale.jobs(settings, save)
        level = settings.get("player_anime4k") or "balanced"
        for p in todo:
            jobs.add(p, engine, level, mult=upscale.smooth_mult(settings))
    return todo


def make(window, paths: list[str], engine: str):
    """Queue 4K copies of these files (skips 4K files themselves and ones that already have that copy)."""
    s, save = window.m.settings, window.m.save_settings
    todo = queue(s, save, paths, engine)
    if not todo:
        window.status("They have that 4K copy already (in the 4K folder next to the episode).")
        return
    window.status(f"{upscale.full_name(engine, s)}: {len(todo)} in the list - progress at the bottom of the window "
                  f"(made on {upscale.gpu_text(upscale.chosen_gpu(s))}).")
    if hasattr(window, "upscale_bar"):
        window.upscale_bar.refresh()


def add_make(menu, parent, paths: list[str], window):
    """The kinds of 4K copy that can still be made (filled when the menu opens)."""
    def fill():
        menu.clear()
        s = window.m.settings
        times = _times(paths, s)
        jobs = upscale._jobs.jobs if upscale._jobs is not None else []
        for e in upscale.ENGINES:
            if all(e in upscale.copies(p) for p in paths):
                continue
            job = next((j for j in jobs if len(paths) == 1 and j["src"] == paths[0] and j["engine"] == e
                        and j["status"] in ("queued", "running", "paused")), None)
            if job:
                menu.addAction(upscale.full_name(e, s, upscale.mult_hz(job.get("mult")) if e in upscale.SMOOTH else 0)
                               + "  ·  in the list already").setEnabled(False)
                continue
            why = upscale.missing(e)
            a = menu.addAction(upscale.full_name(e, s) + (f"  ·  {times[e]}" if e in times else ""),
                               lambda k=e: make(window, paths, k))
            a.setEnabled(not why)
            a.setToolTip(why)
        if len(paths) == 1:
            def compare():
                import upscale_dialog
                upscale_dialog.UpscaleDialog(parent, source=paths[0], settings=s, save_settings=window.m.save_settings,
                                             colors=window.colors).exec()
            menu.addSeparator()
            menu.addAction("Compare / 4K options…", compare)
    menu.setToolTipsVisible(True)
    menu.addAction("…")                # (an empty submenu doesn't open)
    menu.aboutToShow.connect(fill)


def add_actions(menu, parent, paths: list[str], window, mid: int | None = None, ep: int | None = None):
    paths = [str(p) for p in paths if p]
    if not paths:
        return
    menu.addSeparator()
    if len(paths) == 1:
        have = upscale.copies(paths[0])
        for e, out in have.items():
            menu.addAction(f"Play {upscale.full_name(e, hz=upscale.copy_hz(out))}",
                           lambda o=str(out): window.play_file(o, mid, ep))
        if have:
            menu.addAction("Play the original", lambda: window.play_file(paths[0], mid, ep, original=True))
    add_make(menu.addMenu("Make a 4K copy" if len(paths) == 1 else f"Make 4K copies of {len(paths)} episodes"),
             parent, paths, window)
