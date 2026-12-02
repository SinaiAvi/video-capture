"""What the tray icon's right-click menu shows: quick status of downloads, auto-download, 4K copies and Netflix,
plus a few actions. Built on the UI thread every few seconds (build) and handed to the tray as plain data; the tray
thread only draws it. A chosen action comes back as "act:<name>" through the tray's event queue (run).

Menu data: ("info", text) greyed line · ("item", text, action) · ("sep",) · ("sub", text, [entries]) ·
("default", text, action) the bold first line."""

from __future__ import annotations

import time
from pathlib import Path

MAX_LINES = 8


def _short(text: str, n: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _when(t: float) -> str:
    if not t:
        return "never"
    lt = time.localtime(t)
    today = time.localtime()
    return time.strftime("%H:%M" if lt[:3] == today[:3] else "%d/%m %H:%M", lt)


def downloads_part(w) -> list:
    o = w.m.overall()
    if o["running"]:
        speed = o.get("speed") or 0
        text = f"Downloads: {o['running']} running · {o['percent']:.0f}%" + (
            f" · {speed / 2**20:.1f} MB/s" if speed else "")
    else:
        waiting = sum(1 for it in w.m.items if it.get("job_state") in ("queued", "paused"))
        text = "Downloads: none running" + (f" · {waiting} waiting" if waiting else "")
    return [("info", text)]


def auto_part(w) -> list:
    from anilist import title_of
    auto = w.auto
    lib = w.lib
    if auto.paused():
        state = "paused"
    elif not lib.auto_shows and not auto.waiting:
        state = "no shows"
    elif auto.jobs:
        state = "working"
    elif auto._wants_auto():
        state = "on"
    else:
        state = "waiting for its hours"
    sub: list = [("info", f"Status: {state}")]
    for job in sorted(auto.jobs.values(), key=lambda j: j["start"]):
        sub.append(("info", _short("Now: " + (job.get("label") or job.get("url") or ""))))
    if auto.waiting:
        sub.append(("info", f"In line ({len(auto.waiting)}):"))
        for x in auto.waiting[:MAX_LINES]:
            sub.append(("info", _short("   " + (x[1] or x[0]))))
        if len(auto.waiting) > MAX_LINES:
            sub.append(("info", f"   +{len(auto.waiting) - MAX_LINES} more"))
    if auto.retry:
        sub.append(("info", f"Trying again later: {len(auto.retry)}"))
    if lib.auto_shows:
        sub.append(("info", f"Shows ({len(lib.auto_shows)}):"))
        names = sorted((title_of(lib.media_for(m)) or f"#{m}", m) for m in lib.auto_shows)
        for name, mid in names[:MAX_LINES]:
            e = lib.entries.get(mid) or {}
            total = (e.get("media") or {}).get("episodes")
            sub.append(("info", _short(f"   {name}  ·  {e.get('progress') or 0}/{total or '?'}")))
        if len(names) > MAX_LINES:
            sub.append(("info", f"   +{len(names) - MAX_LINES} more"))
    if auto.history:
        h = auto.history[0]
        sub.append(("info", _short(f"Last: {'✓' if h['ok'] else '✗'} {h['label']} - {h['text']}")))
    sub.append(("sep",))
    sub.append(("item", "Resume auto-download" if auto.paused() else "Pause auto-download",
                "auto_resume" if auto.paused() else "auto_pause"))
    sub.append(("item", "Run now (ignore the hours)", "auto_run"))
    sub.append(("item", "Open the Auto-download page", "auto_page"))
    head = f"Auto-download: {state}" + (f" · {len(auto.waiting)} in line" if auto.waiting else "")
    return [("sub", head, sub)]


def upscale_part(w) -> list:
    import upscale
    js = upscale._jobs
    live = [j for j in js.jobs if j["status"] in ("running", "queued", "paused", "failed")] if js else []
    sub: list = []
    run = next((j for j in live if j["status"] == "running"), None)
    for j in live[:MAX_LINES]:
        done, total, fps = j.get("done", 0), j.get("total", 0), j.get("fps", 0.0)
        if j["status"] == "running":
            bit = f"{100 * done / total:.0f}%" if total else "starting"
            if fps and total:
                bit += f", {upscale.nice_time((total - done) / fps)} left"
        elif j["status"] == "paused":
            bit = "paused" + (f" at {100 * done / total:.0f}%" if total else "")
        elif j["status"] == "failed":
            bit = "failed"
        else:
            bit = "waiting"
        sub.append(("info", _short(f"{Path(j['src']).stem}", 48) + f"  ·  {bit}"))
    if len(live) > MAX_LINES:
        sub.append(("info", f"+{len(live) - MAX_LINES} more"))
    if not live:
        sub.append(("info", "Nothing being made"))
    sub.append(("sep",))
    first = run or (live[0] if live else None)
    if first is not None:
        sub.append(("item", "Go on" if first["status"] in ("paused", "failed") else "Pause",
                    "4k_toggle"))
    sub.append(("item", "All 4K files…", "4k_list"))
    if run is not None and run.get("total"):
        head = f"4K: {100 * run['done'] / run['total']:.0f}%" + (f" · +{len(live) - 1} waiting" if len(live) > 1
                                                                  else "")
    elif live:
        head = f"4K: {len(live)} waiting" + (" (paused)" if all(j["status"] == "paused" for j in live) else "")
    else:
        head = "4K copies: none"
    return [("sub", head, sub)]


def netflix_part(w) -> list:
    nf = getattr(w, "netflix", None)
    if nf is None:
        return []
    last = max((p.get("last_sync") or 0 for p in nf.profiles.values()), default=0)
    sub: list = [("info", "Syncing now…" if nf.busy else f"Last sync: {_when(last)}")]
    for name, rec in sorted((p.get("name") or "?", p) for p in nf.profiles.values()):
        sub.append(("info", _short(f"   {name}: {_when(rec.get('last_sync') or 0)}"
                                   + (" (error)" if rec.get("error") else ""))))
    sub.append(("sep",))
    sub.append(("item", "Sync now", "netflix_sync"))
    return [("sub", "Netflix: syncing…" if nf.busy else f"Netflix: synced {_when(last)}", sub)]


def build(w) -> list:
    """The whole menu (each part on its own: one failing only drops that part)."""
    out: list = [("default", "Open Video Capture", "show"), ("sep",)]
    for part in (downloads_part, auto_part, upscale_part, netflix_part):
        try:
            out += part(w)
        except Exception:  # noqa: BLE001 - the menu must always open
            pass
    out += [("sep",), ("item", "Settings…", "settings"), ("item", "Exit", "exit")]
    return out


def run(w, action: str):
    """A menu action chosen in the tray (on the UI thread)."""
    import upscale
    if action == "auto_pause":
        w.auto.set_paused(True)
        w.status("Auto-download paused")
    elif action == "auto_resume":
        w.auto.set_paused(False)
        w.status("Auto-download on")
    elif action == "auto_run":
        w.auto.run_now()
        w.status("Auto-download: fetching now")
    elif action == "auto_page":
        w.show_window()
        w.show_page("auto")
    elif action == "4k_toggle":
        js = upscale.jobs(w.m.settings, w.m.save_settings)
        live = [j for j in js.jobs if j["status"] in ("running", "queued", "paused", "failed")]
        j = next((x for x in live if x["status"] == "running"), None) or (live[0] if live else None)
        if j is not None:
            (js.resume if j["status"] in ("paused", "failed") else js.pause)(j["id"])
    elif action == "4k_list":
        import upscale_dialog
        w.show_window()
        upscale_dialog.open_jobs_window(w, w.m.settings, w.m.save_settings, w.colors)
    elif action == "netflix_sync":
        msg = w.netflix_sync_now(by_hand=True)
        w.tray.notify("Netflix", msg)
    elif action == "settings":
        w.show_window()
        w.open_settings()
