"use strict";
const $ = (id) => document.getElementById(id);
const DEFAULTS = { profile: 'balanced', enabled: true, disabledHosts: [] };
const NOTES = {
  basic: 'Canvas noise and a lower core count. Least likely to break sites.',
  balanced: 'Adds WebGL and audio masking, one language, rounded screen size.',
  strong: 'Fixed core/memory/screen values, UTC timezone, English only. May break some sites.'
};
const LABELS = { canvas: 'CANVAS', webgl: 'WEBGL', audio: 'AUDIO', navigator: 'NAVIGATOR', screen: 'SCREEN', timezone: 'TIMEZONE' };
let settings = { ...DEFAULTS }, tab = null, host = null, changed = false;

async function load() {
  settings = { ...DEFAULTS, ...(await chrome.storage.local.get(DEFAULTS)) };
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  try { const u = new URL(tab && tab.url); host = /^https?:$/.test(u.protocol) ? u.hostname : null; } catch (e) { host = null; }
  render(); renderReport();
}
function save(patch) {
  Object.assign(settings, patch); changed = true;
  chrome.storage.local.set(patch); render();
}
function render() {
  const on = settings.enabled;
  $('master').textContent = on ? 'ON' : 'OFF'; $('master').setAttribute('aria-checked', String(on));
  document.querySelectorAll('input[name="profile"]').forEach((r) => { r.checked = r.value === settings.profile; r.disabled = !on; });
  $('profile-note').textContent = NOTES[settings.profile] || '';
  const siteBlock = $('site-block');
  siteBlock.classList.toggle('hidden', !host);
  if (host) {
    const excluded = settings.disabledHosts.includes(host);
    $('host').textContent = host;
    $('site').textContent = excluded ? 'EXCLUDED' : 'PROTECTED'; $('site').setAttribute('aria-checked', String(!excluded)); $('site').disabled = !on;
  }
  $('reload').classList.toggle('hidden', !changed || !tab);
}
async function renderReport() {
  const ul = $('report'); ul.replaceChildren();
  const li = (cls, html) => { const e = document.createElement('li'); if (cls) e.className = cls; return e; };
  if (!tab) { const e = li('empty'); e.textContent = 'No active tab.'; ul.appendChild(e); return; }
  if (!host) { const e = li('empty'); e.textContent = 'Protection does not run on browser pages.'; ul.appendChild(e); return; }
  const key = 'tab:' + tab.id, o = await chrome.storage.session.get(key), frames = o[key] || {}, totals = {};
  for (const f of Object.values(frames)) for (const [c, n] of Object.entries(f)) totals[c] = (totals[c] || 0) + n;
  const cats = Object.keys(LABELS).filter((c) => totals[c]);
  $('tab-meta').textContent = cats.length ? cats.length + ' GROUP' + (cats.length === 1 ? '' : 'S') + ' TOUCHED' : '';
  if (!cats.length) {
    const e = li('empty');
    e.textContent = !settings.enabled ? 'Protection is off.' : settings.disabledHosts.includes(host) ? 'This site is excluded.' : 'No protected signals have been read on this page yet.';
    ul.appendChild(e); return;
  }
  cats.forEach((c) => { const e = li(''); const a = document.createElement('span'); a.textContent = LABELS[c]; const b = document.createElement('b'); b.textContent = totals[c] + ' READS'; e.append(a, b); ul.appendChild(e); });
}

$('master').addEventListener('click', () => save({ enabled: !settings.enabled }));
document.querySelectorAll('input[name="profile"]').forEach((r) => r.addEventListener('change', () => save({ profile: r.value })));
$('site').addEventListener('click', () => {
  if (!host) return;
  const list = new Set(settings.disabledHosts);
  list.has(host) ? list.delete(host) : list.add(host);
  save({ disabledHosts: [...list] });
});
$('reload-btn').addEventListener('click', () => { if (tab) chrome.tabs.reload(tab.id); window.close(); });
chrome.storage.onChanged.addListener((_c, area) => { if (area === 'session') renderReport(); });
load();
