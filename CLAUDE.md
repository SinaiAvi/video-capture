# Video Capture (Windows) — notes for future sessions

Part of a two-app "anime suite". The other app is **Anime Tracker** (Android, Kotlin):
`C:\Users\sinai\Desktop\anime tracker` — read its `CLAUDE.md` too (user goals are listed there).
Shared source of truth: the user's **AniList** list (anime). **Trakt** (TV/movies that aren't anime) is PC-only.
The user communicates in English, watches anime on **aniplus.co** (Hebrew subs), non-anime on **Netflix**,
in **VLC** and from downloaded files. User wants **no manual tracking**.

## What the app does
1. **Downloader** (original app): browser extension (`extension/`, Chrome/Edge MV3) captures media URLs
   (HLS/DASH/files, AES keys) → local server `127.0.0.1:9614` (`capture_server.py`) → `manager.py` queues →
   `downloader.py`/`http_engine.py` (multi-connection) → ffmpeg merge → verify. Naming `naming.py`
   (`"<series> עונה 2 פרק 8"` → `Series/Season 02/Series S02E08.mkv`).
2. **Library** page (`library.py` logic, `library_page.py` UI). Filters: On this PC · TV & Movies · Watching ·
   Planned · Completed · Paused · Dropped · All.
   - AniList list grouped by franchise (`franchise.py`, same rules as the phone's `FranchiseResolver.kt`):
     seasons in watch order, "Not on your list: … → Mark as watched…", next/announced season → "Add to list".
   - Watch next → exact aniplus episode page; +1/−1 (text only, no icon)/Set progress/Add show (switches to
     the show's status view and selects it); Play downloaded.
   - **How Watch next finds links**: extension `tabs.onUpdated` → `POST /visited` (also every capture) →
     `Library.note_page` → `learn_url` reads the public `/episode/<id>` + `/anime/<id>` pages and every other
     season in the show's `seasons` list → `Library.aniplus` (by aniplus anime id, linked or not) →
     `_link`/`_resolve` → `shows` (AniList id → episode links) + `episode_ids`. aniplus's `anilistId`/`malId`
     are often **null** (all Slime seasons): then linked by MAL id, by a linked sibling season + franchise
     season number, or by romaji name + season (`_best_by_name`; ties → no link). Unlinked shows are relinked
     after each sync/franchise refresh. Season numbers are trusted only from fetched franchise nodes.
     `watch_link` also guesses an unread season from a read sibling's `seasons` list; last resort = aniplus
     search (`search_name`, verified working; the search page renders client-side, so it can't be read by code).
     At start, aniplus pages of old captures not yet known are re-read (max 5).
   - **Seasons** (`Library.season_line/next_season/next_step/not_out/_advance`): Watch next on a finished
     season opens the next season's next episode (added to Watching if needed); finishing a season's last
     episode (any source, or +1/Set progress) puts the next season in Watching when it is out. "Not out yet"
     comes from AniList (status NOT_YET_RELEASED + start date, `nextAiringEpisode` + 7 days per later
     episode) → a message, no website. Franchise nodes now store `next_airing` (nodes without it are
     re-fetched once). Split seasons: `franchise.number_seasons` labels the first entry "Part 1" (or
     "Part 1 & 2" from the title) when a season has several entries, none when it has one; the page shows
     "Season N" with the parts below it. **The phone's FranchiseResolver.kt still uses the old labels.**
   - Group rows act on the season you're on (`TARGET_ROLE`); folded, they show its progress/status/next.
   - New aniplus season a year later: `watch_link` re-reads a linked sibling season's page (fresh `seasons`
     list) before falling back to the search; the sibling rule works both ways.
   - Folds remembered in `library.json` `ui.fold` (keys `al|<group id>`, `local|show|<name>`,
     `local|continue`, `local|movies`, `trakt|next`, `trakt|done`); defaults: Watching open, other AniList
     groups with >4 rows folded, local shows folded. Expand all / Collapse all. Column widths per view in
     `ui.columns` (only after the user drags; else fit to text; header right-click → "Fit columns"). Every cell
     has its full text as a tooltip.
   - Toolbar per view (`VIEW_ACTIONS`): On this PC = Play/Resume (a show → its next unwatched ep), Play from
     start, Mark watched (→ AniList/Trakt if linked), Mark unwatched, Open folder, Link show… (MatchDialog,
     searches the parsed name; then `send_local_watched`). Double-click/Enter (`itemActivated`) plays.
     Trakt view = "Up next" / "Up to date" groups, Open on Trakt.
   - Unmatched shows → "Link…" (AniList results + "Search Trakt"); links remembered (`map`, `trakt_map`).
3. **Watched detection, automatic**
   - aniplus in the browser: `extension/hook.js` (MAIN world) reports a video ≥5 min played to 85% →
     `relay.js` → `background.js` → `POST /watched` → `Library.watched()`. aniplus episode pages carry
     `anilistId` + `episodeNumber` in their Next.js data (`aniplus.py`) → exact AniList mark.
   - Netflix in Chrome/Edge: hook.js reads the title from Netflix player state / `[data-uia="video-title"]`
     (sends "Show S01E02 - Ep" as pageTitle). **Untested on real Netflix** (no account here). Netflix Windows
     app / phone: impossible.
   - Other sites: page title parsed → AniList (if matched) else Trakt (if matched) else "Match…" once.
     Movies: video ≥40 min without episode number, not YouTube → Trakt movie match.
   - Built-in player (`player.py`) at 85%; other players via `local_library.PlayerWatcher` every 5 s:
     window titles of VLC/MPC-HC/BE/PotPlayer/mpv/KMPlayer/WMP + VLC's `%APPDATA%\vlc\vlc-qt-interface.ini`
     `[RecentsMRL]` (full paths + stop positions). Watched = open ≥90% of ffprobe length (pause can't be seen).
     **Untested with a real VLC session.**
4. **On this PC**: user-chosen folders scanned (`local_library.scan`, release-name parser `parse_release`),
   Continue watching (positions from built-in player + VLC), shows/episodes/movies, play with resume.
5. **Built-in player** (Qt Multimedia, FFmpeg backend): tracks, subtitle files (srt/vtt/ass, cp1255),
   delay, speed, resume, next episode, **Skip intro/recap/credits from real data** (`intros.py`: AniSkip by
   MAL id for anime, IntroDB by IMDb id for TV), auto-skip option, **online subtitles**
   (`subtitles.py`, `subtitle_dialog.py`: Wizdom Hebrew by IMDb id; OpenSubtitles with API key; saved as
   `<video>.<lang>.srt` next to the file). The user plans to improve the "streamer"/player later.

## Accounts, keys, data (never commit these)
- Data dir `%LOCALAPPDATA%\VideoCapture\`: `settings.json` (AniList client id, Trakt client id, OpenSubtitles
  API key, download folder, …), `library.json` (list cache, maps, aniplus shows/episode ids, franchise graph,
  Trakt map/pending/shows, local folders/files/progress, resume), `anilist_account.json` and
  `trakt_account.json` (tokens, DPAPI-encrypted), `captures.json`, `keys.json`, `logs\`.
- AniList: same client as the phone (redirect `animetracker://anilist-auth`). PC sign-in: Windows URL handler
  `HKCU\Software\Classes\animetracker` → `VideoCapture.exe "%1"`; a 2nd instance hands the link to the
  running one via `POST /anilist-auth`. AniList is behind Cloudflare: **always send a User-Agent**
  (Python's default gets 403/1010).
- Trakt: app "Video Capture", device-code sign-in, **no client secret** (works; token refresh in ~3 months
  is untested without a secret → may need reconnect).
- aniplus private backend (`server.chataniplus.com`) — do NOT call it (blocked as unauthorized access);
  use only public pages (`/episode/<id>`, `/anime/<id>`) and the public search page.
- aniplus search: case-insensitive but punctuation breaks it → `library.search_name()` uses the first
  punctuation-free part ("Dr. STONE" → "STONE").
- IMDb ids: Trakt search (official) first, IMDb suggestion JSON as fallback (flaky TLS resets → retries).

## Build / run / test / install
- Run from source: `python app\main.py` (needs `PySide6-Essentials` + `PySide6-Addons` 6.12, Python 3.14).
- Tests: `python tests\run_all.py` (or single `python -X utf8 tests\test_<x>.py`): naming, engine, manager,
  extension (real Edge), gui, library, franchise, trakt, local, exe. Offline fakes; a few live checks
  (AniList/aniplus reachability) skip when offline.
- Build: `python build.py` → `dist\Video Capture\` (~333 MB, PyInstaller, bundles ffmpeg + extension).
- **Installed copy**: `%LOCALAPPDATA%\Programs\Video Capture\VideoCapture.exe`; Desktop + Start-menu
  shortcuts point there. Update = stop `VideoCapture` process (closing only hides to tray!), then
  `robocopy "dist\Video Capture" "%LOCALAPPDATA%\Programs\Video Capture" /MIR`, start the exe.
- Extension: loaded unpacked in the browser (user reloads it after changes; current version **1.4.0**).
- Gotcha: closing the window minimizes to tray. Starting the exe again now sends `POST /show` to the running
  copy and exits (several copies used to run at once and overwrite each other's `library.json`).

## Known limits / to-do ideas
- Netflix + real VLC tracking need a real-world test; Netflix DOM/state selectors may change.
- Player watcher counts paused time; could add Windows media-session (SMTC, needs `winrt` package —
  ask before installing) for exact positions in apps that support it.
- Intro times only when AniSkip/IntroDB have them; could add local detection (audio fingerprint across
  episodes of a season, like Jellyfin's intro skipper).
- Phone ↔ PC: "Download on PC" from the phone and downloaded marks on the phone need a small cloud DB
  (not started). Phone still uses old guessy aniplus links.
- Ideas listed earlier: stats, notifications for new episodes, scores/notes, recommendations, smarter
  player ("streamer") features.

## Git
Branch `anime-suite` (only branch, repo created here). `.gitignore` keeps out personal data, ffmpeg,
build/dist, test output. Author is set in the repo-local git config. No remote.
