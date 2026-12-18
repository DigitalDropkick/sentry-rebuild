#!/bin/bash
# Site - Evidence Clip Flagging
# Usage: flag_clip.sh <camera_id> [reason]
TELEGRAM_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
TELEGRAM_CHAT_ID="REBUILD_TELEGRAM_CHAT_11_END"
EVIDENCE_DIR="/opt/AgentDVR/Media/WebServerRoot/Media/evidence"
VIDEO_BASE="/opt/AgentDVR/Media/WebServerRoot/Media/video"

declare -A CAM_DIRS=([1]="YCYQH" [2]="DLHEK" [3]="NTNLB" [4]="AJSYK")
declare -A CAM_NAMES=([1]="BMESS Camera 1" [2]="BMESS Camera 2" [3]="BMESS Camera 3" [4]="BMESS Camera 4")

CAM_ID="${1:-}"; REASON="${2:-No reason provided}"
if [ -z "$CAM_ID" ] || [ -z "${CAM_DIRS[$CAM_ID]}" ]; then
    echo "Usage: flag_clip.sh <camera_id> [reason]"; exit 1
fi

CAM_DIR="${CAM_DIRS[$CAM_ID]}"; CAM_NAME="${CAM_NAMES[$CAM_ID]}"
LATEST=$(ls -t "$VIDEO_BASE/$CAM_DIR"/*.mkv 2>/dev/null | head -1)
if [ -z "$LATEST" ]; then echo "No clips found for Camera $CAM_ID"; exit 1; fi

mkdir -p "$EVIDENCE_DIR"
TIMESTAMP=$(date '+%Y-%m-%d_%H-%M-%S')
EVIDENCE_FILE="$EVIDENCE_DIR/CAM${CAM_ID}_EVIDENCE_${TIMESTAMP}.mkv"
cp "$LATEST" "$EVIDENCE_FILE"
SIZE=$(du -sh "$EVIDENCE_FILE" | cut -f1)

echo "✅ Clip flagged: $EVIDENCE_FILE ($SIZE)"
echo "   Camera: $CAM_NAME | Reason: $REASON"

MSG="📋 Evidence Clip Flagged
Camera: $CAM_NAME
Flagged at: $(date '+%Y-%m-%d %H:%M:%S')
Reason: $REASON
File: $(basename $EVIDENCE_FILE) ($SIZE)"

curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    -d "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=$MSG" >/dev/null 2>&1
echo "Telegram notified."
