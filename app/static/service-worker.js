// Why: the /service-worker.js endpoint injects the build version (VIRGIL_GIT_SHA), so every deploy busts the static cache.
var CACHE_NAME = 'virgil-{{SW_VERSION}}';

var PRECACHE_URLS = [
    '/static/css/app.css',
    '/static/js/app.js',
    '/static/js/charts.js',
    '/static/js/components.js',
    '/static/js/theme.js',
    '/static/vendor/htmx-2.0.8.min.js',
    '/static/vendor/alpinejs-csp-3.15.8.min.js',
    '/static/vendor/chart-4.5.1.umd.min.js',
    '/static/vendor/lucide-0.575.0.min.js',
    '/static/vendor/flatpickr-4.6.13.min.css',
    '/static/vendor/flatpickr-4.6.13.min.js',
    '/static/vendor/fonts/fonts.css',
    '/static/icons/icon-192x192.png',
    '/static/icons/icon-512x512.png',
    '/static/icons/favicon-32x32.png',
    '/static/icons/favicon-64x64.png',
    '/static/manifest.json',
    '/offline'
];

self.addEventListener('install', function(event) {
    event.waitUntil(
        caches.open(CACHE_NAME).then(function(cache) {
            return cache.addAll(PRECACHE_URLS);
        }).then(function() {
            return self.skipWaiting();
        })
    );
});

self.addEventListener('activate', function(event) {
    event.waitUntil(
        caches.keys().then(function(names) {
            return Promise.all(
                names.filter(function(name) { return name !== CACHE_NAME; })
                    .map(function(name) { return caches.delete(name); })
            );
        }).then(function() {
            return self.clients.claim();
        })
    );
});

self.addEventListener('fetch', function(event) {
    var url = new URL(event.request.url);

    // Why: requests of other schemes, such as chrome-extension://, reach the worker too.
    if (!url.protocol.startsWith('http')) return;

    if (event.request.method !== 'GET') return;

    if (url.pathname.startsWith('/static/')) {
        event.respondWith(
            caches.match(event.request).then(function(cached) {
                return cached || fetch(event.request).then(function(response) {
                    var clone = response.clone();
                    caches.open(CACHE_NAME).then(function(cache) {
                        cache.put(event.request, clone);
                    });
                    return response;
                });
            })
        );
        return;
    }

    // Why: every asset is served from this origin; anything from elsewhere goes to the network.
    if (url.origin !== self.location.origin) return;

    // Why: see docs/adr/0045-offline-mode-is-read-only.md
    if (event.request.headers.get('Accept') && event.request.headers.get('Accept').includes('text/html')) {
        event.respondWith(
            fetch(event.request).catch(function() {
                return caches.match('/offline');
            })
        );
        return;
    }
});
