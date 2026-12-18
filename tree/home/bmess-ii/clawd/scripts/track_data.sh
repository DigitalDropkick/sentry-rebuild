#!/bin/bash
# track_data.sh — Cellular data usage tracker for X750v (5GB SIM)
# Runs every 6 hours via cron. Handles router reboots gracefully.
# Log: /home/bmesecurity/.openclaw/workspace/cellular_usage.log
# State: /tmp/argus_data_state (last known RX/TX bytes)

LOG="/home/bmesecurity/.openclaw/workspace/cellular_usage.log"
STATE="/tmp/argus_data_state"
ROUTER_PW="REBUILD_X750V_PW_23_END"
PLAN_GB=10
PLAN_BYTES=$((PLAN_GB * 1024 * 1024 * 1024))

# Pull current wwan0 stats from router
RAW=$(sshpass -p "$ROUTER_PW" ssh -o StrictHostKeyChecking=no -o ConnectTimeout=6 root@REBUILD_ADDRESS_9_END \
    'ifconfig wwan0 2>/dev/null | grep "RX bytes"' 2>/dev/null)

if [ -z "$RAW" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ERROR: Could not reach X750v" >> "$LOG"
    exit 1
fi

# Parse RX and TX bytes
CUR_RX=$(echo "$RAW" | grep -oP 'RX bytes:\K[0-9]+')
CUR_TX=$(echo "$RAW" | grep -oP 'TX bytes:\K[0-9]+')

if [ -z "$CUR_RX" ] || [ -z "$CUR_TX" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ERROR: Could not parse wwan0 bytes" >> "$LOG"
    exit 1
fi

# Load previous state (last RX, last TX, cumulative total bytes)
if [ -f "$STATE" ]; then
    LAST_RX=$(sed -n '1p' "$STATE")
    LAST_TX=$(sed -n '2p' "$STATE")
    CUMULATIVE=$(sed -n '3p' "$STATE")
else
    LAST_RX=0
    LAST_TX=0
    CUMULATIVE=0
fi

# Calculate delta (handle router reboot — if current < last, treat last as 0)
if [ "$CUR_RX" -ge "$LAST_RX" ]; then
    DELTA_RX=$((CUR_RX - LAST_RX))
else
    DELTA_RX=$CUR_RX
fi

if [ "$CUR_TX" -ge "$LAST_TX" ]; then
    DELTA_TX=$((CUR_TX - LAST_TX))
else
    DELTA_TX=$CUR_TX
fi

DELTA_TOTAL=$((DELTA_RX + DELTA_TX))
CUMULATIVE=$((CUMULATIVE + DELTA_TOTAL))

# Save state
printf "%s\n%s\n%s\n" "$CUR_RX" "$CUR_TX" "$CUMULATIVE" > "$STATE"

# Human-readable sizes
hr() {
    local bytes=$1
    if [ "$bytes" -ge $((1024*1024*1024)) ]; then
        echo "$(echo "scale=2; $bytes/1073741824" | bc) GB"
    elif [ "$bytes" -ge $((1024*1024)) ]; then
        echo "$(echo "scale=1; $bytes/1048576" | bc) MB"
    else
        echo "$(echo "scale=0; $bytes/1024" | bc) KB"
    fi
}

TOTAL_HR=$(hr $CUMULATIVE)
PLAN_PCT=$(echo "scale=2; $CUMULATIVE * 100 / $PLAN_BYTES" | bc)
REMAINING_BYTES=$((PLAN_BYTES - CUMULATIVE))
REMAINING_HR=$(hr $REMAINING_BYTES)
SESSION_HR=$(hr $DELTA_TOTAL)

# Append to log
cat >> "$LOG" << EOF
[$(date '+%Y-%m-%d %H:%M:%S')] Used this period: ${SESSION_HR} | Cumulative: ${TOTAL_HR} / ${PLAN_GB}GB (${PLAN_PCT}%) | Remaining: ${REMAINING_HR}
EOF

# Alert if over 80%
if (( $(echo "$PLAN_PCT > 80" | bc -l) )); then
    BOT_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d "chat_id=REBUILD_BMESS_CHAT_ID_6_END" \
        -d "text=⚠️ Argus: Cellular data at ${PLAN_PCT}% of ${PLAN_GB}GB plan. ${REMAINING_HR} remaining." \
        --max-time 10 > /dev/null 2>&1
fi
