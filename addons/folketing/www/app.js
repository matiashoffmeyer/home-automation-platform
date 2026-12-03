'use strict';
// Folketinget, the public page (addons/folketing/server.py). Everything lives under
// the person's own link /t/<token>/, so every URL here is relative to BASE.
const BASE = location.pathname.replace(/[^/]*$/, '');
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const SVAR = [['FOR', '👍', 'For'], ['IMOD', '👎', 'Imod'], ['NEUTRAL', '🤷', 'Neutral']];
const UA = navigator.userAgent;
const IOS = /iPhone|iPad|iPod/.test(UA) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const IOS_ANDEN = IOS && /CriOS|FxiOS|EdgiOS|OPiOS/.test(UA); // Chrome/Firefox on iOS: no home-screen push
const STANDALONE = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const PUSH_OK = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

let doc = null;
let fane = 'spg';
const aabne = new Set();
const tekster = {};
let installEvt = null;

async function api(path, body) {
  const opt = body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(BASE + 'api/' + path, opt);
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

const b64d = (s) => {
  const b = atob((s + '='.repeat((4 - (s.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
};
const type = (n) => (String(n).startsWith('B') ? 'Beslutningsforslag' : 'Lovforslag');
const partiNavn = (kode) => ((doc && doc.partier) || []).find((p) => p.parti === kode)?.navn || kode;

// --- Share mode (?del=1): the link the household sends ---------------------------

function visDel() {
  const url = location.origin + BASE;
  const tekst = 'Her er dit link til Folketinget: svar på forslagene og se hvilke partier du er mest enig med.';
  const s = $('#del');
  s.hidden = false;
  $('#sub').textContent = 'Tilmeldingslink';
  s.innerHTML = `<div class="boks fremhaev">
    <p><b>Send linket til den, der skal være med.</b> Åbn det ikke selv: så tilmelder du din egen telefon.</p>
    <code class="link">${esc(url)}</code>
    ${navigator.share ? '<button class="stor" id="delKnap">Del …</button>' : ''}
    <a class="knap stor lys" href="sms:?&body=${encodeURIComponent(tekst + ' ' + url)}">Send som SMS</a>
    <a class="knap stor lys" href="mailto:?subject=${encodeURIComponent('Folketinget')}&body=${encodeURIComponent(tekst + '\n\n' + url)}">Send som mail</a>
    <button class="stor lys" id="kopi">Kopiér link</button>
    <p class="lille" id="delStatus"></p></div>`;
  $('#delKnap')?.addEventListener('click', () => navigator.share({ title: 'Folketinget', text: tekst, url }).catch(() => {}));
  $('#kopi').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(url); $('#delStatus').textContent = 'Kopieret ✓'; } catch (_) { $('#delStatus').textContent = 'Tryk længe på linket for at kopiere det.'; }
  });
}

// --- Notifications ---------------------------------------------------------------

async function swReg() {
  return navigator.serviceWorker.register(BASE + 'sw.js', { scope: BASE });
}

function sammeNoegle(sub, key) {
  const a = sub.options && sub.options.applicationServerKey;
  if (!a) return true;
  const x = new Uint8Array(a), y = b64d(key);
  return x.length === y.length && x.every((v, i) => v === y[i]);
}

async function abonner(reg, test) {
  const { key } = await api('vapid');
  let sub = await reg.pushManager.getSubscription();
  if (sub && !sammeNoegle(sub, key)) { await sub.unsubscribe(); sub = null; }
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64d(key) });
  await api('abonner', { sub: sub.toJSON() });
  if (test) await api('test', {});
  return sub;
}

async function slaaTil() {
  const knap = $('#slaaTil');
  if (knap) { knap.disabled = true; knap.textContent = 'Et øjeblik …'; }
  try {
    const perm = await Notification.requestPermission(); // first: iOS wants it straight from the tap
    if (perm !== 'granted') return visTilmeld();
    const reg = await swReg();
    await navigator.serviceWorker.ready;
    await abonner(reg, true);
    await hent();
    visTilmeld('✓ Notifikationer er slået til. Der kommer en prøve-notifikation om et øjeblik, og de næste forslag kommer samme vej.');
  } catch (e) {
    visTilmeld('', 'Det lykkedes ikke (' + esc(e.message) + '). Prøv igen om lidt.');
  }
}

async function tilstand() {
  if (!PUSH_OK) return 'kan-ikke';
  if (Notification.permission === 'denied') return 'afvist';
  if (Notification.permission !== 'granted') return 'mangler';
  const reg = await navigator.serviceWorker.getRegistration(BASE);
  const sub = reg && (await reg.pushManager.getSubscription());
  return sub ? 'til' : 'mangler';
}

async function visTilmeld(ok = '', fejl = '') {
  const s = $('#tilmeld');
  const t = await tilstand();
  let html = '';
  if (IOS && !STANDALONE) {
    html = IOS_ANDEN
      ? `<p><b>Åbn linket i Safari</b> for at få notifikationer på iPhone. Kopiér det og sæt det ind i Safari.</p>
         <code class="link">${esc(location.origin + BASE)}</code>`
      : `<p><b>Få forslagene som notifikationer:</b></p>
         <ol><li>Tryk på <b>Del</b>-knappen <span aria-hidden="true">⬆︎</span> nederst i Safari.</li>
         <li>Vælg <b>Føj til hjemmeskærm</b> og tryk <b>Tilføj</b>.</li>
         <li>Åbn <b>Folketinget</b> fra hjemmeskærmen og tryk <b>Slå notifikationer til</b>.</li></ol>
         <p class="lille">Kræver iOS 16.4 eller nyere. Du kan også bare svare her på siden.</p>`;
  } else if (t === 'kan-ikke') {
    html = '<p>Den her browser kan ikke vise notifikationer. Du kan stadig svare her: gem siden som bogmærke.</p>';
  } else if (t === 'afvist') {
    html = `<p><b>Notifikationer er slået fra</b> for siden. Slå dem til i ${IOS ? 'Indstillinger → Notifikationer → Folketinget' : 'browserens indstillinger for siden (låsen ved adressen)'}, og åbn siden igen.</p>`;
  } else if (t === 'mangler') {
    html = `<p><b>Få forslagene som notifikationer.</b> Et tryk på en notifikation åbner forslaget på ft.dk, og du svarer her på siden. Notifikationen bliver liggende, til du har svaret.</p>
      <button class="stor" id="slaaTil">🔔 Slå notifikationer til</button>`;
  }
  if (t === 'til' && !ok && !fejl) { s.hidden = true; return fod(t); }
  if (installEvt && !STANDALONE) html += '<button class="stor lys" id="install">Læg Folketinget på startskærmen</button>';
  s.innerHTML = `<div class="boks fremhaev">${ok ? `<p>${esc(ok)}</p>` : html}${fejl ? `<p class="fejl">${fejl}</p>` : ''}</div>`;
  s.hidden = false;
  $('#slaaTil')?.addEventListener('click', slaaTil);
  $('#install')?.addEventListener('click', async () => { installEvt.prompt(); installEvt = null; visTilmeld(); });
  fod(t);
}

function fod(t) {
  const f = $('#fod');
  if (t !== 'til') { f.innerHTML = ''; return; }
  f.innerHTML = '🔔 Notifikationer er til på denne enhed · <button id="proeve">Send en prøve</button> · <button id="fra">Slå fra</button>';
  $('#proeve').addEventListener('click', async () => {
    try { await api('test', {}); $('#proeve').textContent = 'Sendt ✓'; } catch (_) { $('#proeve').textContent = 'Prøv igen om lidt'; }
  });
  $('#fra').addEventListener('click', async () => {
    const reg = await navigator.serviceWorker.getRegistration(BASE);
    const sub = reg && (await reg.pushManager.getSubscription());
    if (sub) { await api('afmeld', { endpoint: sub.endpoint }).catch(() => {}); await sub.unsubscribe(); }
    visTilmeld();
  });
}

async function lukNotifikation(id) {
  try {
    const reg = await navigator.serviceWorker.getRegistration(BASE);
    if (!reg) return;
    for (const n of await reg.getNotifications({ tag: 'ft_' + id })) n.close();
  } catch (_) { /* no notifications here */ }
}

function badge() {
  const n = (doc && doc.push && doc.push.length) || 0;
  if (navigator.setAppBadge) (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
}

// --- Page data -------------------------------------------------------------------

async function hent() {
  doc = await api('doc');
  render();
  badge();
}

async function hentTekst(id) {
  if (tekster[id] !== undefined) return;
  tekster[id] = null;
  try { tekster[id] = (await api('tekst?id=' + encodeURIComponent(id))).tekst; } catch (_) { tekster[id] = ''; }
  const el = document.getElementById('t' + id);
  if (el) el.textContent = tekster[id] || 'Folketinget har ikke skrevet et resumé.';
}

async function svar(id, s, knap) {
  const boks = knap.closest('.svar');
  boks.querySelectorAll('button').forEach((b) => { b.disabled = true; });
  try {
    doc = await api('svar', { sag: id, svar: s });
    aabne.delete(id);
    lukNotifikation(id);
    const naeste = ubesvarede()[0];
    if (naeste && fane === 'spg') aabne.add(naeste.id);
    render();
    badge();
    setTimeout(() => hent().catch(() => {}), 9000); // the parties' votes arrive from HA
  } catch (e) {
    boks.querySelectorAll('button').forEach((b) => { b.disabled = false; });
    alert('Svaret blev ikke gemt (' + e.message + '). Prøv igen.');
  }
}

const ubesvarede = () => (doc.alle || []).filter((r) => !r.s);
const besvarede = () => (doc.alle || []).filter((r) => r.s);

function sagHtml(r, nu) {
  const aaben = aabne.has(r.id);
  if (aaben) hentTekst(r.id);
  const t = tekster[r.id];
  const maerke = r.s ? `<span class="mærke ${r.s.toLowerCase()}">${SVAR.find((x) => x[0] === r.s)[1]} ${SVAR.find((x) => x[0] === r.s)[2]}</span>`
    : r.st ? '<span class="mærke">stemt om</span>' : '';
  let res = '';
  if (r.s && r.st && r.v !== undefined) {
    res = `<div class="res">${r.v ? 'Vedtaget' : 'Forkastet'} · For: ${esc((r.f || []).map(partiNavn).join(', ') || '–')} · Imod: ${esc((r.i || []).map(partiNavn).join(', ') || '–')}</div>`;
  } else if (r.s && r.ny) {
    res = '<div class="res">Gemt ✓</div>';
  } else if (r.s && !r.st) {
    res = '<div class="res">Folketinget har ikke stemt endnu.</div>';
  }
  return `<article class="sag${aaben ? ' aaben' : ''}${nu ? ' nu' : ''}" id="s${esc(r.id)}">
    <button class="hoved" data-aaben="${esc(r.id)}"><span class="nr">${esc(r.n)}</span><span class="k">${esc(r.k)}</span>${maerke}</button>
    <div class="krop">
      <p class="lille">${type(r.n)}${r.d ? ' · stemt om ' + esc(r.d) : ''}</p>
      <p class="tekst" id="t${esc(r.id)}">${t === undefined || t === null ? 'Henter …' : esc(t || 'Folketinget har ikke skrevet et resumé.')}</p>
      ${r.u ? `<a class="ft" href="${esc(r.u)}" target="_blank" rel="noopener noreferrer">Læs hele forslaget på ft.dk ↗</a>` : ''}
      <div class="svar">${SVAR.map(([k, i, n]) => `<button data-sag="${esc(r.id)}" data-svar="${k}" class="${r.s === k ? 'valgt ' + k.toLowerCase() : ''}">${i} ${n}</button>`).join('')}</div>
      ${res}
    </div></article>`;
}

function renderSpg() {
  const ub = ubesvarede();
  const pushIds = new Set((doc.push || []).map((p) => String(p.id)));
  const nu = ub.filter((r) => pushIds.has(String(r.id)));
  const rest = ub.filter((r) => !pushIds.has(String(r.id)));
  if (!ub.length) return '<p class="tom">Du har svaret på alle forslag. Nye kommer, når Folketinget fremsætter dem.</p>';
  let h = '';
  if (nu.length) h += `<h2>Til dig nu</h2>${nu.map((r) => sagHtml(r, true)).join('')}`;
  h += `<h2>${nu.length ? 'Flere forslag' : 'Næste forslag'} <span class="lille">(${rest.length})</span></h2>`;
  h += '<p class="lille">De nyeste først. Svar på så mange du vil: du kan altid ændre et svar.</p>';
  h += rest.map((r, i) => sagHtml(r, !nu.length && i === 0)).join('');
  return h;
}

function raekke(navn, sub, pct, faa) {
  return `<div class="raekke${faa ? ' faa' : ''}"><div class="navn">${esc(navn)} <small>${esc(sub)}</small>
    <div class="bar"><i style="width:${pct ?? 0}%"></i></div></div><div class="pct">${pct === null || pct === undefined ? '–' : pct + ' %'}</div></div>`;
}

function renderRes() {
  const d = doc;
  let h = '<p class="lille">Hvor tit partier og politikere har stemt som dig. Kun forslag Folketinget har stemt om tæller med, og Neutral tæller ikke.</p>';
  if (!d.sammenlignet) {
    h += `<div class="boks"><p>Dit resultat kommer her, når Folketinget har stemt om et forslag, du har svaret For eller Imod på.</p>
      <p class="lille">${d.besvaret || 0} svar i alt${d.venter ? ` · ${d.venter} venter på afstemningen` : ''}.</p></div>`;
    return h;
  }
  h += `<p class="lille">${d.sammenlignet} forslag sammenlignet${d.venter ? ` · ${d.venter} svar venter på afstemningen` : ''}.</p>`;
  h += '<h2>Partier</h2><div class="boks">' + (d.partier || []).map((p) =>
    raekke(p.navn, `${p.enig} enig · ${p.uenig} uenig`, p.pct, p.enig + p.uenig < 5)).join('') + '</div>';
  if ((d.politikere || []).length) {
    h += '<h2>Mest enige politikere</h2><div class="boks">' + d.politikere.map((p) =>
      raekke(p.navn, `${p.parti} · ${p.enig}/${p.enig + p.uenig}`, p.pct)).join('') + '</div>';
  }
  if ((d.politikere_mindst || []).length) {
    h += '<h2>Mindst enige</h2><div class="boks">' + d.politikere_mindst.map((p) =>
      raekke(p.navn, `${p.parti} · ${p.enig}/${p.enig + p.uenig}`, p.pct)).join('') + '</div>';
  }
  h += '<p class="lille">Lyse rækker: færre end 5 fælles forslag, så tallet siger ikke meget endnu.</p>';
  return h;
}

function renderMine() {
  const b = besvarede();
  if (!b.length) return '<p class="tom">Dine svar kommer her.</p>';
  const nye = b.filter((r) => r.ny), gamle = b.filter((r) => !r.ny);
  return '<p class="lille">Tryk på et forslag for at se, hvordan partierne stemte, eller for at ændre dit svar.</p>'
    + [...nye, ...gamle].map((r) => sagHtml(r, false)).join('');
}

function render() {
  if (!doc) return;
  const ub = ubesvarede().length;
  $('#sub').textContent = `${ub} ubesvarede · ${doc.besvaret || 0} besvaret`;
  $('#faner').hidden = false;
  for (const id of ['spg', 'res', 'mine']) $('#' + id).hidden = id !== fane;
  document.querySelectorAll('#faner button').forEach((b) => b.classList.toggle('valgt', b.dataset.fane === fane));
  const el = $('#' + fane);
  el.innerHTML = fane === 'spg' ? renderSpg() : fane === 'res' ? renderRes() : renderMine();
}

document.addEventListener('click', (e) => {
  const t = e.target.closest('button');
  if (!t) return;
  if (t.dataset.fane) { fane = t.dataset.fane; render(); window.scrollTo(0, 0); return; }
  if (t.dataset.aaben) {
    const id = t.dataset.aaben;
    if (aabne.has(id)) aabne.delete(id); else aabne.add(id);
    render();
    return;
  }
  if (t.dataset.svar) svar(t.dataset.sag, t.dataset.svar, t);
});

window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); installEvt = e; visTilmeld(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden && doc) hent().catch(() => {}); });

function aabnFraHash() {
  const id = decodeURIComponent(location.hash.slice(1));
  if (!/^\d{1,9}$/.test(id) || !doc) return;
  aabne.add(id);
  const r = (doc.alle || []).find((x) => String(x.id) === id);
  fane = r && r.s ? 'mine' : 'spg';
  render();
  document.getElementById('s' + id)?.scrollIntoView({ block: 'start' });
}
window.addEventListener('hashchange', aabnFraHash);

async function start() {
  if (new URLSearchParams(location.search).has('del')) return visDel();
  try {
    await hent();
  } catch (e) {
    $('#sub').textContent = 'Siden kunne ikke hentes (' + e.message + '). Prøv igen om lidt.';
    return;
  }
  if (location.hash) aabnFraHash();
  else {
    const f = ubesvarede()[0];
    if (f) { aabne.add(f.id); render(); }
  }
  if (PUSH_OK && Notification.permission === 'granted') {
    // Keep the server's copy of this device's subscription fresh (it can rotate).
    try { const reg = await swReg(); await navigator.serviceWorker.ready; await abonner(reg, false); } catch (_) { /* shown below */ }
  }
  visTilmeld();
}

start();
