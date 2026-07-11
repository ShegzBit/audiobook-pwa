const CACHE_NAME = 'novel-tts-v4';
const STATIC_ASSETS = [
  '/static/style.css',
  '/static/app.js',
  '/static/batch.js',
  '/static/manifest.json',
  '/static/icons/icon-192x192.png',
  '/static/icons/icon-512x512.png',
  '/static/icons/apple-touch-icon.png',
  '/static/offline.html',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(STATIC_ASSETS);
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
      );
    }).then(() => self.clients.claim())
  );
});

function isNavigationRequest(request) {
  return request.mode === 'navigate';
}

function isApiRequest(url) {
  return url.pathname.startsWith('/api/');
}

function isOutputRequest(url) {
  return url.pathname.startsWith('/output/');
}

function isStaticAsset(url) {
  return url.pathname.startsWith('/static/');
}

function networkFirst(request, fallbackUrl) {
  return fetch(request).then((response) => {
    if (response.ok) {
      const clone = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(request, clone));
    }
    return response;
  }).catch(() => {
    return caches.match(request).then((cached) => {
      return cached || caches.match(fallbackUrl);
    });
  });
}

function cacheFirst(request) {
  return caches.match(request).then((cached) => {
    return cached || fetch(request).then((response) => {
      const clone = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(request, clone));
      return response;
    });
  });
}

function networkOnly(request) {
  return fetch(request);
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  if (isApiRequest(url) || isOutputRequest(url)) {
    event.respondWith(networkOnly(event.request));
    return;
  }

  if (isStaticAsset(url)) {
    event.respondWith(cacheFirst(event.request));
    return;
  }

  if (isNavigationRequest(event.request)) {
    event.respondWith(networkFirst(event.request, '/static/offline.html'));
    return;
  }

  event.respondWith(networkFirst(event.request));
});
