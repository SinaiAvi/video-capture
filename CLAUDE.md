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
   - **aniplus download names** use AniList's numbering when the episode page is known
     (`naming.EXACT = Library.exact_numbers`): "עונה 4 חלק 2 פרק 2" → S04E14 (earlier parts' episodes added);
     the download dialog re-checks for 20 s after opening (page is read just after the capture) unless the
     user edited the name. `ד"ר` → `ד״ר` (gershayim). Each finished aniplus download is remembered in
     `library.json` `file_ids` (file → [AniList id, episode]); On this PC play / watched (any player) use it
     first, so tracking never depends on the file name.
2. **Home** page (`home_page.py`, start page, sidebar "Home"): rails of cover cards — **Up next** (Watching
   shows with unseen aired episodes first + "N new" badge, then the rest, then On this PC videos stopped halfway),
   **This week** calendar (7 day columns; AniList `airingSchedules` for list ids, refreshed every 30 min),
   **Downloaded, not watched yet**, **New & coming seasons** (groups' next season out / announced), **Planned**.
   Click = show page, right-click = Show page / Watch next / Play downloaded. Test: `tests/test_home.py`.
   **Stats** page (`stats.py` logic, no Qt; `stats_page.py` UI; sidebar under Home; built 2026-11-25): tiles
   (hours watched = AniList progress × episode length + this PC's watched files that are NOT AniList-linked,
   episodes, shows finished, this week/month, streak + best), episodes per week (12 weeks, painted bars), "<year>
   in review" card (hours, episodes, shows finished, most watched show, genre, busiest month, streak), genres and
   main studios (bars = number of shows). Data: AniList details (duration/genres/studios, batched, weekly) +
   the user's list **activity** (`activities(type: ANIME_LIST)`, last 400 days, hourly) cached in
   `<data>\cache\stats.json`. History entry must not count as watching now: a "completed" adds ≤3 episodes and
   only within 3 days of the show's last episode activity; it counts as finished only with episode activity in
   the 30 days before (the user's 2026-11-23 history entry otherwise gave "66 episodes this week").
   Test: `tests/test_stats.py` (fake AniList, screenshots `tests/_work/stats_page*.png`).
3. **Library** page (`library.py` logic, `library_page.py` UI). Filters: On this PC · TV & Movies · Watching ·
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
   - Movies: `franchise.crawl` also reads MOVIE nodes one hop from the main line (never crawls from them);
     groups get `movies` (not on the list) → "Movie (year) · title — Add to list" rows. Add show… reads the
     new show's relations at once (`set_progress` on a new entry → `refresh_franchises`, re-run if busy) and
     then offers its other seasons + movies (`AlsoAddDialog`, nothing pre-ticked). Remove from list =
     right-click / Del (`Library.remove`, pending `{"delete": True}` retried by sync). **Phone: no movies yet.**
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
   - **Show page** (`show_page.py`, toolbar "Show page" / right-click / Ctrl+I, own window): AniList banner +
     cover + facts (format, season, episodes × min, studio, score, genres, next airing), Watch next / Play
     downloaded / status menu / Trailer / AniList; tabs **Seasons & movies** (franchise cards with covers,
     progress, Add/Open, Back), **Episodes** (AniList `streamingEpisodes` titles + thumbnails, ✓/Next/⬇,
     double-click plays the file or opens aniplus, right-click marks up to there), **About** (description,
     cast + Japanese VAs), **Wallpapers** (`wallpapers.py`: wallhaven.cc API, anime + SFW only, PC=landscape /
     phone=portrait, 4K/8K/FHD minimum, + AniList banner/cover; Save → `Pictures\Video Capture
     Wallpapers\<show>`, Set as PC wallpaper via SystemParametersInfoW). Details cached 1 day in
     `<data>\cache\media\<id>.json`, pictures in `<data>\cache\img`. Test: `tests/test_show.py` (offline).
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
   - **Auto-link (On this PC)**: `Library.auto_link_local()` after each scan and sync: (1) a file of the
     show/season has `file_ids` (aniplus download) → that id, (2) Hebrew name seen on aniplus pages (`urls`
     keys, persisted - survives clearing Downloads) → exact id, (3) English name fits exactly one franchise on
     the list → that season (`_franchise_match`). 1-2 also send already-watched episodes; 3 doesn't.
     Split seasons: file numbers count on across parts (`Library.in_season`: S04E14 → Part 2 ep 2); `_mark`
     refuses an episode past the entry's end.
4. **File paths for positions** (`library.ppath`): one spelling per file (normpath, drive letter upper) -
   `local_progress`, `resume`, `local_files` keys; old duplicates (scan `C:/x\y` vs downloads `C:\x\y`) are merged
   at load (newest stop wins); `scan`, `progress_of`, `local_*`, `gui.play_file` normalise. Home "Up next": a
   Watching show whose next episode is a file stopped halfway = ONE "Resume" card (plays the file), no extra
   "On this PC" card.
4. **On this PC**: user-chosen folders scanned (`local_library.scan`, release-name parser `parse_release`),
   Continue watching (positions from built-in player + VLC), shows/episodes/movies, play with resume.
5. **Built-in player** (`player.py`, Qt Multimedia, FFmpeg backend): tracks, subtitle files (srt/vtt/ass,
   cp1255), speed, resume, next episode, **Skip intro/recap/credits from real data** (`intros.py`: AniSkip by
   MAL id for anime, IntroDB by IMDb id for TV), auto-skip option, **online subtitles** (`subtitles.py`,
   `subtitle_dialog.py`: Wizdom Hebrew by IMDb id; OpenSubtitles with API key; saved as `<video>.<lang>.srt`).
   - All subtitles are drawn by us from cues: embedded *text* tracks are read with ffmpeg in the background
     (`subsync.extract_track`, until then Qt's text is shown; picture tracks PGS/VobSub can't be read), so
     delay/sync/style work for them too. Style (size, colour, box, height) in `settings.json`
     `player_sub_style`; second subtitle line at the top (More menu).
   - Timing: `−` / offset / `+` next to the subtitle menu, `[ ]` ±0.1 s, `Ctrl+[ ]` ±1 s. **Sync** menu:
     **Auto-sync (A)** = `subsync.py` (numpy, no AI service, ~3-5 s per episode):
     1. ffmpeg audio 8 kHz mono → spectrum every 10 ms → two independent "hearings": *loudness* (voice band
        300-3400 Hz) and the *voice model* (logistic regression over `FEATURES`: loudness + its local contrast,
        cepstral pitch strength + contrast, syllable rhythm 3-8 Hz, spectral flux, flatness, bass/treble/F1
        ratios; weights `DEFAULT_MODEL` or learned `sync_model.json`).
     2. Every hearing → *local contrast* (minus its 4 s average; plain loudness failed on real anime audio) →
        FFT cross-correlation for every frame-rate ratio (23.976/24/25/29.97/30) + odd speeds ±0.4 % →
        `t' = a·t + b`, normal speed preferred unless clearly better after the split fit.
     3. Split fit (DP over all lines, ±90 s, jump penalty, lines keep their order, parts must stand out with
        z ≥ 4 or follow their neighbour) for ads / extra or missing scenes.
     4. Third hearing **neural voice**: Silero VAD (`app/models/silero_vad.onnx`, MIT, from
        github.com/snakers4/silero-vad; run by `onnxruntime` 1.32, installed with the user's OK 2026-11-23;
        8 kHz, 256-sample chunks + 32 context, 32 parallel streams as one batch, ~2 s/episode; optional - if
        onnxruntime or the model is missing the other two are used). `build.py` copies `app/models`.
        `align_best` votes: the fit most other hearings land on wins (z breaks ties); agreeing → confidence up. Lines that are
        not dialogue (♪ songs, [sounds], ASS signs `\pos`/`\move`, karaoke `\k`, OP/ED/sign/song styles) have
        weight 0 (`dialogue_weights`) and just follow their neighbours.
     5. Cross-check: if the video has another embedded text track it is fitted too (`align_to_reference`);
        agreement → "agrees with the English track ✓"; if the voices are unclear its timing is used.
     Sync menu also has **Match timing to another subtitle track** (copy timing of a track that is in sync).
     Result saved as `<video>.<lang>.synced.srt` (or `.trackN.synced.srt`), selected, Undo (Ctrl+Z).
     Manual: **J** = "which line did you just hear?" (1 line = shift, 2+ = speed + shift, `fit_points`).
   - **Training** (`app/sync_train.py`): `python app\sync_train.py <folder|video> [--track N] --save`.
     Needs videos with *correct* subtitles next to them (same name) or a correct embedded track. It refits
     each file first (slightly-off files are corrected if both hearings agree, else skipped), learns the
     voice model, then breaks every file 6 ways (shifts, both fps directions, a scene more in the subtitles,
     a scene more in the video) and fixes it with old vs new model (leave-one-out with 3+ files); saves
     `%LOCALAPPDATA%\VideoCapture\sync_model.json` only if not worse. The user will provide such files.
   - Memory `%LOCALAPPDATA%\VideoCapture\player.json` (`player_memory.py`): per file chosen subtitles, delay,
     audio track; per show (`show_key` from the release name) last delay (offered as a one-click toast on the
     next episode), subtitle language/kind, audio language. Synced files are listed first.
   - Fullscreen: controls leave the layout and float over the video (`_overlay`), shown only when the mouse
     is in the bottom ~110 px, hidden with the pointer after 2.5 s without movement (`_mouse_tick` polls
     `QCursor.pos()` every 150 ms; kept while a menu is open or the seek bar dragged). Esc/F leave.
   - Extras: next-episode countdown at credits/end (setting `player_autoplay`; `on_next` = AniList episodes,
     or for files on this PC `player_memory.next_episode_file`: same folder, then next "Season NN" folder -
     wired in `gui.play_file`), click-to-seek + seek-bar **preview pictures** (`Thumbs`: ffmpeg grabs one
     frame per 5 s on demand), wheel = volume, Shift+S screenshot (Pictures\Video Capture), B = A-B repeat,
     T = always on top, F1/? = shortcut help.
   - **Even out the volume** (Ctrl+N, setting `player_normalize`): `audio_boost.py` - ffmpeg reads the sound track's
     loudness in the background (`Loudness`), a 40 ms timer looks the moment up and turns Qt's own volume down in
     loud parts. Volume is at most 100 %. **Never use `QAudioBufferOutput`** (Python on Qt's sound thread: freezes
     and crashes), and **never call `QMediaPlayer.stop()` directly**: PySide keeps the GIL while Qt waits for its sound
     thread = the whole app freezes (~2 in 100 closed players). Use `QMetaObject.invokeMethod(player, "stop", ...)`.
   - **Mini player** (P, ⧉ button, More menu): the same window turns frameless + always-on-top + Tool, ~¼ screen
     wide in the bottom-right corner, controls hidden; playback never stops (same QMediaPlayer). Drag the picture to
     move, click = pause, size grip bottom-right, ⏯ ⤢ ✕ + thin progress line only while the mouse is over it;
     double-click / ⤢ / Esc / P = back (geometry, flags, maximized restored). Plain toasts are not shown in it.
   - **Chapter marks**: the AniSkip/IntroDB segments are drawn on the seek bar (`SeekSlider.paintEvent`, intro
     accent / recap grey / credits amber with start/end ticks); the hover preview names the chapter.
   - **Picture** (More → "Picture: sharpen / Anime4K upscale", E = last mode on/off; settings `player_picture`
     normal/sharpen/anime4k, `player_anime4k` fast/balanced/high, `player_picture_last`; old `player_sharpen`
     still read): Qt Multimedia has no filter hook, so `sharpen.py` switches the view to a `QOpenGLWidget`
     viewport, hides the video item and draws each frame itself: NV12/YUV420P planes mapped + uploaded as
     R8/RG8 textures → YUV→RGB shader (BT.709 ≥600 px high else 601, limited range) → RGB texture (~5 ms for
     1080p; `toImage` fallback for other formats was ~17 ms). Then either **Sharpen** (bilinear + CAS shader,
     videos < 1000 px) or **Anime4K** (`anime4k.py`, videos ≤ 1100 px).
   - **Anime4K** (github.com/bloc97/Anime4K v4.0.1, MIT, shader files unchanged in `app/shaders/anime4k`):
     `anime4k.py` is a small mpv-user-shader runner (parses //!HOOK/BIND/SAVE/WIDTH/HEIGHT/WHEN, RPN sizes,
     RGBA16F FBO pool, MAIN then PREKERNEL passes, OUTPUT = video rect in device px). Modes = "Mode A":
     fast (Restore S + Upscale S), balanced (M + M + S), high (VL + VL + M). Output matches ffmpeg's libplacebo
     run of the same files (avg diff 0.15/255, tested). Measured full screen 2880×1800 on the Arc 140T, 1080p
     episode: fast/balanced 24/24 fps (balanced ~19 ms GPU), high drops frames. The player judges every 3 s
     while playing: < 90 % of decoded frames shown (`SharpenItem.received/shown`) **3 times in a row (~9 s)**
     → one level lower → Sharpen (if < 1000 px); at the lightest level it STAYS ON (2026-11-28: the user saw it
     "go back to normal after some time" - short hiccups / seeks / minimizing / resizing used to count as slow
     and stepped it down to normal). Not judged: minimized / hidden, a position jump (seek) or < 4 s after a
     resize / full-screen switch. The level that ran well is handed to the next episode (`_a4k_now`).
     `sharpen.RENDERER` = GL_RENDERER (Picture menu shows "Live picture drawn by: …"; llvmpipe/WARP = CPU).
   - **Next episode = same window state** (2026-11-28): `next_episode` → `window_state()` (geometry, full
     screen, maximized, mini player, on top, Anime4K level) → `on_next(state)` → `gui.play_file(..., like=state)`
     → `PlayerWindow.take_state` (`enter_fullscreen`): full screen stays full screen. The Skip / "Next episode ▶"
     button in full screen sits at a fixed height above where the bar appears (it used to jump with the bar).
   - **Upscaling stats** (I, or Picture menu): panel top-left - picture mode (and the level you chose if the
     GPU stepped down), video → drawn size (×scale), frames upscaled last 10 s / since on (shown of decoded),
     GPU ms per frame vs the frame's budget, "drawn by" GL renderer. `stats_numbers()`; setting `player_stats`
     keeps it on for the next episode.
   - **Window sizes** (`window_fit.py`, app-wide event filter installed in `main.py`): every window at its first
     show is cut to **2/3** of the screen's free area (user, 2026-11-28) and centred, twice (again after the first
     resize, when wrapping bars / compact banners have made the contents smaller); only an explicit minimum is
     lowered, never the contents' own. Contents fit any size: button rows use `flow_layout.FlowLayout` (wrap to
     more lines: Library filters + actions, the player's control bar - `_bar_h()` = its height at this width -,
     the show page buttons), name columns stretch (show page episodes, Auto page lists), the show page has a
     compact banner below 640 px high, main window minimum 560×380 (it was 1263 px wide because of the Library
     action row and the player's bar was 1263 too). Windows frame gets resize border + min/max
     buttons (also dialogs). Skips message boxes, frameless (mini player), full screen / maximized, property
     `vc_no_fit` (the next-episode player). Test `tests/test_windows.py`.
   - Screenshots: Windows screen capture (`grabWindow`, PrintWindow) can't see the GL picture (shows what's
     behind / black) - set `sharp.want_grab = True` and read `sharp.grabbed` (re-draws into an FBO).
     Tests: `tests/test_player_extras.py`, `tests/test_upscale.py` (real screen, video without sound, volume 0).
   - **4K files** (`upscale.py`, window `upscale_dialog.py` = "Better picture": More → Picture → Compare...).
     One-click (2026-11-28, `upscale_menu.py`): "Make a 4K copy - Fast / Best" in the right-click menus of show
     page episodes (also "4K copies of all N downloaded episodes of this season"), Library → On this PC (a file or
     a whole show), Downloads → Finished, and the player's Picture menu. Progress: `upscale_bar.py` at the
     bottom of the main window (hidden when none; Pause / Go on, Cancel, "All 4K files…"). GPU: `upscale.gpus()`
     (ffmpeg -v verbose Vulkan "GPU listing"), `chosen_gpu` = setting `upscale_gpu` (picker in the Better
     picture window) else discrete before integrated; ffmpeg `-init_hw_device vulkan=vk:<n> -filter_hw_device vk`,
     Real-ESRGAN `-g <n>`, encoder of that maker first (NVIDIA → nvenc). Here: only the Arc 140T (integrated).
     The window: three cards (live / fast file /
     best file) with this video's wait, disk, where it works; "See the difference" makes one frame three ways
     at 4K (bicubic / Anime4K via libplacebo / Real-ESRGAN) and shows the same crop 1:1; a job list (progress,
     fps, time left, pause / go on / cancel, open, play). Jobs in `<data>/upscale_jobs.json`, one at a time in a
     thread, resumed 10 s after app start (`upscale.resume_pending`), status line "4K copy ready" when done.
     * fast = ffmpeg `libplacebo` + Anime4K balanced + GPU HEVC (`hevc_qsv` here, else nvenc/amf/x264):
       1080p→4K ~42 fps (episode ~14 min, ~15 MB/min). Needs an ffmpeg WITH libplacebo: the bundled one is the
       essentials build (no libplacebo), so `upscale.placebo_ffmpeg()` finds the winget full build.
     * best = Real-ESRGAN `realesr-animevideov3` (realesrgan-ncnn-vulkan 20220424, BSD-3, git-ignored
       `app/tools/realesrgan`, 10 MB, copied by build.py): 5 s pieces (frames → PNG → ESRGAN x2/x3/x4 →
       HEVC piece), concat + original audio/subs/fonts. ~1 fps 720p, ~0.5 fps 1080p here (10-18 h an episode),
       below-normal priority; survives pause / app restart (finished pieces kept).
     * smooth = **"4K 144"** (2026-11-29; user's goal: 4K + 144 Hz together on the future PC, RTX 2080 Ti, a
       4K 144 Hz monitor - needs DisplayPort, the 2080 Ti's HDMI is 2.0 = 4K 60). One pre-made file: live
       144 fps interpolation at 4K isn't possible on that card. RIFE `rife-v4.6` (rife-ncnn-vulkan 20221029,
       MIT, git-ignored `app/tools/rife`, only exe + v4.6 model kept, ~18 MB) at the video's own size, then
       Anime4K (libplacebo) → 4K, GPU HEVC. Per 5 s piece: one ffmpeg pass writes PNGs + `mpdecimate`
       (showinfo@dup = new pictures; the user's episodes: 55-65 % of frames are new, drawn on twos/threes) +
       scene scores (metadata@cut, > 0.3 = cut) → `smooth_plan`: RIFE gets only the new pictures (+ the next
       piece's first frame), dir mode `-n keys*mult` (output o at o/mult between keys); each pair is placed in
       real time (held ≤ 3 frames → motion spread over them, longer = still then one frame of motion, a cut is
       never blended), every output frame = the latest started RIFE frame. `mult` 6 (144) or 5 (120, setting
       `smooth_hz`, else the rate saved in Windows: the user's screen is at 120 Hz by choice, 2026-12-03). Arc 140T: ~2 RIFE frames/s at 1080p (first run ever is slow: shader compile) → many hours
       an episode; ~45 MB/min (estimate). Output `[4K 144].mkv`, 143.86 fps.
     * **Names (2026-12-04)**: every label comes from `upscale.short_name / full_name` ("4K 120 Best"), with the copy's
       own rate (`mult_hz(job mult)`, `copy_hz(file)`). Menus offer one smooth rate only (Settings → App → 4K copies,
       `smooth_hz`, 0 = this screen), only kinds not made yet, and Play only for copies that exist. File tags
       `[4K 120]` / `[4K 144]` (`TAGS`). Smooth speeds are stored as for 144 (`as_144`).
     * **Auto 4K per series** (show page banner "✨ Auto 4K" menu: Off / Fast / Best / 4K 144, setting
       `auto_4k` {AniList id: engine}): choosing one queues the downloaded episodes you haven't watched;
       every later finished download of that show (`AutoDownloader.auto_4k` via `finish_hooks`,
       `lib.file_episode`) is queued too. "Download the whole season and make 4K copies" = that + auto season.
     * **The 4K copy plays first** (2026-11-29, user: "playing ... a video that has a 4k copy should start it
       and not original. in both phone and pc"). Setting `play_4k` (default on; Picture menu toggle).
       `upscale.pick_copy(src, hz)`: screen ≥ 100 Hz → smooth 4K 144 first, else Best > Fast > smooth.
       `gui.play_file` is the one door: it swaps in the copy (PC: the screen's best rate from `display_hz.rates`)
       but keeps watched / resume / next episode / player memory (`PlayerWindow(source=)` = `self.src`) on the
       episode's own file; a copy opened by name maps back via `upscale.original_of`. 4K menus also have
       "Play the original". Phone: `/api/file` sends the copy too (`?hz=` = phone screen, `?original=1` when
       the phone can't decode it), with ETag + If-Range so a resumed "Save to phone" never mixes two files.
     * **4K 144 Best** (engine `smooth_best`, tag `[4K 144 Best]`, 2026-11-29): `_smooth` with RIFE, then
       Real-ESRGAN only on the pictures the plan shows (`kref` -> `kup`, scale 2-4x, lanczos to 3840x2160), no
       Anime4K. `SMOOTH = ("smooth", "smooth_best")`; pick_copy: 100 Hz+ screens get it first.
     * **Estimates for the PC the app runs on**: `DEFAULT_FPS` = the Arc 140T laptop; `gpu_factor(gpu)` =
       sqrt(TFLOPS ratio x memory-bandwidth ratio) from `GPU_SPECS` (unknown card 2x, built-in 0.8x);
       `estimate(..., settings=)` uses real job speeds only if measured on the chosen chip
       (`upscale_speed_gpu`), and says "estimate for <chip> - exact after the first job" / "measured on this PC".
       RTX 2080 Ti ~3.9x the laptop. Better picture window: 5 cards (2 rows).
     * **Public networks**: Windows' "Allow access?" box makes the inbound rule for **Private** only, so on a
       Wi-Fi Windows calls Public the TV / phone are blocked (Tailscale = Private, works). `public_networks()`
       (Get-NetConnectionProfile) -> warning + "Make it Private…" (ms-settings:network-wifi) in Settings → Phone
       and a status line when the link starts. The app never changes the firewall itself.
     * **TV / devices without a camera** (2026-11-29, phone app on the user's Google TV): `/api/ping` (no code),
       `POST /api/pair` + `GET /api/pair/<id>` (no code; the PC shows "Link a device - Allow?" (`_ask_pair`, parent =
       main window so closing it never quits a tray-hidden app); on Allow the device gets `link()` once; 3 min,
       5 requests / 10 min per address), `GET /api/anilist` (code) = the PC's AniList token+user for devices with
       no browser. `/api/file?smooth=0` = never the 4K 144 copy (TVs decode 4K only to 60).
     * Screen refresh rate (`display_hz.py`, Win32 EnumDisplaySettings / ChangeDisplaySettingsEx; Windows lists
       only modes screen + cable can do): Picture menu "Screen: N Hz (can do M)", "Switch this screen to M Hz"
       (kept in Windows), "Full screen: switch the screen to the Hz that fits the video" (`player_auto_hz`;
       highest rate that's an exact multiple of the fps, e.g. 24 → 144/120; a screen at 100+ Hz that already fits stays; back on leaving full screen /
       closing; handed to the next episode; `hz_restore` setting puts it back at app start after a crash).
       Stats panel (I) shows the screen line too. This laptop: 2880×1800, rates 24-120, runs at 120 (WMI said 60
       - wrong, `display_hz` reads the real mode).
     * Output `<episode folder>\4K\<name> [4K Anime4K|Real-ESRGAN].mkv` + sidecar subtitles; the library scan
       skips folders named `4K` (`local_library.scan`). Speeds of finished jobs → setting `upscale_speed`.
     * Tried on the user's real 1080p episode (Spy×Family S02E05): live levels, the 3-way preview, speeds.
       **Not yet tried by the user**; no whole real episode made into 4K yet.
   - Tested only off-screen with generated media (`tests/test_player.py`) + the sync on one real episode's
     audio with artificial shifts/cuts; **not yet tried by the user with real out-of-sync subtitles**.
   - numpy + onnxruntime are imported by `subsync.py` → PyInstaller bundles them (exe folder grows ~50-80 MB);
     sync shows a message if numpy is missing, and skips the neural hearing without onnxruntime.

6. **Best server** (`servers.py`): every server the user plays on one episode page is a capture with the same
   `pageUrl`; they share ONE download window (`gui.ask_download` adds to an open dialog), ranked: working >
   has sound > resolution > bitrate (HEVC/AV1/VP9 ×1.5). Playlists with codecs are judged as is; plain files /
   single-quality playlists are probed with ffprobe (start of the stream only). Auto-switches to the best unless
   the user picked a server. Test: `tests/test_servers.py`.
   **aniplus episode pages (from the user, for the planned auto-download):** ~30-40 s loading screen
   ("טוען את הפרק...") before the player; server buttons under the player: "שרת ניסיון" (trial server) is
   usually the fastest; the coloured buttons with a 🔒 ("שרת תורמים" etc.) are premium - the user doesn't pay,
   NEVER try them; usually ~5 more free servers, not always the same ones. Some servers have one resolution,
   some lack sound, some don't work. Tested 2026-11-24 on Spy×Family ep 1 (/episode/536): free buttons
   "שרת ניסיון", "שרת 1".."שרת 4"; premium buttons have aria-label "שרת זה זמין למשתמשים תורמים". Only
   ניסיון + 4 worked (1, 3 "The system is under maintenance", 2 black). Some players need 2+ clicks on play,
   some open an ad tab/window on the first click (close it, click again). Broken servers send no stream at
   all (so they never reach the app). ניסיון claimed 2.5 Mbps but measured 1.9 = same file as שרת 4, faster.
   - Real bitrate: `servers.measure` downloads 3 pieces (20/50/80%) of the media playlist with the captured
     headers → real bitrate + download speed (ties within 3% → faster wins); a playlist/pieces that don't load
     = not working. Server names: `extension/relay.js` notes the clicked aniplus button (not 🔒 ones) →
     `background.js` adds `server` to captures (≤3 min) → shown in the dialog (bidi-isolated).
   **One Piece (AniList 21) comes from onepiece-nakama.com, not aniplus (`nakama.py`, 2026-12-06):** episode page
   `/episode/פרק-N/` (worked out from the number; `Library.watch_link` / `episode_url` answer it without a page read),
   server buttons with direct links in `data-dl`: Google Drive (`uc?export=download`, then the "can't scan" form's
   `confirm=t` address; old ids give 404) and MEGA / MEGA 1 / MEGA 2 (API "g" request → temporary address + size;
   AES-128-CTR, key after `#`; `MegaDownload` fetches pieces then decrypts). No browser. `pick` reads the first 4 MB of
   each server's file (ffprobe: real height) - servers can hold different files - highest resolution, then biggest
   file, Drive among equals. MEGA's free allowance is per IP (~5 GB / 6 h, HTTP 509 / API -17).
   Allowance used up = `nakama.MegaLimit`, not a failure: `mega_wait()` leaves MEGA alone (X-MEGA-Time-Left or 1 h), its
   items stay "queued" in the manager ("Waiting for MEGA's free allowance") and go on by themselves, also after a
   restart. Other failures: `AutoDownloader._nakama_finished` retries after 1 h, 3 h...
   **aniplus's show page changed in mid-December 2026** (episode entries without `anime_id`: every list read empty);
   `parse_show` reads both forms, `_store_show` never replaces known episodes by none.
   **Auto-download (built 2026-11-24, `auto_download.py`):** shows switched on (show page "⬇ Auto-download",
     Library right-click; `library.json` `auto_dl`) get their next `auto_ahead` (Settings, default 2) aired,
     not-yet-on-PC episodes fetched one at a time, every minute inside the download schedule (if on).
     App offers `{id,url}` at `GET /auto-next`; `background.js` polls every 30 s, opens it in its own small
     unfocused window (players don't start in background tabs), closes ad tabs/popups; `extension/auto.js`
     (top frame) waits for free buttons, tries each (ניסיון first, 🔒 never), nudges players (muted play,
     big-play buttons, in every frame via `vc-play`) until a capture arrives or 25 s; then `POST /auto-done`.
     App ranks with `servers.py` (measures real bitrate) and queues the best with `start_now` - no window
     (`ask_download` skips pages `auto.owns`). Failures retried after 20 min, max 3/day. Show page episode
     right-click "Download automatically" and `POST /auto-try {pageUrl}` start one now. Test: `test_auto.py`.
   **Stopping / cancelling (2026-11-28, Auto-download page):** "Stop everything" (empties the line, closes the
     pages in Chrome, pauses), "Stop this one" (In Chrome now), a **Downloading** section (aniplus downloads not
     finished: Pause / Resume / Cancel download / Cancel all = stop + remove + delete pieces), line rows can be
     multi-selected. Stopped / cancelled episodes go to setting `auto_skip` ("mid:ep") so auto shows don't fetch
     them again; asking for one again by hand clears it. App → extension: `/auto-next` also returns
     `cancel: [job ids]` (`CaptureServer.cancel_auto`), `background.js cancelAuto` closes those windows
     (extension 1.8.4). Captures of a stopped page open no download window for 10 min (`owns`).
     **Whole season = from your progress on** (show page "Download the whole season automatically" and the
     phone's `season: true`): episodes ≤ AniList progress are skipped (the user had Re:Zero S2 Part 2 watched to
     9 and it fetched all 12); a watched one can still be fetched alone (right-click it).
   **Auto-download smarts (2026-11-25):**
   - Expired links: `_blocks(item)` - a paused / queued (not running) download whose capture `time` is > 30 min old
     (`STALE`) no longer blocks its episode (`_has_download`, `candidates`); the page is opened again, a fresh
     capture of the same server resumes it via `manager._refresh_link`, else the new best download is queued and
     the expired items of that page are removed from the list (pieces kept; the downloader's fingerprint check
     reuses or clears them). (Spy×Family S1E8 /episode/544 was stuck that way on 2026-11-24.)
   - Pacing: `refused()` on aniplus download failures matching `HTTP 401|403|429|5xx` (via `Manager.finish_hooks`,
     called at the end of `_on_download_finished`) and on pages where no free server played / no key (after the
     small-window retry). `PACE`: <2 in a row = normal; 2-3 → 2 at once + 1 min between pages; 4-5 → 1 + 3 min;
     6+ → 1 + 10 min. A started/finished download resets it; 1 h without refusals resets it. Shown on the page.
   - `move_on()` (each tick): an auto show whose season is FINISHED on AniList with every episode after your
     progress on this PC → the next season (`Library.next_season`, skipping COMPLETED ones; not DROPPED, out per
     `not_out`) is switched on and the old one off; works for a next season not on the list (progress 0).
   - Free space / clean-up / wake: `disk_care.py` (`DiskCare`, created by `AutoDownloader`, ticked by it every
     minute). Settings card "Disk space and night runs" (`disk_care.settings_card`, inserted in `SettingsDialog`
     after Auto-download): `min_free_gb` (default 5, 0 = off) → `space_ok()` blocks new pages + one warning per 6 h;
     `cleanup_mode` off|recycle|move (default off), `cleanup_days` (7), `cleanup_to`: only files this app downloaded
     (done items' outputs + `library.file_ids`) that are WATCHED (local_progress watched, or AniList progress ≥ the
     file's episode; "since" = local `updated` or the first time seen watched, kept in `<data>\disk_care.json`),
     never ones being re-watched (`watched: False` with a position) or open in a player; subtitle files with the
     same stem go along; Recycle Bin = `SHFileOperationW` FO_DELETE + ALLOWUNDO, only on DRIVE_FIXED (else kept);
     move keeps `<show>\Season NN` and updates file_ids / local_progress / resume / item output. Hourly.
   - Wake: `wake_pc` + schedule on → on Settings Save `schtasks /Create /XML` task **"Video Capture - wake for
     downloads"** (daily at `schedule_from`, WakeToRun, InteractiveToken, runs `VideoCapture.exe --wake`; `main.py`:
     `--wake` exits at once if port 9614 answers, else starts hidden in the tray). Recreated when the start time
     changes (`wake_task_at`), deleted when unticked. While the line works inside the schedule the PC is kept awake
     (`SetThreadExecutionState`); sleep again (`SetSuspendState`) only if the minute timer had a > 5 min gap (the
     PC was asleep), no input since that wake (`GetLastInputInfo`), 2 quiet ticks, inside the schedule, no player
     open. **Not yet tried with a real wake from sleep** (schtasks call tested with a fake runner only; Windows
     must allow wake timers).
   - Hebrew subtitles: `auto_subs.py` (`AutoSubs`, finish hook): finished non-aniplus download, no subtitle tracks in
     the job, no `<stem>.*.srt` next to it, ffprobe finds no subtitle stream → name from the file ("Show S02E03")
     or page title → IMDb id (`subtitles.imdb_search`) → Wizdom (season/episode) best by file name, else
     OpenSubtitles (`he`) with the user's key → `<video>.he.srt`. Setting `auto_subs` (default on). Tests:
     `tests/test_disk.py` (offline fakes; Recycle Bin faked).

7. **Phone link** (`phone_link.py`, built 2026-11-24): the Anime Tracker phone app talks to THIS PC - no cloud
   database (the user refuses paid DBs). Own port **9615**, bound to all interfaces, **off by default**:
   Settings → "Phone (Anime Tracker app)" card (`settings_card`, inserted at the end of `SettingsDialog`)
   switches it (`settings.json` `phone_link`) and shows the QR code (`qr.py`, own tiny encoder, byte mode
   v1-10, no package) + addresses + port + pairing code (`phone_token`, 16 chars, "New code" replaces it).
   QR/pairing link: `animetracker://pc-link?n=<pc>&p=9615&h=<lan ip>,<100.x tailscale ip>&t=<code>`.
   Every request needs `Authorization: Bearer <code>` (or `?t=`), constant-time compare; 20 wrong codes from one
   address in 10 min → 429 for 10 min. API: `GET /api/hello`, `GET /api/downloaded` (AniList id → episode →
   size/name from `Library.downloaded()`, + `busy` = downloading / in Chrome / in line with exact ids),
   `GET /api/status` (auto-download paused, Chrome last seen, in Chrome, line, history), `POST /api/download
   {id, episodes[] | season:true, title}` (skips on-PC / busy / `not_out`, resolves `watch_link` → `auto.try_now`),
   `GET|HEAD /api/file/<id>/<ep>` (streams the file, HTTP ranges → the phone can seek). `GET /api/position/<id>/<ep>` /
   `POST /api/position {id, ep, pos, dur, final}`: resume shared with the phone (latest stop wins, written to
   `local_progress` + `resume` under EVERY spelling of the path - the On this PC scan stores `C:/x\y`, downloads
   `C:\x\y`; saved to disk only on `final`/watched). Handlers run on server
   threads; data is read on the UI thread via `_Ui.run` (queued signal + wait). Nothing on the PC polls - the
   phone asks (idle cost: a few MB). gui.py: `self.phone = PhoneLink(self)`, `phone.apply()` after
   `m.start()`, `phone.stop()` on close. Windows Firewall asks on first switch-on (allow private networks).
   **Away from home = Tailscale** (free personal plan): install on PC + phone, same account; the PC's
   100.x address appears in the card; scan again. Phone tries home address first, then Tailscale.
   Test: `tests/test_phone.py` (also writes the QR fixture for the phone's ZXing test via `VC_QR_FIXTURE`).
   Not yet tried with the real phone / real Tailscale (emulator e2e against a fake PC passed).
- **Netflix history, every profile** (`netflix.py`, `extension/netflix.js`, added 2026-12-02 on the PC): the app asks
   (`ask_netflix` -> GET `/netflix-next`) nightly at `netflix_hour` (default 4, or later that day) and with
   Library -> TV & Movies -> "Netflix sync now" (also POST `/netflix-sync-now`). The extension opens
   netflix.com/viewingactivity (-> /settings/viewed) minimized; netflix.js reads the profiles from the page HTML
   (`"firstName":"..","guid":".."`) and, per GUID, Netflix's own GraphQL `ViewingHistoryPaginated` (persisted query
   id `d17f5a15-6eff-464c-8099-1a1fe5a4d82c` v102, headers content-type json only, POST /graphql, 100 a page,
   only newer than `since`). No profile switch / PIN. The old shakti `/viewingactivity` API is gone (404). If
   Netflix changes the query id, every profile reports an error (shown on its row in the tab). Kept in
   `<data>/netflix.json`; POST `/netflix-history` up to 24 MB. Not sent to Trakt (other people's profiles).
- **Chrome on demand** (`browser.py`, setting `chrome_on_demand`): browser work waiting (auto-download pages, a
   Netflix sync) and the extension silent > 75 s -> starts Chrome (`--profile-directory=<profile with the
   extension, from Secure Preferences> --no-startup-window`). The extension reports the user's own windows
   (`/auto-next?w=N`); a Chrome the APP started is closed after 3 idle min only when N == 0 (taskkill, then /F
   20 s later). A Chrome the user had open is never closed.
- **Trakt for what's watched on this PC** (library.py `trakt_refresh`): non-anime files on this PC are linked by
   themselves when Trakt has exactly one match (title [+ year]); a show link covers all its seasons
   (`trakt_key_for`); watched files are sent once (`trakt_sent`, a 2nd send = a 2nd play); Trakt pictures
   (`?extended=images`) for the TV & Movies tab and Home cards. Anime (Hebrew aniplus names, AniList-linked) never.

- **Claude desktop app = MSIX container** (found 2026-12-02): programs started from Claude's shells (PowerShell /
   Bash / the Terminal panel) get their NEW files under %LOCALAPPDATA% redirected to
   `%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Local\...` (existing files are changed in place). The app
   started that way used another data folder than the app started from the Start menu. So: never start
   VideoCapture.exe (or copy app data) from a Claude shell - ask the user to start it; a shell sees a MERGED view
   (redirected files shadow the real ones). `tools-local/merge_data.ps1` merged the redirected data back once.
   Building into `dist\` (Desktop) and copying the program over the existing Programs folder is fine.

- **Added 2026-12-02 (research ideas)**: `tray_menu.py` (tray right-click quick status / actions; tray.py draws data
   built on the UI thread every 2 s; app icon = `cache\tray_icon.ico`). `watch_log.py` (`watch_log.jsonl`: every watch,
   every source, `who` = Netflix profiles / TV choice; same watch within 6 h noted once; filled once from past data by
   `Library.fill_watch_log`). `scrobble.py` (Trakt live start/pause/stop from the PC player, non-anime; the stop
   replaces the history mark via `Scrobbler.claim`). Netflix sending `netflix_push` auto/review/off +
   `netflix_review.py`. Stats "All your watching" (`stats.watch_review`). `dup_scan.py`/`dup_dialog.py` (Recycle Bin).
   `backup.py` (nightly zip, no tokens/keys, 14 kept). `id_map.py` (+ `Library.netflix_ids`; next season by a known
   name). `where.py` (show page). Calendar: aniplus `seen` times + `air_times` -> `Library.subs_delay`,
   `home_page.subs_text`. Phone API: `/api/profiles`, `/api/position` takes `who` ("A+B") and `at` (late send).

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
- **Work moved to the user's desktop PC (RTX 2080 Ti) on 2026-11-30.** Fresh PC: Python 3.14,
  `python -m pip install -r requirements.txt`, `winget install Gyan.FFmpeg` (full build = libplacebo for the Fast
  / 4K 144 engines), git-ignored pieces from the laptop's transfer kit ("Anime suite - move to PC": `app/tools`
  (RIFE + Real-ESRGAN), `app/ffmpeg` (essentials build bundled by build.py), `tests/media`, the app data
  `%LOCALAPPDATA%\VideoCapture` without the AniList / Trakt logins - DPAPI, laptop-only: sign in again). Same
  `phone_token` in settings.json = the phone / TV find the new PC on the home network by themselves
  (rediscover); away from home they need the new PC's Tailscale address (scan the QR once). On the 2080 Ti
  (discrete) RIFE / Real-ESRGAN use their default threads; estimates scale ~3.9x the laptop until measured.
  Open item: the laptop's Re:Zero S2E15 Best job (paused, 14,963 / 39,562) is NOT moved - remake it on the PC.
- Run from source: `python app\main.py` (needs `PySide6-Essentials` + `PySide6-Addons` 6.12, Python 3.14).
- Tests: `python tests\run_all.py` (or single `python -X utf8 tests\test_<x>.py`): naming, engine, manager,
  extension (real Edge), gui, library, franchise, trakt, local, player (subtitle sync + player window), auto, disk (clean-up, wake, auto subtitles), phone, exe. Offline fakes; a few live checks
  (AniList/aniplus reachability) skip when offline.
- `build.py` `NOT_OURS`: packages installed on this PC for other things (PyTorch) that PyInstaller would pack.
- Build: `python build.py` → `dist\Video Capture\` (~333 MB, PyInstaller, bundles ffmpeg + extension).
- **Installed copy**: `%LOCALAPPDATA%\Programs\Video Capture\VideoCapture.exe`; Desktop + Start-menu
  shortcuts point there. Update = stop `VideoCapture` process (closing only hides to tray!), then
  `robocopy "dist\Video Capture" "%LOCALAPPDATA%\Programs\Video Capture" /MIR`, start the exe.
  Killing the app (Stop-Process) leaves a running 4K job's tool (realesrgan / rife / ffmpeg) alive, writing into
  the same work folder as the resumed job: stop those orphans too (parent = the old PID).
- Extension: loaded unpacked in the browser (user reloads it after changes; current version **1.6.0**).
- Gotcha: closing the window minimizes to tray. Starting the exe again now sends `POST /show` to the running
  copy and exits (several copies used to run at once and overwrite each other's `library.json`).

## Known limits / to-do ideas
- **Next session plan** (phone + PC items): `C:\Users\sinai\Desktop\anime tracker\NEXT_STEPS.md`.
- Sync: train on the user's files (`sync_train.py`, prints how often each hearing alone was right); Silero is
  tested on Windows-synthesised speech over music (tests), not yet on real out-of-sync anime subtitles.
  The exe build with onnxruntime is untested (PyInstaller should pick it up; check `models\` is next to the exe). Boost path lip-sync
  (~0.1 s) not measured on real hardware.
- Netflix + real VLC tracking need a real-world test; Netflix DOM/state selectors may change.
- Player watcher counts paused time; could add Windows media-session (SMTC, needs `winrt` package —
  ask before installing) for exact positions in apps that support it.
- Intro times only when AniSkip/IntroDB have them; could add local detection (audio fingerprint across
  episodes of a season, like Jellyfin's intro skipper).
- Phone ↔ PC: done through the phone link (section 7, PC = server, Tailscale away from home). Phone still
  uses old guessy aniplus links for "Watch".
- Ideas listed earlier: stats, notifications for new episodes, scores/notes, recommendations, smarter
  player ("streamer") features.

## Git
Branch `anime-suite` (repo created here). Remote: private GitHub repo `SinaiAvi/video-capture` (remote URL names the SinaiAvi account; this PC's Git has another saved account too). `.gitignore` keeps out personal data, ffmpeg,
build/dist, test output. Author is set in the repo-local git config. No remote.

## Added 2026-12-03
- **Find** (`find.py`, `find_page.py`): movies / series by Hebrew or English name (Trakt + Wikidata) and where to watch:
  this PC, Netflix in Israel (TMDB token, `tmdb_account.json`, encrypted), free legal sites; watchlist in `find.json`.
  Torrent / pirate-site search was asked for and declined - don't add it.
- VLC's handled positions are kept (`library.vlc_seen`): without them every start flipped finished movies back.
- `awake.py`: screen on while playing; the fullscreen border that keeps menus above the OpenGL picture.
  Full screen on Windows = `awake.fill_screen` / `restore_window`, NOT Qt's showFullScreen: an OpenGL window that covers
  the screen without a border is taken over by the driver ("no signal" on the user's 4K 120 Hz screen). So Qt's
  `isFullScreen()` is False: use `PlayerWindow.is_full()`. Qt builds the window anew for the first OpenGL viewport and for
  window flags: `_refill_screen()` after those (2026-12-04).
- **Clean space** (`clean_space.py`, `clean_dialog.py`, `/api/clean`; the app's CleanScreen): deletes watched videos with their
  4K copies + subtitles. Phones send ids of the app's own list, never paths; what's playing or upscaling stays.
- **Torrents** (`torrents.py`, Find box, `/api/torrent`): a link is looked up first; only public-domain films in the Internet
  Archive's curated collections and the Blender films (`OPEN`) pass. Keep that check - it's the condition the feature was built on.
  aria2 is bundled from `app/tools/aria2` (git-ignored).

## Full review, 2026-12-24
- `Library.groups()` is cached (key: entries' status + the franchise dict's values): callers must not change the result;
  replace a `franchise[...]` value, don't change it in place. Home refresh 359 -> 73 ms on the real list.
- `safe_json.py` reads library.json / settings.json / the download list: a broken file is kept as `.broken`,
  library.json and settings.json fall back to a daily `.bak`.
- `library_changed()` waits while a video is full screen (`_film_on`), then runs from `_tick`.
- `Library.run_aside` = own thread for things that must not wait behind network work (the VLC & co. watcher).
- `intro_detect` loads numpy at first use (0.3 s of the start).
- Trakt watched lists: all pages (`Trakt._pages`).
