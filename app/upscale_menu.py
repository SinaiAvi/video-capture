"""“Make a 4K copy” right in the right-click menus (show page episodes, On this PC, Downloads → Finished), without
going through the comparison window. Several files at once = one job each, made one after another.

  Make a 4K copy - Fast (Anime4K, ~14 min an episode)
  Make a 4K copy - Best (Real-ESRGAN, ~18 h an episode)
  Play the 4K copy                (when there is one)
  Compare / 4K options…           (the Better picture window)
"""

from __future__ import annotations

from pathlib import Path

import upscale


def _est(engine: str, paths: list[str], settings: dict) -> str:
    try:
        info = upscale.probe(paths[0])
        e = upscale.estimate(engine, info["h"] or 1080, info["duration"] or 1440, settings.get("upscale_speed"))
        each = upscale.nice_time(e["seconds"])
    except Exception:  # noqa: BLE001 - only a hint
        each = "~14 min" if engine == "fast" else "~18 h"
    return each + (" each" if len(paths) > 1 else "")


def make(window, paths: list[str], engine: str):
    """Queue 4K copies of these files (skips 4K files themselves and ones that already have that copy)."""
    s, save = window.m.settings, window.m.save_settings
    todo = [p for p in paths if "4K" not in Path(p).parent.name and not upscale.out_path(p, engine).exists()]
    if not todo:
        window.status("They have a 4K copy already (in the 4K folder next to the episode).")
        return
    jobs = upscale.jobs(s, save)
    level = s.get("player_anime4k") or "balanced"
    for p in todo:
        jobs.add(p, engine, level)
    name = "Fast (Anime4K)" if engine == "fast" else "Best (Real-ESRGAN)"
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
    if len(paths) == 1:
        for eng in ("fast", "best"):
            out = upscale.out_path(paths[0], eng)
            if out.exists():
                menu.addAction(f"Play the 4K copy ({out.stem.rsplit('[', 1)[-1].rstrip(']')})",
                               lambda o=str(out): window.play_file(o, mid, ep))

        def compare():
            import upscale_dialog
            upscale_dialog.UpscaleDialog(parent, source=paths[0], settings=s, save_settings=window.m.save_settings,
                                         colors=window.colors).exec()
        menu.addAction("Compare / 4K options…", compare)
