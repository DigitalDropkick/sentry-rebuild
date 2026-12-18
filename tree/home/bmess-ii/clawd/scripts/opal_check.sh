#!/bin/bash
# Checks if connected to Opal (192.168.8.x) via ethernet.
# If not, splashes a desktop banner every 30 minutes.

GATEWAY=$(ip route | grep default | awk '{print $3}' | head -1)
IFACE=$(ip route | grep default | awk '{print $5}' | head -1)

if [[ "$GATEWAY" == 192.168.8.* ]] && [[ "$IFACE" == "enp1s0" ]]; then
    # On Opal ethernet — all good, exit silently
    exit 0
fi

# Not on Opal — show banner
export DISPLAY=:0
export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus

/usr/bin/notify-send \
    --urgency=critical \
    --icon=network-error \
    --app-name="Argus" \
    "⚠️ NOT ON OPAL NETWORK" \
    "Connect: Hotspot → Ethernet → Opal → Ethernet → Argus\nCurrently on: ${IFACE} via ${GATEWAY}"
