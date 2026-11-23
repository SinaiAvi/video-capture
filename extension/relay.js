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
