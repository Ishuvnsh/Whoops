"""WHOOPS fingerprint minimisation research prototype.

Important: this module transforms stored research records only. It does not change
browser APIs or provide browser-wide protection.

Every signal WHOOPS collects is covered by a policy, and each policy has graduated
levels so the three profiles differ meaningfully:

  generalise  - keep a coarser version of the value (a range, a family, a category)
  normalise   - replace the value with the most common value
  mask        - remove the value (reported as "restricted")
"""
import csv
import json
import math
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, jsonify, render_template, request

try:  # keep the signature columns identical to the feature-ablation engine
    from analysing_module import METADATA_COLUMNS, VOLATILE_COLUMNS
except Exception:  # pragma: no cover - fallback if the analysis module cannot be imported
    METADATA_COLUMNS = {"timestamp", "origin", "record_id", "request_id", "browser_id",
                        "session_id", "source_dataset", "origin_class"}
    VOLATILE_COLUMNS = {"viewportWidth", "viewportHeight"}

protection_bp = Blueprint("protection", __name__, url_prefix="/protection")

# ---------------------------------------------------------------------------
# Policy catalogue: which record fields each policy is responsible for.
# ---------------------------------------------------------------------------
SCREEN_KEYS = ("screenWidth", "screenHeight", "viewportWidth", "viewportHeight",
               "screenAvailWidth", "screenAvailHeight", "availWidth", "availHeight")
EXT_MASK = ("webglVendor", "webglRenderer", "webglHash", "audioFingerprint", "audioHash",
            "audioSignature", "fontHash", "fonts", "fontList", "plugins", "mimeTypes",
            "canvasHash", "doNotTrack")
EXT_BAND = ("deviceMemory",)

POLICY_FIELDS = {
    "screen": set(SCREEN_KEYS),
    "language": {"language", "languages"},
    "canvas": {"canvasChecksum"},
    "webgl": {"webglAvailable"},
    "timezone": {"timezone"},
    "hardware": {"hardwareConcurrency"},
    "platform": {"platform", "userAgent"},
    "display": {"colorDepth", "devicePixelRatio"},
    "touch": {"touchPoints"},
    "cookies": {"cookieEnabled"},
    "extended": set(EXT_MASK) | set(EXT_BAND),
}

# Policy -> level for each profile.  Basic is compatibility-first; Strong removes everything it can.
PROFILES = {
    "basic": {
        "name": "Basic Protection",
        "description": "Compatibility-focused minimisation: screen, language, timezone, hardware, canvas, colour depth, pixel ratio, touch and browser-version detail are generalised, not removed.",
        "levels": {"screen": "bucket400", "language": "primary", "canvas": "truncate",
                   "timezone": "region", "hardware": "band4", "platform": "ua_major",
                   "display": "normalise", "touch": "category"},
    },
    "balanced": {
        "name": "Balanced Protection",
        "description": "Much stronger minimisation: coarse screen classes, canvas and WebGL suppressed, timezone and hardware reduced to categories, colour depth, pixel ratio, touch and cookie settings normalised, user-agent and platform reduced to families.",
        "levels": {"screen": "bucket1000", "language": "primary", "canvas": "mask", "webgl": "mask",
                   "timezone": "presence", "hardware": "band2", "platform": "ua_family",
                   "display": "normalise", "touch": "category", "cookies": "normalise",
                   "extended": "balanced"},
    },
    "strong": {
        "name": "Strong Protection",
        "description": "Strictest supported research representation. Every collected signal is suppressed or replaced by a common default; compatibility may be affected.",
        "levels": {"screen": "mask", "language": "default", "canvas": "mask", "webgl": "mask",
                   "timezone": "presence", "hardware": "mask", "platform": "mask",
                   "display": "mask", "touch": "mask", "cookies": "mask", "extended": "strong"},
    },
}
for _p in PROFILES.values():
    _p["policies"] = list(_p["levels"])

MESSAGES = {
    ("screen", "bucket400"): "Screen and viewport dimensions generalised into broad ranges",
    ("screen", "bucket1000"): "Screen and viewport dimensions generalised into very coarse 1000-pixel classes",
    ("screen", "mask"): "Screen and viewport dimensions suppressed",
    ("language", "primary"): "Language region and secondary language details reduced",
    ("language", "default"): "Language replaced with a common default (en) and the language list reduced to one entry",
    ("canvas", "truncate"): "Canvas checksum truncated to a one-character bucket",
    ("canvas", "mask"): "Canvas checksum suppressed in the research representation",
    ("webgl", "mask"): "WebGL availability detail suppressed in the research representation",
    ("timezone", "region"): "Timezone generalised to its continental region",
    ("timezone", "presence"): "Exact timezone identifier replaced with a presence category",
    ("hardware", "band4"): "Hardware concurrency generalised into four broad bands",
    ("hardware", "band2"): "Hardware concurrency reduced to a broad category",
    ("hardware", "mask"): "Hardware concurrency suppressed",
    ("platform", "ua_major"): "User-agent reduced to browser family and major version",
    ("platform", "ua_family"): "User-agent reduced to browser family and platform to operating-system family",
    ("platform", "mask"): "Platform and user-agent details suppressed",
    ("display", "normalise"): "Colour depth normalised to a common value and pixel ratio rounded to a whole-number class",
    ("display", "mask"): "Colour depth and pixel ratio suppressed",
    ("touch", "category"): "Touch-point count reduced to touch / no-touch",
    ("touch", "mask"): "Touch support detail suppressed",
    ("cookies", "normalise"): "Cookie setting normalised to the common value (enabled)",
    ("cookies", "mask"): "Cookie setting suppressed",
    ("extended", "balanced"): "Additional signals present in the record (audio, fonts, plugins, WebGL strings, device memory) masked or generalised",
    ("extended", "strong"): "Additional signals present in the record (audio, fonts, plugins, WebGL strings, device memory) suppressed",
}

IGNORED_COLUMNS = set(METADATA_COLUMNS) | set(VOLATILE_COLUMNS) | {
    "timestamp", "origin", "record_id", "request_id", "browser_id", "session_id",
    "source_dataset", "origin_class"}


def data_dir():
    path = Path(current_app.config.get("WHOOPS_PROTECTION_DATA_DIR", Path(current_app.root_path) / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# Small value helpers (inputs may be typed values or raw CSV strings)
# ---------------------------------------------------------------------------
def _blank(value):
    return value is None or value == ""


def _bucket(value, step=400):
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    lower = ((number - 1) // step) * step + 1
    upper = lower + step - 1
    return f"{lower}-{upper}"


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _boolish(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in {"true", "1", "yes"}:
            return True
        if v in {"false", "0", "no"}:
            return False
    return None


def _set(out, key, new, changed):
    """Assign out[key] = new; record the change. Returns True if the value actually changed."""
    if out.get(key) != new:
        out[key] = new
        changed.add(key)
        return True
    return False


def _mask(out, keys, changed):
    hit = False
    for key in keys:
        if key in out and out[key] is not None:
            hit |= _set(out, key, None, changed)
    return hit


def _browser(user_agent):
    """(family, major) parsed from a user-agent string; ('Other', None) if unknown."""
    ua = user_agent if isinstance(user_agent, str) else ""
    for token, family in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                          ("Chrome/", "Chrome"), ("CriOS/", "Chrome")):
        m = re.search(re.escape(token) + r"(\d+)", ua)
        if m:
            return family, m.group(1)
    m = re.search(r"Version/(\d+)[^ ]* .*Safari/", ua)
    if m:
        return "Safari", m.group(1)
    return "Other", None


def _os_family(platform):
    p = str(platform or "").lower()
    if "win" in p:
        return "Windows"
    if "mac" in p:
        return "macOS"
    if "iphone" in p or "ipad" in p or "ios" in p:
        return "iOS"
    if "android" in p:
        return "Android"
    if "linux" in p or "x11" in p:
        return "Linux"
    return "Other"


def _band(value, edges):
    n = _int(value)
    if n is None or n <= 0:
        return None
    lower = 1
    for edge in edges:
        if n <= edge:
            return f"{lower}-{edge}"
        lower = edge + 1
    return f"{edges[-1] + 1}+"


# ---------------------------------------------------------------------------
# One function per policy. Each returns True if it changed anything.
# ---------------------------------------------------------------------------
def _p_screen(out, level, changed):
    hit = False
    step = {"bucket400": 400, "bucket1000": 1000}.get(level)
    for key in SCREEN_KEYS:
        if key in out and not _blank(out[key]):
            hit |= _set(out, key, _bucket(out[key], step) if step else None, changed)
    return hit


def _p_language(out, level, changed):
    hit = False
    if level == "default":
        if isinstance(out.get("language"), str) and out["language"]:
            hit |= _set(out, "language", "en", changed)
        if isinstance(out.get("languages"), list):
            hit |= _set(out, "languages", ["en"], changed)
        return hit
    if isinstance(out.get("language"), str):
        hit |= _set(out, "language", out["language"].split("-")[0].lower(), changed)
    if isinstance(out.get("languages"), list):
        hit |= _set(out, "languages", [str(x).split("-")[0].lower() for x in out["languages"][:1]], changed)
    return hit


def _p_canvas(out, level, changed):
    if level == "truncate":
        value = out.get("canvasChecksum")
        if _blank(value):
            return False
        return _set(out, "canvasChecksum", str(value)[:1].lower() + "*", changed)
    return _mask(out, ("canvasChecksum",), changed)


def _p_webgl(out, level, changed):
    return _mask(out, ("webglAvailable",), changed)


def _p_timezone(out, level, changed):
    value = out.get("timezone")
    if _blank(value):
        return False
    if level == "region":
        return _set(out, "timezone", str(value).split("/")[0], changed)
    return _set(out, "timezone", "timezone-present", changed)


def _p_hardware(out, level, changed):
    value = out.get("hardwareConcurrency")
    if _blank(value):
        return False
    if level == "mask":
        return _set(out, "hardwareConcurrency", None, changed)
    if level == "band4":
        return _set(out, "hardwareConcurrency", _band(value, (4, 8, 16)), changed)
    n = _int(value)
    return _set(out, "hardwareConcurrency", None if n is None else ("1-4" if n <= 4 else "5+"), changed)


def _p_platform(out, level, changed):
    hit = False
    if level == "mask":
        return _mask(out, ("platform", "userAgent"), changed)
    if not _blank(out.get("userAgent")):
        family, major = _browser(out["userAgent"])
        new = f"{family}/{major}" if (level == "ua_major" and major) else family
        hit |= _set(out, "userAgent", new, changed)
    if level == "ua_family" and not _blank(out.get("platform")):
        hit |= _set(out, "platform", _os_family(out["platform"]), changed)
    return hit


def _p_display(out, level, changed):
    if level == "mask":
        return _mask(out, ("colorDepth", "devicePixelRatio"), changed)
    hit = False
    if not _blank(out.get("colorDepth")):
        hit |= _set(out, "colorDepth", 24, changed)
    if not _blank(out.get("devicePixelRatio")):
        try:
            whole = int(math.floor(float(out["devicePixelRatio"])))
            new = f"{whole}x" if whole < 3 else "3x+"
        except (TypeError, ValueError):
            new = None
        hit |= _set(out, "devicePixelRatio", new, changed)
    return hit


def _p_touch(out, level, changed):
    value = out.get("touchPoints")
    if _blank(value):
        return False
    if level == "mask":
        return _set(out, "touchPoints", None, changed)
    n = _int(value)
    return _set(out, "touchPoints", None if n is None else ("touch" if n > 0 else "no-touch"), changed)


def _p_cookies(out, level, changed):
    value = out.get("cookieEnabled")
    if _blank(value):
        return False
    if level == "mask":
        return _set(out, "cookieEnabled", None, changed)
    return _set(out, "cookieEnabled", True, changed)


def _p_extended(out, level, changed):
    """Signals WHOOPS may collect in future (audio, fonts, plugins, WebGL strings, device memory).
    Applied only when the record actually contains them."""
    hit = _mask(out, EXT_MASK, changed)
    for key in EXT_BAND:
        if key in out and not _blank(out[key]):
            hit |= _set(out, key, None if level == "strong" else _band(out[key], (4,)), changed)
    return hit


POLICY_FUNCS = {
    "screen": _p_screen, "language": _p_language, "canvas": _p_canvas, "webgl": _p_webgl,
    "timezone": _p_timezone, "hardware": _p_hardware, "platform": _p_platform,
    "display": _p_display, "touch": _p_touch, "cookies": _p_cookies, "extended": _p_extended,
}


def protect_signals(signals, profile):
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError("Unknown protection profile.")
    if not isinstance(signals, dict):
        raise ValueError("Fingerprint record must be a JSON object.")
    out = dict(signals)
    applied, changed = [], set()
    for policy, level in PROFILES[profile]["levels"].items():
        if POLICY_FUNCS[policy](out, level, changed):
            applied.append(MESSAGES[(policy, level)])
    return out, applied, changed


# ---------------------------------------------------------------------------
# Reading collected data
# ---------------------------------------------------------------------------
_NUMERIC_KEYS = {"screenWidth", "screenHeight", "colorDepth", "viewportWidth", "viewportHeight",
                 "devicePixelRatio", "hardwareConcurrency", "touchPoints", "deviceMemory"}
_BOOL_KEYS = {"webglAvailable", "cookieEnabled"}


def _coerce_row(row):
    """Turn raw CSV strings into the same typed values for every record."""
    row = dict(row)
    for key, value in list(row.items()):
        if value == "":
            row[key] = None
        elif key in _NUMERIC_KEYS and value is not None:
            try:
                row[key] = int(float(value)) if float(value).is_integer() else float(value)
            except (ValueError, TypeError):
                pass
        elif key in _BOOL_KEYS and value is not None:
            row[key] = str(value).strip().lower() in {"true", "1", "yes"}
    return row


def _read_csv(path):
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _latest_record():
    """Read the latest actual collected record; prefer the ID-bearing CSV."""
    for key in ("WHOOPS_NEW_CSV", "WHOOPS_MAIN_CSV"):
        rows = _read_csv(current_app.config[key])
        if rows:
            return _coerce_row(rows[-1])
    return None


def _sample_path():
    configured = current_app.config.get("WHOOPS_SAMPLE_CSV")
    candidates = [Path(configured)] if configured else []
    candidates.append(data_dir() / "sample_fingerprints.csv")
    try:
        from storage_module import SAMPLE_NAME, resolve_data_file
        found = resolve_data_file(SAMPLE_NAME)
        if found:
            candidates.append(Path(found))
    except Exception:
        pass
    for path in candidates:
        if path.exists() and path.stat().st_size:
            return path
    return None


def _read_cohort():
    """Reference/sample dataset plus every collected record, with identical typing.

    Returns (rows, info). Using the full dataset (not just the handful of records collected on
    this server) is what makes the uniqueness and anonymity-set figures meaningful."""
    collected = [dict(_coerce_row(r), origin="collected") for r in _read_csv(current_app.config["WHOOPS_MAIN_CSV"])]
    sample_path = _sample_path()
    reference = [_coerce_row(r) for r in _read_csv(sample_path)] if sample_path else []
    for r in reference:
        r.setdefault("origin", "reference")
    info = {"records": len(reference) + len(collected), "collected": len(collected),
            "reference": len(reference), "reference_file": sample_path.name if sample_path else None}
    return reference + collected, info


def _signature(values):
    stable = {k: v for k, v in values.items() if k not in IGNORED_COLUMNS}
    return json.dumps(stable, sort_keys=True, default=str, separators=(",", ":"))


def _signatures(rows, profile=None):
    out = []
    for row in rows:
        values = protect_signals(row, profile)[0] if profile else row
        out.append(_signature(values))
    return out


def _metrics(signatures):
    """Dataset-level exact-row metrics; descriptive only, not a tracking guarantee."""
    n = len(signatures)
    if n < 2:
        return {"records": n, "uniqueness_percent": None, "unique_once_percent": None,
                "largest_group": None, "shannon_entropy_bits": None,
                "normalized_entropy": None, "collision_rate_percent": None}
    counts = Counter(signatures)
    unique = len(counts)
    entropy = -sum((c / n) * math.log2(c / n) for c in counts.values())
    max_entropy = math.log2(n)
    return {
        "records": n,
        "uniqueness_percent": round(unique / n * 100, 2),            # distinct signatures / records
        "unique_once_percent": round(sum(1 for c in counts.values() if c == 1) / n * 100, 2),  # records nobody else shares
        "largest_group": max(counts.values()),
        "shannon_entropy_bits": round(max(0.0, entropy), 4),
        "normalized_entropy": round(entropy / max_entropy, 4) if max_entropy else None,
        "collision_rate_percent": round((n - unique) / n * 100, 2),
    }


def _cohort_metrics(rows, profile=None):
    return _metrics(_signatures(rows, profile))


def _feature_ablation_comparison(rows, profile):
    """Run the existing WHOOPS feature-ablation engine on original and transformed cohorts."""
    if len(rows) < 2:
        return {"available": False, "note": "At least two collected records are required by the existing feature-ablation engine."}
    try:
        import pandas as pd
        from analysing_module import run_analysis
        original_frame = pd.DataFrame(rows)
        protected_frame = pd.DataFrame([protect_signals(row, profile)[0] for row in rows])
        before = run_analysis(original_frame)
        after = run_analysis(protected_frame)
        return {
            "available": True,
            "original_uniqueness": before["original_uniqueness"],
            "protected_uniqueness": after["original_uniqueness"],
            "original_results": before["results"],
            "protected_results": after["results"],
            "note": "Existing WHOOPS feature-ablation engine applied independently to the original cohort and to the same cohort transformed with the selected profile.",
        }
    except Exception as exc:
        return {"available": False, "note": f"Existing feature-ablation comparison could not be completed: {exc}"}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@protection_bp.get("/")
def page():
    return render_template("protection.html", profiles=PROFILES)


@protection_bp.get("/status")
def status():
    return jsonify({"available": True, "profiles": PROFILES,
                    "scope": "research representation only; not browser-wide protection"})


@protection_bp.get("/latest")
def latest():
    try:
        record = _latest_record()
    except (OSError, csv.Error) as exc:
        return jsonify({"error": f"Could not read the WHOOPS collection file: {exc}"}), 500
    if record is None:
        return jsonify({"error": "No fingerprint has been collected yet. Return to WHOOPS and collect a fingerprint first."}), 404
    return jsonify({"record": record})


@protection_bp.post("/apply")
def apply():
    payload = request.get_json(silent=True) or {}
    profile = payload.get("profile", "basic")
    if not isinstance(profile, str) or profile not in PROFILES:
        return jsonify({"error": "Choose Basic, Balanced or Strong protection."}), 400
    try:
        original = _latest_record()
    except (OSError, csv.Error) as exc:
        return jsonify({"error": f"Could not read the latest collected fingerprint: {exc}"}), 500
    if original is None:
        return jsonify({"error": "No fingerprint has been collected yet. Collect a fingerprint before applying protection."}), 404

    try:
        protected, policies, changed = protect_signals(original, profile)
        cohort, cohort_info = _read_cohort()
        sigs_before = _signatures(cohort)
        sigs_after = _signatures(cohort, profile)
        before_metrics, after_metrics = _metrics(sigs_before), _metrics(sigs_after)
        # Anonymity set: how many cohort records are indistinguishable from this one (counting itself).
        k_before = max(1, Counter(sigs_before)[_signature(original)])
        k_after = max(1, Counter(sigs_after)[_signature(protected)])
        n = max(1, len(cohort))
        anonymity = {"cohort_records": len(cohort), "before": k_before, "after": k_after,
                     "before_percent": round(k_before / n * 100, 2), "after_percent": round(k_after / n * 100, 2)}
        feature_ablation = _feature_ablation_comparison(cohort, profile)

        metadata_keys = {"timestamp", "record_id", "request_id", "origin", "browser_id", "session_id"}
        signal_keys = sorted((set(original) | set(protected)) - metadata_keys)
        selected_targets = set().union(*(POLICY_FIELDS[name] for name in PROFILES[profile]["policies"]))
        statuses = {}
        for key in signal_keys:
            if original.get(key) != protected.get(key):
                statuses[key] = "modified" if protected.get(key) is not None else "restricted"
            elif key in selected_targets and original.get(key) in (None, ""):
                statuses[key] = "unsupported"
            else:
                statuses[key] = "unchanged"
        record_id = str(uuid.uuid4())
        protection_record = {
            "protection_record_id": record_id,
            "original_record_id": original.get("record_id"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "profile": profile,
            "levels": PROFILES[profile]["levels"],
            "original": original,
            "protected_representation": protected,
            "policies_applied": policies,
            "signal_status": statuses,
            "summary": {
                "signals_examined": len(signal_keys),
                "signals_modified": sum(v == "modified" for v in statuses.values()),
                "signals_restricted": sum(v == "restricted" for v in statuses.values()),
                "signals_unchanged": sum(v == "unchanged" for v in statuses.values()),
                "signals_unsupported": sum(v == "unsupported" for v in statuses.values()),
            },
            "cohort": cohort_info,
            "cohort_metrics_before": before_metrics,
            "cohort_metrics_after_same_policy": after_metrics,
            "anonymity_set": anonymity,
            "feature_ablation_comparison": feature_ablation,
            "metrics_note": "Dataset-level exact-row metrics describe the reference dataset plus the records collected on this server. They do not establish protection against a website or real-world tracker.",
            "browser_level_protection": False,
        }
        path = data_dir() / "whoops_protection_records.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(protection_record, ensure_ascii=False, default=str) + "\n")
    except (OSError, csv.Error, ValueError, TypeError) as exc:
        return jsonify({"error": f"Protection could not be completed or saved: {exc}"}), 500

    return jsonify({
        "record_id": record_id,
        "original_record_id": original.get("record_id"),
        "timestamp": protection_record["timestamp"],
        "profile": profile,
        "levels": PROFILES[profile]["levels"],
        "original": original,
        "protected": protected,
        "policies_applied": policies,
        "signal_status": statuses,
        "summary": protection_record["summary"],
        "cohort": cohort_info,
        "metrics_before": before_metrics,
        "metrics_after": after_metrics,
        "anonymity_set": anonymity,
        "feature_ablation": feature_ablation,
        "metrics_note": protection_record["metrics_note"],
        "notice": "This is a transformed research representation. It does not change browser APIs or protect unrelated websites.",
    })


@protection_bp.get("/report")
def report():
    path = data_dir() / "whoops_protection_records.jsonl"
    rows = []
    if path.exists():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except OSError as exc:
            return jsonify({"error": f"Could not read protection records: {exc}"}), 500
    return jsonify({"count": len(rows), "records": rows[-100:]})


def register_protection(app):
    if "protection" not in app.blueprints:
        app.register_blueprint(protection_bp)
