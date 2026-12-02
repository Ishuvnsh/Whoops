"use strict";
// Isolated-world bridge. The protections themselves run in the page's world (inject.js);
// this script only relays their anonymous call counts to the extension.
(() => {
  const CATS = ['canvas', 'webgl', 'audio', 'navigator', 'screen', 'timezone'];
  document.addEventListener('whoops-protect:report', (e) => {
    try {
      // The page can forge this event, so only forward a strictly validated shape.
      const raw = JSON.parse(String(e.detail));
      const counts = {};
      for (const c of CATS) {
        const n = Number(raw && raw[c]);
        if (Number.isFinite(n) && n > 0) counts[c] = Math.min(Math.floor(n), 1e9);
      }
      chrome.runtime.sendMessage({ type: 'report', counts });
    } catch (err) { /* extension reloaded or malformed event: ignore */ }
  }, true);
})();
