"""Where to watch a show - from what this app actually knows (no paid catalog service): the episodes on this PC (and
their 4K copies), its aniplus page (Hebrew subtitles), and Netflix when it was watched there by someone at home
(the Netflix id learned by the history sync; or the same name). Show page → "Where to watch"."""

from __future__ import annotations



import id_map


def options(lib, netflix, mid: int, downloaded: dict) -> list[tuple[str, str]]:
    """[(text, target)]: target "play" (this PC), or a web address."""
    out = []
    if downloaded:
        n4k = 0
        try:
            import upscale
            n4k = sum(1 for p in downloaded.values() if p and upscale.pick_copy(p, 0))
        except Exception:   # noqa: BLE001
            pass
        out.append((f"This PC: {len(downloaded)} episode{'s' if len(downloaded) != 1 else ''}"
                    + (f" ({n4k} in 4K)" if n4k else ""), "play"))
    sh = lib.shows.get(str(mid))
    if sh and sh.get("anime_id"):
        out.append(("aniplus (Hebrew subtitles)", f"https://aniplus.co/anime/{sh['anime_id']}"))
    else:
        out.append(("aniplus: search (Hebrew subtitles)", lib.episode_url(mid, 1)))
    for k in netflix_ids_for(lib, netflix, mid):
        who = netflix_who(netflix, k)
        out.append((f"Netflix" + (f" (watched by {', '.join(who)})" if who else ""),
                    f"https://www.netflix.com/title/{k}"))
    return out


def netflix_ids_for(lib, netflix, mid: int) -> list[str]:
    ids = [k.split("|")[0] for k, v in (getattr(lib, "netflix_ids", {}) or {}).items() if int(v) == int(mid)]
    if not ids and netflix is not None:     # never synced to this show: the same name in the Netflix history
        names = {id_map.norm(n) for n in id_map.build(lib).get(int(mid), {}).get("names", [])}
        for p in netflix.profiles.values():
            for i in p.get("items") or []:
                if i.get("show") and id_map.norm(i["show"]) in names and str(i.get("showId")) not in ids:
                    ids.append(str(i["showId"]))
    return list(dict.fromkeys(ids))


def netflix_who(netflix, show_id: str) -> list[str]:
    if netflix is None:
        return []
    from netflix import base_name
    return sorted({base_name(p.get("name") or "") for p in netflix.profiles.values()
                   if any(str(i.get("showId")) == str(show_id) for i in p.get("items") or [])})


def menu(page, mid: int):
    """The show page's Where to watch menu."""
    import webbrowser
    from PySide6.QtGui import QCursor
    from PySide6.QtWidgets import QMenu
    w = page.w
    try:
        dl = w.lib.downloaded(w.m.items).get(mid, {})
    except Exception:   # noqa: BLE001
        dl = {}
    m = QMenu(page)
    for text, target in options(w.lib, getattr(w, "netflix", None), mid, dl):
        if target == "play":
            m.addAction(text, page.play_downloaded)
        else:
            m.addAction(text, lambda u=target: webbrowser.open(u))
    m.exec(QCursor.pos())



