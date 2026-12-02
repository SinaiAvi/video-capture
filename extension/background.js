// Video Capture - background service worker.
// Watches every network response the browser receives, picks out real media
// (whole files and stream manifests, not the thousands of small segments),
// remembers the request headers the site used (Referer, Cookie, User-Agent...)
// so the desktop app can repeat the request exactly, and sends it to the app.

const APP_URL = "http://127.0.0.1:9614";
const MIN_FILE_BYTES = 300 * 1024; // ignore tiny clips: ads, previews, UI sounds

// Extensions that mark a whole media file or a manifest.
const MANIFEST_HLS = /\.m3u8?(?:[?#]|$)/i;
const MANIFEST_DASH = /\.mpd(?:[?#]|$)/i;
const FILE_EXT = /\.(mp4|m4v|webm|mkv|mov|flv|f4v|avi|wmv|3gp|mp3|m4a|aac|ogg|oga|opus|wav|flac)(?:[?#]|$)/i;

// Things that are pieces of a stream, never the whole video.
const SEGMENT_EXT = /\.(ts|m4s|m4f|cmfv|cmfa|cmft|vtt|webvtt|key)(?:[?#]|$)/i;
const SEGMENT_NAME = /(?:^|[\/_\-.])(seg|segment|frag|fragment|chunk|part)[_\-]?\d+/i;
const SEGMENT_TYPES = ["video/mp2t", "video/iso.segment", "audio/iso.segment"];

const HLS_TYPES = ["application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl"];
const DASH_TYPES = ["application/dash+xml"];

// Request headers we must not replay (the app sets these itself).
const DROP_HEADERS = new Set(["range", "host", "content-length", "connection", "accept-encoding", "if-range", "if-none-match", "if-modified-since"]);

const pendingHeaders = new Map(); // requestId -> request headers

function header(list, name) {
  if (!list) return "";
  const h = list.find((x) => x.name.toLowerCase() === name);
  return h ? h.value || "" : "";
}

function totalSize(responseHeaders, status) {
  // 206 responses: "Content-Range: bytes 0-1023/987654" -> total is after the slash.
  const range = header(responseHeaders, "content-range");
  const m = range.match(/\/(\d+)\s*$/);
  if (m) return Number(m[1]);
  const len = Number(header(responseHeaders, "content-length"));
  return status === 200 && len > 0 ? len : 0;
}

function classify(url, contentType) {
  const path = url.split(/[?#]/)[0];
  const ct = contentType.toLowerCase().split(";")[0].trim();

  if (HLS_TYPES.includes(ct) || MANIFEST_HLS.test(path)) return "hls";
  if (DASH_TYPES.includes(ct) || MANIFEST_DASH.test(path)) return "dash";

  if (SEGMENT_TYPES.includes(ct) || SEGMENT_EXT.test(path) || SEGMENT_NAME.test(path)) return null;

  if (ct.startsWith("video/") || ct.startsWith("audio/")) return "file";
  if (FILE_EXT.test(path) && (ct === "" || ct === "application/octet-stream" || ct === "binary/octet-stream")) return "file";
  return null;
}

async function getSettings() {
  const s = await chrome.storage.local.get({ autoSend: true });
  return s;
}

async function getTabItems(tabId) {
  const key = "tab_" + tabId;
  const data = await chrome.storage.session.get({ [key]: [] });
  return data[key];
}

async function setTabItems(tabId, items) {
  await chrome.storage.session.set({ ["tab_" + tabId]: items });
  if (tabId >= 0) {
    chrome.action.setBadgeText({ tabId, text: items.length ? String(items.length) : "" }).catch(() => {});
    chrome.action.setBadgeBackgroundColor({ tabId, color: "#1a73e8" }).catch(() => {});
  }
}

async function sendToApp(item) {
  try {
    const r = await fetch(APP_URL + "/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(item),
    });
    return r.ok;
  } catch (e) {
    return false; // app not running
  }
}

// URLs the app decided to hide (quality-only parts of a master playlist, ads).
async function getHidden() {
  try {
    const r = await fetch(APP_URL + "/hidden");
    return r.ok ? (await r.json()).urls : [];
  } catch (e) {
    return [];
  }
}

// Badge = number of real videos (the app needs a few seconds to classify each stream).
async function refreshBadge(tabId) {
  if (tabId < 0) return;
  const hidden = new Set(await getHidden());
  const n = (await getTabItems(tabId)).filter((x) => !hidden.has(x.url)).length;
  chrome.action.setBadgeText({ tabId, text: n ? String(n) : "" }).catch(() => {});
}

// Serialize storage updates so parallel responses don't overwrite each other.
let queue = Promise.resolve();
function enqueue(fn) {
  queue = queue.then(fn).catch((e) => console.warn("Video Capture:", e));
  return queue;
}

async function recordMedia(details, kind, contentType, size, requestHeaders) {
  let pageUrl = details.initiator || "";
  let pageTitle = "";
  if (details.tabId >= 0) {
    try {
      const tab = await chrome.tabs.get(details.tabId);
      pageUrl = tab.url || pageUrl;
      pageTitle = tab.title || "";
    } catch (e) { /* tab closed */ }
  }
  let server = "";
  if (details.tabId >= 0) {   // the aniplus server button clicked last in this tab (relay.js)
    const k = "server_" + details.tabId;
    const s = (await chrome.storage.session.get(k))[k];
    if (s && Date.now() - s.t < 180000) server = s.name;
  }

  const headers = {};
  for (const h of requestHeaders || []) {
    if (!DROP_HEADERS.has(h.name.toLowerCase()) && !h.name.startsWith(":")) headers[h.name] = h.value || "";
  }

  const item = {
    url: details.url,
    kind,               // "file" | "hls" | "dash"
    contentType,
    size,               // bytes, 0 if unknown (always 0 for manifests)
    method: details.method,
    headers,            // exact headers the browser sent (incl. Cookie, Referer)
    pageUrl,
    pageTitle,
    server,
    tabId: details.tabId,
    time: Date.now(),
    sent: false,
  };

  await enqueue(async () => {
    const items = await getTabItems(details.tabId);
    const existing = items.find((x) => x.url === item.url);
    if (existing) {
      if (!existing.size && item.size) existing.size = item.size;
      await setTabItems(details.tabId, items);
      return;
    }
    items.push(item);
    await setTabItems(details.tabId, items);
    await flushUnsent();
  });
}

// Send everything the app hasn't received yet, oldest first (keys, then media).
// Covers the app being started after the page loaded: the master playlist and key
// are requested on page load, before the user presses play. Runs inside enqueue().
async function flushUnsent() {
  const { autoSend } = await getSettings();
  if (!autoSend) return;

  const { pendingKeys = [] } = await chrome.storage.session.get("pendingKeys");
  while (pendingKeys.length) {
    if (!(await sendToApp(pendingKeys[0]))) {
      await chrome.storage.session.set({ pendingKeys });
      return; // app not running - try again later
    }
    pendingKeys.shift();
  }
  await chrome.storage.session.set({ pendingKeys });

  const all = await chrome.storage.session.get(null);
  const unsent = [];
  for (const [key, items] of Object.entries(all)) {
    if (key.startsWith("tab_")) for (const it of items) if (!it.sent) unsent.push([key, it]);
  }
  unsent.sort((a, b) => a[1].time - b[1].time);
  const touched = new Set();
  for (const [key, it] of unsent) {
    if (!(await sendToApp(it))) break;
    it.sent = true;
    touched.add(key);
  }
  for (const key of touched) {
    await chrome.storage.session.set({ [key]: all[key] });
    const tabId = Number(key.slice(4));
    setTimeout(() => refreshBadge(tabId), 2000);
    setTimeout(() => refreshBadge(tabId), 6000);
  }
}

// "Watched" reports wait here while the app is closed (sent when it runs again). Runs inside enqueue().
async function flushWatched() {
  const { pendingWatched = [] } = await chrome.storage.session.get("pendingWatched");
  while (pendingWatched.length) {
    try {
      const r = await fetch(APP_URL + "/watched", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(pendingWatched[0]),
      });
      if (!r.ok && r.status !== 400) break;
    } catch (e) {
      break; // app not running
    }
    pendingWatched.shift();
  }
  await chrome.storage.session.set({ pendingWatched });
}

// Retry regularly, so captures made while the app was closed arrive once it starts.
chrome.alarms.create("flush", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name === "flush") {
    enqueue(flushUnsent); enqueue(flushWatched);
    (async () => { await checkUpdate(); await checkAuto(); await checkNetflix(); })();   // never update while auto pages are open
  }
});

// ---- Netflix history: the app asks (nightly / "Sync now"); a minimized Netflix window reads it (netflix.js)
const NETFLIX_TIMEOUT = 2 * 60 * 1000;    // no word from the page for this long = stuck (a first sync takes minutes)
const NETFLIX_MAX = 30 * 60 * 1000;
async function checkNetflix() {
  const { netflixJob } = await chrome.storage.session.get("netflixJob");
  if (netflixJob) {
    const quiet = Date.now() - (netflixJob.seen || netflixJob.start);
    if (quiet > NETFLIX_TIMEOUT || Date.now() - netflixJob.start > NETFLIX_MAX) {
      const why = netflixJob.seen ? `stopped after ${netflixJob.note || "starting"}` : "the Netflix page never answered";
      await finishNetflix({ id: netflixJob.id, report: { error: "timed out: " + why } });
    }
    return;
  }
  let job = null;
  try {
    const r = await fetch(APP_URL + "/netflix-next");
    if (r.ok) job = (await r.json()).job;
  } catch (e) { return; }   // app not running
  if (!job) return;
  const win = await chrome.windows.create({ url: "https://www.netflix.com/viewingactivity", focused: false,
                                            state: "minimized" });
  const tab = win.tabs && win.tabs[0];
  if (!tab) return;
  chrome.tabs.update(tab.id, { muted: true }).catch(() => {});
  await chrome.storage.session.set({ netflixJob: { id: job.id, since: job.since || {}, floor: job.floor || 0,
                                                   known: job.known || [],
                                                   tabId: tab.id, windowId: win.id,
                                                   start: Date.now() } });
}

async function finishNetflix(result) {
  const { netflixJob } = await chrome.storage.session.get("netflixJob");
  await chrome.storage.session.remove("netflixJob");
  try {
    await fetch(APP_URL + "/netflix-history", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: result.id || (netflixJob && netflixJob.id) || "", report: result.report || {} }) });
  } catch (e) { /* app gone */ }
  if (netflixJob) setTimeout(() => chrome.windows.remove(netflixJob.windowId).catch(() => {}), 1000);
}

// Loaded unpacked from the app's folder: when the app has a newer copy, reload to use it (no manual reload).
async function checkUpdate() {
  if (Object.keys(await getAutoTabs()).length) return;   // never in the middle of an auto-download
  if ((await chrome.storage.session.get("netflixJob")).netflixJob) return;   // nor of a Netflix sync
  try {
    const r = await fetch(APP_URL + "/ext-version");
    if (!r.ok) return;
    const { version } = await r.json();
    const cur = chrome.runtime.getManifest().version;
    const newer = (a, b) => { const x = a.split(".").map(Number), y = b.split(".").map(Number);
      for (let i = 0; i < 3; i++) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); } return false; };
    if (version && newer(version, cur)) chrome.runtime.reload();
  } catch (e) { /* app not running */ }
}

// ---- auto-download: the app asks for an episode page to be opened and its free servers tried (auto.js).
// The page opens in its own small window (players don't start in background tabs); ad tabs it opens are closed.
const AUTO_TIMEOUT = 5 * 60 * 1000;
async function getAutoTabs() {
  const { autoTabs = {} } = await chrome.storage.session.get("autoTabs");
  return autoTabs;
}
async function setAutoTabs(t) { await chrome.storage.session.set({ autoTabs: t }); }

async function checkAuto() {
  const tabs = await getAutoTabs();
  for (const [tabId, job] of Object.entries(tabs)) {   // stuck pages
    if (Date.now() - job.start > AUTO_TIMEOUT) await finishAuto(Number(tabId), { timeout: true, tried: [] });
  }
  // several at once (the app decides how many it offers); each page in its own window, so every captured
  // request carries its own tab id = its own episode page - streams can't get mixed between episodes
  const w = await userWindows();
  for (let n = 0; n < 6; n++) {
    let job = null;
    try {
      const r = await fetch(APP_URL + "/auto-next?w=" + w);
      if (r.ok) {
        const d = await r.json();
        job = d.job;
        if (n === 0) tidyKeepalive().catch(() => {});
        if (d.cancel && d.cancel.length) await cancelAuto(d.cancel);
      }
    } catch (e) { return; }   // app not running
    if (!job) return;
    if (/^https:\/\/(www\.)?aniplus\.co\/episode\/\d+/.test(job.url || "")) await openAuto(job);
  }
}

// A Chrome the app started (its keep-alive page is open) may also reopen the last session's tabs ("continue where
// you left off"): those aren't the user using Chrome. Noted once, a few seconds after the start.
const isKeepalive = (t) => (t.url || t.pendingUrl || "").startsWith(APP_URL + "/keepalive");
async function noteStartupTabs() {
  const { startupTabs } = await chrome.storage.session.get("startupTabs");
  if (startupTabs) return;
  const tabs = await chrome.tabs.query({});
  await chrome.storage.session.set({ startupTabs: tabs.some(isKeepalive) ? tabs.map((t) => t.id) : [] });
}
setTimeout(() => noteStartupTabs().catch(() => {}), 8000);

// Keep-alive pages pile up: Chrome saves them in its session and restores them at the next start. Keep at most one,
// and none in a window that has tabs of the user's (there it isn't needed to keep Chrome alive).
async function tidyKeepalive() {
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"], populate: true });
  let kept = false;
  for (const w of wins) {
    const keep = (w.tabs || []).filter(isKeepalive);
    const other = (w.tabs || []).length - keep.length;
    for (const t of keep) {
      if (other > 0 || kept) {
        await chrome.tabs.remove(t.id).catch(() => {});   // a duplicate, or not needed beside the user's tabs
      } else {
        kept = true;   // (the only window: closing it would end Chrome - the app does that when its work is done)
      }
    }
  }
}

// Chrome windows of the user's own (not the minimized ones this extension opened, not the keep-alive page or the
// restored tabs of a Chrome the app started): the app may close a Chrome it started only when there are none.
async function userWindows() {
  try {
    const { startupTabs = [] } = await chrome.storage.session.get("startupTabs");
    const restored = new Set(startupTabs);
    const wins = (await chrome.windows.getAll({ windowTypes: ["normal", "popup", "app"], populate: true }))
      .filter((x) => !(x.tabs || []).every((t) => isKeepalive(t) || restored.has(t.id)));
    const { autoWindows = [] } = await chrome.storage.local.get("autoWindows");
    const { netflixJob } = await chrome.storage.session.get("netflixJob");
    const ours = new Set([...autoWindows, ...(netflixJob ? [netflixJob.windowId] : [])]);
    return wins.filter((x) => !ours.has(x.id)).length;
  } catch (e) { return 1; }   // unknown: count as in use
}

async function openAuto(job) {
  // own small window, never focused, tab muted. Not minimized: Chrome stops minimized pages' players, so the key never
  // came and most episodes needed a second try (2026-12-02 log: 11 times). Bottom-right of the last Chrome window's
  // area, out of the way; other windows may cover it (a Chrome the app starts doesn't slow covered windows -
  // browser.py's switches).
  const W = 480, H = 300;
  let left = 0, top = 0;
  try {
    const last = await chrome.windows.getLastFocused();
    if (last && last.width && last.height) {
      left = Math.max(0, (last.left || 0) + last.width - W - 8);
      top = Math.max(0, (last.top || 0) + last.height - H - 8);
    }
  } catch (e) { /* no window yet: top-left */ }
  const win = await chrome.windows.create({ url: job.url, focused: false, state: "normal", width: W, height: H,
                                            left, top });
  const tab = win.tabs && win.tabs[0];
  if (!tab) return;
  chrome.tabs.update(tab.id, { muted: true }).catch(() => {});
  const t = await getAutoTabs();
  t[tab.id] = { id: job.id, url: job.url, windowId: win.id, start: Date.now() };
  await setAutoTabs(t);
  const { autoWindows = [] } = await chrome.storage.local.get("autoWindows");   // survives a reload
  await chrome.storage.local.set({ autoWindows: [...autoWindows, win.id] });
}

// After the extension reloads (update), auto windows it opened before are no longer tracked: close them.
(async () => {
  const { autoWindows = [] } = await chrome.storage.local.get("autoWindows");
  const tracked = new Set(Object.values(await getAutoTabs()).map((j) => j.windowId));
  for (const id of autoWindows) if (!tracked.has(id)) chrome.windows.remove(id).catch(() => {});
  await chrome.storage.local.set({ autoWindows: autoWindows.filter((id) => tracked.has(id)) });
})();

// pages stopped in the app (Auto-download page -> Stop): close their windows, no report back
async function cancelAuto(ids) {
  const t = await getAutoTabs();
  const { autoWindows = [] } = await chrome.storage.local.get("autoWindows");
  let wins = autoWindows;
  for (const [tabId, job] of Object.entries(t)) {
    if (!ids.includes(job.id)) continue;
    delete t[tabId];
    chrome.windows.remove(job.windowId).catch(() => {});
    wins = wins.filter((id) => id !== job.windowId);
  }
  await setAutoTabs(t);
  await chrome.storage.local.set({ autoWindows: wins });
}

async function finishAuto(tabId, result) {
  const t = await getAutoTabs();
  const job = t[tabId];
  if (!job) return;
  delete t[tabId];
  await setAutoTabs(t);
  await enqueue(flushUnsent);   // every capture reaches the app before it decides
  try {
    await fetch(APP_URL + "/auto-done", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: job.id, pageUrl: job.url, tried: result.tried || [], found: result.found || 0,
                             timeout: !!result.timeout, broken: !!result.broken }) });
  } catch (e) { /* app gone */ }
  setTimeout(() => chrome.windows.remove(job.windowId).catch(() => {}), 2000);
  const { autoWindows = [] } = await chrome.storage.local.get("autoWindows");
  await chrome.storage.local.set({ autoWindows: autoWindows.filter((id) => id !== job.windowId) });
}

// ads: ONLY a tab that an auto page itself opened is closed (never any other tab of the user's or of other
// extensions - a new tab can land in a minimized auto window when that was the last active one)
chrome.tabs.onCreated.addListener(async (tab) => {
  if (!tab.openerTabId) return;
  const t = await getAutoTabs();
  if (t[tab.openerTabId]) setTimeout(() => chrome.tabs.remove(tab.id).catch(() => {}), 300);
});
chrome.runtime.onStartup.addListener(() => enqueue(flushUnsent));

// Encrypted HLS: the player fetches a 16-byte AES key, often from an address that
// requires the player's authorization (header or cookie). Send those exact request
// headers to the app so it can fetch the same key for the download.
const KEY_PATH = /(?:^|[\/_.\-])keys?(?:[\/_.\-?]|$)/i;

function isKeyRequest(details, contentType) {
  const path = details.url.split(/[?#]/)[0];
  const len = Number(header(details.responseHeaders, "content-length") || -1);
  const ct = contentType.toLowerCase();
  if (ct.includes("html") || ct.includes("json") || ct.startsWith("image/") || ct.includes("javascript")) return false;
  return (KEY_PATH.test(path) && len <= 64) || (len === 16 && /\.key(?:$)|\/key/i.test(path));
}

function sendKey(details, requestHeaders) {
  const headers = {};
  for (const h of requestHeaders || []) {
    if (!DROP_HEADERS.has(h.name.toLowerCase()) && !h.name.startsWith(":")) headers[h.name] = h.value || "";
  }
  const key = { url: details.url, kind: "key", headers, method: details.method,
                pageUrl: details.initiator || "", time: Date.now() };
  enqueue(async () => {
    const { pendingKeys = [] } = await chrome.storage.session.get("pendingKeys");
    pendingKeys.push(key);
    await chrome.storage.session.set({ pendingKeys: pendingKeys.slice(-20) });
    await flushUnsent();
  });
}

// 1) Remember the exact headers each request was sent with.
chrome.webRequest.onSendHeaders.addListener(
  (details) => {
    pendingHeaders.set(details.requestId, details.requestHeaders);
  },
  { urls: ["<all_urls>"] },
  ["requestHeaders", "extraHeaders"]
);

// 2) When the response headers arrive, decide whether it is media.
chrome.webRequest.onHeadersReceived.addListener(
  (details) => handleResponse(details),
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object", "main_frame", "sub_frame"] },
  ["responseHeaders", "extraHeaders"]
);

// Responses served from the browser cache skip onHeadersReceived; catch them here.
chrome.webRequest.onResponseStarted.addListener(
  (details) => { if (details.fromCache) handleResponse(details); },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object", "main_frame", "sub_frame"] },
  ["responseHeaders", "extraHeaders"]
);

function handleResponse(details) {
    const requestHeaders = pendingHeaders.get(details.requestId);
    pendingHeaders.delete(details.requestId);

    if (details.method !== "GET" && details.method !== "POST") return;
    if (details.statusCode < 200 || details.statusCode >= 300) return;
    if (details.url.startsWith(APP_URL)) return;

    const contentType = header(details.responseHeaders, "content-type");
    const kind = classify(details.url, contentType);
    if (!kind) {
      if (isKeyRequest(details, contentType)) sendKey(details, requestHeaders);
      return;
    }

    const size = totalSize(details.responseHeaders, details.statusCode);
    if (kind === "file" && size > 0 && size < MIN_FILE_BYTES) return;

    recordMedia(details, kind, contentType, size, requestHeaders);
}

const forget = (details) => pendingHeaders.delete(details.requestId);
chrome.webRequest.onErrorOccurred.addListener(forget, { urls: ["<all_urls>"] });
chrome.webRequest.onCompleted.addListener(forget, { urls: ["<all_urls>"] });

// An aniplus show or episode page was opened: the app reads it to learn the exact episode links
// (only these aniplus addresses are sent, nothing else about your browsing).
const ANIPLUS_PAGE = /^https:\/\/(?:www\.)?aniplus\.co\/(?:anime|episode)\/\d+/;

// New page in the tab -> start a fresh list.
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.url && ANIPLUS_PAGE.test(changeInfo.url)) {
    fetch(APP_URL + "/visited", { method: "POST", headers: { "Content-Type": "application/json" },
                                  body: JSON.stringify({ pageUrl: changeInfo.url }) }).catch(() => {});
  }
  if (changeInfo.url) {
    enqueue(async () => {
      const items = await getTabItems(tabId);
      // Keep items captured in the last 2s: the new page's first media can
      // arrive before the "url changed" event does.
      const fresh = items.filter((x) => Date.now() - x.time < 2000 && x.pageUrl === changeInfo.url);
      await setTabItems(tabId, fresh);
    });
  }
});
chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove("tab_" + tabId));

// Messages from the popup.
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (msg.type === "list") {
      reply({ items: await getTabItems(msg.tabId), settings: await getSettings() });
    } else if (msg.type === "send") {
      const items = await getTabItems(msg.tabId);
      const item = items.find((x) => x.url === msg.url);
      const ok = item ? await sendToApp(item) : false;
      if (item && ok) { item.sent = true; await setTabItems(msg.tabId, items); }
      reply({ ok });
    } else if (msg.type === "netflix-am-i") {   // netflix.js: is this the window opened for a history sync?
      const { netflixJob } = await chrome.storage.session.get("netflixJob");
      reply({ job: netflixJob && sender.tab && netflixJob.tabId === sender.tab.id
        ? { id: netflixJob.id, since: netflixJob.since || {}, floor: netflixJob.floor || 0,
            known: netflixJob.known || [] } : null });
    } else if (msg.type === "netflix-progress") {   // the sync page is alive (a first sync takes minutes)
      const { netflixJob } = await chrome.storage.session.get("netflixJob");
      if (netflixJob && sender.tab && netflixJob.tabId === sender.tab.id) {
        netflixJob.seen = Date.now();
        netflixJob.note = `${msg.name}: ${msg.count}`;
        await chrome.storage.session.set({ netflixJob });
      }
      reply({ ok: true });
    } else if (msg.type === "netflix-result") {
      const { netflixJob } = await chrome.storage.session.get("netflixJob");
      if (netflixJob && sender.tab && netflixJob.tabId === sender.tab.id) {
        await finishNetflix({ id: msg.id, report: msg.report });
      }
      reply({ ok: true });
    } else if (msg.type === "auto-am-i") {
      const tab = sender.tab ? (await getAutoTabs())[sender.tab.id] : null;
      reply({ auto: !!tab });
    } else if (msg.type === "auto-count") {
      const items = sender.tab ? await getTabItems(sender.tab.id) : [];
      const kk = sender.tab ? "keys_" + sender.tab.id : "";
      const keys = kk ? ((await chrome.storage.session.get(kk))[kk] || 0) : 0;
      reply({ count: items.filter((x) => x.kind !== "key").length, keys });
    } else if (msg.type === "auto-play") {
      if (sender.tab) chrome.tabs.sendMessage(sender.tab.id, { type: "vc-play" }).catch(() => {});
      reply({ ok: true });
    } else if (msg.type === "auto-finished") {
      if (sender.tab) await finishAuto(sender.tab.id, { tried: msg.tried || [], found: msg.found || 0, broken: !!msg.broken });
      reply({ ok: true });
    } else if (msg.type === "server") {
      if (sender.tab && typeof msg.name === "string") {
        await chrome.storage.session.set({ ["server_" + sender.tab.id]: { name: msg.name.slice(0, 40), t: Date.now() } });
      }
      reply({ ok: true });
    } else if (msg.type === "keydata") {
      // exact key bytes the page's player received (from hook.js)
      if (typeof msg.url === "string" && /^[0-9a-f]{32}$/.test(msg.hex || "")) {
        if (sender.tab) {   // auto-download waits for this: an encrypted stream is useless without its key
          const k = "keys_" + sender.tab.id;
          const n = ((await chrome.storage.session.get(k))[k] || 0) + 1;
          await chrome.storage.session.set({ [k]: n });
        }
        const key = { url: msg.url, kind: "key", headers: {}, keyHex: msg.hex,
                      pageUrl: (sender.tab && sender.tab.url) || sender.url || "", time: Date.now() };
        enqueue(async () => {
          const { pendingKeys = [] } = await chrome.storage.session.get("pendingKeys");
          pendingKeys.push(key);
          await chrome.storage.session.set({ pendingKeys: pendingKeys.slice(-20) });
          await flushUnsent();
        });
      }
      reply({ ok: true });
    } else if (msg.type === "watched") {
      // an episode on this tab was played to the end: the app marks it watched (AniList)
      const tab = sender.tab || {};
      // the player's own title (Netflix) beats the tab title ("Netflix")
      const ev = { pageUrl: tab.url || "", pageTitle: msg.title || tab.title || "", position: msg.position,
                   duration: msg.duration, time: Date.now() };
      if (/^https?:/.test(ev.pageUrl)) {
        enqueue(async () => {
          const { pendingWatched = [] } = await chrome.storage.session.get("pendingWatched");
          pendingWatched.push(ev);
          await chrome.storage.session.set({ pendingWatched: pendingWatched.slice(-30) });
          await flushWatched();
        });
      }
      reply({ ok: true });
    } else if (msg.type === "hidden") {
      reply({ urls: await getHidden() });
    } else if (msg.type === "ping") {
      try {
        const r = await fetch(APP_URL + "/ping");
        reply({ ok: r.ok });
      } catch (e) {
        reply({ ok: false });
      }
    } else if (msg.type === "clear") {
      await setTabItems(msg.tabId, []);
      reply({ ok: true });
    } else if (msg.type === "settings") {
      await chrome.storage.local.set(msg.settings);
      reply({ ok: true });
    }
  })();
  return true; // async reply
});
