#!/bin/bash
# boot_notify.sh — Smart boot notification to Operator DM
# Detects: new location vs normal reboot vs self-heal
# Fires from bmess-location-reminder.service after network is up

TELEGRAM_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
ADDAM_CHAT="REBUILD_BMESS_CHAT_ID_6_END"
STATE_FILE="/home/bmesecurity/.openclaw/workspace/memory/last_gateway.txt"

send_dm() {
    curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
        --data-urlencode "chat_id=${ADDAM_CHAT}" \
        --data-urlencode "text=$1" \
        > /dev/null 2>&1
}

# Wait for real internet
for i in {1..12}; do
    curl -s --max-time 5 https://1.1.1.1 > /dev/null 2>&1 && break
    sleep 5
done

# Get current gateway
CURRENT_GW=$(ip route | grep default | awk '{print $3}' | head -1)
UPTIME_SECS=$(awk '{print int($1)}' /proc/uptime)

# Read last known gateway
LAST_GW=""
[ -f "$STATE_FILE" ] && LAST_GW=$(cat "$STATE_FILE")

# Save current gateway
echo "$CURRENT_GW" > "$STATE_FILE"

# Determine situation
if [ "$CURRENT_GW" != "REBUILD_ADDRESS_9_END" ]; then
    # Not on Opal at all
    send_dm "👁️ Argus rebooted but I'm NOT on the Opal network.
Gateway: ${CURRENT_GW}
WiFi: $(iwgetid -r 2>/dev/null || echo unknown)
Cameras unreachable. Manual network fix needed."

elif [ "$UPTIME_SECS" -lt 300 ] && [ -n "$LAST_GW" ]; then
    # Fresh boot (under 5 min) — likely a move or unplanned outage
    # Check if this might be a new location by checking cam connectivity
    CAM_STATUS=$(curl -s --max-time 5 "http://localhost:8090/command.cgi?cmd=getObjects" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    connected = sum(1 for o in d.get('objectList',[]) if o.get('typeID')==2 and o.get('data',{}).get('connected'))
    total = sum(1 for o in d.get('objectList',[]) if o.get('typeID')==2)
    print(f'{connected}/{total} cams online')
except:
    print('AgentDVR not ready yet')
" 2>/dev/null)

    send_dm "👁️ Argus is back up — looks like a move or unplanned reboot.
Uptime: ${UPTIME_SECS}s
Network: Opal ✅ (${CURRENT_GW})
${CAM_STATUS}

If this is a new location, let me know and I'll run setup."
else
    # Normal boot / self-heal — just a quick ping, no drama
    send_dm "👁️ Argus online. Opal ✅ | Uptime ${UPTIME_SECS}s"
fi
