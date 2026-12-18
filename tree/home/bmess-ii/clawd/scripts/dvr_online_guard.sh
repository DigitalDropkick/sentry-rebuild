#!/usr/bin/env bash
# dvr_online_guard.sh
# Boot / back-online guard for Sentry:
#   1) Maximized Firefox on Agent DVR live view
#   2) Prove all cameras are actually writing video to disk
#   3) On-screen reminder to confirm the red recording dots
#
# --boot  always run the full check (graphical login / new location)
# --tick  timer mode: full check only if last-online gap >= 30 minutes
# --force full check regardless of gap
set -euo pipefail

MODE="${1:---tick}"
SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
VIDEO_ROOT="${VIDEO_ROOT:-/home/bmess-ii/agentdvr/Media/WebServerRoot/Media/video}"
LIVE_URL="${LIVE_URL:-http://localhost:8090/#Live}"
STATE_FILE="${STATE_FILE:-/home/bmess-ii/clawd/memory/online-guard-state.json}"
LOG_FILE="${LOG_FILE:-/tmp/dvr_online_guard.log}"
LOCK_FILE="${LOCK_FILE:-/tmp/dvr_online_guard.lock}"
GAP_SECS="${GAP_SECS:-1800}"
EXPECTED_CAMS="${EXPECTED_CAMS:-4}"
GROW_SECS="${GROW_SECS:-5}"
ADDAM_DM="${ADDAM_DM:-REBUILD_OPERATOR_DM_END}"
TOKEN_SCRIPT="${TOKEN_SCRIPT:-/home/bmess-ii/clawd/scripts/after_hours_start.sh}"

export DISPLAY="${DISPLAY:-:0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/1000}"
if [[ -z "${XAUTHORITY:-}" ]]; then
  for a in /run/user/1000/gdm/Xauthority /run/user/1000/.Xauthority; do
    if [[ -f "$a" ]]; then export XAUTHORITY="$a"; break; fi
  done
fi

log() { echo "[$(date '+%F %T')] dvr_online_guard: $*" | tee -a "$LOG_FILE"; }

now_epoch() { date +%s; }

mkdir -p "$(dirname "$STATE_FILE")" "$(dirname "$LOG_FILE")"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log "another guard is running — skip"
  exit 0
fi

read_state() {
  python3 - "$STATE_FILE" <<'PY'
import json, os, sys
p = sys.argv[1]
if not os.path.exists(p):
    print("0")
    raise SystemExit
try:
    d = json.load(open(p))
    print(int(d.get("lastOnlineEpoch") or 0))
except Exception:
    print("0")
PY
}

write_state() {
  local last="$1" gap="$2" result="$3"
  python3 - "$STATE_FILE" "$last" "$gap" "$result" <<'PY'
import json, sys, time
p, last, gap, result = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
d = {}
try:
    d = json.load(open(p))
except Exception:
    d = {}
d.update({
    "lastOnlineEpoch": last,
    "lastGapSecs": gap,
    "lastResult": result,
    "lastCheckIso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
})
if result != "tick-only":
    d["lastFullCheckEpoch"] = last
    d["lastFullCheckIso"] = d["lastCheckIso"]
open(p, "w").write(json.dumps(d, indent=2) + "\n")
PY
}

telegram_dm() {
  local text="$1"
  python3 - "$TOKEN_SCRIPT" "$ADDAM_DM" "$text" <<'PY'
import re, sys, json, urllib.request
from pathlib import Path
script, chat, text = sys.argv[1], sys.argv[2], sys.argv[3]
t = Path(script).read_text()
m = re.search(r'TELEGRAM_TOKEN="\$\{TELEGRAM_TOKEN:-([^}]+)\}"', t)
token = m.group(1) if m else ""
if not token:
    raise SystemExit("no telegram token")
body = json.dumps({"chat_id": chat, "text": text}).encode()
req = urllib.request.Request(
    "https://api.telegram.org/bot%s/sendMessage" % token,
    data=body,
    headers={"Content-Type": "application/json"},
    method="POST",
)
urllib.request.urlopen(req, timeout=20).read()
PY
}

wait_dvr() {
  local i
  for i in $(seq 1 30); do
    if curl -fsS --max-time 3 "${AGENT_DVR}/command.cgi?cmd=getStatus" >/dev/null; then
      return 0
    fi
    sleep 2
  done
  return 1
}

ensure_firefox_live() {
  if ! command -v firefox >/dev/null; then
    log "ERROR: firefox not installed"
    return 1
  fi
  if xdotool search --onlyvisible --class firefox >/dev/null 2>&1; then
    firefox "$LIVE_URL" >/dev/null 2>&1 || true
  else
    firefox --new-window "$LIVE_URL" >/dev/null 2>&1 &
  fi
  local tries id geom w h
  for tries in $(seq 1 15); do
    id=$(xdotool search --onlyvisible --class firefox 2>/dev/null | tail -1 || true)
    if [[ -n "${id:-}" ]]; then
      xdotool windowactivate --sync "$id" >/dev/null 2>&1 || true
      geom=$(xdpyinfo 2>/dev/null | awk '/dimensions:/{print $2; exit}')
      w=${geom%x*}; h=${geom#*x}
      if [[ -n "${w:-}" && -n "${h:-}" ]]; then
        xdotool windowmove "$id" 0 0 >/dev/null 2>&1 || true
        xdotool windowsize "$id" "$w" "$h" >/dev/null 2>&1 || true
      fi
      log "firefox aimed at $LIVE_URL (window $id)"
      return 0
    fi
    sleep 1
  done
  log "WARN: firefox window not found after launch"
  return 1
}

show_red_dot_reminder() {
  local extra="$1"
  local text="Sentry recording check

Please look at the live camera grid.

Each camera should show a small RED recording dot.

If a camera has no red dot, it is NOT recording.

${extra}"
  if [[ -n "${DISPLAY:-}" ]] && command -v zenity >/dev/null; then
    zenity --warning --title="Sentry — check the red dots" --width=520 --timeout=45 --text="$text" >/dev/null 2>&1 &
  fi
  if command -v notify-send >/dev/null; then
    notify-send -u critical "Sentry — check the red dots" "Each live camera should show a red recording dot." || true
  fi
}

prove_disk_recording() {
  python3 - "$AGENT_DVR" "$VIDEO_ROOT" "$EXPECTED_CAMS" "$GROW_SECS" <<'PY'
import json, os, sys, time, glob, urllib.request
dvr, root, need, grow = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
problems = []
try:
    data = json.loads(urllib.request.urlopen(dvr + "/command.cgi?cmd=getObjects&ot=2", timeout=8).read())
except Exception as e:
    print("FAIL Agent DVR unreachable:", e)
    raise SystemExit(2)

cams = []
for o in data.get("objectList") or []:
    if o.get("typeID") != 2:
        continue
    x = o.get("data") or {}
    cams.append({
        "id": o.get("id"),
        "name": o.get("name"),
        "connected": bool(x.get("connected")),
        "recording": bool(x.get("recording")),
    })
if len(cams) < need:
    problems.append("API only reports %s/%s cameras" % (len(cams), need))

before = {}
for cam in cams:
    cid = cam["id"]
    if not cam["connected"]:
        problems.append("cam %s %s not connected" % (cid, cam["name"]))
    if not cam["recording"]:
        problems.append("cam %s %s API recording=false" % (cid, cam["name"]))
    matches = glob.glob(os.path.join(root, "**", "%s_*.mkv" % cid), recursive=True)
    matches = [p for p in matches if os.path.isfile(p)]
    if not matches:
        problems.append("cam %s %s has no .mkv files on disk" % (cid, cam["name"]))
        continue
    newest = max(matches, key=os.path.getmtime)
    st = os.stat(newest)
    age = time.time() - st.st_mtime
    if age > 180:
        problems.append("cam %s newest file is %.0fs old: %s" % (cid, age, os.path.basename(newest)))
    before[cid] = {"path": newest, "size": st.st_size, "name": cam["name"]}

if before:
    time.sleep(grow)
    grew = 0
    for cid, info in before.items():
        try:
            sz = os.path.getsize(info["path"])
        except FileNotFoundError:
            problems.append("cam %s file vanished during check: %s" % (cid, info["path"]))
            continue
        delta = sz - info["size"]
        if delta > 1024:
            grew += 1
            print("OK cam %s %s grew %+d bytes (%s)" % (cid, info["name"], delta, os.path.basename(info["path"])))
        else:
            # maybe rolled to a new file
            matches = glob.glob(os.path.join(root, "**", "%s_*.mkv" % cid), recursive=True)
            newest = max(matches, key=os.path.getmtime) if matches else ""
            if newest and newest != info["path"] and os.path.getsize(newest) > 0:
                grew += 1
                print("OK cam %s %s rolled to new file %s" % (cid, info["name"], os.path.basename(newest)))
            else:
                problems.append("cam %s %s file not growing (%s size=%s delta=%s)" % (
                    cid, info["name"], os.path.basename(info["path"]), sz, delta))
    if grew < need:
        problems.append("only %s/%s cameras proved disk writes" % (grew, need))

if problems:
    print("FAIL")
    for p in problems:
        print(" -", p)
    raise SystemExit(1)
print("PASS all %s cameras connected, API recording, and writing to disk" % need)
PY
}

NOW=$(now_epoch)
LAST=$(read_state)
GAP=0
if [[ "$LAST" -gt 0 ]]; then
  GAP=$((NOW - LAST))
fi
if [[ "$GAP" -lt 0 ]]; then GAP=0; fi

RUN_FULL=0
REASON=""
case "$MODE" in
  --boot|--force) RUN_FULL=1; REASON="boot/force" ;;
  --tick)
    if [[ "$LAST" -eq 0 || "$GAP" -ge "$GAP_SECS" ]]; then
      RUN_FULL=1
      REASON="online gap ${GAP}s"
    fi
    ;;
  *) log "unknown mode $MODE"; exit 9 ;;
esac

if [[ "$RUN_FULL" -eq 0 ]]; then
  write_state "$NOW" "$GAP" "tick-only"
  exit 0
fi

log "FULL CHECK ($REASON) last=$LAST gap=${GAP}s"
FAILS=()

if ! wait_dvr; then
  FAILS+=("Agent DVR not responding on :8090")
fi

if [[ -n "${DISPLAY:-}" ]]; then
  ensure_firefox_live || FAILS+=("could not open/maximize Firefox on Agent DVR")
else
  log "no DISPLAY — skipped Firefox"
fi

DISK_OUT=""
if DISK_OUT=$(prove_disk_recording 2>&1); then
  log "disk proof PASS"
  log "$DISK_OUT"
else
  FAILS+=("disk recording proof failed: $DISK_OUT")
  log "disk proof FAIL: $DISK_OUT"
fi

if [[ ${#FAILS[@]} -eq 0 ]]; then
  RESULT="PASS"
  show_red_dot_reminder "Recording proof: PASS — files are growing on disk for all cameras.
Still look for the red dots on Cam 1–4."
  write_state "$NOW" "$GAP" "$RESULT"
  log "done PASS"
  exit 0
fi

RESULT="FAIL"
MSG="${SITE_NAME} recording guard FAIL after ${REASON}:
$(printf ' - %s\n' "${FAILS[@]}")"
log "$MSG"
show_red_dot_reminder "Recording proof: FAIL
${MSG}

Look at the live grid. Missing red dots = not recording."
telegram_dm "WARNING $MSG" || log "telegram dm failed"
write_state "$NOW" "$GAP" "$RESULT"
exit 1
