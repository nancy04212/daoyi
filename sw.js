const V = "daoyi-v14";
const SHELL = ["./", "index.html", "manifest.webmanifest", "topics.json", "icons/icon-180.png", "icons/icon-192.png", "icons/icon-512.png", "icons/icon-64.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(V).then(c => c.addAll(SHELL))); self.skipWaiting(); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== V).map(k => caches.delete(k))))); self.clients.claim(); });
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  if (url.pathname.includes("/audio/")) return; // let the browser stream audio (range requests)
  // stories & page: network first, fall back to cache (offline reading)
  if (url.origin === location.origin && (url.pathname.includes("/stories/") || url.pathname.endsWith("topics.json") || e.request.mode === "navigate")) {
    const nav = e.request.mode === "navigate";
    // 連線偶爾會斷：先重試一次，再退回離線快取
    const net = () => fetch(e.request).catch(() => new Promise(ok => setTimeout(ok, 400)).then(() => fetch(e.request)));
    e.respondWith(net().then(r => { if(r.ok){ const cp = r.clone(); caches.open(V).then(c => c.put(e.request, cp)); } return r; })
      .catch(() => caches.match(e.request, {ignoreSearch: true}).then(r => r || (nav ? caches.match("index.html") : Response.error()))));
    return;
  }
  // everything else (icons, fonts): cache first
  e.respondWith(caches.match(e.request).then(r => r || fetch(e.request).then(res => {
    if (res.ok || res.type === "opaque") { const cp = res.clone(); caches.open(V).then(c => c.put(e.request, cp)); }
    return res;
  })));
});

// 新故事通知
self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || "每日道義", {
    body: d.body || "今天的故事來了",
    icon: "icons/icon-192.png",
    badge: "icons/icon-64.png",
    tag: d.tag || "daoyi",
    data: { url: d.url || "./" }
  }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "./", self.registration.scope).href;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(list => {
    const w = list.find(c => c.url.startsWith(self.registration.scope));
    if (w) return w.navigate(url).then(c => (c || w).focus()).catch(() => w.focus());
    return self.clients.openWindow(url);
  }));
});
