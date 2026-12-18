#!/bin/bash
# Keepalive — pings 8.8.8.8 every 30s to keep hotspot connection alive
# Alerts Operator via Telegram when packet loss hits threshold
# No OpenClaw, no API calls — raw curl to Telegram bot only

BOT_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
CHAT_ID="REBUILD_BMESS_CHAT_ID_6_END"
ALERTS_ENABLED=true
TARGET="8.8.8.8"
PING_INTERVAL=30         # seconds between pings
WINDOW=9                 # rolling window size (9 pings = ~4.5 min)
LOSS_THRESHOLD=50        # alert at 50% loss
RECOVERY_THRESHOLD=15    # clear alert when loss drops below 15%
# NOTE: healthchecks.io ping is handled by cron (*/2 * * * *), NOT here.
# Cron fires independently of OpenClaw — catches crashes, hangs, and agent freezes.

# Ring buffer for results (1=success, 0=fail)
declare -a RESULTS
for i in $(seq 0 $((WINDOW-1))); do RESULTS[$i]=1; done
INDEX=0
ALERT_SENT=0

send_telegram() {
    local msg="$1"
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d "chat_id=${CHAT_ID}" \
        -d "text=${msg}" \
        --max-time 10 > /dev/null 2>&1
}

echo "[$(date)] Keepalive started. Window=${WINDOW} pings, threshold=${LOSS_THRESHOLD}%"

while true; do
    # Ping once
    if ping -c 1 -W 3 "$TARGET" > /dev/null 2>&1; then
        RESULTS[$INDEX]=1
    else
        RESULTS[$INDEX]=0
    fi

    INDEX=$(( (INDEX + 1) % WINDOW ))

    # Calculate loss %
    FAILS=0
    for val in "${RESULTS[@]}"; do
        [ "$val" -eq 0 ] && ((FAILS++))
    done
    LOSS=$(( (FAILS * 100) / WINDOW ))

    # Alert logic
    if [ "$ALERTS_ENABLED" = "true" ] && [ "$LOSS" -ge "$LOSS_THRESHOLD" ] && [ "$ALERT_SENT" -eq 0 ]; then
        MSG="⚠️ Argus connectivity warning%0A${LOSS}% packet loss to 8.8.8.8 over last ${WINDOW} pings%0ACurrent time: $(date '+%H:%M:%S')%0AMonitoring for full outage..."
        send_telegram "$MSG"
        echo "[$(date)] ALERT SENT — ${LOSS}% loss"
        ALERT_SENT=1
    elif [ "$ALERTS_ENABLED" = "true" ] && [ "$LOSS" -lt "$RECOVERY_THRESHOLD" ] && [ "$ALERT_SENT" -eq 1 ]; then
        MSG="✅ Argus connection restored%0APacket loss back to ${LOSS}% — all clear%0ATime: $(date '+%H:%M:%S')"
        send_telegram "$MSG"
        echo "[$(date)] RECOVERY SENT — ${LOSS}% loss"
        ALERT_SENT=0
    fi

    sleep "$PING_INTERVAL"
done
