# WHOOPS Protection (browser extension, research prototype)

A Chrome / Brave (Manifest V3) companion to WHOOPS. It applies the same three profiles as the
Fingerprint Protection page (Basic, Balanced, Strong) to the browser signals WHOOPS measures,
so you can run WHOOPS with protection off and on and compare.

## Install (Chrome or Brave)
1. Unzip this folder.
2. Open `chrome://extensions` (Chrome) or `brave://extensions` (Brave).
3. Turn on **Developer mode**, click **Load unpacked**, pick the folder that contains `manifest.json`.
4. Pin the extension. Click its icon to choose a profile.
5. Reload any open tab after changing a setting.

## What each profile does
| Signal group | Basic | Balanced | Strong |
|---|---|---|---|
| Canvas (getImageData, toDataURL, toBlob) | tiny noise | more noise | most noise |
| WebGL vendor/renderer, readPixels | - | masked + noise | masked + noise |
| Audio (AudioBuffer, Analyser) | - | tiny noise | tiny noise |
| hardwareConcurrency / deviceMemory | cap 8 / - | cap 4 / cap 8 | fixed 4 / fixed 8 |
| Languages | - | primary only | en-US, en |
| Screen size, colour depth | - | rounded to 100px, 24-bit | fixed 1920x1080, 24-bit |
| devicePixelRatio | - | - | rounded to whole number |
| Timezone | - | - | UTC (partial, see below) |
| Touch points, UA high-entropy hints | - | - | 0 / low-entropy only |

Noise is a +/-1 change on a few opaque pixels, seeded per page load, so repeated reads within one page stay
consistent but differ between loads. The extension never edits the page's own canvas, only the exported copy.

## Testing with WHOOPS
Run WHOOPS with the extension off, then on, and compare the saved records. The canvas checksum,
WebGL availability value, cores, screen and timezone fields should change by profile.

## Brave
Brave Shields already randomizes canvas, WebGL, audio and some navigator values ("farbling").
For a clean measurement of this extension, set Shields > Fingerprinting to **Allow all** on the
test site. Leaving both on stacks two layers of noise, which is not a problem but muddies the comparison.

## Honest limitations
- **Not covered:** Web Workers, HTTP headers (User-Agent, Accept-Language), fonts, viewport size,
  `navigator.userAgent` and `navigator.platform` strings, and everything outside JavaScript APIs.
  A fingerprinting script that reads values inside a Worker bypasses these patches.
- **Timezone (Strong)** changes `getTimezoneOffset`, `Intl.DateTimeFormat` and `toLocale*String` only.
  `Date.prototype.toString()` and `getHours()` still show local time, so a careful script can detect the mismatch.
- **Protection can make you more distinctive.** Unusual values (or noise that a site can detect) may be rarer than your real
  ones. Treat the result as research data, not a guarantee of anonymity.
- Strong may break sites that depend on language, timezone, touch or screen size.
- Reported counts in the popup come from the page itself, which could forge them. They are for information only.
- No data leaves your browser. The extension makes no network requests and loads no remote fonts or code.
