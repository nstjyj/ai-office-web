/* AI 비서실 웹 푸시 서비스워커 — v2026-12-18-all-openrouter-meeting */
self.addEventListener("install", (event) => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    // 옛 화면 캐시만 비운다. 열려 있는 화면을 여기서 강제 이동시키면
    // 글 쓰는 중/읽는 중인 사용자를 튕기므로, 리로드는 페이지가 안전한 때에 한다.
    const cacheNames = await caches.keys();
    await Promise.all(cacheNames.map((name) => caches.delete(name)));
    await self.clients.claim();
  })());
});

// 화면 이동은 항상 네트워크에서 새로 받아 옛 이름표 같은 캐시 화면이 남지 않게 한다.
self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request, { cache: "no-store" }).catch(() => fetch(event.request)));
  }
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = {};
  }
  const title = data.title || "🏢 AI 비서실";
  const options = {
    body: data.body || "새 소식이 있어요.",
    icon: data.icon || "https://ai-office-relay-rwd9.onrender.com/icon-192.png",
    badge: data.badge || "https://ai-office-relay-rwd9.onrender.com/badge-96.png",
    tag: "ai-office",
    renotify: true,
    data: { url: data.url || "./" }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = new URL(
    (event.notification.data && event.notification.data.url) || "./",
    self.registration.scope
  ).href;
  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clientList) => {
        for (const client of clientList) {
          if (client.url.startsWith(self.registration.scope) && "focus" in client) {
            return client.focus();
          }
        }
        if (self.clients.openWindow) {
          return self.clients.openWindow(targetUrl);
        }
      })
  );
});
