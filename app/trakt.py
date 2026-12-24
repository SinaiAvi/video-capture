"""Trakt.tv (TV shows and movies that aren't anime; Trakt is linked to IMDb/TMDB).

Sign-in uses Trakt's device flow: the app shows a short code, the user enters it at
trakt.tv/activate and approves - no redirect or browser hand-off needed. The token is stored
encrypted for this Windows user (DPAPI, like the AniList one) and renewed automatically.
No Qt here; blocking calls, run on the library's worker thread.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from anilist import _dpapi

API = "https://api.trakt.tv"
UA = "VideoCapture/1.3 (Trakt)"


class TraktAuthExpired(Exception):
    pass


class TraktError(Exception):
    pass


class TraktTokens:
    """trakt_account.json: {"user": {...}, "token": <DPAPI-encrypted JSON of the token response>}"""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> tuple[dict, dict] | None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return json.loads(_dpapi(bytes.fromhex(d["token"]), protect=False)), d["user"]
        except (OSError, ValueError, KeyError):
            return None

    def save(self, token: dict, user: dict):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"user": user, "token": _dpapi(json.dumps(token).encode(), protect=True).hex()}),
                       encoding="utf-8")
        tmp.replace(self.path)

    def clear(self):
        self.path.unlink(missing_ok=True)


class Trakt:
    def __init__(self, client_id: str, client_secret: str = "", token: dict | None = None, on_token=None):
        self.client_id, self.client_secret = client_id, client_secret
        self.token = token
        self.on_token = on_token  # called with a renewed token (to store it)

    # ------------------------------------------------------------------ HTTP
    def _call(self, method: str, path: str, body=None, auth: bool = True, retry_auth: bool = True):
        headers = {"Content-Type": "application/json", "trakt-api-version": "2", "trakt-api-key": self.client_id,
                   "User-Agent": UA}
        if auth and self.token:
            if self.token.get("created_at", 0) + self.token.get("expires_in", 0) - 3600 < time.time():
                self._refresh()
            headers["Authorization"] = "Bearer " + self.token["access_token"]
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(3):
            req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    time.sleep(min(30, int(e.headers.get("Retry-After") or 5)))
                    continue
                if e.code == 401 and auth and retry_auth and self.token and self.token.get("refresh_token"):
                    self._refresh()
                    return self._call(method, path, body, auth, retry_auth=False)
                if e.code == 401:
                    raise TraktAuthExpired("Trakt sign-in expired - connect again") from None
                raise TraktError(f"Trakt error {e.code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise TraktError("No connection to Trakt") from e
        raise TraktError("Trakt is busy - try again in a minute")

    def _refresh(self):
        body = {"refresh_token": self.token.get("refresh_token"), "client_id": self.client_id,
                "redirect_uri": "urn:ietf:wg:oauth:2.0:oob", "grant_type": "refresh_token"}
        if self.client_secret:
            body["client_secret"] = self.client_secret
        try:
            tok = self._call("POST", "/oauth/token", body, auth=False)
        except TraktError:
            raise TraktAuthExpired("Trakt sign-in expired - connect again") from None
        self.token = tok
        if self.on_token:
            self.on_token(tok)

    # ------------------------------------------------------------------ sign-in (device flow)
    def device_code(self) -> dict:
        """{device_code, user_code, verification_url, expires_in, interval}"""
        return self._call("POST", "/oauth/device/code", {"client_id": self.client_id}, auth=False)

    def poll_token(self, device_code: str) -> dict | None:
        """The token once the user approved; None while still waiting. Raises when denied/expired."""
        body = {"code": device_code, "client_id": self.client_id}
        if self.client_secret:
            body["client_secret"] = self.client_secret
        req = urllib.request.Request(API + "/oauth/device/token", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (400, 429):  # pending / slow down
                return None
            raise TraktError({404: "Invalid code", 409: "Code already used", 410: "Code expired - try again",
                              418: "Access denied"}.get(e.code, f"Trakt sign-in failed ({e.code})")) from None

    def me(self) -> dict:
        u = self._call("GET", "/users/me")
        return {"name": u.get("name") or u.get("username"), "username": u.get("username"),
                "slug": (u.get("ids") or {}).get("slug")}

    # ------------------------------------------------------------------ data
    def search(self, text: str, kinds: str = "show,movie") -> list[dict]:
        """[{kind, title, year, ids{trakt,imdb,tmdb,slug}}]"""
        q = urllib.parse.urlencode({"query": text, "limit": 12, "extended": "full"})
        out = []
        for r in self._call("GET", f"/search/{kinds}?{q}", auth=False) or []:
            kind = r.get("type")
            item = r.get(kind) or {}
            out.append({"kind": kind, "title": item.get("title"), "year": item.get("year"), "ids": item.get("ids") or {},
                        "episodes": item.get("aired_episodes"), "status": item.get("status"),
                        "genres": item.get("genres") or []})
        return out

    def mark_episode(self, show_trakt_id: int, season: int, episode: int) -> dict:
        body = {"shows": [{"ids": {"trakt": show_trakt_id},
                           "seasons": [{"number": season, "episodes": [{"number": episode}]}]}]}
        return self._call("POST", "/sync/history", body)

    def add_history(self, marks: list[dict]) -> dict:
        """Many watched items in ONE request: [{kind, trakt, season, episode, at (ms, optional)}]. With "at" Trakt gets
        the time it was really watched (Netflix's), not now."""
        def when(m):
            return ({"watched_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(m["at"] / 1000))}
                    if m.get("at") else {})
        shows: dict = {}
        movies = []
        for m in marks:
            if m["kind"] == "movie":
                movies.append({"ids": {"trakt": m["trakt"]}, **when(m)})
            else:
                seasons = shows.setdefault(m["trakt"], {})
                seasons.setdefault(m["season"], []).append({"number": m["episode"], **when(m)})
        body = {"movies": movies,
                "shows": [{"ids": {"trakt": t}, "seasons": [{"number": n, "episodes": eps} for n, eps in ss.items()]}
                          for t, ss in shows.items()]}
        return self._call("POST", "/sync/history", body)

    def scrobble(self, action: str, item: dict, progress: float) -> dict:
        """Live watching: action start / pause / stop; item {"show": {ids}, "episode": {season, number}} or
        {"movie": {ids}}; progress 0-100 (a stop at 80+ marks it watched; below, Trakt keeps the spot)."""
        if action not in ("start", "pause", "stop"):
            raise ValueError(action)
        return self._call("POST", f"/scrobble/{action}", {**item, "progress": round(float(progress), 2)})

    def mark_movie(self, movie_trakt_id: int) -> dict:
        return self._call("POST", "/sync/history", {"movies": [{"ids": {"trakt": movie_trakt_id}}]})

    def watched_shows(self) -> list[dict]:
        """Shows the user watched: [{show, last_watched_at, seasons:[{number, episodes:[{number}]}]}]"""
        return self._pages("/sync/watched/shows?extended=full")

    def watched_movies(self) -> list[dict]:
        """Movies the user watched: [{movie, last_watched_at, plays}]"""
        return self._pages("/sync/watched/movies?extended=full")

    def _pages(self, path: str, per: int = 250) -> list[dict]:
        """Every page of a list (paged since 2026-07; a server that sends everything at once is fine too)."""
        out: list[dict] = []
        for page in range(1, 41):
            got = self._call("GET", f"{path}&limit={per}&page={page}") or []
            if page > 1 and got and got[0] == out[0]:
                break                 # (the page number was ignored: the same list again)
            out += got
            if len(got) != per:
                break
        return out

    def images(self, kind: str, trakt_id: int) -> dict:
        """{"poster", "fanart", "banner", "thumb", ...} picture URLs of a show / movie (Trakt keeps them; no other
        key needed). Trakt gives them without "https://"."""
        r = self._call("GET", f"/{'movies' if kind == 'movie' else 'shows'}/{trakt_id}?extended=images",
                       auth=False) or {}
        out = {}
        for name, urls in (r.get("images") or {}).items():
            if urls:
                u = urls[0]
                out[name] = u if u.startswith("http") else "https://" + u
        return out

    def show_progress(self, show_trakt_id: int) -> dict:
        """{aired, completed, next_episode{season, number, title}, last_episode{...}}"""
        return self._call("GET", f"/shows/{show_trakt_id}/progress/watched?hidden=false&specials=false") or {}
