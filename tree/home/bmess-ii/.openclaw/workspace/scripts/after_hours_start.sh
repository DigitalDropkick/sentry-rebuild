#!/usr/bin/env bash
# after_hours_start.sh - deterministic 7pm after-hours bring-up (Sentry)
# Always expects cam1-cam4. Missing/offline cams are reported as failures,
# not silently omitted from the group check-in.
set -euo pipefail

SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-REBUILD_TELEGRAM_TOKEN_1_END}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-REBUILD_TELEGRAM_CHAT_ID_2_END}"
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
SNAP_SH="${SNAP_SH:-/home/bmess-ii/.openclaw/workspace/scripts/snap.sh}"
MIN_BYTES="${SNAP_MIN_BYTES:-5000}"
EXPECTED_CAMS="${EXPECTED_CAMS:-4}"
ENABLE_ROUTER_REINIT="${ENABLE_ROUTER_REINIT:-0}"
ROUTER_HOST="${ROUTER_HOST:-REBUILD_ADDRESS_9_END}"
ROUTER_PASS="${ROUTER_PASS:-REBUILD_X750V_PW_23_END}"
LOG_TAG="after_hours_start"

log() { echo "[$(date "+%F %T")] $LOG_TAG: $*"; }

# Motion paging paused by operator: do not arm listener or send check-in photos.
if [ -f /tmp/sentry_motion_paused ]; then
  log "SKIP: /tmp/sentry_motion_paused present - motion paging paused, not arming"
  exit 0
fi

send_text() {
  local text="$1"
  python3 - "$TELEGRAM_TOKEN" "$TELEGRAM_CHAT_ID" "$text" <<'PY'
import json, sys, urllib.request
token, chat, text = sys.argv[1], sys.argv[2], sys.argv[3]
body = json.dumps({"chat_id": chat, "text": text}).encode()
req = urllib.request.Request(
    "https://api.telegram.org/bot%s/sendMessage" % token,
    data=body,
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=20) as r:
    print(r.read().decode())
PY
}

send_photo() {
  local file="$1" caption="$2"
  curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendPhoto" \
    -F "chat_id=${TELEGRAM_CHAT_ID}" \
    -F "photo=@${file}" \
    -F "caption=${caption}" >/tmp/tg_photo.json
}

count_good_frames() {
  python3 - <<'PY'
import json, urllib.request, io
from PIL import Image
objs = json.loads(urllib.request.urlopen("http://localhost:8090/command.cgi?cmd=getObjects", timeout=5).read().decode())
good = 0
for o in objs.get("objectList", []):
    if o.get("typeID") != 2:
        continue
    if not bool((o.get("data") or {}).get("connected")):
        continue
    oid = o.get("id")
    try:
        data = urllib.request.urlopen("http://localhost:8090/grab.jpg?oid=%s&ot=2&size=640x360" % oid, timeout=5).read()
        im = Image.open(io.BytesIO(data)).convert("L")
        mean = sum(im.getdata()) / float(im.size[0] * im.size[1])
        if mean < 245 and len(data) > 5000:
            good += 1
    except Exception:
        pass
print(good)
PY
}

discover_expected_cams() {
  EXPECTED_CAMS="$EXPECTED_CAMS" AGENT_DVR="$AGENT_DVR" python3 - <<'PY'
import json, os, re, sys, urllib.request
agent = os.environ.get("AGENT_DVR", "http://localhost:8090")
expected_n = int(os.environ.get("EXPECTED_CAMS", "4"))
try:
    objs = json.loads(urllib.request.urlopen(agent + "/command.cgi?cmd=getObjects", timeout=8).read().decode())
except Exception as e:
    print("discover failed: %s" % e, file=sys.stderr)
    sys.exit(2)

cams = []
for o in objs.get("objectList", []):
    if o.get("typeID") != 2:
        continue
    d = o.get("data") or {}
    oid = o.get("id")
    name = o.get("name") or ("Camera %s" % oid)
    w = int(d.get("width") or 640)
    h = int(d.get("height") or 360)
    connected = bool(d.get("connected"))
    cams.append({"oid": oid, "name": name, "w": w, "h": h, "connected": connected})

alias_to_cam = {}
used = set()
for cam in cams:
    m = re.search(r"(?i)\b(?:camera|cam)\s*([0-9]+)\b", cam["name"] or "")
    if not m:
        continue
    n = int(m.group(1))
    if n < 1 or n > expected_n:
        continue
    alias = "cam%s" % n
    if alias in alias_to_cam:
        continue
    alias_to_cam[alias] = cam
    used.add(cam["oid"])

idx = 1
for cam in sorted(cams, key=lambda c: int(c["oid"]) if str(c["oid"]).isdigit() else 9999):
    if cam["oid"] in used:
        continue
    while idx <= expected_n and ("cam%s" % idx) in alias_to_cam:
        idx += 1
    if idx > expected_n:
        break
    alias = "cam%s" % idx
    alias_to_cam[alias] = cam
    used.add(cam["oid"])
    idx += 1

for n in range(1, expected_n + 1):
    alias = "cam%s" % n
    if alias not in alias_to_cam:
        alias_to_cam[alias] = {
            "oid": n,
            "name": "Camera %s (missing from DVR)" % n,
            "w": 640,
            "h": 360,
            "connected": False,
        }

for n in range(1, expected_n + 1):
    alias = "cam%s" % n
    cam = alias_to_cam[alias]
    print("%s|%s|%s|%sx%s|%s" % (
        alias,
        cam["oid"],
        cam["name"],
        cam["w"],
        cam["h"],
        "1" if cam.get("connected") else "0",
    ))
PY
}

router_set_cam_wan_block() {
  local enabled="$1"
  command -v sshpass >/dev/null 2>&1 || return 0
  sshpass -p "$ROUTER_PASS" ssh -o StrictHostKeyChecking=no -o ConnectTimeout=8 root@"$ROUTER_HOST" \
    "for i in 10 11 12 13; do uci set firewall.@rule[\$i].enabled=$enabled; done; uci commit firewall; /etc/init.d/firewall reload" >/tmp/router_fw.log 2>&1 || true
}

ensure_live_frames() {
  local good need
  need="${EXPECTED_CAMS}"
  good=$(count_good_frames || echo 0)
  if (( good >= need )); then
    log "live frames already available good=$good need=$need"
    return 0
  fi
  log "only $good/$need live frames so far"
  if [[ "$ENABLE_ROUTER_REINIT" != "1" ]]; then
    if (( good >= 1 )); then
      log "proceeding with partial live set (router reinit disabled)"
      return 0
    fi
    log "no live frames and router reinit disabled"
    return 1
  fi
  log "insufficient live frames - temporarily opening camera WAN block for ONVIF reinit"
  router_set_cam_wan_block 0
  local i
  for i in $(seq 1 20); do
    sleep 3
    good=$(count_good_frames || echo 0)
    log "reinit wait i=$i good=$good need=$need"
    if (( good >= need )); then
      break
    fi
  done
  log "re-enabling camera WAN block"
  router_set_cam_wan_block 1
  sleep 2
  good=$(count_good_frames || echo 0)
  if (( good < 1 )); then
    return 1
  fi
  if (( good < need )); then
    log "WARN: still only $good/$need after reinit - will post what is live and flag missing"
  fi
  return 0
}

if systemctl is-active --quiet bmess-alert-listener; then
  log "alert listener already active"
else
  log "starting bmess-alert-listener"
  sudo systemctl start bmess-alert-listener
  sleep 3
fi
if ! systemctl is-active --quiet bmess-alert-listener; then
  log "ERROR: alert listener failed to start"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - alert listener not active"
  exit 1
fi

# Verify listener is actually accepting webhooks on 5050
if ! curl -fsS --max-time 5 "http://127.0.0.1:5050/health" >/tmp/alert_listener_health.json; then
  log "ERROR: alert listener health check failed on :5050"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - listener not healthy on port 5050"
  exit 7
fi
log "alert listener health OK: $(tr -d '\n' </tmp/alert_listener_health.json | head -c 200)"

# End-to-end self-check: hit /alert for cam1 (rate-limited path still returns ok; photo may send)
if ! curl -fsS --max-time 5 "http://127.0.0.1:5050/alert?oid=1&name=SelfCheck%20Camera%201" >/tmp/alert_selfcheck.txt; then
  log "ERROR: alert self-check webhook failed"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - /alert webhook self-check failed"
  exit 8
fi
log "alert webhook self-check OK: $(tr -d '\n' </tmp/alert_selfcheck.txt)"

if ! curl -fsS --max-time 5 "${AGENT_DVR}/command.cgi?cmd=getStatus" >/tmp/advr_status.json; then
  log "ERROR: Agent DVR not responding"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - Agent DVR unreachable"
  exit 2
fi

if ! ensure_live_frames; then
  log "ERROR: could not obtain live frames"
  send_text "WARNING ${SITE_NAME}: after-hours listener active but no live camera frames available. No photos sent."
  exit 5
fi

export AGENT_DVR SNAP_MIN_BYTES="$MIN_BYTES"
ts="$(date +%Y%m%d-%H%M%S)"
outdir="/tmp/snaps/afterhours-${ts}"
mkdir -p "$outdir"

mapfile -t CAM_LINES < <(discover_expected_cams)

if (( ${#CAM_LINES[@]} == 0 )); then
  log "ERROR: no cameras discovered"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - no cameras discovered"
  exit 3
fi

ok_files=()
ok_labels=()
fail_notes=()
live_map_parts=()

for line in "${CAM_LINES[@]}"; do
  alias=${line%%|*}; rest=${line#*|}
  oid=${rest%%|*}; rest=${rest#*|}
  name=${rest%%|*}; rest=${rest#*|}
  res=${rest%%|*}; connected=${rest#*|}
  dest="${outdir}/${alias}.jpg"
  live_map_parts+=("${alias}=OID${oid}/${name}")
  if [[ "$connected" != "1" ]]; then
    fail_notes+=("${alias}/OID ${oid} offline")
    log "FAIL $alias oid=$oid offline (not connected in Agent DVR)"
    continue
  fi
  if AGENT_DVR="$AGENT_DVR" "$SNAP_SH" "$alias" "$dest" full; then
    ok_files+=("$dest")
    ok_labels+=("${alias} (OID ${oid} / ${name})")
    log "OK snap $alias oid=$oid"
  else
    fail_notes+=("${alias}/OID ${oid} blank")
    log "FAIL snap $alias oid=$oid blank/error"
  fi
done

if (( ${#ok_files[@]} == 0 )); then
  log "ERROR: all snapshots blank/failed"
  send_text "WARNING ${SITE_NAME}: listener active but ALL camera snapshots failed/blank. No photos sent. Failed: ${fail_notes[*]}"
  exit 4
fi

live_map=$(IFS=', '; echo "${live_map_parts[*]}")

status_line="After-hours monitoring active on ${SITE_NAME} - motion alerts ON."
if (( ${#fail_notes[@]} > 0 )); then
  status_line+=" ${#ok_files[@]}/${EXPECTED_CAMS} cameras checked in."
  status_line+=" MISSING: ${fail_notes[*]}."
else
  status_line+=" All ${#ok_files[@]} live cameras checked in."
fi
status_line+=" Live map: ${live_map}."
send_text "$status_line"
log "sent status text"

idx=0
for f in "${ok_files[@]}"; do
  cap="${ok_labels[$idx]}"
  send_photo "$f" "$cap"
  log "sent photo $cap"
  idx=$((idx+1))
done

ok_count=${#ok_files[@]}
fail_count=${#fail_notes[@]}
log "done ok=$ok_count fail=$fail_count expected=$EXPECTED_CAMS"

if (( ok_count < EXPECTED_CAMS )); then
  echo "AFTER_HOURS_PARTIAL site=$SITE_NAME ok=$ok_count fail=$fail_count expected=$EXPECTED_CAMS"
  exit 6
fi

echo "AFTER_HOURS_OK site=$SITE_NAME ok=$ok_count fail=$fail_count"
exit 0
