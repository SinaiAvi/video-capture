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
      window.postMessage({ __videoCaptureWatched: true, position: v.currentTime, duration: d }, "*");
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
