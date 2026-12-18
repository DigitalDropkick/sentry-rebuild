#!/usr/bin/env bash
# Rolling 7-day Agent DVR footage retention.
# Keep files dated >= today-7 days. Skip dates listed in footage-keep-days.txt
# (owner-flagged). Never touch today's files if KEEP_DAYS is mis-set.
set -euo pipefail
VIDEO_ROOT="${VIDEO_ROOT:-/home/bmess-ii/agentdvr/Media/WebServerRoot/Media/video}"
KEEP_DAYS="${KEEP_DAYS:-7}"
KEEP_FILE="${KEEP_FILE:-/home/bmess-ii/clawd/memory/footage-keep-days.txt}"
LOG_FILE="${LOG_FILE:-/tmp/footage_retention.log}"
DRY="${DRY:-0}"

log() { echo "[$(date '+%F %T')] footage_retention: $*" | tee -a "$LOG_FILE"; }

python3 - "$VIDEO_ROOT" "$KEEP_DAYS" "$KEEP_FILE" "$DRY" <<'PY'
import os, re, sys, json, datetime
root, keep_days, keep_file, dry = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4] == "1"
pat = re.compile(r"(\d{4}-\d{2}-\d{2})")
today = datetime.date.today()
cutoff = today - datetime.timedelta(days=keep_days)
pinned = set()
if os.path.exists(keep_file):
    for line in open(keep_file):
        line = line.split("#", 1)[0].strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", line):
            pinned.add(line)

to_delete = []
bytes_by = {}
for dirpath, dirs, files in os.walk(root):
    base = os.path.basename(dirpath).lower()
    if "evidence" in dirpath.lower():
        continue
    for f in files:
        if "EVIDENCE" in f:
            continue
        if not f.lower().endswith((".mkv", ".mp4", ".avi")):
            continue
        m = pat.search(f)
        if not m:
            continue
        d = m.group(1)
        try:
            dt = datetime.date.fromisoformat(d)
        except ValueError:
            continue
        if d in pinned or dt >= cutoff:
            continue
        p = os.path.join(dirpath, f)
        try:
            sz = os.path.getsize(p)
        except OSError:
            continue
        to_delete.append(p)
        bytes_by[d] = bytes_by.get(d, 0) + sz

deleted_files = 0
deleted_bytes = 0
if not dry:
    for p in to_delete:
        try:
            sz = os.path.getsize(p)
            os.remove(p)
            deleted_files += 1
            deleted_bytes += sz
        except OSError:
            pass
else:
    deleted_files = len(to_delete)
    deleted_bytes = sum(bytes_by.values())

result = {
    "today": today.isoformat(),
    "cutoff": cutoff.isoformat(),
    "keep_days": keep_days,
    "pinned": sorted(pinned),
    "days_deleted": sorted(bytes_by),
    "files": deleted_files,
    "gb": round(deleted_bytes / (1024**3), 1),
    "dry_run": dry,
}
print(json.dumps(result))
PY
