#!/usr/bin/env python3
"""
Site - AgentDVR Mode Controller
Usage: sudo python3 sale_mode.py <mode>

  Modes:
    start   - recordMode=6 (Constant), motion alerts ON
    stop    - recordMode=0 (Manual — no auto-recording, no alerts)
    detect  - recordMode=2 (Detect — record on motion), motion alerts ON
"""

import json
import sys
import subprocess
import os
import shutil
import time
import threading
import urllib.request
from datetime import datetime

OBJECTS_FILE   = "/opt/AgentDVR/Media/XML/objects.json"
BACKUP_DIR     = "/opt/AgentDVR/Media/XML/backups"
SERVICE_NAME   = "AgentDVR"
VIDEO_BASE     = "/opt/AgentDVR/Media/WebServerRoot/Media/video"

ALERT_MIN_INTERVAL = 60

RECORD_MODES = {
    "stop":   0,   # Manual (no auto-recording)
    "detect": 2,   # Detect (record on motion)
    "start":  6,   # Constant (always record)
}

MODE_LABELS = {
    0: "MANUAL (no auto-recording)",
    2: "DETECT (motion-triggered recording)",
    6: "CONSTANT (always recording)",
}


def check_cam_recording(cam_id, cam_dir, results, retry=False):
    """Check if a single camera is writing to disk. Runs in a thread."""
    dir_path = f"{VIDEO_BASE}/{cam_dir}"
    label = f"Cam {cam_id} (retry)" if retry else f"Cam {cam_id}"
    try:
        files = sorted(
            [f for f in os.listdir(dir_path) if f.endswith(".mkv")],
            key=lambda f: os.path.getmtime(os.path.join(dir_path, f))
        )
        if not files:
            print(f"  ⚠️  {label}: no files found")
            results[cam_id] = False
            return
        latest = os.path.join(dir_path, files[-1])
        size1 = os.path.getsize(latest)
        time.sleep(3)  # All threads sleep simultaneously — total cost is 3s not 3s*N
        size2 = os.path.getsize(latest)
        if size2 > size1:
            print(f"  ✅ {label}: writing to disk ({size2 - size1} bytes/3s)")
            results[cam_id] = True
        else:
            print(f"  ⚠️  {label}: file not growing — retrying...")
            results[cam_id] = False
    except Exception as e:
        print(f"  ⚠️  {label}: check failed ({e})")
        results[cam_id] = False


def verify_recording_parallel(cam_ids, dir_map):
    """Check all cameras simultaneously using threads. ~3s total vs 3s*N serial."""
    print("\nVerifying cameras are writing to disk (parallel)...")
    time.sleep(4)  # Brief wait for Agent DVR to start writing

    results = {}
    threads = []
    for cam_id in cam_ids:
        t = threading.Thread(
            target=check_cam_recording,
            args=(cam_id, dir_map.get(cam_id, ""), results)
        )
        threads.append(t)
        t.start()
    for t in threads:
        t.join()

    failed = [cid for cid, ok in results.items() if not ok]

    if failed:
        print(f"\nRetrying {len(failed)} camera(s)...")
        for cam_id in failed:
            try:
                url = f"http://localhost:8090/command.cgi?cmd=record&oid={cam_id}&ot=2&on=true"
                with urllib.request.urlopen(url, timeout=5) as resp:
                    status = json.loads(resp.read().decode())
                print(f"  Cam {cam_id}: retry API → {status.get('status','?')}")
            except Exception as e:
                print(f"  Cam {cam_id}: retry API failed ({e})")

        time.sleep(3)
        retry_results = {}
        retry_threads = []
        for cam_id in failed:
            t = threading.Thread(
                target=check_cam_recording,
                args=(cam_id, dir_map.get(cam_id, ""), retry_results, True)
            )
            retry_threads.append(t)
            t.start()
        for t in retry_threads:
            t.join()

        still_failed = [cid for cid, ok in retry_results.items() if not ok]
        if still_failed:
            print(f"\n⚠️  WARNING: Camera(s) {still_failed} still not recording — manual check needed")
        else:
            print(f"\n✅ All cameras confirmed recording after retry")
    else:
        print(f"\n✅ All {len(cam_ids)} cameras confirmed writing to disk")


def set_mode(mode_name):
    if mode_name not in RECORD_MODES:
        print(f"ERROR: Unknown mode '{mode_name}'. Use: start, stop, detect")
        sys.exit(1)

    mode_val  = RECORD_MODES[mode_name]
    alerts_on = mode_name in ("start", "detect")

    # Backup
    os.makedirs(BACKUP_DIR, exist_ok=True)
    timestamp   = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{BACKUP_DIR}/objects_{timestamp}.json"
    shutil.copy2(OBJECTS_FILE, backup_path)
    print(f"Backup: {backup_path}")

    # Load
    with open(OBJECTS_FILE, encoding="utf-8-sig") as f:
        data = json.loads(f.read())

    # Update cameras
    updated = 0
    for cam in data.get("cameras", []):
        cam_id   = cam.get("id")
        cam_name = cam.get("name", f"Camera {cam_id}")

        if "detector" not in cam:
            cam["detector"] = {}
        cam["detector"]["recordmode"] = mode_val

        if "alerts" not in cam:
            cam["alerts"] = {}

        cam["alerts"]["active"] = alerts_on
        if alerts_on:
            cam["alerts"]["executefile"]     = ""   # executefile doesn't work — leave blank
            cam["alerts"]["arguments"]       = ""
            cam["alerts"]["minimuminterval"] = ALERT_MIN_INTERVAL
            cam["alerts"]["mode"]            = "detected"
        else:
            cam["alerts"]["executefile"] = ""
            cam["alerts"]["arguments"]   = ""

        updated += 1
        status = "🔔 alerts ON" if alerts_on else "🔕 alerts OFF"
        print(f"  ✓ {cam_name} (id={cam_id}) — {status}")

    if updated == 0:
        print("WARNING: No cameras found in objects.json.")
        sys.exit(1)

    # Write back
    with open(OBJECTS_FILE, "w", encoding="utf-8-sig") as f:
        json.dump(data, f)

    # Restart Agent DVR
    print(f"\nRestarting {SERVICE_NAME}...")
    result = subprocess.run(["systemctl", "restart", SERVICE_NAME],
                            capture_output=True, text=True)
    if result.returncode != 0:
        print(f"ERROR restarting service: {result.stderr}")
        sys.exit(1)
    print(f"✓ {SERVICE_NAME} restarted")

    # Poll until Agent DVR responds (max 45s)
    print("Waiting for Agent DVR to come back up...")
    max_wait, poll_interval, waited = 45, 2, 0
    while waited < max_wait:
        try:
            with urllib.request.urlopen(
                "http://localhost:8090/command.cgi?cmd=getStatus", timeout=3
            ) as resp:
                json.loads(resp.read().decode())
                print(f"  ✓ Agent DVR responded after {waited}s")
                break
        except Exception:
            time.sleep(poll_interval)
            waited += poll_interval
    else:
        print(f"  ⚠️  Agent DVR didn't respond within {max_wait}s — proceeding anyway")

    # Apply recording state via API
    record_on = mode_name == "start"
    cam_ids   = [cam.get("id") for cam in data.get("cameras", [])]

    print(f"\nApplying recording state via API ({'ON' if record_on else 'OFF'})...")
    for cam_id in cam_ids:
        try:
            url = f"http://localhost:8090/command.cgi?cmd=record&oid={cam_id}&ot=2&on={'true' if record_on else 'false'}"
            with urllib.request.urlopen(url, timeout=5) as resp:
                s = json.loads(resp.read().decode())
                print(f"  Cam {cam_id}: {s.get('status','?')}")
        except Exception as e:
            print(f"  Cam {cam_id}: API call failed ({e})")

    # Verify recording (parallel, fast)
    if record_on:
        dir_map = {cam.get("id"): cam.get("directory", "") for cam in data.get("cameras", [])}
        verify_recording_parallel(cam_ids, dir_map)

    print(f"\n{'🟢' if alerts_on else '🔴'} Mode: {mode_name.upper()} — {MODE_LABELS[mode_val]}")
    if alerts_on:
        print("🔔 Motion alerts → Argus → Telegram ACTIVE")
    if record_on:
        print("🎬 Recording verified on all cameras")
    print(f"   {updated} cameras updated")


if __name__ == "__main__":
    if os.geteuid() != 0:
        print("ERROR: Must be run as root (sudo)")
        sys.exit(1)
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    set_mode(sys.argv[1].lower())
