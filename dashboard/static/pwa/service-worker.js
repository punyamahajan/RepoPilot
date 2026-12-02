// CodeImpact AI service worker.
// Safety contract: only the public static shell is cached. Every /api/ request is
// network-only, nothing authenticated is ever stored, and navigations are not cached.
const CACHE_VERSION = '2';
const CACHE_NAME = `codeimpact-static-v${CACHE_VERSION}`;
const STATIC_ASSETS = [
  '/offline',
  '/manifest.webmanifest',
  '/static/pwa/codeimpact-icon.svg',
  '/static/pwa/icon-192.png',
  '/static/pwa/icon-512.png',
  '/static/command-centre.css',
  '/static/command-centre.js',
  '/static/mobile.css',
  '/static/mobile.js'
];

self.addEventListener('install', event => {
  // Pre-cache the shell, but do not activate until the page asks (see SKIP_WAITING),
  // so an open session is never switched to new code mid-use.
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(STATIC_ASSETS)));
});

self.addEventListener('message', event => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(
      keys.filter(key => key.startsWith('codeimpact-static-') && key !== CACHE_NAME).map(key => caches.delete(key))
    )).then(() => self.clients.claim())
  );
});

function cacheable(response) {
  const cacheControl = response.headers.get('Cache-Control') || '';
  return response.ok && response.type === 'basic' && !cacheControl.includes('no-store') && !cacheControl.includes('private');
}

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;

  // Authenticated/private API data is always network-only and never stored.
  if (url.pathname.startsWith('/api/')) {
    const networkOnly = () => { return fetch(request); };
    event.respondWith(networkOnly());
    return;
  }

  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match('/offline')));
    return;
  }

  // Static shell: network first so deployments take effect immediately; the cached
  // copy is used only when the network is unavailable.
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
    event.respondWith(
      fetch(request).then(response => {
        if (cacheable(response)) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(request, copy));
        }
        return response;
      }).catch(() => caches.match(request).then(cached => cached || Response.error()))
    );
  }
});
