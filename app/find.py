"""Find a movie or series and where to watch it: this PC, Netflix in Israel, free and legal sites. No Qt here.

- Titles: Trakt's search (English names). A Hebrew name is looked up on Wikidata, which knows the official Hebrew
  AND English names - often not a translation of each other ("מת לחיות" = Die Hard) - and the title's Netflix page.
- On Netflix in Israel right now: TMDB (data by JustWatch), with the user's own free TMDB token. Without it the
  Netflix page is offered, not confirmed.
- Free: what TMDB lists as free in Israel; old public-domain films on the Internet Archive; for Israeli titles a
  search of Kan / Mako / 13.
- Watchlist (find.json): checked once a day; "now on Netflix" is reported once.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import id_map

log = logging.getLogger("vc.find")
UA = "VideoCapture/1.3 (personal media library)"
WIKIDATA = "https://www.wikidata.org/w/api.php"
TMDB = "https://api.themoviedb.org/3"
ARCHIVE = "https://archive.org/advancedsearch.php"
REGION = "IL"
EPISODE = "Q21191270"               # Wikidata: television series episode
ARCHIVE_LAST_YEAR = 1977            # later films are practically never public domain, whatever an uploader wrote
CHECK_EVERY = 20 * 3600
SITES = (("Kan", "kan.org.il"), ("Mako", "mako.co.il"), ("Channel 13", "13tv.co.il"))


class FindError(Exception):
    pass


class Busy(FindError):
    """The site asked for a pause (HTTP 429)."""


def is_hebrew(text: str) -> bool:
    return any("א" <= ch <= "ת" for ch in text or "")


def http_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            b = Busy("busy")
            try:
                b.wait = min(600, int(e.headers.get("Retry-After") or 60))
            except ValueError:
                b.wait = 60
            raise b from None
        raise FindError(f"error {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise FindError("no connection") from e


def _claims(entity: dict, prop: str) -> list:
    out = []
    for c in (entity.get("claims") or {}).get(prop) or []:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        out.append(v.get("id") if isinstance(v, dict) and "id" in v else v)
    return [v for v in out if v]


def trakt_item(kind: str, d: dict) -> dict:
    ids = d.get("ids") or {}
    poster = ((d.get("images") or {}).get("poster") or [""])[0]
    if poster and not poster.startswith("http"):
        poster = "https://" + poster
    return {"kind": kind, "title": d.get("title") or "", "he": "", "year": d.get("year"), "imdb": ids.get("imdb") or "",
            "trakt": ids.get("trakt"), "tmdb": ids.get("tmdb"), "overview": d.get("overview") or "",
            "genres": d.get("genres") or [], "rating": d.get("rating") or 0, "poster": poster,
            "country": (d.get("country") or "").lower(), "netflix": ""}


class Finder:
    def __init__(self, data_dir: Path, trakt, get=http_json):
        """trakt(): a trakt.Trakt to ask (public data, no sign-in). get: http_json (tests give their own)."""
        self.dir, self.trakt, self.get = Path(data_dir), trakt, get
        self._cache: dict[str, tuple[float, object]] = {}
        self._wikidata_until = 0.0
        self._lock = threading.Lock()
        self.notes: list[str] = []            # what the last search couldn't ask
        d = self._read("find.json")
        self.want: list[dict] = d.get("want") or []
        self.last_check = d.get("last_check") or 0
        self.token = self._load_token()

    # ------------------------------------------------------------------ files
    def _read(self, name: str) -> dict:
        try:
            d = json.loads((self.dir / name).read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, d: dict):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.dir / name)

    def save(self):
        self._write("find.json", {"want": self.want, "last_check": self.last_check})

    def _load_token(self) -> str:
        try:
            from anilist import _dpapi
            return _dpapi(bytes.fromhex(self._read("tmdb_account.json")["token"]), protect=False).decode()
        except Exception:   # noqa: BLE001 - none saved, or another Windows user's
            return ""

    def connect_tmdb(self, token: str):
        """Checks the token and that TMDB covers Israel, then keeps it encrypted. Raises FindError with the reason."""
        token = "".join((token or "").split())
        if not token.startswith("eyJ"):
            raise FindError("That isn't the API Read Access Token - it's the long one that starts with eyJ.")
        try:
            r = self.get(f"{TMDB}/watch/providers/regions", {"Authorization": "Bearer " + token})
        except Busy:
            raise FindError("TMDB is busy - try again in a minute.") from None
        except FindError as e:
            raise FindError("TMDB didn't accept this token." if "401" in str(e) else f"TMDB: {e}") from None
        if not any(x.get("iso_3166_1") == REGION for x in r.get("results") or []):
            raise FindError("TMDB has no streaming data for Israel.")
        from anilist import _dpapi
        self._write("tmdb_account.json", {"token": _dpapi(token.encode(), protect=True).hex()})
        self.token = token

    # ------------------------------------------------------------------ Wikidata (names, Netflix page)
    def _wikidata(self, search: str, limit: int) -> list[dict]:
        """[{imdb, en, he, netflix}] best match first; two requests, remembered for a day."""
        with self._lock:
            hit = self._cache.get(search)
            if hit and time.time() - hit[0] < 86400:
                return hit[1]
            if time.time() < self._wikidata_until:
                raise Busy("busy")
            try:
                r = self.get(WIKIDATA + "?" + urllib.parse.urlencode(
                    {"action": "query", "list": "search", "srlimit": limit, "srsearch": search, "format": "json",
                     "formatversion": 2}))
                ids = [x["title"] for x in (r.get("query") or {}).get("search") or []]
                ents = {}
                if ids:
                    ents = self.get(WIKIDATA + "?" + urllib.parse.urlencode(
                        {"action": "wbgetentities", "ids": "|".join(ids), "props": "labels|claims",
                         "languages": "he|en|mul", "format": "json", "formatversion": 2})).get("entities") or {}
            except Busy as e:
                self._wikidata_until = time.time() + getattr(e, "wait", 60)
                raise
            out = []
            for i in ids:
                e = ents.get(i) or {}
                imdb = next((x for x in _claims(e, "P345") if str(x).startswith("tt")), "")
                if not imdb or EPISODE in _claims(e, "P31"):
                    continue
                lab = {k: (v or {}).get("value") or "" for k, v in (e.get("labels") or {}).items()}
                out.append({"imdb": imdb, "en": lab.get("en") or lab.get("mul") or "", "he": lab.get("he") or "",
                            "netflix": str(next(iter(_claims(e, "P1874")), ""))})
            self._cache[search] = (time.time(), out)
            return out

    # ------------------------------------------------------------------ search
    def _by_imdb(self, imdb: str) -> dict | None:
        for r in self.trakt()._call("GET", f"/search/imdb/{imdb}?extended=full,images", auth=False) or []:
            if r.get("type") in ("movie", "show"):
                return trakt_item(r["type"], r[r["type"]])
        return None

    def search(self, text: str, limit: int = 10) -> list[dict]:
        text = " ".join((text or "").split())
        self.notes = []
        if not text:
            return []
        out: list[dict] = []
        hebrew = is_hebrew(text)
        if hebrew:              # the title with that Hebrew name, under its real English one
            try:
                found = self._wikidata(text.replace(":", " ") + " haswbstatement:P345", 12)[:limit]
                with ThreadPoolExecutor(4) as ex:
                    for w, it in zip(found, ex.map(lambda w: self._by_imdb(w["imdb"]), found)):
                        if it:
                            out.append({**it, "he": w["he"], "netflix": w["netflix"]})
            except FindError:
                self.notes.append("Hebrew names can't be looked up right now - try again in a minute, or the "
                                  "English name.")
        q = urllib.parse.urlencode({"query": text, "limit": limit, "extended": "full,images"})
        have = {(i["kind"], i["trakt"]) for i in out}
        for r in self.trakt()._call("GET", f"/search/movie,show?{q}", auth=False) or []:
            it = trakt_item(r.get("type"), r.get(r.get("type")) or {})
            if it["trakt"] and (it["kind"], it["trakt"]) not in have:
                out.append(it)
        want = id_map.norm(text)
        out.sort(key=lambda i: want not in (id_map.norm(i["he"]), id_map.norm(i["title"])))   # exactly that name first
        out = out[:limit]
        rest =[i for i in out if i["imdb"] and not i["he"] and not i["netflix"]]
        if rest:                # English search: the Hebrew name (files on this PC, Israeli sites) and Netflix page
            try:
                names = {w["imdb"]: w for w in self._wikidata(
                    "haswbstatement:" + "|".join("P345=" + i["imdb"] for i in rest), len(rest) + 5)}
                for i in rest:
                    w = names.get(i["imdb"]) or {}
                    i["he"], i["netflix"] = w.get("he", ""), w.get("netflix", "")
            except FindError:
                pass
        return out

    # ------------------------------------------------------------------ where
    def providers(self, item: dict) -> dict | None:
        """{"netflix": bool, "free": [names], "link"} in Israel now; None = not known (no token / no answer)."""
        if not self.token or not item.get("tmdb"):
            return None
        kind = "movie" if item["kind"] == "movie" else "tv"
        try:
            r = self.get(f"{TMDB}/{kind}/{item['tmdb']}/watch/providers", {"Authorization": "Bearer " + self.token})
        except FindError as e:
            log.info("TMDB: %s", e)
            return None
        il = (r.get("results") or {}).get(REGION) or {}
        names = lambda key: [p.get("provider_name") or "" for p in il.get(key) or []]  # noqa: E731
        return {"netflix": any(n.lower().startswith("netflix") for n in names("flatrate") + names("ads")),
                "free": list(dict.fromkeys(names("free") + [n for n in names("ads")
                                                            if not n.lower().startswith("netflix")])),
                "link": il.get("link") or ""}

    def archive(self, item: dict) -> str:
        """A public-domain film's page on the Internet Archive ("" = none)."""
        if item["kind"] != "movie" or not item.get("year") or item["year"] > ARCHIVE_LAST_YEAR:
            return ""
        title = item["title"].replace('"', " ")
        q = urllib.parse.urlencode([("q", f'title:("{title}") AND mediatype:movies AND collection:feature_films '
                                          "AND licenseurl:*publicdomain*"), ("rows", 20), ("output", "json"),
                                    ("sort[]", "downloads desc"), ("fl[]", "identifier"), ("fl[]", "title"),
                                    ("fl[]", "year")])
        try:
            docs = (self.get(f"{ARCHIVE}?{q}").get("response") or {}).get("docs") or []
        except FindError:
            return ""
        title = id_map.norm(item["title"])
        for d in docs:
            name = id_map.norm(str(d.get("title") or "").replace("(", " ").replace(")", " "))
            year = str(d.get("year") or item["year"])
            if name in (title, f"{title} {item['year']}") and year.isdigit() and abs(int(year) - item["year"]) <= 1:
                return "https://archive.org/details/" + urllib.parse.quote(d["identifier"])
        return ""

    def sources(self, item: dict) -> list[tuple[str, str, str]]:
        """[(text, web address, "yes" | "maybe")] - asks TMDB and the Internet Archive (call on a thread)."""
        out = []
        p = self.providers(item)
        page = (f"https://www.netflix.com/title/{item['netflix']}" if item.get("netflix") else
                "https://www.netflix.com/search?" + urllib.parse.urlencode({"q": item["title"]}))
        if p and p["netflix"]:
            out.append(("Netflix", page, "yes"))
        elif p is None:
            out.append(("Netflix page" if item.get("netflix") else "Look on Netflix", page, "maybe"))
        if p and p["free"] and p["link"]:
            out.append(("Free: " + ", ".join(p["free"][:3]), p["link"], "yes"))
        a = self.archive(item)
        if a:
            out.append(("Free: Internet Archive", a, "yes"))
        if item.get("country") == "il":
            name = item.get("he") or item["title"]
            out += [(f"Look on {label}", "https://www.google.com/search?" + urllib.parse.urlencode(
                {"q": f"site:{site} {name}"}), "maybe") for label, site in SITES]
        return out

    # ------------------------------------------------------------------ watchlist
    @staticmethod
    def key(item: dict) -> str:
        return f"{item['kind']}:{item['trakt']}"

    def wanted(self, item: dict) -> bool:
        return any(self.key(w) == self.key(item) for w in self.want)

    def toggle_want(self, item: dict) -> bool:
        if self.wanted(item):
            self.want = [w for w in self.want if self.key(w) != self.key(item)]
        else:
            self.want = self.want + [{**item, "added": time.time(), "on": None}]
        self.save()
        return self.wanted(item)

    def due(self, now: float | None = None) -> bool:
        return bool(self.token and self.want) and (now or time.time()) - self.last_check > CHECK_EVERY

    def ask(self) -> dict:
        """Where the watchlist's titles are now (on a thread); then apply_check() on the UI thread."""
        state = {}
        for w in list(self.want):
            p = self.providers(w)
            if p is not None:
                state[self.key(w)] = (["Netflix"] if p["netflix"] else []) + p["free"]
        return state

    def apply_check(self, state: dict) -> list[tuple[dict, str]]:
        """[(title, where)] that became available since the last check."""
        news = []
        for w in self.want:
            on = state.get(self.key(w))
            if on is None:
                continue
            new = [s for s in on if s not in (w.get("on") or [])]
            if new:
                news.append((w, ", ".join(new)))
            w["on"] = on
        self.last_check = time.time()
        self.save()
        return news


# ---------------------------------------------------------------------- this PC
def on_pc(lib, item: dict) -> list[dict]:
    """The files on this PC of a movie / series (by its Trakt link, or its English / Hebrew name), in order."""
    names = {id_map.norm(n) for n in (item.get("title"), item.get("he")) if n} - {""}
    out = []
    for f in lib.local_files:
        series = f.get("series")
        if bool(series) != (item["kind"] == "show"):
            continue
        t = lib.trakt_for_file(f)
        if t:
            same = t.get("trakt") == item["trakt"] and t.get("kind") == item["kind"]
        else:
            same = id_map.norm(series or f.get("title") or "") in names and (
                series or not f.get("year") or not item.get("year") or abs(f["year"] - item["year"]) <= 1)
        if same:
            out.append(f)
    return sorted(out, key=lambda f: (f.get("season") or 0, f.get("episode") or 0))


def next_file(lib, files: list[dict]) -> dict | None:
    """The first one not watched yet (all watched: the first)."""
    return next((f for f in files if not (lib.local_progress.get(f["path"]) or {}).get("watched")),
                files[0] if files else None)
