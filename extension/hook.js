// Runs inside the page (MAIN world, every frame - video players often live in an iframe).
// When the page's player receives a 16-byte AES-128 key for an encrypted HLS stream,
// pass those exact bytes to the extension. The downloader then needs no second key
// request, so key servers that require the player's login/token, keys served from the
// browser cache and one-time key links all work.
(() => {
  if (window.__videoCaptureHooked) return;
  window.__videoCaptureHooked = true;

  const KEY_PATH = /(?:^|[\/_.\-])keys?(?:[\/_.\-?]|$)/i;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return ""; } };
  const isKeyUrl = (u) => { try { return KEY_PATH.test(new URL(u, location.href).pathname); } catch (e) { return false; } };

  function report(url, buf) {
    if (!buf || buf.byteLength !== 16) return; // AES-128 keys are exactly 16 bytes
    const hex = Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
    window.postMessage({ __videoCaptureKey: true, url: abs(url), hex }, "*");
  }

  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__vcUrl = url;
    return open.apply(this, arguments);
  };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function () {
    if (this.__vcUrl && isKeyUrl(String(this.__vcUrl))) {
      this.addEventListener("load", () => {
        try {
          if (this.status < 200 || this.status >= 300) return;
          const url = this.responseURL || String(this.__vcUrl);
          if (this.responseType === "arraybuffer") report(url, this.response);
          else if (this.responseType === "blob") this.response.arrayBuffer().then((b) => report(url, b));
        } catch (e) { /* never disturb the player */ }
      });
    }
    return send.apply(this, arguments);
  };

  // Netflix shows only "Netflix" as the tab title. Read what is playing from the player instead:
  // 1) Netflix's own player state (show, season, episode), 2) the title shown on the player controls
  //    (kept from the last time the controls were visible). Result: "Show S01E02 - Episode" or "Movie".
  let netflixLast = "";
  function pad(n) { return String(n).padStart(2, "0"); }
  function netflixFromState() {
    try {
      const id = (location.pathname.match(/\/watch\/(\d+)/) || [])[1];
      const vp = window.netflix.appContext.state.playerApp.getState().videoPlayer;
      const metas = Object.values(vp.videoMetadata || {});
      for (const m of metas) {
        const v = (m && (m._metadata || m.metadata || {}).video) || null;
        if (!v || !v.title) continue;
        if (v.type === "movie") return v.title;
        for (const season of v.seasons || []) {
          for (const ep of season.episodes || []) {
            if (String(ep.id || ep.episodeId) === id) {
              return `${v.title} S${pad(season.seq)}E${pad(ep.seq)}` + (ep.title ? ` - ${ep.title}` : "");
            }
          }
        }
      }
    } catch (err) { /* not available */ }
    return "";
  }
  function netflixFromControls() {
    const el = document.querySelector('[data-uia="video-title"]');
    if (!el) return "";
    const show = (el.querySelector("h4") || {}).textContent || "";
    const spans = [...el.querySelectorAll("span")].map((s) => s.textContent.trim()).filter(Boolean);
    const se = spans.map((t) => t.match(/(\d+)\D+(\d+)/)).find(Boolean);
    if (show && se) {
      const epTitle = spans.find((t) => !/\d+\D+\d+/.test(t)) || "";
      return `${show.trim()} S${pad(se[1])}E${pad(se[2])}` + (epTitle ? ` - ${epTitle}` : "");
    }
    return (show || el.textContent || "").trim();
  }
  if (/(^|\.)netflix\.com$/.test(location.hostname)) {
    new MutationObserver(() => {
      const t = netflixFromControls();
      if (t) netflixLast = t;
    }).observe(document.documentElement, { childList: true, subtree: true });
    window.addEventListener("popstate", () => { netflixLast = ""; });
  }
  function playingTitle() {
    if (!/(^|\.)netflix\.com$/.test(location.hostname)) return "";
    return netflixFromState() || netflixFromControls() || netflixLast;
  }

  // Episode progress: tell the app once when a long video (an episode, not an ad or a trailer)
  // has been played to 85%. The app marks that episode watched on AniList.
  const sentWatched = new WeakMap(); // video element -> "src|duration" already reported
  document.addEventListener("timeupdate", (e) => {
    try {
      const v = e.target;
      if (!(v instanceof HTMLVideoElement)) return;
      const d = v.duration;
      if (!isFinite(d) || d < 300 || v.currentTime / d < 0.85) return;
      const key = (v.currentSrc || "") + "|" + Math.round(d);
      if (sentWatched.get(v) === key) return;
      sentWatched.set(v, key);
      window.postMessage({ __videoCaptureWatched: true, position: v.currentTime, duration: d,
                           title: playingTitle() }, "*");
    } catch (err) { /* never disturb the player */ }
  }, true);

  const origFetch = window.fetch;
  window.fetch = function (input, init) {
    const p = origFetch.apply(this, arguments);
    try {
      const url = typeof input === "string" ? input : (input && input.url) || String(input);
      if (isKeyUrl(url)) {
        p.then((r) => { if (r.ok) r.clone().arrayBuffer().then((b) => report(r.url || url, b)).catch(() => {}); })
         .catch(() => {});
      }
    } catch (e) { /* never disturb the player */ }
    return p;
  };
})();
