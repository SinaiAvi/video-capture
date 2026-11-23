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
