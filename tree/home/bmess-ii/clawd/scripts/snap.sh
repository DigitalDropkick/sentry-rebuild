#!/usr/bin/env bash
# snap.sh - Sentry camera snapshot helper
# Auto-discovers LIVE connected Agent DVR cameras and rejects blank placeholders.
#
# Usage:
#   snap.sh                       # preferred live cams cam1-cam4
#   snap.sh cam1                  # named camera
#   snap.sh cam1 /tmp/x.jpg       # custom output path
#   snap.sh cam1 - thumb          # thumbnail to stdout
#   snap.sh --json                # discovered cam map as JSON
#   snap.sh --all-objects         # include every connected camera object
#
set -euo pipefail
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
MIN_BYTES="${SNAP_MIN_BYTES:-5000}"
INCLUDE_ALL="${SNAP_INCLUDE_ALL:-0}"

if [[ "${1:-}" == "--all-objects" ]]; then INCLUDE_ALL=1; shift; fi

discover_cams() {
  INCLUDE_ALL="$INCLUDE_ALL" AGENT_DVR="$AGENT_DVR" python3 - <<'PY'
import json, urllib.request, os, sys, re
agent = os.environ.get("AGENT_DVR", "http://localhost:8090")
include_all = os.environ.get("INCLUDE_ALL", "0") == "1"
try:
    with urllib.request.urlopen(agent + "/command.cgi?cmd=getObjects", timeout=8) as r:
        data = json.loads(r.read().decode())
except Exception as e:
    print("discover failed: %s" % e, file=sys.stderr)
    sys.exit(2)

live = []
for obj in data.get("objectList", []):
    if obj.get("typeID") != 2:
        continue
    d = obj.get("data") or {}
    if not bool(d.get("connected")):
        continue
    oid = obj.get("id")
    name = obj.get("name") or ("Camera %s" % oid)
    w = int(d.get("width") or 640)
    h = int(d.get("height") or 360)
    live.append({"oid": oid, "name": name, "w": w, "h": h})

# Prefer name-based aliases (Camera 1 -> cam1). Never hardcode foreign-box OIDs.
alias_to_cam = {}
used = set()
for cam in live:
    m = re.search(r"(?i)\b(?:camera|cam)\s*([0-9]+)\b", cam["name"] or "")
    if not m:
        continue
    alias = "cam%s" % int(m.group(1))
    if alias in alias_to_cam:
        continue
    alias_to_cam[alias] = cam
    used.add(cam["oid"])

# Fill remaining connected cams as camN in OID order
idx = 1
for cam in sorted(live, key=lambda c: int(c["oid"]) if str(c["oid"]).isdigit() else 9999):
    if cam["oid"] in used:
        continue
    while True:
        alias = "cam%s" % idx
        idx += 1
        if alias not in alias_to_cam:
            break
    alias_to_cam[alias] = cam
    used.add(cam["oid"])

def sort_key(item):
    alias, cam = item
    m = re.match(r"cam(\d+)$", alias)
    return (0, int(m.group(1))) if m else (1, alias)

rows = []
for alias, cam in sorted(alias_to_cam.items(), key=sort_key):
    if not include_all:
        m = re.match(r"cam(\d+)$", alias)
        if not m or int(m.group(1)) > 4:
            continue
    rows.append((alias, cam["oid"], cam["name"], "%sx%s" % (cam["w"], cam["h"])))

for alias, oid, name, res in rows:
    print("%s|%s|%s|%s" % (alias, oid, name, res))
PY
}

is_blank_jpeg() {
  local f="$1"
  [[ -f "$f" ]] || return 0
  local sz
  sz=$(stat -c%s "$f" 2>/dev/null || echo 0)
  if (( sz < MIN_BYTES )); then
    return 0
  fi
  python3 - "$f" <<'PY'
import sys
from PIL import Image
p = sys.argv[1]
im = Image.open(p).convert("L")
px = list(im.getdata())
mean = sum(px) / len(px)
sys.exit(0 if mean > 245 else 1)
PY
}

grab_one() {
  local name="$1" out="$2" mode="${3:-full}"
  local meta oid res url tries=0
  meta=$(discover_cams | awk -F'|' -v n="$name" '$1==n{print; exit}')
  [[ -n "$meta" ]] || { echo "unknown or offline camera: $name" >&2; return 2; }
  oid=$(echo "$meta" | cut -d'|' -f2)
  res=$(echo "$meta" | cut -d'|' -f4)
  url="${AGENT_DVR}/grab.jpg?oid=${oid}&ot=2"
  [[ "$mode" == "full" ]] && url="${url}&size=${res}"
  if [[ "$out" == "-" ]]; then
    curl -fsS "$url"
    return 0
  fi
  # retry a few times - Agent DVR can report connected before first decoded frame
  while (( tries < 5 )); do
    curl -fsS -o "$out" "$url" || true
    if [[ -f "$out" ]] && ! is_blank_jpeg "$out"; then
      echo "$out"
      return 0
    fi
    tries=$((tries+1))
    sleep 1
  done
  echo "BLANK_FRAME oid=$oid file=$out" >&2
  return 3
}

cam="${1:-all}"; out="${2:-}"; mode="${3:-full}"

if [[ "$cam" == "--json" ]]; then
  discover_cams | python3 -c 'import sys,json
rows=[]
for line in sys.stdin:
    a,o,n,r=line.strip().split("|",3)
    rows.append({"alias":a,"oid":int(o) if str(o).isdigit() else o,"name":n,"res":r})
print(json.dumps(rows, indent=2))'
  exit 0
fi

if [[ "$cam" == "all" ]]; then
  mkdir -p /tmp/snaps
  ts="$(date +%Y%m%d-%H%M%S)"
  fail=0
  ok=0
  while IFS='|' read -r name oid cname res; do
    dest="/tmp/snaps/${name}-${ts}.jpg"
    if grab_one "$name" "$dest" "$mode"; then
      ok=$((ok+1))
    else
      fail=$((fail+1))
      rm -f "$dest"
    fi
  done < <(discover_cams)
  echo "snap_summary ok=$ok fail=$fail ts=$ts" >&2
  (( ok > 0 )) || exit 4
  exit 0
fi

[[ -z "$out" ]] && { mkdir -p /tmp/snaps; out="/tmp/snaps/${cam}-$(date +%Y%m%d-%H%M%S).jpg"; }
grab_one "$cam" "$out" "$mode"
