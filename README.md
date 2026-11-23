# Video Capture

An IDM-style video downloader. A browser extension spots video streams while you watch, and
a desktop app downloads them fast (many connections at once), merges them into one `.mkv`,
and verifies that the file is complete, with video and sound.

## The program (.exe)

- **Built program:** `dist\Video Capture\VideoCapture.exe`, with shortcuts on the Desktop and in
  the Start menu. It needs no Python and no separate ffmpeg, because ffmpeg is inside.
- **To give it to a friend:** zip the `dist\Video Capture` folder. `HOW TO INSTALL.txt` inside the
  folder explains the steps. Settings → "Open extension folder" also helps with installing the
  extension.
- **Your data** (list, settings, keys, logs) lives in `%LOCALAPPDATA%\VideoCapture`, so the program
  folder can be replaced by a newer build at any time.
- **To rebuild after code changes:** run `python build.py`, then `python tests\run_all.py`. The
  test run also checks the built .exe itself.

## Running from source (setup)

1. Install the requirements:
   ```
   winget install Gyan.FFmpeg
   pip install PySide6-Essentials PySide6-Addons
   ```
2. Install the extension:
   - Chrome: open `chrome://extensions`. Edge: open `edge://extensions`.
   - Turn on **Developer mode**.
   - Click **Load unpacked** and select the `extension` folder.
   - Pin the extension icon.
3. Start the app:
   ```
   python "C:\Users\sinai\Desktop\video capture\app\main.py"
   ```

## Using it

Play a video in the browser. A download window pops up showing:

- every quality, with the highest selected
- the audio track (the site's default; others are selectable)
- subtitles, which are embedded in the file
- the file name and folder

Click **Download**. Then you can leave the page.

The window has three pages:

- **Captured:** videos seen in the browser. Only complete videos are listed: quality-only links,
  ads and other clips shorter than 60 seconds are hidden.
- **Downloads:** a progress bar with downloaded / total size, speed and time left, grouped by
  series · season.
- **Finished:** verified files, with their full check results under **Details**. Login cookies
  and tokens are erased from the record once a download finishes.

Other features:

- **Folder sorting** (on by default):
  `Downloads\<series>\Season 02\<series> S02E08.mkv`, parsed from titles such as `עונה 2 פרק 8`,
  `Season 2 Episode 8` or `S02E08`.
- **Already downloaded:** the popup tells you when you already have an episode.
- **Expired links:** if a link expires mid-download, play the episode again. The app picks up the
  fresh link and continues from the pieces it already has.
- **Remove:** for an unfinished download you choose whether to also delete its downloaded pieces.
  Finished video files are never deleted by the app.
- **Settings (⚙):**
  - speed limit, shared by all downloads
  - downloads at the same time
  - schedule window
  - folder sorting
  - tray
  - silent notifications
  - dark or light theme
- **Tray:** minimizing hides the window to the notification area. Click the tray icon to open it
  again; right-click it for Exit.

## Library (AniList) - the same list as the Anime Tracker phone app

- **Library** (top of the sidebar) shows your AniList list: Watching / Planned / Completed / Paused /
  Dropped, progress, downloaded episodes and the next episode (or when it airs).
- **Sign in with AniList** once (uses the same AniList client as the phone app; the Client ID is in
  Settings → `anilist_client_id`). Windows may ask to open Video Capture when AniList sends you
  back - allow it. The sign-in is stored encrypted for your Windows user.
- **Watched episodes are marked automatically:**
  - aniplus in Chrome/Edge: when an episode has played to 85%, the extension tells the app, and
    the episode is saved to AniList (so the phone shows it too).
  - Downloaded episodes: **Play** (Finished page or Library) opens the built-in player, which marks
    the episode at 85%.
  - The first time a show + season is seen (aniplus titles are Hebrew), it is matched to its AniList
    entry - automatically when it is obvious from your list, otherwise Library shows **Match…** once.
- **Watch next** opens the next episode on aniplus (the exact page once the app has seen an episode
  of that season), or plays it if it's downloaded. **+1 / −1 / Set progress…** edit by hand.
- Offline changes are kept and uploaded on the next sync. The list syncs on start and every 10 minutes.

### Built-in player

Plays MKV/MP4/WebM/AVI (H.264, HEVC, AV1, AAC, Opus…). Subtitle and audio tracks can be switched;
**Add subtitle file…** loads .srt/.vtt/.ass/.ssa (files next to the video with the same name load
automatically; old Hebrew cp1255 files are read correctly). Subtitle delay, speed 0.5x–2x, resume where
you stopped, skip intro (+85 s), next episode, fullscreen.
Keys: Space play/pause · ←/→ 10 s · ↑/↓ volume · F fullscreen · S skip intro · N next · M mute · [ ] subtitle delay.

## How downloads stay correct

- **Many connections:** it starts with 8 and adds more while the speed keeps rising (up to 32).
  If the server says it's busy, the count is halved.
- **Every piece is checked:** the bytes received must match what the server announced. A short or
  cut piece is retried (up to 8 times), otherwise the download fails with a clear reason.
- **Encrypted streams (AES-128):** the key is taken from the browser's own player, so sites that
  protect their key server still work. DRM (Netflix and similar) is not supported.
- **Merge:** done without re-encoding, so the quality is identical to the source.
- **Verification**, before a file is marked "Done & verified":
  - a video stream is present
  - an audio stream is present (the download fails with "NO SOUND" otherwise)
  - the full length (within 1%)
  - the whole file is read back and all of the audio is decoded without errors
- **Pieces are kept** in `<name>.mkv.parts` until verification passes, so Pause, closing the app
  or a crash loses nothing.
- Pieces left from an earlier attempt are reused only if they belong to the same stream.

## Files

- `app/main.py`: start the app. `app/gui.py` and `app/gui_dialogs.py`: the window.
  `app/manager.py`: all the app logic, with no window code.
- `%LOCALAPPDATA%\VideoCapture\`:
  - `captures.json`: your list
  - `settings.json`: settings
  - `keys.json`: keys from the last 24 hours
  - `logs\`: one log file per day, kept 14 days. Useful for tracking down problems. Secrets are
    masked.
- `extension/`: the browser extension.

## Tests

```
python tests\run_all.py
```

The run takes about 5 minutes. It uses its own fake video sites, ports and the `tests\_work`
folder, so your real list, settings and videos are never touched.

- **Engine:** every format, against a server that randomly refuses or cuts connections.
- **Logic:** link refresh, schedule, speed limit, disk space and removing.
- **Extension:** the real extension, in an invisible Edge.
- **Window:** runs off-screen.

## Known limits

- aniplus links expire about 30 minutes after you play the video. Start the download soon after
  capturing (with the schedule on, tick "Start now"). Opening other episodes does **not** break an
  earlier link.
- DRM-protected streams are detected, but Download is disabled for them.
- Live streams can't be downloaded as a whole file.
- DASH streams made of several periods: only the first period is downloaded.
