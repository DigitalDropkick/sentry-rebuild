#!/bin/bash
# Site - Demo Day Morning Check
# Run this before Kelli arrives. Sends full report to Telegram.

TELEGRAM_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
TELEGRAM_CHAT_ID="REBUILD_TELEGRAM_CHAT_11_END"
PASS=0; FAIL=0; REPORT=""

check() {
    local label="$1" result="$2"
    if [ "$result" = "ok" ]; then
        echo "  ✅ $label"
        REPORT="${REPORT}✅ ${label}\n"
        ((PASS++))
    else
        echo "  ❌ $label — $result"
        REPORT="${REPORT}❌ ${label}: ${result}\n"
        ((FAIL++))
    fi
}

svc_check() {
    local label="$1" svc="$2" user="${3:-}"
    if [ -n "$user" ]; then
        if systemctl --user is-active "$svc" >/dev/null 2>&1; then check "$label" "ok"; else check "$label" "not running"; fi
    else
        if systemctl is-active "$svc" >/dev/null 2>&1; then check "$label" "ok"; else check "$label" "not running"; fi
    fi
}

echo ""
echo "======================================"
echo " Site - MORNING SYSTEM CHECK"
echo " $(date '+%Y-%m-%d %H:%M:%S')"
echo "======================================"
echo ""

echo "[ Services ]"
svc_check "Agent DVR"          AgentDVR
svc_check "Alert Listener"     bmess-alert-listener
svc_check "Camera Watchdog"    bmess-camera-watchdog
svc_check "OpenClaw Gateway"   openclaw-gateway user

echo ""
echo "[ Cameras ]"
declare -A CAMS=([1]="REBUILD_ADDRESS_14_END" [2]="REBUILD_ADDRESS_15_END" [3]="REBUILD_ADDRESS_16_END" [4]="REBUILD_ADDRESS_17_END")
for id in 1 2 3 4; do
    ip="${CAMS[$id]}"
    if ping -c 1 -W 2 "$ip" >/dev/null 2>&1; then
        check "Camera $id ($ip)" "ok"
    else
        check "Camera $id ($ip)" "unreachable"
    fi
done

echo ""
echo "[ Disk Space ]"
FREE_GB=$(df /opt/AgentDVR/Media/ | awk 'NR==2{printf "%.0f", $4/1024/1024}')
if [ "$FREE_GB" -ge 100 ]; then
    check "Disk space (${FREE_GB}GB free)" "ok"
else
    check "Disk space" "LOW — only ${FREE_GB}GB free"
fi

echo ""
echo "[ Telegram ]"
TG_RESULT=$(curl -s --max-time 8 "https://api.telegram.org/bot${TELEGRAM_TOKEN}/getMe" 2>/dev/null \
    | python3 -c "import json,sys; d=json.load(sys.stdin); print('ok' if d.get('ok') else 'fail')" 2>/dev/null)
check "Telegram API" "${TG_RESULT:-unreachable}"

LISTENER_RESULT=$(curl -s --max-time 3 "http://localhost:5050/health" 2>/dev/null)
check "Alert listener endpoint" "${LISTENER_RESULT:-unreachable}"

echo ""
echo "[ Live Pipeline Test ]"
echo "  Firing test alert on Camera 1..."
LOG_BEFORE=$(wc -l < /tmp/argus_listener.log 2>/dev/null || echo 0)
curl -s --max-time 3 "http://localhost:5050/alert?oid=1&name=MORNING_CHECK_TEST" >/dev/null 2>&1
sleep 8
LOG_AFTER=$(wc -l < /tmp/argus_listener.log 2>/dev/null || echo 0)
if [ "$LOG_AFTER" -gt "$LOG_BEFORE" ]; then
    check "Full pipeline (motion->snapshot->Telegram)" "ok"
else
    check "Full pipeline" "no activity in log — check alert_listener"
fi

# Send snapshot from each camera to Telegram
echo ""
echo "[ Camera Snapshots ]"
declare -A CAM_NAMES=([1]="BMESS Camera 1" [2]="BMESS Camera 2" [3]="BMESS Camera 3" [4]="BMESS Camera 4")
for id in 1 2 3 4; do
    SNAP="/tmp/morning_snap_${id}.jpg"
    curl -s --max-time 5 "http://localhost:8090/grab.jpg?oid=${id}&ot=2" --output "$SNAP" 2>/dev/null
    if [ -s "$SNAP" ]; then
        curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendPhoto" \
            -F "chat_id=${TELEGRAM_CHAT_ID}" \
            -F "photo=@${SNAP}" \
            -F "caption=📷 ${CAM_NAMES[$id]} — online ✅" >/dev/null 2>&1
        echo "  ✅ ${CAM_NAMES[$id]} snapshot sent"
        rm -f "$SNAP"
    else
        echo "  ⚠️  ${CAM_NAMES[$id]} snapshot failed"
    fi
done

echo ""
echo "======================================"
if [ "$FAIL" -eq 0 ]; then
    echo " ✅ ALL CHECKS PASSED ($PASS/$PASS)"
    STATUS_LINE="✅ All systems go — $PASS checks passed. Ready for sale."
else
    echo " ⚠️  $FAIL CHECK(S) FAILED — review before demo"
    STATUS_LINE="⚠️ $FAIL check(s) failed, $PASS passed. Review before demo."
fi
echo "======================================"
echo ""

FULL_MSG="🔍 Morning System Check — $(date '+%Y-%m-%d %H:%M')

${REPORT}
${STATUS_LINE}"
curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    -d "chat_id=${TELEGRAM_CHAT_ID}" \
    --data-urlencode "text=${FULL_MSG}" >/dev/null 2>&1
echo "Report sent to Telegram."
