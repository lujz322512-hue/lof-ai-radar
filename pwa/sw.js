const CACHE_NAME = 'lof-ai-radar-v4-0';
const ASSETS = [
  './', './index.html', './style.css',
  './app.core.js', './app.hero.js', './app.cards.js', './app.market.js', './app.ledger.js', './app.boot.js',
  './manifest.json', './icon.svg', './icon-180.png', './icon-192.png', './icon-512.png',
];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// 统一缓存 key：去掉 ?t=时间戳 等查询串，否则断网时永远匹配不上，缓存还会无限膨胀
function cacheKey(url) {
  return url.origin + url.pathname;
}

// 网络优先（在线时始终拿到最新页面与数据），断网回退缓存
self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET') return;
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;
  const key = cacheKey(url);
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res && res.ok) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(key, clone));
        }
        return res;
      })
      .catch(() =>
        caches.match(key).then((hit) => hit || (e.request.mode === 'navigate' ? caches.match('./index.html') : Response.error()))
      )
  );
});
