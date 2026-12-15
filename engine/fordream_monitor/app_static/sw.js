/* 앱 화면은 저장해 두고(오프라인에서도 열림), 공고 자료(data.enc.json)는 항상 새로 받는다.
   PC가 보낸 '새 공고' 알림(웹 푸시)을 받아 보여 주고, 누르면 오늘 공고 화면을 연다. */
const VER = 'fdm-v10';
const SHELL = ['./', 'index.html', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png', 'apple-touch-icon.png', 'logo-mark.svg'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(VER).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VER).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  if (u.pathname.endsWith('.enc.json')) return;               // 자료는 페이지가 직접 받고, 실패 시 페이지가 보관본을 씀
  // 화면 파일: 네트워크 우선(업데이트 즉시 반영), 안 되면 저장본
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const cp = r.clone(); caches.open(VER).then(c => c.put(e.request, cp)); }
    return r;
  }).catch(() => caches.match(e.request).then(r => r || caches.match('index.html'))));
});

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = {body: e.data ? e.data.text() : ''}; }
  const title = d.title || '공고 알리미';
  e.waitUntil(self.registration.showNotification(title, {
    body: d.body || '새 공고를 확인하세요.', tag: d.tag || 'daily', renotify: true,
    icon: 'icon-192.png', badge: 'icon-192.png', data: {url: d.url || './#/today', test: !!d.test},
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  if (e.notification.data && e.notification.data.test) return;   // 시험 알림: 닫기만 한다
  const target = new URL((e.notification.data && e.notification.data.url) || './#/today', self.registration.scope).href;
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) {
      if (c.url.startsWith(self.registration.scope) && 'focus' in c) {
        const hash = new URL(target).hash;
        c.postMessage({go: hash});                       // 열려 있는 앱은 그 공고로 화면만 이동(다시 잠금 없음)
        return c.focus();
      }
    }
    return self.clients.openWindow(target);
  }));
});
