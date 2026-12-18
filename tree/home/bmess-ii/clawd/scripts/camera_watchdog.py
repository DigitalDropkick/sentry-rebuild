#!/usr/bin/env python3
"""
Site - Camera Watchdog
Monitors all 4 cameras and alerts Telegram if any go offline.

- Checks every 30 seconds
- Silent when all cameras are up
- Sends alert when a camera goes offline
- Sends recovery notification when it comes back
- Tracks state so it doesn't spam repeated alerts
"""

import urllib.request
import json
import logging
import time
from logging.handlers import RotatingFileHandler

AGENTDVR_URL     = "http://localhost:8090"
TELEGRAM_TOKEN   = "REBUILD_TELEGRAM_TOKEN_10_END"
TELEGRAM_CHAT_ID = "REBUILD_TELEGRAM_CHAT_11_END"
LOG_FILE         = "/tmp/argus_watchdog.log"
CHECK_INTERVAL   = 30   # seconds between checks

CAMERAS = {
    1: "BMESS Camera 1",
    2: "BMESS Camera 2",
    3: "BMESS Camera 3",
    4: "BMESS Camera 4",
}

_rot_handler = RotatingFileHandler(LOG_FILE, maxBytes=2*1024*1024, backupCount=2)
_rot_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[
    _rot_handler,
    logging.StreamHandler()
])


def send_telegram(message):
    try:
        body = json.dumps({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message
        }).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
            return result.get("ok", False)
    except Exception as e:
        logging.error(f"Telegram send failed: {e}")
        return False


def get_camera_states():
    """Returns dict of {cam_id: online_bool} from Agent DVR API."""
    try:
        url = f"{AGENTDVR_URL}/command.cgi?cmd=getObjects"
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode())

        states = {}
        for obj in data.get("objectList", []):
            if obj.get("typeID") == 2:
                cam_id = obj.get("id")
                online = obj.get("data", {}).get("online", False)
                states[cam_id] = bool(online)

        # If Agent DVR responded but returned no cameras, all are unknown
        return states
    except Exception as e:
        logging.warning(f"Could not reach Agent DVR: {e}")
        return None  # None = Agent DVR itself is unreachable


def main():
    logging.info("🔵 Camera watchdog starting")
    send_telegram("👁️ Argus camera watchdog started — monitoring all 4 cameras.")

    # Track previous state: None = unknown, True = online, False = offline
    prev_states = {cam_id: None for cam_id in CAMERAS}
    agentdvr_was_down = False

    while True:
        states = get_camera_states()

        if states is None:
            # Agent DVR itself is unreachable
            if not agentdvr_was_down:
                logging.warning("Agent DVR unreachable")
                send_telegram("⚠️ BMESS: Agent DVR is unreachable. Camera monitoring paused.")
                agentdvr_was_down = True
        else:
            if agentdvr_was_down:
                logging.info("Agent DVR back online")
                send_telegram("✅ BMESS: Agent DVR is back online. Resuming camera monitoring.")
                agentdvr_was_down = False

            for cam_id, cam_name in CAMERAS.items():
                current = states.get(cam_id)
                previous = prev_states.get(cam_id)

                if current is False and previous is not False:
                    # Camera just went offline
                    msg = f"🔴 CAMERA OFFLINE: {cam_name} has lost connection.\nCheck the camera and network."
                    logging.warning(f"Camera {cam_id} offline")
                    send_telegram(msg)

                elif current is True and previous is False:
                    # Camera came back online
                    msg = f"🟢 Camera restored: {cam_name} is back online."
                    logging.info(f"Camera {cam_id} restored")
                    send_telegram(msg)

                elif current is None and previous is not None:
                    logging.warning(f"Camera {cam_id} not found in Agent DVR response")

                prev_states[cam_id] = current

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
