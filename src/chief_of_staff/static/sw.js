const CACHE_NAME = 'cos-v2';
const ASSETS = ['/', '/manifest.json', '/icon-192.svg', '/icon-512.svg', '/marathon-tokens.css', '/marathon-components.css', '/marathon-widgets.css'];

self.addEventListener('install', (e) => {
    e.waitUntil(caches.open(CACHE_NAME).then(c => c.addAll(ASSETS)));
    self.skipWaiting();
});

self.addEventListener('activate', (e) => {
    e.waitUntil(
        caches.keys().then(keys =>
            Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
        )
    );
    self.clients.claim();
});

self.addEventListener('fetch', (e) => {
    // Network-first for API/WebSocket, cache-first for static assets
    if (e.request.url.includes('/ws/') || e.request.url.includes('/health')) {
        return;
    }
    e.respondWith(
        fetch(e.request).catch(() => caches.match(e.request))
    );
});
