#!/usr/bin/env bash
# after_hours_watchdog.sh - 19:02 verification that after-hours arm succeeded
set -euo pipefail
SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
SCRIPT=/home/bmess-ii/.openclaw/workspace/scripts/after_hours_start.sh
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-REBUILD_TELEGRAM_CHAT_ID_2_END}"
ADDAM_DM="REBUILD_BMESS_CHAT_ID_6_END"
if [[ -z "$TELEGRAM_TOKEN" && -f "$SCRIPT" ]]; then
  TELEGRAM_TOKEN=$(python3 - <<'PY2'
import re
from pathlib import Path
t = Path("/home/bmess-ii/.openclaw/workspace/scripts/after_hours_start.sh").read_text()
m = re.search(r'TELEGRAM_TOKEN="\$\{TELEGRAM_TOKEN:-([^}]+)\}"', t)
print(m.group(1) if m else "")
PY2
)
fi
log(){ echo "[$(date "+%F %T")] after_hours_watchdog: $*"; }
send(){
  local chat="$1" text="$2"
  python3 - "$TELEGRAM_TOKEN" "$chat" "$text" <<'PY2'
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
    print(r.read().decode()[:200])
PY2
}
fail=0
notes=()
if ! systemctl is-active --quiet bmess-alert-listener; then
  fail=1; notes+=("listener_inactive")
fi
if ! curl -fsS --max-time 5 http://127.0.0.1:5050/health >/tmp/ah_wd_health.json; then
  fail=1; notes+=("health_fail")
fi
if ! curl -fsS --max-time 5 "http://localhost:8090/command.cgi?cmd=getStatus" >/tmp/ah_wd_dvr.json; then
  fail=1; notes+=("dvr_down")
fi
TODAY=$(date +%F)
if ! grep -q "$TODAY .*after_hours_start" /tmp/after_hours_start.log 2>/dev/null; then
  fail=1; notes+=("no_start_success_log")
fi
conn=$(python3 - <<'PY2'
import json, urllib.request
try:
    d = json.loads(urllib.request.urlopen("http://localhost:8090/command.cgi?cmd=getObjects&ot=2", timeout=8).read())
    print(sum(1 for o in d.get("objectList", []) if o.get("typeID") == 2 and (o.get("data") or {}).get("connected")))
except Exception:
    print(0)
PY2
)
if [[ "$conn" -lt 1 ]]; then
  fail=1; notes+=("no_cameras_connected")
fi
if [[ $fail -eq 0 ]]; then
  msg="Sentry after-hours watchdog 19:02: OK — listener up, health OK, DVR up, ${conn}/4 cams connected."
  log "$msg"
  send "$ADDAM_DM" "$msg" || true
  exit 0
else
  msg="Sentry after-hours watchdog 19:02: FAIL — ${notes[*]} (connected=${conn}). Check /tmp/after_hours_start.log"
  log "$msg"
  send "$ADDAM_DM" "WARNING $msg" || true
  send "$TELEGRAM_CHAT_ID" "WARNING ${SITE_NAME}: after-hours arm verification FAILED (${notes[*]})." || true
  exit 1
fi
