"use strict";
const DEFAULTS = { profile: 'balanced', enabled: true, disabledHosts: [] };
const SCRIPT_ID = 'whoops-protect';
const PROFILES = ['basic', 'balanced', 'strong'];
const CATS = ['canvas', 'webgl', 'audio', 'navigator', 'screen', 'timezone'];

// ---- keep the registered MAIN-world scripts in sync with the saved settings ----
async function sync() {
  const s = await chrome.storage.local.get(DEFAULTS);
  try { await chrome.scripting.unregisterContentScripts({ ids: [SCRIPT_ID] }); } catch (e) { /* not registered yet */ }
  if (!s.enabled || !PROFILES.includes(s.profile)) return;
  const hosts = (Array.isArray(s.disabledHosts) ? s.disabledHosts : []).filter((h) => /^[a-z0-9.\-]+$/i.test(h));
  const script = {
    id: SCRIPT_ID,
    matches: ['<all_urls>'],
    js: ['profiles/' + s.profile + '.js', 'inject.js'],
    world: 'MAIN',
    runAt: 'document_start',
    allFrames: true,
    matchOriginAsFallback: true,
    persistAcrossSessions: true
  };
  if (hosts.length) script.excludeMatches = hosts.flatMap((h) => ['*://' + h + '/*']);
  await chrome.scripting.registerContentScripts([script]);
}
let queue = Promise.resolve();
const schedule = () => { queue = queue.then(sync).catch((e) => console.warn('WHOOPS Protection sync failed:', e)); };

// Reads always fall back to DEFAULTS, so nothing is written at install time (avoids overwriting early changes).
chrome.runtime.onInstalled.addListener(schedule);
chrome.runtime.onStartup.addListener(schedule);
chrome.storage.onChanged.addListener((_c, area) => { if (area === 'local') schedule(); });

// ---- per-tab report (counts of protected API calls, never page content) ----
let reportQueue = Promise.resolve();
chrome.runtime.onMessage.addListener((msg, sender) => {
  if (!msg || msg.type !== 'report' || !sender.tab || sender.tab.id == null) return;
  const tabId = sender.tab.id, frame = String(sender.frameId || 0), key = 'tab:' + tabId;
  const counts = {};
  for (const c of CATS) { const n = Number(msg.counts && msg.counts[c]); if (Number.isFinite(n) && n > 0) counts[c] = n; }
  reportQueue = reportQueue.then(async () => {
    const o = await chrome.storage.session.get(key);
    const cur = o[key] || {};
    if (Object.keys(cur).length < 64 || cur[frame]) cur[frame] = counts;
    await chrome.storage.session.set({ [key]: cur });
    const touched = new Set();
    for (const f of Object.values(cur)) for (const c of Object.keys(f)) touched.add(c);
    await chrome.action.setBadgeBackgroundColor({ tabId, color: '#4a4a4a' });
    await chrome.action.setBadgeText({ tabId, text: touched.size ? String(touched.size) : '' });
  }).catch(() => {});
});
chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === 'loading') { chrome.storage.session.remove('tab:' + tabId).catch(() => {}); chrome.action.setBadgeText({ tabId, text: '' }).catch(() => {}); }
});
chrome.tabs.onRemoved.addListener((tabId) => { chrome.storage.session.remove('tab:' + tabId).catch(() => {}); });
