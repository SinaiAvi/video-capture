"""Watching statistics for the Stats page: no Qt here, so it can be tested offline.

Sources
  * the user's AniList list (`Library.entries`): progress per show, status
  * AniList details for every show on the list (episode length, genres, main studios) - one batched query,
    cached in `<data>\\cache\\stats.json`, refreshed weekly (new shows are fetched at once)
  * AniList list activity ("watched episode 3 - 5 of X", "completed X") - dates of every episode marked, any
    device (this PC, the phone, the AniList site); last ~400 days, cached, refreshed every hour
  * this PC's own watch history (`Library.local_progress`) for videos that are NOT on AniList (TV, movies):
    files marked watched with the time they were finished

compute() turns all of it into one dict the page shows: total hours, shows finished, episodes this week / month,
current + longest streak, episodes per week (last 12 weeks), genres, studios, and a year in review.
"""

import json
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

DETAILS_QUERY = """query ($ids: [Int], $page: Int) { Page(page: $page, perPage: 50) {
  pageInfo { hasNextPage } media(id_in: $ids, type: ANIME) { id duration episodes format genres
  studios(isMain: true) { nodes { name } } } } }"""
ACTIVITY_QUERY = """query ($u: Int, $page: Int, $since: Int) { Page(page: $page, perPage: 50) {
  pageInfo { hasNextPage } activities(userId: $u, type: ANIME_LIST, sort: ID_DESC, createdAt_greater: $since) {
  ... on ListActivity { id createdAt status progress media { id } } } } }"""
DETAILS_TTL = 7 * 86400
ACTIVITY_TTL = 3600
HISTORY_DAYS = 400
DEFAULT_MINUTES = 24       # an episode when AniList doesn't know its length


# ---------------------------------------------------------------------------- cache + fetching
class StatsCache:
    """cache/stats.json: {"details": {id: {...}}, "details_at": t, "activity": [...], "activity_at": t, "user": id}"""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "cache" / "stats.json"
        try:
            self.d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}
        self.d.setdefault("details", {})
        self.d.setdefault("activity", [])

    @property
    def details(self) -> dict[int, dict]:
        return {int(k): v for k, v in self.d["details"].items()}

    @property
    def activity(self) -> list[dict]:
        return self.d["activity"]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def missing_details(self, ids, now: float | None = None) -> list[int]:
        now = now or time.time()
        if now - self.d.get("details_at", 0) > DETAILS_TTL:
            return sorted(ids)
        have = self.d["details"]
        return sorted(i for i in ids if str(i) not in have)

    def activity_stale(self, user_id, now: float | None = None) -> bool:
        return (self.d.get("user") != user_id or (now or time.time()) - self.d.get("activity_at", 0) > ACTIVITY_TTL)

    def update(self, details: dict | None = None, activity: list | None = None, user_id=None, full_details=False):
        now = time.time()
        if details is not None:
            if full_details:
                self.d["details"] = {}
                self.d["details_at"] = now
            self.d["details"].update({str(k): v for k, v in details.items()})
            self.d.setdefault("details_at", now)
        if activity is not None:
            self.d["activity"], self.d["activity_at"], self.d["user"] = activity, now, user_id
        self.save()


def fetch_details(api, ids: list[int]) -> dict[int, dict]:
    """{id: {duration, episodes, format, genres, studios}} for AniList ids (50 per request)."""
    out = {}
    for i in range(0, len(ids), 50):
        page = 1
        while page <= 3:
            d = api.query(DETAILS_QUERY, {"ids": ids[i:i + 50], "page": page}, auth=False)["Page"]
            for m in d.get("media") or []:
                out[m["id"]] = {"duration": m.get("duration"), "episodes": m.get("episodes"),
                                "format": m.get("format"), "genres": m.get("genres") or [],
                                "studios": [s["name"] for s in ((m.get("studios") or {}).get("nodes") or [])]}
            if not (d.get("pageInfo") or {}).get("hasNextPage"):
                break
            page += 1
    return out


def fetch_activity(api, user_id: int, days: int = HISTORY_DAYS, max_pages: int = 30) -> list[dict]:
    """The user's list activity of the last `days` days: [{t, id, status, progress}] newest first."""
    since = int(time.time()) - days * 86400
    out, page = [], 1
    while page <= max_pages:
        d = api.query(ACTIVITY_QUERY, {"u": user_id, "page": page, "since": since}, auth=False)["Page"]
        for a in d.get("activities") or []:
            if a and a.get("createdAt") and a.get("media"):
                out.append({"t": a["createdAt"], "id": a["media"]["id"], "status": a.get("status") or "",
                            "progress": a.get("progress")})
        if not (d.get("pageInfo") or {}).get("hasNextPage"):
            break
        page += 1
    return out


# ---------------------------------------------------------------------------- activity -> episodes
def _range(progress) -> tuple[int, int] | None:
    """"3 - 5" -> (3, 5); "4" -> (4, 4); None/"" -> None."""
    nums = [int(x) for x in re.findall(r"\d+", str(progress or ""))]
    if not nums:
        return None
    return (nums[0], nums[-1]) if nums[-1] >= nums[0] else (nums[-1], nums[0])


FINISH_GAP = 3 * 86400       # "completed" right after the last episodes marked = the last ones watched now
FINISH_SEEN = 30 * 86400     # a show counts as finished then only if episodes of it were marked shortly before
FINISH_MAX_EPS = 3


def episode_events(activity: list[dict], details: dict[int, dict], entries: dict[int, dict]) -> list[dict]:
    """Activities -> [{t, id, eps, finished}], oldest first. "watched episode 3 - 5" = 3 episodes.
    "completed" = the few episodes after the last one marked (only if that was within 3 days); finished=True
    only if episodes of the show were marked in the 30 days before - so past shows entered as history
    ("completed" with no episodes before, or months after episode 1) don't count as watched now."""
    events, last = [], {}     # last: id -> (episode, time)
    for a in sorted(activity, key=lambda x: x["t"]):
        mid, st = a["id"], (a.get("status") or "").lower()
        if "episode" in st:   # watched / rewatched episode
            r = _range(a.get("progress"))
            if r:
                events.append({"t": a["t"], "id": mid, "eps": r[1] - r[0] + 1, "finished": False})
                last[mid] = (r[1], a["t"])
        elif st.startswith("completed") or st == "rewatched":
            total = (details.get(mid) or {}).get("episodes") or \
                ((entries.get(mid) or {}).get("media") or {}).get("episodes")
            ep, when = last.get(mid, (None, 0))
            eps = 0
            if ep is not None and total and a["t"] - when <= FINISH_GAP:
                eps = max(0, min(FINISH_MAX_EPS, total - ep))
            events.append({"t": a["t"], "id": mid, "eps": eps,
                           "finished": ep is not None and a["t"] - when <= FINISH_SEEN})
            last[mid] = (total or ep or 0, a["t"])
    return events


def local_events(local_progress: dict, is_anilist) -> list[dict]:
    """Files watched on this PC that AniList doesn't count (TV, movies, unlinked anime): [{t, minutes, name}].
    is_anilist(path) -> True when the file belongs to an AniList show (its episode is already in the activity)."""
    out = []
    for path, p in local_progress.items():
        if not p.get("watched") or not p.get("updated"):
            continue
        try:
            if is_anilist(path):
                continue
        except Exception:   # noqa: BLE001
            pass
        out.append({"t": p["updated"], "minutes": (p.get("dur") or 0) / 60, "name": Path(path).stem})
    return out


# ---------------------------------------------------------------------------- streaks
def streaks(days: set[date], today: date) -> tuple[int, int]:
    """(current, longest) runs of consecutive days with at least one episode. The current streak is still
    alive if the last episode was yesterday (today isn't over yet)."""
    if not days:
        return 0, 0
    longest = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev is not None and (d - prev).days == 1 else 1
        longest = max(longest, run)
        prev = d
    cur = 0
    d = today if today in days else today - timedelta(days=1)
    while d in days:
        cur += 1
        d -= timedelta(days=1)
    return cur, longest


# ---------------------------------------------------------------------------- everything
def minutes_per_episode(mid: int, details: dict[int, dict]) -> float:
    return float((details.get(mid) or {}).get("duration") or DEFAULT_MINUTES)


def compute(entries: dict[int, dict], details: dict[int, dict], activity: list[dict],
            local: list[dict] | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    today = datetime.fromtimestamp(now).date()
    local = local or []

    # ---- totals from the list (everything ever watched, as AniList counts it)
    anime_min, episodes, finished = 0.0, 0, 0
    genre_n, genre_min, studio_n = Counter(), Counter(), Counter()
    status_n = Counter()
    for mid, e in entries.items():
        st, prog = e.get("status"), e.get("progress") or 0
        if not st:
            continue
        status_n[st] += 1
        if st == "COMPLETED":
            finished += 1
        if prog <= 0:
            continue
        mins = prog * minutes_per_episode(mid, details)
        anime_min += mins
        episodes += prog
        d = details.get(mid) or {}
        for g in d.get("genres") or []:
            genre_n[g] += 1
            genre_min[g] += mins
        for s in (d.get("studios") or [])[:2]:
            studio_n[s] += 1
    local_min = sum(x["minutes"] for x in local)

    # ---- dated episodes (AniList activity + this PC's non-AniList videos)
    events = episode_events(activity, details, entries)
    per_day: dict[date, float] = defaultdict(float)       # episodes per day
    min_day: dict[date, float] = defaultdict(float)       # minutes per day
    for ev in events:
        d = datetime.fromtimestamp(ev["t"]).date()
        if ev["eps"]:
            per_day[d] += ev["eps"]
            min_day[d] += ev["eps"] * minutes_per_episode(ev["id"], details)
    for x in local:
        d = datetime.fromtimestamp(x["t"]).date()
        per_day[d] += 1
        min_day[d] += x["minutes"]
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    this_week = sum(n for d, n in per_day.items() if d >= week_start)
    this_month = sum(n for d, n in per_day.items() if d >= month_start)
    cur, longest = streaks({d for d, n in per_day.items() if n > 0}, today)
    weeks = []   # last 12 weeks, oldest first: (monday, episodes)
    for k in range(11, -1, -1):
        mon = week_start - timedelta(weeks=k)
        weeks.append((mon, sum(n for d, n in per_day.items() if mon <= d < mon + timedelta(days=7))))

    # ---- year in review (this calendar year)
    year = today.year
    y_eps, y_min, y_show, y_genre, y_month = 0, 0.0, Counter(), Counter(), Counter()
    y_finished = []
    for ev in events:
        dt = datetime.fromtimestamp(ev["t"])
        if dt.year != year:
            continue
        if ev["finished"]:
            y_finished.append(ev["id"])
        if not ev["eps"]:
            continue
        m = ev["eps"] * minutes_per_episode(ev["id"], details)
        y_eps += ev["eps"]
        y_min += m
        y_show[ev["id"]] += ev["eps"]
        y_month[dt.month] += ev["eps"]
        for g in (details.get(ev["id"]) or {}).get("genres") or []:
            y_genre[g] += ev["eps"]
    for x in local:
        dt = datetime.fromtimestamp(x["t"])
        if dt.year == year:
            y_eps += 1
            y_min += x["minutes"]
            y_month[dt.month] += 1
    y_days = {d for d in per_day if d.year == year and per_day[d] > 0}
    _, y_longest = streaks(y_days, today)
    review = {
        "year": year, "episodes": int(y_eps), "hours": y_min / 60, "finished": list(dict.fromkeys(y_finished)),
        "top_show": y_show.most_common(1)[0] if y_show else None,
        "top_genre": y_genre.most_common(1)[0][0] if y_genre else None,
        "busiest_month": y_month.most_common(1)[0] if y_month else None,
        "days": len(y_days), "longest_streak": y_longest,
        "first_day": min(y_days) if y_days else None,
    }
    return {
        "hours": (anime_min + local_min) / 60, "anime_hours": anime_min / 60, "other_hours": local_min / 60,
        "episodes": episodes, "finished": finished, "statuses": dict(status_n),
        "this_week": int(this_week), "this_month": int(this_month),
        "week_minutes": sum(m for d, m in min_day.items() if d >= week_start),
        "streak": cur, "longest_streak": longest, "watched_today": per_day.get(today, 0) > 0,
        "weeks": weeks,
        "genres": [(g, n, genre_min[g] / 60) for g, n in genre_n.most_common(12)],
        "studios": studio_n.most_common(10),
        "review": review,
        "has_activity": bool(events) or bool(local),
        "missing_details": sum(1 for mid, e in entries.items() if (e.get("progress") or 0) > 0 and mid not in details),
    }


# ---- everything watched (the watch log: every source, not only AniList)
LOG_MINUTES = {"anime": 24, "show": 42, "movie": 110, "unlinked": 30}


def watch_review(events: list[dict], year: int) -> dict:
    """A year of the watch log: totals, estimated hours, top shows / movies, per person (Netflix profiles; the rest
    is "this PC"), per source and per month."""
    ev = [e for e in events if datetime.fromtimestamp(e["t"]).year == year]
    out = {"year": year, "total": len(ev), "episodes": 0, "movies": 0, "anime": 0, "hours": 0.0,
           "top": [], "movies_list": [], "who": [], "sources": [], "months": [0] * 13, "busiest_month": None}
    shows: dict[str, int] = {}
    who: dict[str, int] = {}
    src: dict[str, int] = {}
    movies: list[str] = []
    for e in ev:
        k = e.get("kind") or "unlinked"
        out["hours"] += LOG_MINUTES.get(k, 30) / 60
        if k == "movie":
            out["movies"] += 1
            if e["title"] not in movies:
                movies.append(e["title"])
        else:
            out["episodes"] += 1
            if k == "anime":
                out["anime"] += 1
            shows[e["title"]] = shows.get(e["title"], 0) + 1
        for w in e.get("who") or ["this PC"]:
            who[w] = who.get(w, 0) + 1
        s = e.get("source") or "app"
        s = "Netflix" if s == "Netflix" else ("phone / TV" if s.startswith("phone") else
                                              ("PC player" if s in ("Video Capture player", "player") else s))
        src[s] = src.get(s, 0) + 1
        out["months"][datetime.fromtimestamp(e["t"]).month] += 1
    out["top"] = sorted(shows.items(), key=lambda x: -x[1])[:8]
    out["movies_list"] = movies[-12:]
    out["who"] = sorted(who.items(), key=lambda x: -x[1])
    out["sources"] = sorted(src.items(), key=lambda x: -x[1])
    m = max(range(1, 13), key=lambda i: out["months"][i])
    out["busiest_month"] = (m, out["months"][m]) if out["months"][m] else None
    return out
