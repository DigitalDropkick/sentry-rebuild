#!/usr/bin/env python3
"""
motion_filter.py - Local motion-based activity detection for BMESS footage.

Scans clips from the previous location (March 12-23), samples frames every 10s,
runs background subtraction to detect activity. Populated clips get symlinked to
an output directory. No API calls. CPU only.

Usage:
  python3 motion_filter.py [--dry-run]

Output:
  /opt/AgentDVR/Media/WebServerRoot/Media/video/populated_clips/  <- symlinks
  /home/bmesecurity/.openclaw/workspace/motion_filter_report.txt  <- activity log
"""

import os
import sys
import cv2
import subprocess
import logging
from datetime import datetime
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────
VIDEO_BASE    = "/opt/AgentDVR/Media/WebServerRoot/Media/video"
CAMERA_DIRS   = {"YCYQH": 1, "DLHEK": 2, "NTNLB": 3, "AJSYK": 4}
OUTPUT_DIR    = "/home/bmesecurity/.openclaw/workspace/populated_clips"
REPORT_FILE   = "/home/bmesecurity/.openclaw/workspace/motion_filter_report.txt"
LOG_FILE      = "/tmp/motion_filter.log"

# Date range: previous location (before March 24)
DATE_FROM     = "2026-03-12"
DATE_UNTIL    = "2026-03-24"   # exclusive

# Detection tuning
SAMPLE_INTERVAL_SEC  = 10      # grab one frame every N seconds
MOG2_HISTORY         = 200
MOG2_THRESHOLD       = 40
MIN_CONTOUR_AREA     = 2500    # pixels² — ignore tiny noise
ACTIVITY_THRESHOLD   = 3       # number of active frames to flag clip as populated

DRY_RUN = "--dry-run" in sys.argv

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout),
    ]
)
log = logging.getLogger(__name__)

# ── Helpers ───────────────────────────────────────────────────────────────────
def clip_date(filename: str) -> str:
    """Extract YYYY-MM-DD from clip filename like 1_2026-03-12_10-00-00_000.mkv"""
    parts = filename.split("_")
    if len(parts) >= 2:
        return parts[1]  # YYYY-MM-DD
    return ""

def get_video_duration(path: str) -> float:
    """Use ffprobe to get duration in seconds."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=10
        )
        return float(result.stdout.strip())
    except Exception:
        return 0.0

def detect_activity(clip_path: str) -> tuple[bool, int, float]:
    """
    Sample frames every SAMPLE_INTERVAL_SEC seconds.
    Run MOG2 background subtraction.
    Returns (is_populated, active_frame_count, duration_seconds)
    """
    cap = cv2.VideoCapture(clip_path)
    if not cap.isOpened():
        return False, 0, 0.0

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    duration = total_frames / fps if fps > 0 else 0.0

    frame_step = int(fps * SAMPLE_INTERVAL_SEC)
    if frame_step < 1:
        frame_step = 1

    fgbg = cv2.createBackgroundSubtractorMOG2(
        history=MOG2_HISTORY,
        varThreshold=MOG2_THRESHOLD,
        detectShadows=False
    )

    active_frames = 0
    frame_idx = 0

    while True:
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ret, frame = cap.read()
        if not ret:
            break

        # Resize for speed (half resolution is plenty for motion detection)
        small = cv2.resize(frame, (0, 0), fx=0.5, fy=0.5)
        fgmask = fgbg.apply(small)

        # Find contours of moving regions
        contours, _ = cv2.findContours(fgmask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        significant = [c for c in contours if cv2.contourArea(c) > MIN_CONTOUR_AREA]

        if significant:
            active_frames += 1

        frame_idx += frame_step
        if frame_idx >= total_frames:
            break

    cap.release()
    is_populated = active_frames >= ACTIVITY_THRESHOLD
    return is_populated, active_frames, duration

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    report_lines = [
        f"BMESS Motion Filter Report",
        f"Run: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Date range: {DATE_FROM} to {DATE_UNTIL} (exclusive)",
        f"Activity threshold: {ACTIVITY_THRESHOLD} active frames (sampled every {SAMPLE_INTERVAL_SEC}s)",
        f"Dry run: {DRY_RUN}",
        "=" * 70,
        ""
    ]

    total_clips   = 0
    populated     = 0
    skipped_date  = 0
    errors        = 0

    for cam_dir, cam_id in CAMERA_DIRS.items():
        cam_path = os.path.join(VIDEO_BASE, cam_dir)
        if not os.path.isdir(cam_path):
            log.warning(f"Camera dir not found: {cam_path}")
            continue

        clips = sorted([
            f for f in os.listdir(cam_path)
            if f.endswith(".mkv")
        ])

        log.info(f"Camera {cam_id} ({cam_dir}): {len(clips)} total clips")

        for clip_name in clips:
            clip_date_str = clip_date(clip_name)

            # Filter to date range
            if not (DATE_FROM <= clip_date_str < DATE_UNTIL):
                skipped_date += 1
                continue

            total_clips += 1
            clip_path = os.path.join(cam_path, clip_name)

            try:
                is_pop, active_count, duration = detect_activity(clip_path)
                status = "POPULATED" if is_pop else "empty"

                log.info(f"Cam{cam_id} {clip_name} → {status} ({active_count} active frames, {duration:.0f}s)")
                report_lines.append(f"[{status:9s}] cam{cam_id} {clip_name}  active_frames={active_count}  dur={duration:.0f}s")

                if is_pop:
                    populated += 1
                    # Symlink into output dir
                    link_name = f"cam{cam_id}_{clip_name}"
                    link_path = os.path.join(OUTPUT_DIR, link_name)
                    if not os.path.exists(link_path) and not DRY_RUN:
                        os.symlink(clip_path, link_path)

            except Exception as e:
                log.error(f"Error processing {clip_name}: {e}")
                errors += 1
                report_lines.append(f"[ERROR    ] cam{cam_id} {clip_name}  error={e}")

    # Summary
    summary = [
        "",
        "=" * 70,
        f"SUMMARY",
        f"  Clips analyzed  : {total_clips}",
        f"  Populated       : {populated}",
        f"  Empty           : {total_clips - populated - errors}",
        f"  Errors          : {errors}",
        f"  Skipped (date)  : {skipped_date}",
        f"  Output dir      : {OUTPUT_DIR}",
        f"  Symlinks created: {'(dry run)' if DRY_RUN else populated}",
    ]
    report_lines.extend(summary)

    for line in summary:
        log.info(line)

    with open(REPORT_FILE, "w") as f:
        f.write("\n".join(report_lines) + "\n")

    log.info(f"Report written to {REPORT_FILE}")

if __name__ == "__main__":
    main()
