#!/usr/bin/env python3
"""
Site - Alert Listener (Direct Pipeline)
Listens on port 5050 for Agent DVR motion alert URL actions.

Flow: Agent DVR motion → GET /alert?oid={ID}&name={NAME}
   → Layer 0: local OpenCV motion score (free) — discard static scenes
   → Layer 1: Haiku triage (~$0.0006) — empty / normal / needs_review
   → Layer 2: sequence frames → Sonnet behavioral analysis
       - 7am–7pm: t0, T+8s, T+16s (3 frames)
       - 7pm–7am suspected motion: t0, T+4s, T+8s, T+12s, T+16s (5 frames)
       - zone map + time phase + normality rules + baseline metrics
       - estate-sale-native taxonomy
   → Route by classification + confidence
   → Telegram only for actionable events

Normality-rule induction:
   GET /baseline?oid={ID}&name={NAME}
   → 16 frames over 5 min → Claude derives rules + zone map + traffic pattern
   → ALSO computes structured baseline metrics (dwell ranges, crowd bands)
   → stored in normality_rules.json + baseline_metrics.json

Telegram commands (plain text):
   false alarm {cam}   → file uncertain frame as normal
   flag {cam}          → file uncertain frame as confirmed anomaly
   watchlist {cam}     → file for watchlist monitoring
   staff expected {cam}→ mark as known staff activity, suppress similar
   good catch {cam}    → confirm anomaly + positive reinforcement
   /summary            → post-sale report
   /insight {cam}      → camera-specific operational summary
   same location       → acknowledged, no zone map change

Event taxonomy (estate-sale-native):
   normal_browsing | extended_linger_high_value | repeated_return_same_zone
   checkout_queue_normal | setup_staff_activity | teardown_inventory_movement
   staff_boundary_crossing | concealment_like_motion | item_to_exit_path
   rapid_exit_after_interaction | customer_conflict | slip_trip_fall
   camera_obstruction | operational_insight
"""

from sentry_vision_auth import anthropic_key as _anthropic_key
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import urllib.request
import json
import base64
import logging
import os
import sys
import time
import shutil
import threading
import re
import io
import numpy as np
import cv2
from datetime import datetime
from logging.handlers import RotatingFileHandler

PORT             = 5050
AGENTDVR_URL     = "http://localhost:8090"
TELEGRAM_TOKEN   = "REBUILD_TELEGRAM_TOKEN_1_END"
TELEGRAM_CHAT_ID = "REBUILD_TELEGRAM_CHAT_ID_2_END"
LOG_FILE         = "/tmp/argus_listener.log"

OPENCLAW_WEBHOOK = "http://127.0.0.1:18789/hooks/agent"
OPENCLAW_TOKEN   = "REBUILD_OPENCLAW_TOKEN_3_END"

WORKSPACE        = "/home/bmess-ii/.openclaw/workspace"
REF_LIBRARY      = os.path.join(WORKSPACE, "reference_library")
NORMALITY_RULES  = os.path.join(REF_LIBRARY, "normality_rules.json")
BASELINE_METRICS = os.path.join(REF_LIBRARY, "baseline_metrics.json")
KNOWLEDGE_LIB    = os.path.join(REF_LIBRARY, "knowledge_library.json")
LAST_ALERTS_FILE = os.path.join(REF_LIBRARY, "last_alerts.json")   # shared state for learning loop
LEARNING_LOG     = os.path.join(REF_LIBRARY, "learning_log.jsonl")  # permanent record of every correction

# Confidence tiers — controls Telegram delivery mode
# critical: immediate + sound | high: standard | medium: silent | low: log only
CONF_CRITICAL = 0.90
CONF_HIGH     = 0.75
CONF_MEDIUM   = 0.60

# Image resize for API calls — 640x480 = ~410 tokens vs ~1600 at full res (75% savings)
RESIZE_W = 640
RESIZE_H = 480

MIN_INTERVAL        = 60    # seconds between alerts per camera
MAX_ALERT_AGE_S     = 120   # drop stale alerts on reconnect
FRAME_INTERVAL      = 8     # seconds between sequence frames (7am–7pm)
FRAME_COUNT         = 3     # total frames per alert sequence (7am–7pm: 0-8-16)
NIGHT_FRAME_INTERVAL = 4    # 7pm–7am suspected motion (0-4-8-12-16)
NIGHT_FRAME_COUNT    = 5    # Operator 2026-10-05: double night-watch sampling over 16s
BASELINE_FRAMES     = 16    # frames over ~5 minutes for normality induction
MOTION_THRESHOLD    = 0.005 # fraction of frame that must show motion to pass Layer 0

# 24h A/B test started 2026-09-19 19:51 EDT (Operator): vision before Telegram photo.
# True  = photo only if triage is person/unclear (suppress no_person pages)
# False = photo-first (legacy). Revert after 2026-09-20 19:51 review.
VISION_FIRST_TEST = True
VISION_FIRST_STATS = "/tmp/sentry_vision_first_test.json"

MODEL_TRIAGE  = "claude-haiku-5-5"
MODEL_ANALYZE = "claude-sonnet-5-5"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"

_last_alert       = {}
_lock             = threading.Lock()
_normality_rules  = {}   # {oid: str} — text rules
_baseline_metrics = {}   # {oid: dict} — structured metrics
_last_uncertain   = {}   # {oid: filepath} — most recent uncertain frame per camera
_watchlist        = {}   # {oid: [patterns]} — operator-flagged watch patterns
_session_corrections = []  # within-session dismissed alert descriptions (in-context learning)
_session_confirms    = []  # within-session confirmed anomaly descriptions
_dismiss_count       = 0   # track dismissal-to-confirm ratio
_confirm_count       = 0

# Shared alert state — written to disk so Argus main session can read + trigger /learn
# Format: {oid: {ts, event_type, frame_path, description, confidence, zone}}
_recent_alerts = {}   # in-memory mirror of last_alerts.json


def load_recent_alerts():
    global _recent_alerts
    if os.path.exists(LAST_ALERTS_FILE):
        try:
            with open(LAST_ALERTS_FILE) as f:
                _recent_alerts = json.load(f)
        except Exception:
            _recent_alerts = {}


def save_recent_alerts():
    try:
        with open(LAST_ALERTS_FILE, "w") as f:
            json.dump(_recent_alerts, f, indent=2)
    except Exception as e:
        logging.warning(f"[State] Could not save last_alerts: {e}")


def record_alert_state(oid, event_type, frame_path, description, confidence, zone, ts):
    """Write alert metadata to shared state so Argus main session can reference it."""
    _recent_alerts[str(oid)] = {
        "ts":          ts,
        "event_type":  event_type,
        "frame_path":  frame_path,
        "description": description,
        "confidence":  confidence,
        "zone":        zone,
        "learned":     False,
    }
    save_recent_alerts()


def process_learning(oid, human_description, was_correct, source="operator"):
    """
    Core learning function. Called when a human explains what was actually in a frame.
    - was_correct=True: alert was right → strengthen confirmed_anomalies
    - was_correct=False: alert was wrong → add explanation to session corrections + field guide
    Always logs to learning_log.jsonl regardless of outcome.
    """
    global _dismiss_count, _confirm_count

    alert = _recent_alerts.get(str(oid), {})
    frame_path = alert.get("frame_path", "")
    event_type = alert.get("event_type", "unknown")
    original_desc = alert.get("description", "")
    ts = alert.get("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    # Log every interaction permanently
    log_entry = {
        "ts":               ts,
        "learned_at":       datetime.now().isoformat(),
        "camera":           str(oid),
        "event_type":       event_type,
        "original_description": original_desc,
        "human_description": human_description,
        "was_correct":      was_correct,
        "source":           source,
        "frame_path":       frame_path,
    }
    try:
        with open(LEARNING_LOG, "a") as f:
            f.write(json.dumps(log_entry) + "\n")
    except Exception as e:
        logging.warning(f"[Learn] Log write failed: {e}")

    if was_correct:
        # Confirmed correct — file to confirmed_anomalies if frame exists
        _confirm_count += 1
        _session_confirms.append(f"{event_type}: {human_description}")
        if frame_path and os.path.exists(frame_path):
            save_reference_frame(oid, "confirmed_anomalies", open(frame_path, "rb").read(),
                                 label=f"confirmed_{event_type}")
        logging.info(f"[Learn] Cam {oid} confirmed correct: {human_description}")

    else:
        # Wrong — this is the gold: human explanation of what it actually was
        _dismiss_count += 1
        correction = f"Camera {oid} — what looked like '{event_type}' was actually: {human_description}"
        _session_corrections.append(correction)

        # File frame to normal_baseline with rich label
        if frame_path and os.path.exists(frame_path):
            safe_label = re.sub(r'[^a-z0-9_]', '_', human_description.lower()[:40])
            save_reference_frame(oid, "normal_baseline", open(frame_path, "rb").read(),
                                 label=f"actually_{safe_label}")

        # Add to field guide under correct category
        _add_to_field_guide(oid, event_type, human_description, frame_path)

        # After 5 dismissals trigger rule synthesis
        if _dismiss_count % 5 == 0:
            threading.Thread(target=synthesize_corrections, daemon=True).start()

        logging.info(f"[Learn] Cam {oid} correction: '{event_type}' was actually '{human_description}'")

    # Mark as learned in shared state
    if str(oid) in _recent_alerts:
        _recent_alerts[str(oid)]["learned"] = True
        _recent_alerts[str(oid)]["human_description"] = human_description
        _recent_alerts[str(oid)]["was_correct"] = was_correct
        save_recent_alerts()

    return log_entry


def _add_to_field_guide(oid, misclassified_as, actual_description, frame_path):
    """
    Add a learning event to the field guide.
    Maps the human description to the nearest field guide category and appends a note.
    """
    # Simple keyword mapping to field guide categories
    desc_lower = actual_description.lower()
    if any(w in desc_lower for w in ["staff", "kelli", "anne", "worker", "employee", "setup", "teardown", "packing"]):
        category = "staff"
    elif any(w in desc_lower for w in ["checkout", "register", "paying", "transaction"]):
        category = "checkout"
    elif any(w in desc_lower for w in ["browse", "shopping", "looking", "customer", "buying"]):
        category = "customer_browse"
    elif any(w in desc_lower for w in ["door", "entry", "arriving", "leaving", "exit"]):
        category = "door_open_rush"
    else:
        category = "customer_browse"  # default — general floor activity

    # Copy frame to field guide frames if it exists
    if frame_path and os.path.exists(frame_path):
        dest_dir = os.path.join(WORKSPACE, "field_guide", "frames", category)
        os.makedirs(dest_dir, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = re.sub(r'[^a-z0-9_]', '_', actual_description.lower()[:30])
        dest = os.path.join(dest_dir, f"cam{oid}_{ts}_learned_{safe}.jpg")
        try:
            shutil.copy2(frame_path, dest)
            logging.info(f"[Learn] Frame added to field_guide/frames/{category}/")
        except Exception as e:
            logging.warning(f"[Learn] Field guide copy failed: {e}")

    # Append learning note to FIELD_GUIDE.md
    note_path = os.path.join(WORKSPACE, "field_guide", "FIELD_GUIDE.md")
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    note = (
        f"\n### 🧠 Learned Event — {ts_str}\n"
        f"- **Camera {oid}** flagged as: `{misclassified_as}`\n"
        f"- **Actually was:** {actual_description}\n"
        f"- **Filed under:** `{category}`\n"
        f"- **Lesson:** When Argus sees `{misclassified_as}` on cam {oid}, "
        f"consider '{actual_description}' as a normal explanation.\n"
    )
    try:
        with open(note_path, "a") as f:
            f.write(note)
        logging.info(f"[Learn] Field guide updated with learned event")
    except Exception as e:
        logging.warning(f"[Learn] Field guide write failed: {e}")

# ---------------------------------------------------------------------------
# ESTATE-SALE-NATIVE EVENT TAXONOMY
# ---------------------------------------------------------------------------
ESTATE_TAXONOMY = {
    # Normal — suppress, log only
    "normal_browsing":              "normal",
    "checkout_queue_normal":        "normal",
    "setup_staff_activity":         "normal",
    "teardown_inventory_movement":  "normal",

    # Watch — uncertain, flag for review
    "extended_linger_high_value":   "watch",
    "repeated_return_same_zone":    "watch",
    "staff_boundary_crossing":      "watch",

    # Alert — send to Telegram
    "concealment_like_motion":      "alert",
    "item_to_exit_path":            "alert",
    "rapid_exit_after_interaction": "alert",
    "customer_conflict":            "alert",
    "slip_trip_fall":               "alert",
    "camera_obstruction":           "alert",

    # Operational — send to Telegram (not theft, but needs attention)
    "operational_insight":          "operational",
}

# ---------------------------------------------------------------------------
# ZONE MAP — redefine at each new location
# ---------------------------------------------------------------------------
ZONE_MAP = {
    "1": {
        "description": "Primary viewing room — general browsing tables, furniture display",
        "zones": ["entry/exit doorway (left frame)", "general browsing tables (center)", "wall display shelving (right)"],
        "high_value": False,
    },
    "2": {
        "description": "Checkout and jewelry area — high-value items, transaction zone",
        "zones": ["jewelry display case (center-left)", "checkout table (center-right)", "staff workspace (far right)"],
        "high_value": True,
    },
    "3": {
        "description": "Secondary room — additional inventory, lower foot traffic",
        "zones": ["entry from main room (left)", "browsing tables (center)", "back wall display (far)"],
        "high_value": False,
    },
    "4": {
        "description": "Entry/exterior coverage — front door, arrival, crowd monitoring",
        "zones": ["exterior approach (far)", "front door threshold (center)", "interior entry queue (near)"],
        "high_value": False,
    },
}
DEFAULT_ZONE = {"description": "Unknown zone", "zones": ["general area"], "high_value": False}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
_rot = RotatingFileHandler(LOG_FILE, maxBytes=5*1024*1024, backupCount=3)
_rot.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
_con = logging.StreamHandler(sys.stdout)
_con.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[_rot, _con])


# ---------------------------------------------------------------------------
# Reference library helpers
# ---------------------------------------------------------------------------

def ref_dir(oid, subdir):
    path = os.path.join(REF_LIBRARY, f"camera_{oid}", subdir)
    os.makedirs(path, exist_ok=True)
    return path


_knowledge_lib = {}   # {tier: {category: [rules]}} — universal + venue-type rules


def load_normality_rules():
    global _normality_rules, _baseline_metrics, _knowledge_lib
    for path, store in [(NORMALITY_RULES, "_normality_rules"), (BASELINE_METRICS, "_baseline_metrics"), (KNOWLEDGE_LIB, "_knowledge_lib")]:
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                if store == "_normality_rules":
                    _normality_rules = data
                elif store == "_baseline_metrics":
                    _baseline_metrics = data
                else:
                    _knowledge_lib = data
                logging.info(f"[Init] Loaded {os.path.basename(path)}")
            except Exception as e:
                logging.warning(f"[Init] Could not load {path}: {e}")


def save_normality_rules():
    os.makedirs(REF_LIBRARY, exist_ok=True)
    with open(NORMALITY_RULES, "w") as f:
        json.dump(_normality_rules, f, indent=2)


def save_baseline_metrics():
    os.makedirs(REF_LIBRARY, exist_ok=True)
    with open(BASELINE_METRICS, "w") as f:
        json.dump(_baseline_metrics, f, indent=2)


def save_reference_frame(oid, subdir, image_bytes, label=""):
    d = ref_dir(oid, subdir)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"cam{oid}_{ts}{'_' + label if label else ''}.jpg"
    path = os.path.join(d, fname)
    with open(path, "wb") as f:
        f.write(image_bytes)
    return path


# ---------------------------------------------------------------------------
# LAYER 0 — Local OpenCV motion score (free, ~2ms)
# ---------------------------------------------------------------------------

def compute_motion_score(image_bytes):
    """
    Decode JPEG, compute motion magnitude via frame difference from a stored
    background. Returns fraction of pixels showing significant motion (0.0-1.0).
    Uses a simple Laplacian variance approach as single-frame sharpness/motion proxy
    when no prior frame exists.
    """
    try:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return 1.0  # can't decode — let it through
        # Resize to 320x240 for speed
        small = cv2.resize(img, (320, 240))
        # Laplacian variance as proxy for activity level
        lap = cv2.Laplacian(small, cv2.CV_64F).var()
        # High variance = busy frame. Low = static/empty.
        # Threshold tuned for typical security cam JPEG
        return min(lap / 500.0, 1.0)
    except Exception:
        return 1.0  # on error, let through


def motion_filter(image_bytes):
    """Returns True if frame should be processed, False if too static to bother."""
    score = compute_motion_score(image_bytes)
    return score >= MOTION_THRESHOLD


# ---------------------------------------------------------------------------
# Core helpers
# ---------------------------------------------------------------------------

def grab_snapshot(oid):
    url = f"{AGENTDVR_URL}/grab.jpg?oid={oid}&ot=2"
    with urllib.request.urlopen(url, timeout=5) as resp:
        data = resp.read()
    if len(data) < 1000:
        raise ValueError(f"Snapshot too small ({len(data)} bytes)")
    return data




def _to_anthropic_content(content):
    """Convert OpenAI-style image_url/text blocks to Anthropic Messages blocks."""
    if isinstance(content, str):
        return content
    out = []
    for blk in content:
        if blk.get("type") == "image_url":
            url = blk["image_url"]["url"]
            head, _, b64 = url.partition(",")
            mt = head.split(";")[0].replace("data:", "") or "image/jpeg"
            out.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
        else:
            out.append(blk)
    return out


def model_request(model, content, max_tokens=300):
    """Call the Anthropic Messages API with multimodal content."""
    payload = json.dumps({
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": _to_anthropic_content(content)}],
    }).encode("utf-8")
    req = urllib.request.Request(
        ANTHROPIC_BASE_URL + "/v1/messages",
        data=payload,
        headers={
            "x-api-key": _anthropic_key(),
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        method="POST",
    )
    timeout = 25 if model == MODEL_TRIAGE else 60
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    try:
        return "".join(b.get("text", "") for b in result["content"] if b.get("type") == "text").strip()
    except Exception:
        raise ValueError("Unexpected model response: %s" % str(result)[:300])


def claude_request(model, content, max_tokens=300):
    # Back-compat alias used throughout this file
    return model_request(model, content, max_tokens=max_tokens)


def resize_image(image_bytes, width=RESIZE_W, height=RESIZE_H):
    """Resize JPEG to 640x480 before sending to the model."""
    try:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return image_bytes
        resized = cv2.resize(img, (width, height), interpolation=cv2.INTER_AREA)
        _, buf = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes()
    except Exception:
        return image_bytes


def img_block(image_bytes, resize=True):
    """Build OpenAI/Anthropic vision image content block."""
    data = resize_image(image_bytes) if resize else image_bytes
    b64 = base64.standard_b64encode(data).decode("utf-8")
    return {
        "type": "image_url",
        "image_url": {
            "url": "data:image/jpeg;base64," + b64
        }
    }



# ---------------------------------------------------------------------------
# LAYER 1 — Haiku triage
# ---------------------------------------------------------------------------

def triage_frame(image_bytes, cam_name):
    """Cheap first pass: person / no_person / unclear."""
    content = [
        img_block(image_bytes),
        {"type": "text", "text": (
            f"Security camera still from {cam_name}.\n"
            "Is a person (whole or partial body) visible in this frame?\n"
            "Reply with EXACTLY one word:\n"
            "  person     — a human is visible\n"
            "  no_person  — no human, only empty room/lights/objects\n"
            "  unclear    — too dark, blurry, or unsure\n"
            "One word only."
        )}
    ]
    result = claude_request(MODEL_TRIAGE, content, max_tokens=10)
    word = (result.strip().lower().replace("-", "_").split() or ["unclear"])[0]
    aliases = {
        "empty": "no_person",
        "no": "no_person",
        "none": "no_person",
        "normal_activity": "person",
        "needs_review": "unclear",
        "yes": "person",
        "human": "person",
        "people": "person",
    }
    word = aliases.get(word, word)
    return word if word in ("person", "no_person", "unclear") else "unclear"


# ---------------------------------------------------------------------------
# LAYER 2 — Normality-rule induction (/baseline)
# ---------------------------------------------------------------------------

def run_baseline(oid, cam_name):
    """
    Capture 16 frames over ~5 minutes.
    Claude outputs: normality rules + zone map + traffic pattern.
    We also compute structured baseline metrics from the frames.
    """
    logging.info(f"[Baseline] Starting for cam {oid} ({cam_name})")
    zone = ZONE_MAP.get(str(oid), DEFAULT_ZONE)

    intervals = [10] * 3 + [20] * 12
    frames = []
    motion_scores = []

    for i in range(BASELINE_FRAMES):
        try:
            img = grab_snapshot(oid)
            frames.append(img)
            score = compute_motion_score(img)
            motion_scores.append(score)
            save_reference_frame(oid, "normal_baseline", img, label=f"baseline_{i+1:02d}")
            logging.info(f"  Frame {i+1}/{BASELINE_FRAMES} — motion score: {score:.3f}")
        except Exception as e:
            logging.warning(f"  Frame {i+1} failed: {e}")
        if i < BASELINE_FRAMES - 1:
            time.sleep(intervals[i] if i < len(intervals) else 20)

    if not frames:
        logging.error("[Baseline] No frames captured")
        return None

    # --- Structured baseline metrics ---
    if motion_scores:
        metrics = {
            "camera": str(oid),
            "cam_name": cam_name,
            "captured_at": datetime.now().isoformat(),
            "frame_count": len(frames),
            "motion": {
                "mean": round(float(np.mean(motion_scores)), 4),
                "max":  round(float(np.max(motion_scores)), 4),
                "min":  round(float(np.min(motion_scores)), 4),
                "std":  round(float(np.std(motion_scores)), 4),
                "active_fraction": round(float(np.mean([s > 0.1 for s in motion_scores])), 3),
            },
            "crowd_bands": {
                "low":    round(float(np.mean([s < 0.05 for s in motion_scores])), 3),
                "medium": round(float(np.mean([0.05 <= s < 0.3 for s in motion_scores])), 3),
                "high":   round(float(np.mean([s >= 0.3 for s in motion_scores])), 3),
            },
            "phase": get_time_phase(),
        }
        _baseline_metrics[str(oid)] = metrics
        save_baseline_metrics()
        logging.info(f"[Baseline] Metrics: {metrics['motion']}")

    # --- Claude text rules ---
    content = []
    for i, img in enumerate(frames):
        content.append({"type": "text", "text": f"Baseline frame {i+1} (motion score: {motion_scores[i]:.3f}):"})
        content.append(img_block(img))

    content.append({"type": "text", "text": (
        f"Camera: {cam_name}\n"
        f"Zone: {zone['description']}\n"
        f"Known zones in frame: {', '.join(zone['zones'])}\n\n"
        "These 16 frames were captured over the first ~5 minutes of an estate sale — "
        "they represent NORMAL baseline activity for this camera.\n\n"
        "Please provide:\n\n"
        "NORMALITY RULES (4-6 numbered rules):\n"
        "What does normal look like here? People count, positions, movement, item interactions. "
        "Be specific to what you actually see.\n\n"
        "ZONE MAP:\n"
        "Describe where key zones are visible — e.g. 'high-value display: center-left', "
        "'checkout: right edge', 'entry: top-left'. Use left/center/right, near/far, top/bottom.\n\n"
        "TRAFFIC PATTERN:\n"
        "Where does most movement occur? Where do people enter, linger, exit? "
        "e.g. 'Most traffic flows through center aisle. Jewelry zone sees brief stops. "
        "Entry is transitional — people pass through, don't linger.'\n\n"
        "DWELL NORMS:\n"
        "Estimate typical dwell time ranges per zone. "
        "e.g. 'General browse: 10-30s. Jewelry display: 30-90s. Checkout: 1-3 min.'\n\n"
        "Format exactly as:\n"
        "NORMALITY RULES:\n1. ...\n\nZONE MAP:\n...\n\nTRAFFIC PATTERN:\n...\n\nDWELL NORMS:\n..."
    )})

    rules = claude_request(MODEL_ANALYZE, content, max_tokens=600)
    _normality_rules[str(oid)] = rules
    save_normality_rules()

    logging.info(f"[Baseline] Rules captured for cam {oid}")

    metrics_summary = ""
    if motion_scores:
        m = _baseline_metrics[str(oid)]
        metrics_summary = (
            f"\n\n📊 Baseline metrics:\n"
            f"  Motion mean: {m['motion']['mean']:.3f} | Active: {m['motion']['active_fraction']:.0%}\n"
            f"  Crowd bands — Low: {m['crowd_bands']['low']:.0%} | Med: {m['crowd_bands']['medium']:.0%} | High: {m['crowd_bands']['high']:.0%}"
        )

    send_telegram_message(
        f"✅ Baseline captured — Camera {oid} ({cam_name})\n\n"
        f"{rules}"
        f"{metrics_summary}\n\n"
        f"Argus is calibrated for this location. Deviations will be flagged."
    )
    return rules


# ---------------------------------------------------------------------------
# LAYER 3 — Sonnet behavioral analysis (estate-sale-native taxonomy)
# ---------------------------------------------------------------------------

def get_time_phase():
    hour = datetime.now().hour
    if hour < 8:   return "setup"
    elif hour < 10: return "door_open_rush"
    elif hour < 14: return "midday"
    elif hour < 17: return "afternoon"
    else:           return "end_of_day"


def is_night_watch(now=None):
    """7 PM–7 AM America/New_York, matching the listener cron window."""
    now = now or datetime.now()
    return now.hour >= 19 or now.hour < 7


def sequence_timing(now=None):
    """Return (interval_s, frame_count) for suspected-motion follow-up."""
    if is_night_watch(now):
        return NIGHT_FRAME_INTERVAL, NIGHT_FRAME_COUNT
    return FRAME_INTERVAL, FRAME_COUNT


def build_analysis_prompt(cam_name, oid, frames, frame_interval=None):
    zone = ZONE_MAP.get(str(oid), DEFAULT_ZONE)
    zone_desc = zone["description"]
    zone_list = "\n".join(f"    - {z}" for z in zone["zones"])
    hv_note = "⚠️ HIGH-VALUE ZONE — elevated attention on item interactions." if zone["high_value"] else ""
    time_labels = " → ".join(f"Frame {i+1} ({t})" for i, (t, _) in enumerate(frames))
    phase = get_time_phase()

    phase_context = {
        "setup":          "Pre-sale setup — staff only expected. Any unknown person is an anomaly.",
        "door_open_rush": "Door-open rush — first 10-15 min. Fast movement and crowding is NORMAL. Watch for concealment under cover of chaos.",
        "midday":         "Midday lull — slow browsing, long dwell is NORMAL. Flag repeated returns to high-value zone.",
        "afternoon":      "Moderate traffic. Watch for distraction tactics and repeated display visits.",
        "end_of_day":     "End of day — staff distracted with markdowns. Second-highest theft risk. Watch for lingering after closing.",
    }.get(phase, "Unknown phase.")

    rules_section = ""
    rules = _normality_rules.get(str(oid))
    if rules:
        rules_section = f"\nNORMALITY BASELINE (learned at event start):\n{rules}\n"

    metrics_section = ""
    metrics = _baseline_metrics.get(str(oid))
    if metrics:
        m = metrics["motion"]
        c = metrics["crowd_bands"]
        metrics_section = (
            f"\nBASELINE METRICS (this camera, {metrics['phase']} phase):\n"
            f"  Normal motion mean: {m['mean']:.3f} | Active fraction: {m['active_fraction']:.0%}\n"
            f"  Normal crowd bands — Low: {c['low']:.0%} | Med: {c['medium']:.0%} | High: {c['high']:.0%}\n"
        )

    # Knowledge library — universal + venue-type rules
    knowledge_section = ""
    universal = _knowledge_lib.get("universal", {})
    venue_type = _knowledge_lib.get("venue_type", {}).get(_knowledge_lib.get("current_venue_type", "indoor_residential"), {})
    kb_rules = []
    if universal.get("normal_behaviors"):
        kb_rules.append("UNIVERSAL NORMAL BEHAVIORS:\n" + "\n".join(f"  • {r}" for r in universal["normal_behaviors"]))
    if universal.get("theft_patterns"):
        kb_rules.append("UNIVERSAL THEFT PATTERNS:\n" + "\n".join(f"  • {r}" for r in universal["theft_patterns"]))
    if venue_type.get("rules"):
        kb_rules.append(f"VENUE-TYPE RULES ({_knowledge_lib.get('current_venue_type','indoor_residential')}):\n" + "\n".join(f"  • {r}" for r in venue_type["rules"]))
    if kb_rules:
        knowledge_section = "\n" + "\n".join(kb_rules) + "\n"

    # Within-session corrections (in-context learning)
    corrections_section = ""
    if _session_corrections:
        recent = _session_corrections[-10:]  # cap at 10 to control tokens
        corrections_section = (
            "\nRECENT OPERATOR CORRECTIONS (confirmed normal at this sale):\n"
            + "\n".join(f"  • {c}" for c in recent) + "\n"
        )

    taxonomy_list = "\n".join(f'  "{k}"' for k in ESTATE_TAXONOMY.keys())

    return f"""You are Argus — physical security agent for a Site Estate Sale.

CAMERA: {cam_name}
ZONE: {zone_desc}
{hv_note}
ZONES IN FRAME:
{zone_list}

TIME PHASE: {phase.upper()} — {phase_context}
{rules_section}{metrics_section}{knowledge_section}{corrections_section}
Reviewing {len(frames)} frames: {time_labels} ({(frame_interval if frame_interval is not None else FRAME_INTERVAL)}s apart). Reason across sequence — not individually.

RED FLAGS TO WATCH FOR:
  • concealment: item slipped into bag/pocket/clothing
  • loitering >30s near high-value without staff
  • price-tag switching or removal
  • distraction tactic: one person engages staff while partner lingers
  • item picked up → moved toward exit, no checkout path
  • repeated return to same zone (3+ times)
  • rapid exit immediately after item interaction
  • unauthorized entry to staff-only area
  • camera obstruction (person blocking lens)
  • falls, arguments, medical issues

MULTI-SIGNAL RULE: Do NOT classify as alert-level without 2+ risk indicators.
Always check for normal explanations first.

Respond ONLY with valid JSON using this estate-sale-native taxonomy:
{{
  "camera": "{cam_name}",
  "zone": "<zone from list>",
  "time_context": "{phase}",
  "scene": "<1 sentence — what exists in the sequence>",
  "behavior_summary": "<1-2 sentences — what is happening over time>",
  "event_type": "<choose exactly one: {' | '.join(ESTATE_TAXONOMY.keys())}>",
  "key_observations": ["<obs1>", "<obs2>"],
  "risk_indicators": ["<list any risk signals observed>"],
  "protective_indicators": ["<list any normal explanations>"],
  "confidence": <0.0-1.0>,
  "reasoning": "<1-2 sentences why this classification>"
}}"""


def analyze_sequence(frames, cam_name, oid, frame_interval=None):
    content = []
    for i, (ts, img_bytes) in enumerate(frames):
        content.append({"type": "text", "text": f"Frame {i+1} ({ts}):"})
        content.append(img_block(img_bytes))
    content.append({"type": "text", "text": build_analysis_prompt(cam_name, oid, frames, frame_interval=frame_interval)})
    raw = claude_request(MODEL_ANALYZE, content, max_tokens=1200)
    return _parse_model_json(raw)


def _parse_model_json(raw):
    """Parse the model's JSON reply, tolerating code fences, prose around it, and trailing commas."""
    import re as _re
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    a, b = raw.find("{"), raw.rfind("}")
    if a != -1 and b > a:
        raw = raw[a:b + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        fixed = _re.sub(r",\s*([}\]])", r"\1", raw)
        return json.loads(fixed)


# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------

def send_telegram_message(text):
    payload = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if not result.get("ok"):
        raise ValueError(f"Telegram error: {result}")


def send_telegram_photo(image_bytes, caption, silent=False):
    """
    Send alert photo. silent=True uses disable_notification for medium-confidence events.
    Always sends original (full-res) T0 for the visible photo — resize only for API analysis.
    """
    boundary = "----BmessAlertBoundary"
    silent_field = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="disable_notification"\r\n\r\ntrue\r\n'
        if silent else ""
    )
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
        f"{TELEGRAM_CHAT_ID}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="caption"\r\n\r\n'
        f"{caption}\r\n"
        f"{silent_field}"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="photo"; filename="alert.jpg"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n"
    ).encode("utf-8") + image_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if not result.get("ok"):
        raise ValueError(f"Telegram photo error: {result}")


def format_caption(analysis, ts):
    event_type = analysis.get("event_type", "unknown")
    action = ESTATE_TAXONOMY.get(event_type, "watch")
    emoji = {"alert": "🚨", "watch": "👀", "operational": "⚙️", "normal": "✅"}.get(action, "❓")
    risk = analysis.get("risk_indicators", [])
    risk_str = "\n".join(f"  • {r}" for r in risk) if risk else "  None"
    return (
        f"{emoji} {event_type.replace('_',' ').upper()} — {analysis.get('camera','?')}\n"
        f"🕐 {ts}  |  📍 {analysis.get('zone','?')}\n\n"
        f"{analysis.get('behavior_summary','')}\n\n"
        f"Reasoning: {analysis.get('reasoning','')}\n"
        f"Risk signals:\n{risk_str}\n"
        f"Confidence: {analysis.get('confidence',0):.0%}"
    )


# ---------------------------------------------------------------------------
# Telegram command parsing
# ---------------------------------------------------------------------------

def handle_telegram_command(text):
    """Parse operator command. Returns reply string or None."""
    t = text.strip().lower()

    m = re.match(r'false\s+alarm\s+(\d+)', t)
    if m:
        return resolve_uncertain(m.group(1), "normal_baseline",
            "✅ Filed as normal. I'll learn from that — won't flag that pattern again.")

    m = re.match(r'flag\s+(\d+)', t)
    if m:
        return resolve_uncertain(m.group(1), "confirmed_anomalies",
            "🚨 Flagged as confirmed anomaly — added to my reference library.")

    m = re.match(r'watchlist\s+(\d+)', t)
    if m:
        oid = m.group(1)
        src = _last_uncertain.get(oid)
        if src:
            save_path = save_reference_frame(oid, "watchlist", open(src,'rb').read() if os.path.exists(src) else b"", label="watchlist")
            _watchlist.setdefault(oid, []).append(os.path.basename(src))
        return f"👁️ Camera {oid} event added to watchlist. I'll keep an eye out for similar patterns."

    m = re.match(r'staff\s+expected\s+(\d+)', t)
    if m:
        oid = m.group(1)
        resolve_uncertain(oid, "normal_baseline", "")
        return f"👷 Noted — staff activity on camera {oid}. Marked as normal."

    m = re.match(r'good\s+catch\s+(\d+)', t)
    if m:
        oid = m.group(1)
        resolve_uncertain(oid, "confirmed_anomalies", "")
        return f"👁️ Confirmed — saved to anomaly library. That pattern is now in my reference for future detection."

    m = re.match(r'/?insight\s+(\d+)', t)
    if m:
        threading.Thread(target=generate_insight, args=(m.group(1),), daemon=True).start()
        return f"📊 Generating camera {m.group(1)} insight..."

    if re.match(r'/?summary', t):
        threading.Thread(target=generate_summary, daemon=True).start()
        return "📋 Generating post-sale summary — give me a moment..."

    if "same location" in t:
        return "👁️ Confirmed — same location. Carrying on with existing zone map and normality rules."

    return None


def resolve_uncertain(oid, dest_subdir, confirm_msg):
    global _dismiss_count, _confirm_count
    src = _last_uncertain.get(str(oid))
    if not src or not os.path.exists(src):
        return f"No pending uncertain frame for camera {oid}."
    dest = ref_dir(oid, dest_subdir)
    shutil.move(src, os.path.join(dest, os.path.basename(src)))
    _last_uncertain.pop(str(oid), None)
    logging.info(f"[Command] Cam {oid} → {dest_subdir}")

    # Track for in-context learning
    label = os.path.basename(src)
    if dest_subdir == "normal_baseline":
        _dismiss_count += 1
        _session_corrections.append(f"{label} (camera {oid})")
        # After 5 dismissals, trigger rule synthesis
        if _dismiss_count % 5 == 0:
            threading.Thread(target=synthesize_corrections, daemon=True).start()
    elif dest_subdir == "confirmed_anomalies":
        _confirm_count += 1
        _session_confirms.append(f"{label} (camera {oid})")

    return confirm_msg


def synthesize_corrections():
    """After 5+ dismissals, ask Sonnet to synthesize a refined normality rule."""
    if len(_session_corrections) < 5:
        return
    recent = _session_corrections[-10:]
    content = [{"type": "text", "text": (
        "An operator has dismissed the following security alerts as normal activity:\n"
        + "\n".join(f"  • {c}" for c in recent)
        + "\n\nGenerate 1-2 concise normality rules that capture this pattern. "
        "These will be added to the baseline to reduce false positives. "
        "Format: 'At this sale, [behavior] is normal because [reason].'"
    )}]
    try:
        new_rule = claude_request(MODEL_ANALYZE, content, max_tokens=150)
        # Append to current scene-specific rules
        for oid in _normality_rules:
            _normality_rules[oid] += f"\n\nOPERATOR-REFINED RULE (session):\n{new_rule}"
        save_normality_rules()
        send_telegram_message(f"🧠 Rule refined from operator feedback:\n{new_rule}")
        logging.info(f"[Learning] Rule synthesized: {new_rule}")
    except Exception as e:
        logging.error(f"[Learning] Synthesis failed: {e}")


def generate_insight(oid):
    log_entries = []
    try:
        with open(LOG_FILE) as f:
            for line in f:
                if f"cam {oid}" in line.lower() or f"camera {oid}" in line.lower():
                    log_entries.append(line.strip())
    except Exception:
        pass
    zone = ZONE_MAP.get(str(oid), DEFAULT_ZONE)
    metrics = _baseline_metrics.get(str(oid), {})
    metrics_str = json.dumps(metrics.get("motion", {}), indent=2) if metrics else "No baseline metrics."

    content = [{"type": "text", "text": (
        f"Camera {oid} — {zone['description']}\n"
        f"Baseline metrics: {metrics_str}\n\n"
        f"Recent log ({len(log_entries[-50:])} entries):\n"
        + "\n".join(log_entries[-50:]) + "\n\n"
        "Generate a brief operational insight (3-5 bullets) covering:\n"
        "• Peak activity times\n• Staff coverage gaps\n• Patterns worth noting\n"
        "• Recommendation for next sale\n"
        "Plain language — for non-technical estate sale owners."
    )}]
    try:
        insight = claude_request(MODEL_ANALYZE, content, max_tokens=300)
        send_telegram_message(f"📊 Camera {oid} Insight\n\n{insight}")
    except Exception as e:
        logging.error(f"[Insight] {e}")


def generate_summary():
    ref_counts = {}
    for oid in ["1", "2", "3", "4"]:
        ref_counts[oid] = {
            "anomalies":     len(os.listdir(ref_dir(oid, "confirmed_anomalies"))),
            "false_positive": len(os.listdir(ref_dir(oid, "known_false_positives"))),
            "baseline":      len(os.listdir(ref_dir(oid, "normal_baseline"))),
        }

    alert_lines = []
    try:
        with open(LOG_FILE) as f:
            for line in f:
                if any(k in line for k in ["Alert:", "Result:", "🔇", "✅", "🤔", "event_type"]):
                    alert_lines.append(line.strip())
    except Exception:
        pass

    ref_str = "\n".join(
        f"  Cam {oid}: {v['anomalies']} anomalies | {v['false_positive']} false positives | {v['baseline']} baseline frames"
        for oid, v in ref_counts.items()
    )

    content = [{"type": "text", "text": (
        "You are Argus generating a post-sale report for Site owners.\n\n"
        f"Reference library:\n{ref_str}\n\n"
        f"Alert log ({len(alert_lines[-80:])} entries):\n"
        + "\n".join(alert_lines[-80:]) + "\n\n"
        "Generate a plain-language 1-page summary:\n\n"
        "📊 SALE SUMMARY — alerts fired, most active camera, any confirmed anomalies\n"
        "⏰ PEAK ACTIVITY — busiest windows by camera\n"
        "👥 STAFFING OBSERVATIONS — coverage gaps, recommendations for next sale\n"
        "🔒 SECURITY NOTES — patterns to watch next time\n"
        "💡 ONE THING TO IMPROVE — single most useful change for next weekend\n\n"
        "Audience: non-technical estate sale owners. Plain English, no jargon."
    )}]
    try:
        report = claude_request(MODEL_ANALYZE, content, max_tokens=700)
        ts = datetime.now().strftime("%Y-%m-%d")
        path = os.path.join(WORKSPACE, f"sale_summary_{ts}.txt")
        with open(path, "w") as f:
            f.write(report)
        send_telegram_message(f"📋 Post-Sale Summary — {ts}\n\n{report}")
        logging.info(f"[Summary] Saved to {path}")
    except Exception as e:
        logging.error(f"[Summary] {e}")


# ---------------------------------------------------------------------------
# Main alert handler
# ---------------------------------------------------------------------------

def _vision_first_stat(key):
    """Count vision-first test outcomes for the 24h review."""
    try:
        data = {}
        if os.path.exists(VISION_FIRST_STATS):
            with open(VISION_FIRST_STATS) as f:
                data = json.load(f) or {}
        data[key] = int(data.get(key, 0)) + 1
        data["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data.setdefault("mode", "vision_first")
        data.setdefault("started", data.get("started"))
        tmp = VISION_FIRST_STATS + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, VISION_FIRST_STATS)
    except Exception:
        pass


def handle_alert(oid, cam_name):
    """Motion alert handler.

    VISION_FIRST_TEST: triage before Telegram photo; no_person suppresses the page.
    Photo-first (flag off): photo is guaranteed even if AI fails.
    """
    now = datetime.now()
    ts  = now.strftime("%Y-%m-%d %H:%M:%S")

    # Per-camera temporary mute: /tmp/sentry_mute_cam<oid> holds an epoch expiry.
    try:
        _mf = f"/tmp/sentry_mute_cam{oid}"
        if os.path.exists(_mf):
            _exp = float(open(_mf).read().strip() or 0)
            if now.timestamp() < _exp:
                logging.info(f"Cam {oid} muted until {datetime.fromtimestamp(_exp).strftime('%H:%M:%S')} - alert suppressed")
                return
            os.remove(_mf)
    except Exception as _e:
        logging.warning(f"mute check failed: {_e}")

    with _lock:
        last = _last_alert.get(oid, 0)
        elapsed = (now - datetime.fromtimestamp(last)).total_seconds() if last else MIN_INTERVAL + 1
        if elapsed < MIN_INTERVAL:
            logging.info(f"Cam {oid} rate-limited ({elapsed:.0f}s)")
            return
        _last_alert[oid] = now.timestamp()

    logging.info(f"Alert: cam {oid} " + repr(cam_name))

    try:
        t0_img = grab_snapshot(oid)
    except Exception as e:
        logging.error(f"  Snapshot grab failed: {e}")
        wake_argus(oid, cam_name, ts, image_bytes=None, alert_time=now)
        return

    try:
        if not motion_filter(t0_img):
            logging.info("  Layer 0: static frame discarded")
            return
    except Exception as e:
        logging.warning(f"  Layer 0 failed ({e}); continuing with photo send")

    photo_sent = False
    triage = "unclear"
    try:
        triage = triage_frame(t0_img, cam_name)
        logging.info(f"  Triage: {triage}")
        _vision_first_stat("triage_" + triage)
    except Exception as e:
        logging.warning(f"  Triage failed ({e}); fail-open to photo")
        triage = "unclear"
        _vision_first_stat("triage_failed")

    if VISION_FIRST_TEST and triage == "no_person":
        logging.info("  Vision-first test: no_person — photo suppressed")
        _vision_first_stat("suppressed_no_person")
        return

    try:
        caption = "Motion - %s%s%s%sOID %s" % (cam_name, "%s" % chr(10), ts, "%s" % chr(10), oid)
        send_telegram_photo(t0_img, caption, silent=False)
        photo_sent = True
        logging.info("  Motion photo sent to Telegram")
        _vision_first_stat("photos_sent")
    except Exception as e:
        logging.error(f"  Motion photo send failed: {e}")

    try:
        if triage == "no_person":
            logging.info("  AI follow-up skipped (no person in first frame)")
            return

        logging.info("  Escalating — person/unclear in frame...")
        interval_s, frame_count = sequence_timing()
        logging.info(f"  Sequence: {frame_count} frames, {interval_s}s apart ({'night' if is_night_watch() else 'day'} watch)")
        frames = [(datetime.now().strftime("%H:%M:%S"), t0_img)]
        for i in range(1, frame_count):
            time.sleep(interval_s)
            try:
                frames.append((datetime.now().strftime("%H:%M:%S"), grab_snapshot(oid)))
            except Exception as e:
                logging.warning(f"  Frame {i+1} failed: {e}")

        analysis = analyze_sequence(frames, cam_name, oid, frame_interval=interval_s)
        event_type = analysis.get("event_type", "normal_browsing")
        action = ESTATE_TAXONOMY.get(event_type, "watch")
        conf = analysis.get("confidence", 0)
        logging.info(f"  -> {event_type} ({action}, {conf:.0%}): {analysis.get("reasoning", "")}")

        summary = (analysis.get("behavior_summary") or analysis.get("reasoning") or "").strip()
        if not summary:
            summary = event_type.replace("_", " ")
        desc = (
            f"{cam_name}\n{ts}\n"
            f"Person check: {triage}\n"
            f"{summary}"
        )
        try:
            send_telegram_message(desc)
            logging.info("  AI description sent")
        except Exception as e:
            logging.error(f"  AI description send failed: {e}")

        if action == "alert":
            caption = format_caption(analysis, ts)
            if conf >= CONF_MEDIUM:
                try:
                    send_telegram_photo(frames[0][1], caption, silent=(conf < CONF_HIGH))
                    logging.info(f"  Analysis follow-up sent conf={conf:.0%}")
                except Exception as e:
                    logging.error(f"  Analysis photo failed: {e}")
            frame_path = save_reference_frame(oid, "confirmed_anomalies", frames[0][1], label=event_type)
            record_alert_state(oid, event_type, frame_path, analysis.get("behavior_summary", ""), conf, analysis.get("zone", ""), ts)
            global _confirm_count
            _confirm_count += 1

        elif action == "operational":
            send_telegram_message(
                f"OPERATIONAL {event_type.replace("_", " ").upper()} - {cam_name}" + chr(10) + f"{ts}" + chr(10) + f"{analysis.get("behavior_summary", "")}"
            )

        elif action == "watch" or (0.4 <= conf <= 0.6):
            saved = save_reference_frame(oid, "known_false_positives", frames[0][1], label=f"{event_type}")
            _last_uncertain[str(oid)] = saved
            record_alert_state(oid, event_type, saved, analysis.get("behavior_summary", ""), conf, analysis.get("zone", ""), ts)
            msg = (
                f"Uncertain - {cam_name} at {ts}" + chr(10) +
                f"Event: {event_type.replace("_", " ")} ({conf:.0%})" + chr(10) +
                f"{analysis.get("behavior_summary", "")}" + chr(10) + chr(10) +
                f"Reply: false alarm {oid} | flag {oid} | watchlist {oid} | staff expected {oid}"
            )
            send_telegram_message(msg)
            logging.info("  Watch event - flagged for review")

    except Exception as e:
        logging.error(f"  AI path failed: {e}")
        if not photo_sent:
            wake_argus(oid, cam_name, ts, image_bytes=t0_img, alert_time=now)



def wake_argus(oid, cam_name, ts, image_bytes=None, alert_time=None):
    if alert_time and (datetime.now() - alert_time).total_seconds() > MAX_ALERT_AGE_S:
        logging.info(f"  ⏱️ Fallback dropped — stale")
        return

    snap_path = f"{WORKSPACE}/snap_cam{oid}.jpg"
    if image_bytes is None:
        try:
            image_bytes = grab_snapshot(oid)
        except Exception as e:
            logging.error(f"  Fallback grab failed: {e}")

    if image_bytes:
        try:
            send_telegram_photo(image_bytes, f"🚨 {cam_name}\n{ts}\n\n⏳ Analyzing...")
            with open(snap_path, "wb") as f:
                f.write(image_bytes)
        except Exception as e:
            logging.error(f"  Fallback send failed: {e}")

    try:
        payload = json.dumps({
            "message": (
                f"MOTION ALERT: Camera '{cam_name}' (id={oid}) at {ts}. "
                f"Snapshot at {snap_path}. Analyze with image tool, send follow-up to "
                f"Telegram (chat_id: {TELEGRAM_CHAT_ID}, token in TOOLS.md). Be concise."
            ),
            "name": "MotionAlertFallback", "wakeMode": "now",
            "deliver": True, "channel": "telegram", "to": TELEGRAM_CHAT_ID,
        }).encode("utf-8")
        req = urllib.request.Request(
            OPENCLAW_WEBHOOK, data=payload,
            headers={"Authorization": f"Bearer {OPENCLAW_TOKEN}", "Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            logging.info(f"  ✅ Argus fallback: {json.loads(resp.read()).get('runId','?')}")
    except Exception as e:
        logging.error(f"  ❌ Fallback failed: {e}")


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

class AlertHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/alert":
            oid      = params.get("oid",  ["unknown"])[0]
            cam_name = params.get("name", ["Unknown Camera"])[0]
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
            threading.Thread(target=handle_alert, args=(oid, cam_name), daemon=True).start()

        elif parsed.path == "/baseline":
            oid      = params.get("oid",  ["unknown"])[0]
            cam_name = params.get("name", ["Unknown Camera"])[0]
            self.send_response(200); self.end_headers(); self.wfile.write(b"baseline started")
            threading.Thread(target=run_baseline, args=(oid, cam_name), daemon=True).start()

        elif parsed.path == "/command":
            text = params.get("text", [""])[0]
            self.send_response(200); self.end_headers()
            if text:
                resp = handle_telegram_command(text)
                self.wfile.write((resp or "unrecognized").encode())
                if resp:
                    threading.Thread(target=send_telegram_message, args=(resp,), daemon=True).start()
            else:
                self.wfile.write(b"no text")

        elif parsed.path == "/learn":
            # Natural language learning from operator reply
            # Usage: curl "http://localhost:5050/learn?oid=2&correct=false&description=thats+kelli+doing+teardown"
            oid         = params.get("oid", ["unknown"])[0]
            description = params.get("description", [""])[0].strip()
            was_correct = params.get("correct", ["false"])[0].lower() == "true"
            self.send_response(200); self.end_headers()
            if description:
                result = process_learning(oid, description, was_correct, source="api")
                self.wfile.write(json.dumps({"ok": True, "logged": result}).encode())
                logging.info(f"[Learn] /learn called: cam {oid}, correct={was_correct}, '{description}'")
            else:
                self.wfile.write(json.dumps({"ok": False, "error": "no description"}).encode())

        elif parsed.path == "/recent_alerts":
            # Read current alert state — used by Argus main session to look up recent alerts
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps(_recent_alerts).encode())

        elif parsed.path == "/summary":
            self.send_response(200); self.end_headers(); self.wfile.write(b"summary started")
            threading.Thread(target=generate_summary, daemon=True).start()

        elif parsed.path == "/health":
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({
                "status": "ok",
                "cameras_with_rules": list(_normality_rules.keys()),
                "cameras_with_metrics": list(_baseline_metrics.keys()),
                "pending_review": {k: os.path.basename(v) for k, v in _last_uncertain.items()},
                "watchlist_counts": {k: len(v) for k, v in _watchlist.items()},
            }).encode())

        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path == "/learn":
            try:
                length = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                oid         = str(data.get("oid", "unknown"))
                description = data.get("description", "").strip()
                was_correct = bool(data.get("was_correct", False))
                source      = data.get("source", "argus_session")
            except Exception:
                oid, description, was_correct, source = "unknown", "", False, "argus_session"
            self.send_response(200); self.end_headers()
            if description:
                result = process_learning(oid, description, was_correct, source=source)
                self.wfile.write(json.dumps({"ok": True, "logged": result}).encode())
                logging.info(f"[Learn] POST /learn cam {oid}, correct={was_correct}: '{description}'")
            else:
                self.wfile.write(json.dumps({"ok": False, "error": "no description"}).encode())

        elif parsed.path == "/command":
            try:
                length = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                text = data.get("text", "") or data.get("message", "")
            except Exception:
                text = ""
            self.send_response(200); self.end_headers()
            if text:
                resp = handle_telegram_command(text)
                if resp:
                    logging.info(f"[Command] '{text}' → '{resp}'")
                    threading.Thread(target=send_telegram_message, args=(resp,), daemon=True).start()
                self.wfile.write(json.dumps({"ok": True, "response": resp}).encode())
            else:
                self.wfile.write(json.dumps({"ok": False}).encode())
        else:
            self.send_response(404); self.end_headers()

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    load_normality_rules()
    load_recent_alerts()
    for oid in ["1", "2", "3", "4"]:
        for sub in ["normal_baseline", "known_false_positives", "confirmed_anomalies", "watchlist"]:
            os.makedirs(os.path.join(REF_LIBRARY, f"camera_{oid}", sub), exist_ok=True)

    logging.info(f"🔵 BMESS Alert Listener v3.0 — port {PORT}")
    logging.info(f"   Triage: {MODEL_TRIAGE} | Analysis: {MODEL_ANALYZE}")
    logging.info(f"   Rules: {list(_normality_rules.keys()) or 'none — run /baseline'}")
    logging.info(f"   Metrics: {list(_baseline_metrics.keys()) or 'none — run /baseline'}")
    server = HTTPServer(("127.0.0.1", PORT), AlertHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Listener stopped")
