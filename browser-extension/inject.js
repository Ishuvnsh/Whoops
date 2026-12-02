"use strict";
/*
 * WHOOPS Protection: page-world protections.
 * Runs at document_start in every frame, before site scripts. The profile
 * (profiles/<name>.js) is handed over through a one-shot symbol property that is
 * deleted immediately. Every patch is wrapped so a failure in one never breaks a page.
 *
 * What it does NOT cover (see README): Web Workers, HTTP headers (User-Agent,
 * Accept-Language), fonts, viewport size, and anything outside JavaScript APIs.
 */
(() => {
  const CFG = Symbol.for('whoops.protect.cfg');
  const ACTIVE = Symbol.for('whoops.protect.active');
  const cfg = globalThis[CFG];
  if (!cfg) return;
  try { delete globalThis[CFG]; } catch (e) { globalThis[CFG] = undefined; }
  if (globalThis[ACTIVE]) return; // never patch twice in one frame
  try { Object.defineProperty(globalThis, ACTIVE, { value: true, enumerable: false }); } catch (e) { return; }

  /* ---------- reporting: anonymous call counts only ---------- */
  const counts = {};
  let timer = 0;
  const flush = () => {
    timer = 0;
    try { document.dispatchEvent(new CustomEvent('whoops-protect:report', { detail: JSON.stringify(counts) })); } catch (e) { /* ignore */ }
  };
  const hit = (cat) => { counts[cat] = (counts[cat] || 0) + 1; if (!timer) timer = setTimeout(flush, 400); };

  /* ---------- per-page-load seed and deterministic noise ---------- */
  const seed = (() => { const a = new Uint32Array(1); crypto.getRandomValues(a); return a[0]; })();
  const mulberry = (a) => () => { a |= 0; a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const jitter = (i) => (((Math.imul(i + 1, 2654435761) ^ seed) >>> 0) / 4294967296) - 0.5; // deterministic in [-.5,.5)

  // Flip a few colour channels by +/-1 on opaque pixels. Same size + same seed => same positions,
  // so repeated reads of the same drawing stay consistent within one page load.
  function perturb(data, pixels, w, h, salt) {
    if (!pixels) return;
    const count = Math.max(12, Math.floor(pixels * cfg.canvasRate));
    const r = mulberry((seed ^ salt ^ Math.imul(w | 0, 73856093) ^ Math.imul(h | 0, 19349663)) >>> 0);
    for (let k = 0; k < count; k++) {
      const i = ((r() * pixels) | 0) * 4;
      if (data[i + 3] === 0) { r(); r(); continue; }
      const ch = (r() * 3) | 0, v = data[i + ch] + (r() < 0.5 ? -1 : 1);
      data[i + ch] = v < 0 ? 1 : v > 255 ? 254 : v;
    }
  }

  /* ---------- patch helpers (proxies keep native-looking toString) ---------- */
  const safe = (fn) => { try { fn(); } catch (e) { /* skip this patch */ } };
  const method = (proto, name, handler) => {
    const d = proto && Object.getOwnPropertyDescriptor(proto, name);
    if (!d || typeof d.value !== 'function') return;
    Object.defineProperty(proto, name, Object.assign({}, d, { value: new Proxy(d.value, { apply: handler }) }));
  };
  const getter = (obj, name, map) => {
    const d = obj && Object.getOwnPropertyDescriptor(obj, name);
    if (!d || typeof d.get !== 'function') return;
    Object.defineProperty(obj, name, Object.assign({}, d, { get: new Proxy(d.get, { apply(t, th, a) { return map(Reflect.apply(t, th, a), th); } }) }));
  };

  /* ---------- canvas ---------- */
  safe(() => {
    const C2D = CanvasRenderingContext2D.prototype, origGet = C2D.getImageData;
    const origURL = HTMLCanvasElement.prototype.toDataURL, origBlob = HTMLCanvasElement.prototype.toBlob;
    const mk = Document.prototype.createElement;
    method(C2D, 'getImageData', (t, th, a) => {
      const img = Reflect.apply(t, th, a);
      try { perturb(img.data, img.width * img.height, img.width, img.height, 1); hit('canvas'); } catch (e) { /* return unmodified */ }
      return img;
    });
    // toDataURL / toBlob: export a noised copy, never touch the page's own canvas.
    const noisyCopy = (canvas) => {
      try {
        const w = canvas.width, h = canvas.height;
        if (!w || !h || w * h > 4194304) return null;
        const tmp = Reflect.apply(mk, document, ['canvas']);
        tmp.width = w; tmp.height = h;
        const tctx = tmp.getContext('2d');
        tctx.drawImage(canvas, 0, 0);
        const img = Reflect.apply(origGet, tctx, [0, 0, w, h]);
        perturb(img.data, w * h, w, h, 1);
        tctx.putImageData(img, 0, 0);
        hit('canvas');
        return tmp;
      } catch (e) { return null; } // tainted or unreadable: fall back to the original
    };
    method(HTMLCanvasElement.prototype, 'toDataURL', (t, th, a) => { const c = noisyCopy(th); return c ? Reflect.apply(origURL, c, a) : Reflect.apply(t, th, a); });
    method(HTMLCanvasElement.prototype, 'toBlob', (t, th, a) => { const c = noisyCopy(th); return c ? Reflect.apply(origBlob, c, a) : Reflect.apply(t, th, a); });
    if (typeof OffscreenCanvasRenderingContext2D !== 'undefined') {
      method(OffscreenCanvasRenderingContext2D.prototype, 'getImageData', (t, th, a) => {
        const img = Reflect.apply(t, th, a);
        try { perturb(img.data, img.width * img.height, img.width, img.height, 1); hit('canvas'); } catch (e) { /* ignore */ }
        return img;
      });
    }
  });

  /* ---------- WebGL ---------- */
  safe(() => {
    for (const name of ['WebGLRenderingContext', 'WebGL2RenderingContext']) {
      const proto = globalThis[name] && globalThis[name].prototype;
      if (!proto) continue;
      if (cfg.webglMask) {
        method(proto, 'getParameter', (t, th, a) => {
          if (a[0] === 0x9245) { hit('webgl'); return 'Google Inc. (Generic)'; }                  // UNMASKED_VENDOR_WEBGL
          if (a[0] === 0x9246) { hit('webgl'); return 'ANGLE (Generic, Generic Renderer)'; }      // UNMASKED_RENDERER_WEBGL
          return Reflect.apply(t, th, a);
        });
      }
      if (cfg.webglNoise) {
        method(proto, 'readPixels', (t, th, a) => {
          const r = Reflect.apply(t, th, a);
          try {
            const px = a[6];
            if (a[4] === 0x1908 && a[5] === 0x1401 && px && (px instanceof Uint8Array || px instanceof Uint8ClampedArray)) {
              perturb(px, Math.min(a[2] * a[3], px.length >> 2), a[2], a[3], 2); hit('webgl');
            }
          } catch (e) { /* ignore */ }
          return r;
        });
      }
    }
  });

  /* ---------- audio ---------- */
  if (cfg.audio) safe(() => {
    const done = new WeakMap();
    method(AudioBuffer.prototype, 'getChannelData', (t, th, a) => {
      const arr = Reflect.apply(t, th, a);
      try {
        let set = done.get(th); if (!set) { set = new Set(); done.set(th, set); }
        if (!set.has(a[0])) {
          set.add(a[0]);
          const step = arr.length > 500000 ? 8 : 1;
          for (let i = 0; i < arr.length; i += step) arr[i] *= 1 + jitter(i) * 2e-7;
        }
        hit('audio');
      } catch (e) { /* ignore */ }
      return arr;
    });
    if (typeof AnalyserNode !== 'undefined') {
      method(AnalyserNode.prototype, 'getFloatFrequencyData', (t, th, a) => {
        const r = Reflect.apply(t, th, a);
        try { const arr = a[0]; for (let i = 0; i < arr.length; i++) arr[i] += jitter(i) * 1e-3; hit('audio'); } catch (e) { /* ignore */ }
        return r;
      });
    }
  });

  /* ---------- navigator ---------- */
  safe(() => {
    const NP = Navigator.prototype;
    if (cfg.cores) getter(NP, 'hardwareConcurrency', (v) => { hit('navigator'); return cfg.cores.fixed != null ? cfg.cores.fixed : Math.min(v, cfg.cores.cap); });
    if (cfg.memory) getter(NP, 'deviceMemory', (v) => { hit('navigator'); return cfg.memory.fixed != null ? cfg.memory.fixed : Math.min(v, cfg.memory.cap); });
    if (cfg.languages) {
      let cached = null;
      getter(NP, 'languages', (v) => {
        hit('navigator');
        if (!cached) cached = Object.freeze(cfg.languages === 'en' ? ['en-US', 'en'] : [v[0]]);
        return cached;
      });
      if (cfg.languages === 'en') getter(NP, 'language', () => { hit('navigator'); return 'en-US'; });
    }
    if (cfg.touch) getter(NP, 'maxTouchPoints', (v) => { hit('navigator'); return v > 0 ? 0 : v; });
    if (cfg.uaData && typeof NavigatorUAData !== 'undefined') {
      method(NavigatorUAData.prototype, 'getHighEntropyValues', (t, th, a) => {
        hit('navigator');
        return Reflect.apply(t, th, a).then((res) => { const o = {}; for (const k of ['brands', 'mobile', 'platform']) if (k in res) o[k] = res[k]; return o; });
      });
    }
  });

  /* ---------- screen ---------- */
  if (cfg.screen) safe(() => {
    const SP = Screen.prototype, s = cfg.screen;
    const dims = { width: 0, height: 1, availWidth: 2, availHeight: 3 };
    for (const k of Object.keys(dims)) {
      getter(SP, k, (v) => { hit('screen'); return s.fixed ? s.fixed[dims[k]] : Math.round(v / s.round) * s.round; });
    }
    for (const k of ['colorDepth', 'pixelDepth']) getter(SP, k, () => { hit('screen'); return s.depth; });
  });
  if (cfg.dpr) safe(() => getter(globalThis, 'devicePixelRatio', (v) => { hit('screen'); return Math.max(1, Math.round(v)); }));

  /* ---------- timezone (Strong only; partial by design, see README) ---------- */
  if (cfg.timezone) safe(() => {
    method(Date.prototype, 'getTimezoneOffset', () => { hit('timezone'); return 0; });
    const DTF = Intl.DateTimeFormat;
    const withUTC = (o) => (o && o.timeZone !== undefined ? o : Object.assign({}, o, { timeZone: 'UTC' }));
    Intl.DateTimeFormat = new Proxy(DTF, {
      construct(t, a, nt) { hit('timezone'); return Reflect.construct(t, [a[0], withUTC(a[1])], nt); },
      apply(t, th, a) { hit('timezone'); return Reflect.apply(t, th, [a[0], withUTC(a[1])]); }
    });
    for (const n of ['toLocaleString', 'toLocaleDateString', 'toLocaleTimeString']) {
      method(Date.prototype, n, (t, th, a) => { hit('timezone'); return Reflect.apply(t, th, [a[0], withUTC(a[1])]); });
    }
  });
})();
