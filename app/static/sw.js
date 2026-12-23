// Minimal service worker: lets the app be installed to the home screen and
// caches static assets. Pages and data always come from the server.
const CACHE = "car-maintenance-v4";
const ASSETS = ["/static/style.css", "/static/app.js", "/static/htmx.min.js", "/static/flatpickr.min.js", "/static/flatpickr-bg.js", "/static/flatpickr.min.css", "/static/icon.svg", "/static/logo.svg", "/static/logo-dark.svg", "/static/favicon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(ASSETS)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method === "GET" && url.pathname.startsWith("/static/")) {
    // Network first so updates show up, cache as offline fallback.
    event.respondWith(
      fetch(event.request)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((cache) => cache.put(event.request, copy));
          return res;
        })
        .catch(() => caches.match(event.request))
    );
  }
});
