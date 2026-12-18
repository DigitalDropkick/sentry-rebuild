#!/usr/bin/env python3
"""
tamper_alert.py — HTTP receiver on 127.0.0.1:5051 for Agent DVR tamper events.
Standard BMESS deployment service (Argus / Sentry / Ranger).

Agent DVR is configured (in objects.json) with an alertevents entry per camera
pointing to:
    http://127.0.0.1:5051/?oid={oid}&name={name}

When fired this script:
  - grabs a fresh snapshot from the camera via /grab.jpg
  - sends a Telegram photo + caption to the operator
  - rate-limits per-camera (MIN_INTERVAL seconds)

Per-host config via env vars (set in the systemd unit):
  BMESS_BOT_TOKEN   - Telegram bot for this site
  BMESS_CHAT_ID     - Telegram operator chat_id
  BMESS_CAM_NAMES   - JSON dict of {oid: "label"}, e.g. {"4":"Cam4","5":"Cam1"}
"""
from http.server import HTTPServer, BaseHTTPRequestHandler
import urllib.request, json, logging, time, os, subprocess

BOT = os.environ.get("BMESS_BOT_TOKEN", "CHANGE_ME")
CHAT = os.environ.get("BMESS_CHAT_ID", "CHANGE_ME")
AGENTDVR = "http://localhost:8090"
MIN_INTERVAL = 120  # seconds between alerts per camera

try:
    CAM_NAMES = {int(k): v for k, v in json.loads(
        os.environ.get("BMESS_CAM_NAMES", '{"4":"Cam4","5":"Cam1","6":"Cam2","7":"Cam3"}')
    ).items()}
except Exception:
    CAM_NAMES = {4: "Cam4", 5: "Cam1", 6: "Cam2", 7: "Cam3"}

last_alert = {}
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')


def send_telegram(text, photo_path=None):
    if photo_path and os.path.exists(photo_path):
        subprocess.run([
            "curl", "-s", "-X", "POST",
            f"https://api.telegram.org/bot{BOT}/sendPhoto",
            "-F", f"chat_id={CHAT}",
            "-F", f"photo=@{photo_path}",
            "-F", f"caption={text}",
        ], capture_output=True)
    else:
        data = json.dumps({"chat_id": CHAT, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{BOT}/sendMessage",
            data=data, headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)


def grab_snap(oid):
    snap_path = f"/tmp/tamper_snap_{oid}.jpg"
    try:
        urllib.request.urlretrieve(f"{AGENTDVR}/grab.jpg?oid={oid}&ot=2", snap_path)
        if os.path.getsize(snap_path) > 1000:
            return snap_path
    except Exception:
        pass
    return None


class TamperHandler(BaseHTTPRequestHandler):
    def _handle(self, body):
        # Parse OID from query string or body
        oid = None
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        if "oid" in qs:
            try:
                oid = int(qs["oid"][0])
            except Exception:
                pass
        if oid is None:
            for token in body.split():
                if token.startswith("OID") or token.isdigit():
                    try:
                        oid = int(''.join(filter(str.isdigit, token)))
                        if oid in CAM_NAMES:
                            break
                    except Exception:
                        pass

        now = time.time()
        key = oid or "unknown"
        if now - last_alert.get(key, 0) < MIN_INTERVAL:
            return
        last_alert[key] = now

        name = CAM_NAMES.get(oid, f"Camera OID {oid}")
        msg = (
            f"⚠️ CAMERA TAMPER DETECTED\n"
            f"{name}\n{time.strftime('%H:%M:%S')}\n"
            f"Camera may have been moved or covered!"
        )
        snap = grab_snap(oid) if oid else None
        try:
            send_telegram(msg, snap)
            logging.info(f"Alert sent for {name}")
        except Exception as e:
            logging.error(f"Alert failed: {e}")

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length).decode('utf-8', errors='replace') if length else ""
        logging.info(f"Tamper event: {body}")
        self._handle(body)
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self._handle("")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"tamper_alert running")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 5051), TamperHandler)
    logging.info("Tamper alert server running on port 5051")
    server.serve_forever()
