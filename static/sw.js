const CACHE_NAME = 'lifestore-app-v50';
const ASSETS_TO_CACHE = [
    '/manifest.json',
    '/static/manifest.json',
    '/static/favicon.ico',
    '/static/favicon-32x32.png',
    '/static/favicon-16x16.png',
    '/static/img/icons/icon-192x192.png',
    '/static/img/icons/icon-512x512.png',
    '/static/img/icons/apple-touch-icon.png',
    '/static/img/lifestore_branding_dark.png',
    '/static/img/lifestore_branding_light.png',
    'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css',
    'https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css',
    'https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then((cache) => Promise.allSettled(
                ASSETS_TO_CACHE.map((url) => cache.add(url).catch(() => null))
            ))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((cacheNames) => {
            return Promise.all(
                cacheNames.map((cache) => {
                    if (cache !== CACHE_NAME) {
                        return caches.delete(cache);
                    }
                })
            );
        }).then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', (event) => {
    // Solo manejar peticiones GET
    if (event.request.method !== 'GET') {
        return;
    }

    const url = new URL(event.request.url);

    // Navegaciones HTML o rutas dinámicas siempre directo a la red (nunca desde caché)
    if (event.request.mode === 'navigate') {
        return;
    }

    const isStaticAsset = url.pathname.startsWith('/static/') ||
        url.hostname.includes('cdnjs.cloudflare.com') ||
        url.hostname.includes('cdn.jsdelivr.net') ||
        /\.(png|jpg|jpeg|svg|ico|css|js|woff2?)$/i.test(url.pathname);

    if (!isStaticAsset) {
        return;
    }

    // Stale-while-revalidate: sirve rápido y actualiza caché en segundo plano para evitar activos viejos en PWA
    event.respondWith(
        caches.open(CACHE_NAME).then((cache) =>
            cache.match(event.request).then((cachedResponse) => {
                const fetchPromise = fetch(event.request).then((networkResponse) => {
                    if (networkResponse && networkResponse.status === 200 && (networkResponse.type === 'basic' || networkResponse.type === 'cors')) {
                        cache.put(event.request, networkResponse.clone()).catch(() => {});
                    }
                    return networkResponse;
                }).catch(() => cachedResponse);

                return cachedResponse || fetchPromise;
            })
        )
    );
});
