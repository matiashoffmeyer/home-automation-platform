'use strict';
// Service worker for the Folketing page (addons/folketing/server.py). A push has
// no payload: it means "look again", so the worker fetches api/doc and shows the
// person's open questions, one notification per proposal (tag ft_<id>).
// The notification stays until it is answered (user-spec 2026-11-26): after a tap,
// or after a swipe away on Android, it is put back silently while the question is
// open. iOS has no close event and ignores `silent`, so there the notification
// centre keeps it, and HA's daily reminder push covers a cleared one.
const SCOPE = self.registration.scope;
const UA = self.navigator.userAgent;
const APPLE = /Safari/.test(UA) && !/Chrome|Chromium|Android/.test(UA);

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

async function hent() {
  const r = await fetch(SCOPE + 'api/doc', { cache: 'no-store' });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

const titel = (p) => `🏛️ ${p.nummer} · ${p.type}`;

function opts(p, lyd) {
  return {
    body: p.kort,
    tag: 'ft_' + p.id,
    icon: SCOPE + 'ikon-192.png',
    badge: SCOPE + 'badge.png',
    requireInteraction: true,
    renotify: lyd,
    silent: !lyd,
    data: { url: p.url || SCOPE, id: String(p.id) },
    actions: [{ action: 'svar', title: '✍️ Svar' }],
  };
}

function badge(n) {
  const nav = self.navigator;
  if (nav.setAppBadge) (n ? nav.setAppBadge(n) : nav.clearAppBadge()).catch(() => {});
}

async function vis(aabne, lyd) {
  const vist = await self.registration.getNotifications();
  const ids = new Set(aabne.map((p) => 'ft_' + p.id));
  for (const n of vist) if (n.tag.startsWith('ft_') && n.tag !== 'ft_info' && !ids.has(n.tag)) n.close();
  // Oldest first, so the newest ends on top. Only the newest, or one not shown yet, makes a sound.
  const nyeste = aabne.length ? String(aabne[0].id) : '';
  for (const p of [...aabne].reverse()) {
    const ny = !vist.some((n) => n.tag === 'ft_' + p.id);
    await self.registration.showNotification(titel(p), opts(p, lyd && (ny || String(p.id) === nyeste)));
  }
  badge(aabne.length);
}

self.addEventListener('push', (e) => e.waitUntil((async () => {
  let d = null;
  try { d = await hent(); } catch (_) { /* offline: still show something (iOS demands it) */ }
  const aabne = (d && d.push) || [];
  if (aabne.length) return vis(aabne, true);
  return self.registration.showNotification('🏛️ Folketinget', {
    body: d && d.test ? 'Notifikationer virker ✓ De næste forslag kommer her.' : 'Der er nye forslag at tage stilling til.',
    tag: 'ft_info',
    icon: SCOPE + 'ikon-192.png',
    badge: SCOPE + 'badge.png',
    data: { url: SCOPE },
  });
})()));

async function igen(id) {
  if (APPLE) return;
  try {
    const d = await hent();
    const p = (d.push || []).find((x) => String(x.id) === String(id));
    if (p) await self.registration.showNotification(titel(p), opts(p, false));
  } catch (_) { /* offline: the next push shows it again */ }
}

async function aabnApp(url) {
  const ws = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  for (const w of ws) {
    if (w.url.startsWith(SCOPE) && 'focus' in w) {
      try { await w.navigate(url); } catch (_) { /* same page, hash only */ }
      return w.focus();
    }
  }
  return self.clients.openWindow(url);
}

self.addEventListener('notificationclick', (e) => {
  const n = e.notification;
  const d = n.data || {};
  n.close();
  e.waitUntil((async () => {
    if (!d.id || e.action === 'svar') {
      await aabnApp(SCOPE + (d.id ? '#' + d.id : ''));
    } else {
      // The tap opens the proposal on ft.dk (user-spec); the answer is given on the page.
      try { await self.clients.openWindow(d.url); } catch (_) { await aabnApp(SCOPE + '#' + d.id); }
    }
    if (d.id) await igen(d.id);
  })());
});

self.addEventListener('notificationclose', (e) => {
  const d = e.notification.data || {};
  if (d.id) e.waitUntil(igen(d.id));
});

const b64d = (s) => {
  const b = atob((s + '='.repeat((4 - (s.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
};

self.addEventListener('pushsubscriptionchange', (e) => e.waitUntil((async () => {
  const { key } = await (await fetch(SCOPE + 'api/vapid', { cache: 'no-store' })).json();
  const sub = await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64d(key) });
  await fetch(SCOPE + 'api/abonner', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sub: sub.toJSON(), gammel: e.oldSubscription && e.oldSubscription.endpoint }),
  });
})()));
