let tabId = -1;

const send = (msg) => chrome.runtime.sendMessage(msg);

function fmtSize(n) {
  if (!n) return "size unknown";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i ? 1 : 0) + " " + u[i];
}

function label(item) {
  if (item.kind === "hls") return "HLS stream";
  if (item.kind === "dash") return "DASH stream";
  return fmtSize(item.size);
}

async function render() {
  const { items: all, settings } = await send({ type: "list", tabId });
  const { urls } = await send({ type: "hidden" });
  const hidden = new Set(urls);
  const items = all.filter((x) => !hidden.has(x.url)); // only complete videos, like the app
  if (tabId >= 0) chrome.action.setBadgeText({ tabId, text: items.length ? String(items.length) : "" });
  document.getElementById("autoSend").checked = settings.autoSend;
  const list = document.getElementById("list");
  list.textContent = "";

  if (!items.length) {
    const d = document.createElement("div");
    d.className = "empty";
    d.textContent = "No video detected yet. Start playing the video on this page.";
    list.appendChild(d);
    return;
  }

  for (const item of [...items].reverse()) {
    const el = document.createElement("div");
    el.className = "item";

    const row = document.createElement("div");
    row.className = "row";
    const kind = document.createElement("span");
    kind.className = "kind " + item.kind;
    kind.textContent = item.kind.toUpperCase();
    const size = document.createElement("span");
    size.className = "size";
    size.textContent = label(item) + (item.contentType ? " · " + item.contentType.split(";")[0] : "");
    const spacer = document.createElement("span");
    spacer.className = "spacer";
    row.append(kind, size, spacer);

    if (item.sent) {
      const s = document.createElement("span");
      s.className = "sent";
      s.textContent = "✓ in app";
      row.appendChild(s);
    }

    const copy = document.createElement("button");
    copy.textContent = "Copy URL";
    copy.onclick = async () => { await navigator.clipboard.writeText(item.url); copy.textContent = "Copied"; };
    const toApp = document.createElement("button");
    toApp.className = "primary";
    toApp.textContent = "Send to app";
    toApp.onclick = async () => {
      const { ok } = await send({ type: "send", tabId, url: item.url });
      toApp.textContent = ok ? "Sent ✓" : "App not running";
      if (ok) setTimeout(render, 600);
    };
    row.append(copy, toApp);

    const url = document.createElement("div");
    url.className = "url";
    url.textContent = item.url;
    url.title = item.url;

    el.append(row, url);
    list.appendChild(el);
  }
}

async function checkApp() {
  const { ok } = await send({ type: "ping" });
  document.getElementById("dot").className = "dot " + (ok ? "on" : "off");
  document.getElementById("status").textContent = ok ? "app connected" : "app not running";
}

document.getElementById("autoSend").onchange = (e) => send({ type: "settings", settings: { autoSend: e.target.checked } });
document.getElementById("clear").onclick = async () => { await send({ type: "clear", tabId }); render(); };

(async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  tabId = tab ? tab.id : -1;
  render();
  checkApp();
  setInterval(render, 1500); // new items appear while the video loads
})();
