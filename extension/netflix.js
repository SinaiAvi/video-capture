// ---- Netflix history sync (asked for by the app: nightly, or "Sync now"). Runs only in the minimized window the
// extension opened for it (the "Viewing activity" page). Reads each profile's history with the account's own
// sign-in, through the request Netflix's own page uses ("ViewingHistoryPaginated", by profile GUID): every
// profile is read without switching to it, no PIN, nothing typed, nothing changed. Checked 2026-12-02.
// job.since: {guid: newest time (ms) the app already has} - a profile is read back only to there.
const NETFLIX_QUERY = { id: "d17f5a15-6eff-464c-8099-1a1fe5a4d82c", version: 102 };   // Netflix's persisted query
(async () => {
  let job = null;
  try { job = (await chrome.runtime.sendMessage({ type: "netflix-am-i" })).job; } catch (e) { return; }
  if (!job) return;
  chrome.runtime.sendMessage({ type: "netflix-progress", name: "(start)", count: 0 }).catch(() => {});
  const report = { started: Date.now(), url: location.href, profiles: [], error: "" };
  try {
    const html = document.documentElement.innerHTML;
    // the account's profiles, as written into this page: "firstName":"...","guid":"..."
    const seen = new Map();
    for (const m of html.matchAll(/"firstName":"((?:[^"\\]|\\.)*)","guid":"([A-Z0-9]{20,40})"/g)) {
      let name = m[1];
      try { name = JSON.parse('"' + m[1] + '"'); } catch (e) { /* keep as is */ }
      if (!seen.has(m[2])) seen.set(m[2], name);
    }
    if (!seen.size) throw new Error("no profiles found on " + location.pathname + " (signed out of Netflix?)");
    const since = job.since || {};
    for (const [guid, name] of seen) {
      const prof = { guid, name, items: [], error: "", note: "" };
      let after = null;
      try {
        for (let page = 0; page < 40; page++) {   // 100 a page; at most 4000 on a first sync
          const vars = { profileGuid: guid, first: 100 };
          if (after) vars.after = after;
          const r = await fetch("/graphql", { method: "POST", credentials: "include",
            headers: { "content-type": "application/json", accept: "*/*" },
            body: JSON.stringify({ operationName: "ViewingHistoryPaginated", variables: vars,
                                   extensions: { persistedQuery: NETFLIX_QUERY } }) });
          const j = await r.json().catch(() => null);
          const vh = j && j.data && j.data.profile && j.data.profile.viewingHistoryPaginated;
          if (!vh) {
            const why = ((j && j.errors || []).map((e) => e.message).join("; ") || "no history").slice(0, 200);
            if (prof.items.length) {   // Netflix fails on some old page (a title it removed?): keep what was read
              const t = new Date(prof.items[prof.items.length - 1].t).toISOString().slice(0, 10);
              prof.note = `history before ${t} can't be read (Netflix error)`;
            } else {
              prof.error = `HTTP ${r.status}: ${why}`;
            }
            break;
          }
          let older = false;
          for (const e of vh.edges || []) {
            const n = e.node || {}, v = n.video || {};
            const stopAt = Math.max(since[guid] || 0, job.floor || 0);   // only what is new, never before floor
            if (stopAt && n.lastWatchedTimeMs <= stopAt) { older = true; break; }
            prof.items.push({ t: n.lastWatchedTimeMs, id: v.videoId, title: v.title || "",
                              show: (v.parentShow || {}).title || "", showId: (v.parentShow || {}).videoId || null,
                              season: (v.parentSeason || {}).title || "" });
          }
          chrome.runtime.sendMessage({ type: "netflix-progress", name, count: prof.items.length }).catch(() => {});
          if (older || !(vh.pageInfo && vh.pageInfo.hasNextPage)) break;
          after = vh.pageInfo.endCursor;
        }
      } catch (e) { prof.error = String(e).slice(0, 300); }
      report.profiles.push(prof);
    }
  } catch (e) {
    report.error = String(e && e.message || e).slice(0, 500);
  }
  report.finished = Date.now();
  chrome.runtime.sendMessage({ type: "netflix-result", id: job.id, report }).catch(() => {});
})();

// Netflix only. Runs in the extension's isolated world and changes nothing on the page: Netflix stops
// playing (error M7121-1331) when a page script replaces fetch/XMLHttpRequest, so hook.js is NOT injected
// here. This only listens to the video's progress and reads the title shown on the player.
// When an episode/movie has played to 85%, the app is told (it marks it on Trakt / AniList).
(() => {
  let last = "";          // last title seen on the player controls
  const sent = new Set(); // "watch id|duration" already reported

  const pad = (n) => String(n).padStart(2, "0");

  function titleFromControls() {
    const el = document.querySelector('[data-uia="video-title"]');
    if (!el) return "";
    const show = ((el.querySelector("h4") || {}).textContent || "").trim();
    const spans = [...el.querySelectorAll("span")].map((s) => s.textContent.trim()).filter(Boolean);
    const se = spans.map((t) => t.match(/(\d+)\D+(\d+)/)).find(Boolean);
    if (show && se) {
      const ep = spans.find((t) => !/\d+\D+\d+/.test(t)) || "";
      return `${show} S${pad(se[1])}E${pad(se[2])}` + (ep ? ` - ${ep}` : "");
    }
    return show || el.textContent.trim();
  }

  // The title is only in the page while the controls are shown: remember it whenever it appears.
  new MutationObserver(() => {
    const t = titleFromControls();
    if (t) last = t;
  }).observe(document.documentElement, { childList: true, subtree: true });

  let lastPath = location.pathname;
  document.addEventListener("timeupdate", (e) => {
    const v = e.target;
    if (!(v instanceof HTMLVideoElement)) return;
    if (location.pathname !== lastPath) { lastPath = location.pathname; last = ""; } // next episode
    const d = v.duration;
    if (!isFinite(d) || d < 300 || v.currentTime / d < 0.85) return;
    const key = location.pathname + "|" + Math.round(d);
    if (sent.has(key)) return;
    sent.add(key);
    const title = titleFromControls() || last;
    chrome.runtime.sendMessage({ type: "watched", position: v.currentTime, duration: d, title }).catch(() => {});
  }, true);
})();
