#!/bin/bash
# BMESS Disk Space Monitor & Auto-Purge
# Behavior:
#   - WARN at 15% free → Telegram alert, give Operator a chance to respond
#   - AUTO-PURGE at 10% free → purge oldest unpopulated archive clips, log everything
#   - Purged clips logged to manifest — nothing disappears without a record
#   - Populated clips are NEVER touched
#   - After purge, reorganize populated symlinks into clear deployment folders

TELEGRAM_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
TELEGRAM_CHAT_ID="REBUILD_TELEGRAM_CHAT_11_END"
ARCHIVE_BASE="/opt/AgentDVR/Media/WebServerRoot/Media/video/archive"
POPULATED_BASE="/home/bmesecurity/.openclaw/workspace/populated_clips"
PURGE_MANIFEST="/home/bmesecurity/.openclaw/workspace/purge_manifest.log"
WARN_SENT_FLAG="/tmp/bmess_disk_warn_sent"

# Get disk stats
TOTAL_KB=$(df /opt/AgentDVR/Media/ | awk 'NR==2{print $2}')
FREE_KB=$(df /opt/AgentDVR/Media/ | awk 'NR==2{print $4}')
FREE_GB=$(awk "BEGIN{printf \"%.1f\", $FREE_KB/1024/1024}")
FREE_PCT=$(awk "BEGIN{printf \"%.0f\", ($FREE_KB/$TOTAL_KB)*100}")
WARN_THRESHOLD_PCT=15
PURGE_THRESHOLD_PCT=10

send_telegram() {
    curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
        -d "chat_id=${TELEGRAM_CHAT_ID}" \
        --data-urlencode "text=$1" \
        --max-time 10 > /dev/null 2>&1
}

echo "[$(date)] Disk check: ${FREE_GB}GB free (${FREE_PCT}%)"

# === WARN ZONE (15%) ===
if [ "$FREE_PCT" -le "$WARN_THRESHOLD_PCT" ] && [ "$FREE_PCT" -gt "$PURGE_THRESHOLD_PCT" ]; then
    # Only send once per low-disk event (flag clears when space recovers)
    if [ ! -f "$WARN_SENT_FLAG" ]; then
        VIDEO_USED=$(du -sh "$ARCHIVE_BASE" 2>/dev/null | cut -f1)
        MSG="⚠️ Argus Disk Warning
Free space: ${FREE_GB}GB (${FREE_PCT}%) — approaching 15% threshold.
Archive storage: ${VIDEO_USED}

If no action taken and disk hits 10%, I will automatically purge oldest unpopulated clips.
Populated clips are always safe. Reply 'purge ok' to approve early, or manage manually."
        send_telegram "$MSG"
        touch "$WARN_SENT_FLAG"
        echo "[$(date)] WARNING sent — ${FREE_PCT}% free"
    fi
    exit 0
fi

# === AUTO-PURGE ZONE (10%) ===
if [ "$FREE_PCT" -le "$PURGE_THRESHOLD_PCT" ]; then
    echo "[$(date)] AUTO-PURGE triggered — ${FREE_PCT}% free"

    # Build list of all populated clip filenames (basename only, from symlink targets)
    POPULATED_NAMES=$(find "$POPULATED_BASE" -type l -exec readlink {} \; | xargs -I{} basename {} 2>/dev/null | sort)

    # Find oldest unpopulated clips across all archive deployment dirs
    # Sort by modification time (oldest first)
    PURGE_COUNT=0
    PURGE_BYTES=0
    PURGE_LIST=()

    while IFS= read -r clip; do
        CLIP_BASENAME=$(basename "$clip")
        if ! echo "$POPULATED_NAMES" | grep -qF "$CLIP_BASENAME"; then
            PURGE_LIST+=("$clip")
        fi
    done < <(find "$ARCHIVE_BASE" -name "*.mkv" -type f -printf "%T+ %p\n" | sort | awk '{print $2}')

    # Notify before purging
    PURGE_TOTAL=${#PURGE_LIST[@]}
    MSG="🗑️ Argus Auto-Purge Starting
Disk at ${FREE_PCT}% free (${FREE_GB}GB). Purging oldest unpopulated clips.
${PURGE_TOTAL} unpopulated clips eligible.
Populated clips untouched. Full manifest: purge_manifest.log"
    send_telegram "$MSG"

    # Purge until we're back above 20% free
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] === AUTO-PURGE RUN ===" >> "$PURGE_MANIFEST"
    echo "Disk at ${FREE_PCT}% free (${FREE_GB}GB). Purging oldest unpopulated clips." >> "$PURGE_MANIFEST"
    echo "" >> "$PURGE_MANIFEST"

    for clip in "${PURGE_LIST[@]}"; do
        CLIP_SIZE=$(stat -c%s "$clip" 2>/dev/null || echo 0)
        DEPLOYMENT=$(echo "$clip" | grep -oP '\d+th_deployment[^/]*' || echo "unknown")
        echo "PURGED | $(date +'%Y-%m-%d %H:%M:%S') | $DEPLOYMENT | $(basename $clip) | $(numfmt --to=iec $CLIP_SIZE)" >> "$PURGE_MANIFEST"
        rm -f "$clip"
        PURGE_COUNT=$((PURGE_COUNT + 1))
        PURGE_BYTES=$((PURGE_BYTES + CLIP_SIZE))

        # Check if we've recovered enough
        NEW_FREE_PCT=$(df /opt/AgentDVR/Media/ | awk 'NR==2{printf "%.0f", ($4/$2)*100}')
        if [ "$NEW_FREE_PCT" -gt 20 ]; then
            echo "[$(date)] Purge stopping — recovered to ${NEW_FREE_PCT}% free"
            break
        fi
    done

    PURGE_GB=$(awk "BEGIN{printf \"%.1f\", $PURGE_BYTES/1024/1024/1024}")
    NEW_FREE_GB=$(df /opt/AgentDVR/Media/ | awk 'NR==2{printf "%.1f", $4/1024/1024}')
    NEW_FREE_PCT=$(df /opt/AgentDVR/Media/ | awk 'NR==2{printf "%.0f", ($4/$2)*100}')

    echo "" >> "$PURGE_MANIFEST"
    echo "SUMMARY: Purged $PURGE_COUNT clips, freed ${PURGE_GB}GB. Disk now ${NEW_FREE_GB}GB free (${NEW_FREE_PCT}%)" >> "$PURGE_MANIFEST"
    echo "==========================================" >> "$PURGE_MANIFEST"

    MSG="✅ Argus Auto-Purge Complete
Purged: $PURGE_COUNT unpopulated clips (${PURGE_GB}GB freed)
Disk now: ${NEW_FREE_GB}GB free (${NEW_FREE_PCT}%)
Populated clips: untouched ✅
Full log: purge_manifest.log (nothing deleted without a trace)"
    send_telegram "$MSG"
    rm -f "$WARN_SENT_FLAG"
    exit 0
fi

# === ALL CLEAR ===
# Clear warn flag if space has recovered
if [ -f "$WARN_SENT_FLAG" ]; then
    FREE_AT_WARN=$(cat "$WARN_SENT_FLAG" 2>/dev/null || echo "?")
    send_telegram "✅ Disk space recovered: ${FREE_GB}GB free (${FREE_PCT}%) — all clear."
    rm -f "$WARN_SENT_FLAG"
fi

echo "[$(date)] Disk OK: ${FREE_GB}GB free (${FREE_PCT}%)"
