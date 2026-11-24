// Auto-download (aniplus only). Runs in every frame of aniplus pages but does nothing unless the
// background worker opened this tab for the app's auto-download.
// Top frame: waits out the loading screen (~30-40 s), then tries each FREE server button in turn
// ("שרת ניסיון" first; the 🔒 donor buttons "שרת תורמים" are never touched), nudging the player to
// start (muted) until a stream is captured or ~25 s pass. Then it reports to the background worker,
// which tells the app; the app compares what was captured and downloads the best one.
// Player frames (servers are often iframes): start the video muted / click the big play button when asked.
(() => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const ask = (msg) => chrome.runtime.sendMessage(msg).catch(() => null);

  function tryPlay() {
    for (const v of document.querySelectorAll("video")) {
      try { v.muted = true; v.volume = 0; v.play().catch(() => {}); } catch (e) { /* ignore */ }
    }
    const sel = [".vjs-big-play-button", ".jw-icon-display", ".plyr__control--overlaid", ".play-button",
                 "[aria-label*='play' i]", "[class*='big-play' i]", "[class*='play-btn' i]", "[class*='playbtn' i]"];
    for (const el of document.querySelectorAll(sel.join(","))) {
      const r = el.getBoundingClientRect();
      if (r.width > 20 && r.height > 20) { try { el.click(); } catch (e) { /* ignore */ } }
    }
  }

  chrome.runtime.onMessage.addListener((m) => { if (m && m.type === "vc-play") tryPlay(); });
  if (window.top !== window) return;   // frames only play when asked
  if (!/(^|\.)aniplus\.co$/.test(location.hostname)) return;

  function freeButtons() {
    return [...document.querySelectorAll("button")].filter((b) => {
      const t = ((b.innerText || "") + " " + (b.getAttribute("aria-label") || "")).replace(/\s+/g, " ");
      return /שרת/.test(t) && !/תורמים/.test(t) && !b.disabled && b.offsetParent !== null;
    });
  }

  (async () => {
    const me = await ask({ type: "auto-am-i" });
    if (!me || !me.auto) return;
    let buttons = [];
    for (let i = 0; i < 120 && !buttons.length; i++) {   // loading screen first
      await sleep(1000);
      buttons = freeButtons();
      if (/Application error|server-side exception/.test(((document.body && document.body.innerText) || "").slice(0, 400))) {
        await ask({ type: "auto-finished", tried: [], found: 0, broken: true });   // aniplus's own page is broken
        return;
      }
    }
    const name = (b) => (b.innerText || "").trim().replace(/\s+/g, " ").slice(0, 40);
    buttons.sort((a, b) => (/ניסיון/.test(name(b)) ? 1 : 0) - (/ניסיון/.test(name(a)) ? 1 : 0));
    const tried = [];
    for (const b of buttons) {
      const n = name(b);
      await ask({ type: "server", name: n });
      const before = ((await ask({ type: "auto-count" })) || {}).count || 0;
      try { b.scrollIntoView({ block: "center" }); b.click(); } catch (e) { /* ignore */ }
      let got = false;
      for (let i = 0; i < 25 && !got; i++) {
        await sleep(1000);
        if (i % 3 === 2) { tryPlay(); await ask({ type: "auto-play" }); }
        got = (((await ask({ type: "auto-count" })) || {}).count || 0) > before;
      }
      if (got) await sleep(3000);   // the master playlist + its parts
      tried.push({ name: n, captured: got });
    }
    // encrypted streams (שרת ניסיון) need the key the player receives: keep the player going until it has it
    for (let i = 0; i < 30; i++) {
      const st = (await ask({ type: "auto-count" })) || {};
      if (!st.count || st.keys) break;
      if (i % 3 === 0) { tryPlay(); await ask({ type: "auto-play" }); }
      await sleep(1000);
    }
    await sleep(1500);   // let the key reach the app
    await ask({ type: "auto-finished", tried, found: buttons.length });
  })();
})();
