#!/usr/bin/env python3
"""camera_angle_check.py - evening camera-angle sanity check (Sentry).

Pulls a live still from each of cams 1-4 via Agent DVR, asks Anthropic vision whether
the camera is pointed at a usable view (not ceiling / floor / wall-up-close / blocked),
and alerts if not. Silent on pass (logs only). Designed to run from cron before 19:00.

Usage:
  camera_angle_check.py              # real run: alert on problems
  camera_angle_check.py --dry        # no Telegram sends, print results
  camera_angle_check.py --test-alert # send a TEST DM to Operator only (verifies the alert path)
"""
from sentry_vision_auth import anthropic_key
import base64, json, os, re, sys, time, urllib.request, urllib.error, uuid
from datetime import datetime
from pathlib import Path

DVR = os.environ.get("AGENT_DVR", "http://localhost:8090")
CAMS = {1: "Camera 1", 2: "Camera 2", 3: "Camera 3", 4: "Camera 4"}
MODEL = "claude-sonnet-5-5"
SNAP_DIR = Path("/home/bmess-ii/clawd/tmp-snaps")
ADDAM_DM = "REBUILD_BMESS_CHAT_ID_6_END"
GROUP = "REBUILD_TELEGRAM_CHAT_ID_2_END"
TOKEN_SRC = "/home/bmess-ii/.openclaw/workspace/scripts/after_hours_start.sh"
MIN_BYTES = 5000
DRY = "--dry" in sys.argv
TEST_ALERT = "--test-alert" in sys.argv


def log(msg):
    print("[%s] camera_angle_check: %s" % (datetime.now().strftime("%F %T"), msg), flush=True)


def telegram_token():
    t = os.environ.get("TELEGRAM_TOKEN", "")
    if t:
        return t
    m = re.search(r'TELEGRAM_TOKEN="\$\{TELEGRAM_TOKEN:-([^}]+)\}"', Path(TOKEN_SRC).read_text())
    return m.group(1) if m else ""


def tg_text(chat, text):
    if DRY:
        log("DRY: would send to %s: %s" % (chat, text)); return
    body = json.dumps({"chat_id": chat, "text": text}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % telegram_token(),
                                 data=body, headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=20).read()


def tg_photo(chat, path, caption):
    if DRY:
        log("DRY: would send photo %s to %s" % (path, chat)); return
    b = "----SentryAngle" + uuid.uuid4().hex
    def field(n, v): return ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, n, v)).encode()
    body = field("chat_id", chat) + field("caption", caption) + (
        '--%s\r\nContent-Disposition: form-data; name="photo"; filename="angle.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' % b
    ).encode() + Path(path).read_bytes() + ("\r\n--%s--\r\n" % b).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendPhoto" % telegram_token(), data=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=" + b}, method="POST")
    urllib.request.urlopen(req, timeout=30).read()


def dvr_connected():
    d = json.loads(urllib.request.urlopen(DVR + "/command.cgi?cmd=getObjects", timeout=10).read())
    return {o["id"]: bool((o.get("data") or {}).get("connected")) for o in d.get("objectList", []) if o.get("typeID") == 2}


def grab(oid):
    data = urllib.request.urlopen("%s/grab.jpg?oid=%d&size=640x360" % (DVR, oid), timeout=15).read()
    if len(data) < MIN_BYTES:
        raise ValueError("snapshot too small (%d bytes)" % len(data))
    return data


PROMPT = (
    "This is a still from a fixed security camera in an estate-sale house. Judge ONLY the camera angle/framing.\n"
    "The camera is supposed to look across a room at roughly eye level or slightly down, showing floor space, "
    "furniture/merchandise and walls.\n"
    "Classify view as exactly one of:\n"
    "  ok         - a useful view of the room (floor space and/or tables/merchandise/doorways visible)\n"
    "  ceiling    - mostly ceiling, ceiling lights, fan or upper wall; little or no usable floor area\n"
    "  floor      - mostly floor/carpet/ground with little of the room visible\n"
    "  wall_close - mostly a blank wall, door, curtain or object very close to the lens\n"
    "  obstructed - lens covered or blocked\n"
    "  too_dark   - too dark/overexposed to tell (infrared grey is NOT too dark if the room is visible)\n"
    "Infrared/night-mode and dim lighting are fine if the layout is clear. People in frame do not matter; ignore them.\n"
    "Reply with ONLY JSON: {\"view\": \"<one of the above>\", \"usable_area_pct\": <0-100 estimate of frame showing useful room>, "
    "\"reason\": \"<one short sentence>\"}"
)


def classify(img):
    key = anthropic_key()
    payload = {"model": MODEL, "max_tokens": 300, "messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(img).decode()}},
        {"type": "text", "text": PROMPT}]}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
                                 headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    out = json.loads(urllib.request.urlopen(req, timeout=60).read())
    text = "".join(b.get("text", "") for b in out["content"] if b.get("type") == "text")
    a, b = text.find("{"), text.rfind("}")
    res = json.loads(re.sub(r",\s*([}\]])", r"\1", text[a:b + 1]))
    res["view"] = str(res.get("view", "")).strip().lower()
    return res


def check_cam(oid, connected):
    """Returns (status, detail, snap_path). status: ok | bad | offline | error"""
    if not connected.get(oid):
        return "offline", "Agent DVR shows it not connected", None
    try:
        img = grab(oid)
        path = SNAP_DIR / ("angle-cam%d.jpg" % oid); path.write_bytes(img)
        res = classify(img)
        if res["view"] == "ok":
            return "ok", "%s%% usable - %s" % (res.get("usable_area_pct", "?"), res.get("reason", "")), path
        # confirm once to avoid a one-frame false alarm (person walking past, flash, etc.)
        time.sleep(10)
        img2 = grab(oid); path.write_bytes(img2)
        res2 = classify(img2)
        if res2["view"] == "ok":
            return "ok", "recovered on recheck - %s" % res2.get("reason", ""), path
        return "bad", "%s (%s%% usable): %s" % (res2["view"], res2.get("usable_area_pct", "?"), res2.get("reason", "")), path
    except Exception as e:
        return "error", "%s: %s" % (type(e).__name__, str(e)[:120]), None


def main():
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    if TEST_ALERT:
        tg_text(ADDAM_DM, "TEST: Sentry camera-angle check alert path works (no problem found, this is only a test).")
        log("test alert sent to Operator DM"); return 0
    try:
        connected = dvr_connected()
    except Exception as e:
        log("DVR unreachable: %s" % e)
        tg_text(ADDAM_DM, "WARNING Sentry camera-angle check could not run: Agent DVR unreachable (%s)." % e)
        return 2
    results = {oid: check_cam(oid, connected) for oid in CAMS}
    for oid, (st, detail, _) in results.items():
        log("cam%d %s - %s" % (oid, st.upper(), detail))
    bad = {o: r for o, r in results.items() if r[0] == "bad"}
    off = {o: r for o, r in results.items() if r[0] == "offline"}
    err = {o: r for o, r in results.items() if r[0] == "error"}
    if bad:
        lines = ["Camera angle check (before 7 PM): %s need%s a look." % (
            ", ".join("Cam %d" % o for o in bad), "" if len(bad) > 1 else "s")]
        for o, (_, detail, _) in bad.items():
            lines.append("- Cam %d: %s" % (o, detail))
        lines.append("Please re-aim before the 7 PM arm.")
        msg = "\n".join(lines)
        tg_text(GROUP, msg)
        tg_text(ADDAM_DM, msg)
        for o, (_, detail, path) in bad.items():
            tg_photo(ADDAM_DM, path, "Cam %d - %s" % (o, detail[:180]))
    if off or err:
        msg = "Camera angle check could not check: " + "; ".join(
            "Cam %d %s" % (o, r[1]) for o, r in {**off, **err}.items())
        tg_text(ADDAM_DM, msg)
    log("done: ok=%d bad=%d offline=%d error=%d" % (
        sum(1 for r in results.values() if r[0] == "ok"), len(bad), len(off), len(err)))
    return 1 if (bad or off or err) else 0


if __name__ == "__main__":
    sys.exit(main())
