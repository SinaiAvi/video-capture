"""“Make a 4K copy” right in the right-click menus (show page episodes, On this PC, Downloads → Finished), without
going through the comparison window. Several files at once = one job each, made one after another.

  Make a 4K copy - Fast (Anime4K, ~14 min an episode)
  Make a 4K copy - Best (Real-ESRGAN, ~18 h an episode)
  Make a 4K 144 copy - smooth motion (RIFE + Anime4K, for a 144 Hz / 120 Hz screen)
  Make a 4K 144 Best copy - smooth motion + Real-ESRGAN (the slowest, for a big graphics card)
  (estimates: this PC's graphics chip - upscale.estimate(settings=))
  Play the 4K copy                (when there is one)
  Compare / 4K options…           (the Better picture window)
"""

from __future__ import annotations

from pathlib import Path

import upscale


def _est(engine: str, paths: list[str], settings: dict) -> str:
    try:
        info = upscale.probe(paths[0])
        e = upscale.estimate(engine, info["h"] or 1080, info["duration"] or 1440, settings=settings)
        each = upscale.nice_time(e["seconds"])
    except Exception:  # noqa: BLE001 - only a hint
        each = {"fast": "~14 min", "best": "~18 h"}.get(engine, "many hours")
    return each + (" each" if len(paths) > 1 else "")


NAMES = {"fast": "Fast (Anime4K)", "best": "Best (Real-ESRGAN)", "smooth": "4K 144 (smooth motion)",
         "smooth_best": "4K 144 Best (smooth motion + Real-ESRGAN)"}


def queue(settings: dict, save, paths: list[str], engine: str) -> list[str]:
    """Add 4K copies of these files to the list (not 4K files themselves, not ones that have that copy already).
    Returns the files added."""
    todo = [p for p in paths if p and "4K" not in Path(p).parent.name and not upscale.out_path(p, engine).exists()]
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
    name = NAMES.get(engine, engine)
    window.status(f"4K copy {name}: {len(todo)} in the list - progress at the bottom of the window "
                  f"(made on {upscale.gpu_text(upscale.chosen_gpu(s))}).")
    if hasattr(window, "upscale_bar"):
        window.upscale_bar.refresh()


def add_actions(menu, parent, paths: list[str], window, mid: int | None = None, ep: int | None = None):
    paths = [str(p) for p in paths if p]
    if not paths:
        return
    s = window.m.settings
    menu.addSeparator()
    n = f" of {len(paths)} episodes" if len(paths) > 1 else ""
    fast = menu.addAction(f"Make a 4K copy{n} - Fast (Anime4K, {_est('fast', paths, s)})",
                          lambda: make(window, paths, "fast"))
    if not upscale.placebo_ffmpeg():
        fast.setEnabled(False)
        fast.setToolTip("Needs the full ffmpeg: winget install Gyan.FFmpeg")
    best = menu.addAction(f"Make a 4K copy{n} - Best (Real-ESRGAN, {_est('best', paths, s)})",
                          lambda: make(window, paths, "best"))
    if not upscale.esrgan_exe():
        best.setEnabled(False)
    hz = 120 if upscale.smooth_mult(s) == 5 else 144
    smooth = menu.addAction(f"Make a 4K {hz} copy{n} - smooth motion (RIFE + Anime4K, {_est('smooth', paths, s)})",
                            lambda: make(window, paths, "smooth"))
    smooth.setToolTip(f"In-between frames for a {hz} Hz screen, then 4K. Slow: best on a big graphics card.")
    if not (upscale.rife_exe() and upscale.placebo_ffmpeg()):
        smooth.setEnabled(False)
    sbest = menu.addAction(f"Make a 4K {hz} Best copy{n} - smooth motion + Real-ESRGAN "
                           f"({_est('smooth_best', paths, s)})", lambda: make(window, paths, "smooth_best"))
    sbest.setToolTip(f"The best picture and {hz} Hz motion: RIFE in-between frames, then Real-ESRGAN on every "
                     "picture shown. The slowest - meant for a big graphics card.")
    if not (upscale.rife_exe() and upscale.esrgan_exe()):
        sbest.setEnabled(False)
    menu.addAction(f"Estimates for {upscale.gpu_text(upscale.chosen_gpu(s))}").setEnabled(False)
    if len(paths) == 1:
        have = upscale.copies(paths[0])
        for eng, out in have.items():
            menu.addAction(f"Play the 4K copy ({out.stem.rsplit('[', 1)[-1].rstrip(']')})",
                           lambda o=str(out): window.play_file(o, mid, ep))
        if have:
            menu.addAction("Play the original (not the 4K copy)",
                           lambda: window.play_file(paths[0], mid, ep, original=True))

        def compare():
            import upscale_dialog
            upscale_dialog.UpscaleDialog(parent, source=paths[0], settings=s, save_settings=window.m.save_settings,
                                         colors=window.colors).exec()
        menu.addAction("Compare / 4K options…", compare)
