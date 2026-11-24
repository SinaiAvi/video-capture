// Isolated-world helper: forwards key bytes found by hook.js to the background worker.
window.addEventListener("message", (e) => {
  if (e.source !== window || !e.data || e.data.__videoCaptureKey !== true) return;
  const { url, hex } = e.data;
  if (typeof url === "string" && /^https?:\/\//.test(url) && typeof hex === "string" && /^[0-9a-f]{32}$/.test(hex)) {
    chrome.runtime.sendMessage({ type: "keydata", url, hex }).catch(() => {});
  }
});

// Forwards "episode played to 85%" from hook.js; the background adds the tab's page and title.
window.addEventListener("message", (e) => {
  if (e.source !== window || !e.data || e.data.__videoCaptureWatched !== true) return;
  const { position, duration } = e.data;
  const title = typeof e.data.title === "string" ? e.data.title.slice(0, 300) : "";
  if (typeof position === "number" && typeof duration === "number") {
    chrome.runtime.sendMessage({ type: "watched", position, duration, title }).catch(() => {});
  }
});

// aniplus: remember which server button was clicked, so the app can name the servers it compares
// ("שרת ניסיון", "שרת 4"). Premium buttons ("שרת תורמים", donors only) are ignored.
if (window.top === window && /(^|\.)aniplus\.co$/.test(location.hostname)) {
  document.addEventListener("click", (e) => {
    const b = e.target && e.target.closest ? e.target.closest("button") : null;
    if (!b) return;
    const text = (b.innerText || "").trim().replace(/\s+/g, " ");
    const label = b.getAttribute("aria-label") || "";
    if (!/שרת/.test(text + label) || /תורמים/.test(text + label)) return;
    chrome.runtime.sendMessage({ type: "server", name: text.slice(0, 40) }).catch(() => {});
  }, true);
}
