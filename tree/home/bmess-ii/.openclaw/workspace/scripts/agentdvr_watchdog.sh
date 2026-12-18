#!/bin/bash
# agentdvr_watchdog.sh — Auto-reconnect cameras that drop from Agent DVR
# Runs every 5 minutes via cron.
# Standard BMESS deployment script (Argus / Sentry / Ranger).
#
# Per-host config (set before deploying):
#   BOT  — Telegram bot token for this site
#   CHAT — Telegram chat_id (operator DM)
#   CAMERA_OIDS — Agent DVR camera object IDs at this site (default 4 5 6 7)
#
# How it works:
#   - Grabs a frame from each OID via /grab.jpg
#   - If frame is < 1KB the stream is dead → fires cmd=disconnect then cmd=connect
#   - Sends a single Telegram alert (1hr cooldown) when any cam was kicked
#   - 100% local, no API costs

BOT="${BMESS_BOT_TOKEN:-CHANGE_ME}"
CHAT="${BMESS_CHAT_ID:-CHANGE_ME}"
CAMERA_OIDS="${BMESS_CAMERA_OIDS:-4 5 6 7}"
ALERT_COOLDOWN="/tmp/agentdvr_alert_cooldown"

RECONNECTED=""

for OID in $CAMERA_OIDS; do
  SNAP=$(curl -s "http://localhost:8090/grab.jpg?oid=${OID}&ot=2" -o /tmp/wd_cam${OID}.jpg -w "%{http_code}" 2>/dev/null)
  SIZE=$(stat -c%s /tmp/wd_cam${OID}.jpg 2>/dev/null || echo 0)

  if [ "$SIZE" -lt 1000 ]; then
    curl -s "http://localhost:8090/command.cgi?cmd=disconnect&oid=${OID}&ot=2" > /dev/null
    sleep 2
    curl -s "http://localhost:8090/command.cgi?cmd=connect&oid=${OID}&ot=2" > /dev/null
    RECONNECTED="${RECONNECTED} OID${OID}"
  fi
done

if [ -n "$RECONNECTED" ]; then
  NOW=$(date +%s)
  LAST=$(cat "$ALERT_COOLDOWN" 2>/dev/null || echo 0)
  if [ $(( NOW - LAST )) -gt 3600 ]; then
    curl -s -X POST "https://api.telegram.org/bot${BOT}/sendMessage" \
      -d "chat_id=${CHAT}" \
      -d "text=👁️ Auto-reconnected cameras:${RECONNECTED} — back online." \
      --max-time 10 > /dev/null
    echo "$NOW" > "$ALERT_COOLDOWN"
  fi
fi
