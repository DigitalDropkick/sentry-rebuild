#!/bin/bash
# Watches for connection to Opal/BMESS network (192.168.8.x)
# Sends Telegram DM to Operator the first time it detects the switch.

FLAG="/tmp/bmess_network_notified"
GATEWAY=$(ip route | grep default | awk '{print $3}' | head -1)

if [[ "$GATEWAY" == 192.168.8.* ]]; then
    if [ ! -f "$FLAG" ]; then
        touch "$FLAG"
        IFACE=$(ip route | grep default | awk '{print $5}' | head -1)
        curl -s -X POST "https://api.telegram.org/botREBUILD_TELEGRAM_TOKEN_10_END/sendMessage" \
            -d "chat_id=REBUILD_BMESS_CHAT_ID_6_END" \
            -d "text=👁️ Back on the BMESS network. Gateway: ${GATEWAY} via ${IFACE}. Cameras should be reachable." \
            --max-time 10 > /dev/null 2>&1
    fi
else
    # Not on BMESS — clear the flag so it fires again next time we reconnect
    rm -f "$FLAG"
fi
