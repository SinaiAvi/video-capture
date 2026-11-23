"""AniList account access for the PC: sign-in, the user's anime list, saving progress.

Sign-in uses the same AniList API client as the phone app (redirect animetracker://anilist-auth).
Windows is told to open that link with Video Capture; the new process hands the token to the
running app over its local server. The token is stored encrypted for this Windows user (DPAPI).
No Qt here: every call is plain blocking HTTP, run from worker threads by library.py.
"""

import ctypes
import ctypes.wintypes
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://graphql.anilist.co"
REDIRECT_SCHEME = "animetracker"
REDIRECT_HOST = "anilist-auth"
# The AniList "Client ID" (public, not a secret). Same client as the phone app.
DEFAULT_CLIENT_ID = os.environ.get("ANILIST_CLIENT_ID", "")

MEDIA_FIELDS = """
  id
  idMal
  title { romaji english native }
  synonyms
  episodes
  format
  status
  season
  seasonYear
  averageScore
  coverImage { medium large }
  nextAiringEpisode { episode airingAt }
"""

STATUSES = ["CURRENT", "PLANNING", "COMPLETED", "PAUSED", "DROPPED", "REPEATING"]
STATUS_LABEL = {"CURRENT": "Watching", "PLANNING": "Planned", "COMPLETED": "Completed", "PAUSED": "Paused",
                "DROPPED": "Dropped", "REPEATING": "Rewatching"}


class AuthExpired(Exception):
    """The token was rejected: sign in again."""


class AniListError(Exception):
    pass


# ----------------------------------------------------------------------------- token storage (DPAPI)
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        return data
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):  # 0x1 = no UI
        raise OSError("Windows could not " + ("encrypt" if protect else "decrypt") + " the AniList token")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


class TokenStore:
    """anilist_account.json: {"user": {...}, "token": <DPAPI-encrypted hex>}"""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> tuple[str, dict] | None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return _dpapi(bytes.fromhex(d["token"]), protect=False).decode(), d["user"]
        except (OSError, ValueError, KeyError):
            return None

    def save(self, token: str, user: dict):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"user": user, "token": _dpapi(token.encode(), protect=True).hex()}),
                       encoding="utf-8")
        tmp.replace(self.path)

    def clear(self):
        self.path.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- sign-in link
def authorize_url(client_id: str) -> str:
    return "https://anilist.co/api/v2/oauth/authorize?" + urllib.parse.urlencode(
        {"client_id": client_id, "response_type": "token"})


def token_from_redirect(url: str) -> str | None:
    """animetracker://anilist-auth#access_token=...&token_type=Bearer -> the token."""
    try:
        p = urllib.parse.urlparse(url)
    except ValueError:
        return None
    if p.scheme != REDIRECT_SCHEME or p.netloc != REDIRECT_HOST:
        return None
    tok = urllib.parse.parse_qs(p.fragment).get("access_token", [""])[0]
    return tok or None


def register_link_handler(command: str) -> bool:
    """Tell Windows (current user only) to open animetracker:// links with `command` + the link."""
    if sys.platform != "win32":
        return False
    import winreg
    base = r"Software\Classes\animetracker"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:Anime Tracker sign-in")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command + ' "%1"')
    return True


def own_command() -> str:
    """How Windows should start this app: the .exe, or pythonw + main.py from source."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{Path(__file__).with_name("main.py")}"'


# ----------------------------------------------------------------------------- API
class AniList:
    def __init__(self, token: str | None = None, timeout: float = 20):
        self.token = token
        self.timeout = timeout

    def query(self, q: str, variables: dict | None = None, auth: bool = True) -> dict:
        body = json.dumps({"query": q, "variables": variables or {}}).encode()
        # AniList's firewall (Cloudflare) rejects Python's default User-Agent with 403 (error 1010)
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "VideoCapture/1.3 (Anime Tracker; Windows)"}
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(3):
            req = urllib.request.Request(API, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    d = json.loads(r.read())
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                if e.code == 429 and attempt < 2:
                    time.sleep(min(60, int(e.headers.get("Retry-After") or 30)))
                    continue
                if e.code == 401 or "invalid token" in text.lower():
                    raise AuthExpired("AniList sign-in expired - sign in again") from None
                raise AniListError(f"AniList error {e.code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise AniListError("No connection to AniList") from e
            if d.get("errors"):
                msg = "; ".join(x.get("message", "") for x in d["errors"])
                if "invalid token" in msg.lower() or "unauthorized" in msg.lower():
                    raise AuthExpired("AniList sign-in expired - sign in again")
                raise AniListError(msg)
            return d["data"]
        raise AniListError("AniList is busy (rate limit) - try again in a minute")

    def viewer(self) -> dict:
        v = self.query("query { Viewer { id name avatar { medium } } }")["Viewer"]
        return {"id": v["id"], "name": v["name"], "avatar": (v.get("avatar") or {}).get("medium")}

    def list_entries(self, user_id: int) -> list[dict]:
        """The user's whole anime list: [{id, mediaId, status, progress, updatedAt, media}]"""
        out, chunk = [], 1
        q = f"""query ($u: Int, $c: Int) {{ MediaListCollection(userId: $u, type: ANIME, chunk: $c, perChunk: 500) {{
                  hasNextChunk lists {{ entries {{ id mediaId status progress updatedAt media {{ {MEDIA_FIELDS} }} }} }} }} }}"""
        while chunk <= 20:
            col = self.query(q, {"u": user_id, "c": chunk})["MediaListCollection"]
            for lst in col.get("lists") or []:
                out += lst.get("entries") or []
            if not col.get("hasNextChunk"):
                break
            chunk += 1
        return out

    def save_entry(self, media_id: int, status: str, progress: int) -> dict:
        q = """mutation ($m: Int, $s: MediaListStatus, $p: Int) {
                 SaveMediaListEntry(mediaId: $m, status: $s, progress: $p) { id mediaId status progress updatedAt } }"""
        return self.query(q, {"m": media_id, "s": status, "p": progress})["SaveMediaListEntry"]

    def entry_id(self, user_id: int, media_id: int) -> int | None:
        q = """query ($u: Int, $m: Int) { MediaList(userId: $u, mediaId: $m) { id } }"""
        try:
            return (self.query(q, {"u": user_id, "m": media_id}).get("MediaList") or {}).get("id")
        except Exception as e:  # 404 = not on the list (any more)
            if "404" in str(e) or "Not Found" in str(e):
                return None
            raise

    def delete_entry(self, entry_id: int) -> bool:
        q = """mutation ($i: Int) { DeleteMediaListEntry(id: $i) { deleted } }"""
        return bool((self.query(q, {"i": entry_id}).get("DeleteMediaListEntry") or {}).get("deleted"))

    def search(self, text: str, per_page: int = 15) -> list[dict]:
        q = f"""query ($s: String, $n: Int) {{ Page(perPage: $n) {{ media(search: $s, type: ANIME) {{ {MEDIA_FIELDS} }} }} }}"""
        return self.query(q, {"s": text, "n": per_page}, auth=False)["Page"]["media"]


def title_of(media: dict) -> str:
    t = media.get("title") or {}
    return t.get("english") or t.get("romaji") or t.get("native") or f"#{media.get('id')}"
