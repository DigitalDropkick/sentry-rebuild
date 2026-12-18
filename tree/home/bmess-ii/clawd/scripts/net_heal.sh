#!/bin/bash
# net_heal.sh — Internet monitoring + alert only
#
# GL-iNet X750v is the sole WAN router (cellular SIM, 50GB plan).
# No mwan3, no multi-WAN failover — single cellular uplink.
# Argus stays on BMESS WiFi (192.168.8.x) at all times.
#
# This script's ONLY job is to:
#   1. Alert Operator when internet goes down
#   2. Alert Operator when it recovers
#   3. Ensure Argus stays on BMESS (reconnect if drifted off)

BOT_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
ADDAM_ID="REBUILD_BMESS_CHAT_ID_6_END"
BMESS_GW="192.168.8."
CHECK_INTERVAL=15
LOGFILE="/var/log/argus-network-heal.log"

DOWN_FLAG="/tmp/net_heal_down"
DOWN_COUNT=0
DOWN_THRESHOLD=3      # ~45s of failures before alerting

send_dm() {
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d "chat_id=${ADDAM_ID}" \
        -d "text=$1" \
        --max-time 10 > /dev/null 2>&1
}

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOGFILE" 2>/dev/null || true
}

internet_ok() {
    curl -s --max-time 4 https://1.1.1.1 > /dev/null 2>&1
}

on_bmess() {
    GATEWAY=$(ip route | grep default | awk '{print $3}' | head -1)
    [[ "$GATEWAY" == ${BMESS_GW}* ]]
}

ensure_on_bmess() {
    if ! on_bmess; then
        log "Not on BMESS — attempting reconnect"
        nmcli dev wifi connect "BMESS" ifname wlo1 > /dev/null 2>&1
        sleep 5
        if on_bmess; then
            log "Reconnected to BMESS"
            send_dm "👁️ Argus: Reconnected to BMESS network."
        else
            log "BMESS reconnect failed — staying put, will retry next cycle"
        fi
    fi
}

log "net_heal started — monitoring every ${CHECK_INTERVAL}s (X750v cellular WAN)"

while true; do
    ensure_on_bmess

    if internet_ok; then
        if [ -f "$DOWN_FLAG" ]; then
            rm -f "$DOWN_FLAG"
            DOWN_COUNT=0
            log "Internet recovered"
            send_dm "✅ Argus: Internet recovered. All clear."
        else
            DOWN_COUNT=0
        fi
    else
        DOWN_COUNT=$((DOWN_COUNT + 1))
        if [ "$DOWN_COUNT" -ge "$DOWN_THRESHOLD" ] && [ ! -f "$DOWN_FLAG" ]; then
            touch "$DOWN_FLAG"
            log "Internet down after ${DOWN_THRESHOLD} checks — cellular WAN may be down"
            send_dm "⚠️ Argus: Internet down (X750v cellular unreachable). Cameras still reachable locally."
        fi
    fi

    sleep "$CHECK_INTERVAL"
done
