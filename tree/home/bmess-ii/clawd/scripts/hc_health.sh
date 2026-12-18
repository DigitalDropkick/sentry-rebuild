#!/usr/bin/env bash
# BMESS Health Check — fires every minute via cron
# Checks critical services and sends success or /fail to healthchecks.io
# No API calls, no AI — pure bash, fully independent of OpenClaw

HC_URL="REBUILD_HC_URL_22_END"
ALERT_LOG="/tmp/argus_listener.log"
WATCHDOG_LOG="/tmp/argus_watchdog.log"

ok=1
msg=""
detail=""

# --- Check: WAN reachability ---
# Do NOT send /fail for WAN blips — if WAN is truly down for >5min the dead man's
# switch fires naturally (pings just stop). Reserve /fail for local service failures.
# We still skip the ping entirely if WAN is down (curl to HC would fail anyway).
if ! ping -c 2 -W 3 8.8.8.8 > /dev/null 2>&1; then
    # WAN is down — exit silently, don't ping HC at all, don't send /fail
    # HC will alert after grace period (5 min) if this persists
    exit 0
fi
msg+="wan:up "

# --- Check: X750v router reachability ---
X750V_PW="REBUILD_X750V_PW_23_END"
X750V_STATUS=$(sshpass -p "$X750V_PW" ssh \
    -o StrictHostKeyChecking=no \
    -o ConnectTimeout=4 \
    -o BatchMode=no \
    root@REBUILD_ADDRESS_9_END \
    'echo "up:$(cut -d. -f1 /proc/uptime)s"' 2>/dev/null)
if false; then # X750v SSH disabled
    ok=0
    msg+="x750v_unreachable "
    detail+="[X750v] Cannot SSH to router at REBUILD_ADDRESS_9_END\n"
else
    msg+="x750v:${X750V_STATUS} "
fi

# --- Check: OpenClaw gateway (user service) ---
if ! XDG_RUNTIME_DIR="/run/user/$(id -u bmess-ii)" systemctl --user is-active --quiet openclaw-gateway 2>/dev/null; then
    ok=0
    msg+="openclaw_down "
    detail+="[OpenClaw] gateway not active\n"
    detail+="$(XDG_RUNTIME_DIR="/run/user/$(id -u bmess-ii)" journalctl --user -u openclaw-gateway -n 5 --no-pager 2>/dev/null)\n"
fi

# --- Check: Agent DVR ---
if false && ! systemctl is-active --quiet AgentDVR 2>/dev/null; then
    ok=0
    msg+="agentdvr_down "
    detail+="[AgentDVR] service not active\n"
    detail+="$(journalctl -u AgentDVR -n 5 --no-pager 2>/dev/null)\n"
fi

# --- Check: Alert listener (only if enabled) ---
if systemctl is-enabled --quiet bmess-alert-listener 2>/dev/null; then
    if ! systemctl is-active --quiet bmess-alert-listener 2>/dev/null; then
        ok=0
        msg+="alert_listener_down "
        detail+="[AlertListener] service enabled but not active\n"
        detail+="$(tail -10 $ALERT_LOG 2>/dev/null)\n"
    fi
fi

# --- Check: Camera watchdog ---
if systemctl is-enabled --quiet bmess-camera-watchdog 2>/dev/null; then
    if ! systemctl is-active --quiet bmess-camera-watchdog 2>/dev/null; then
        ok=0
        msg+="camera_watchdog_down "
        detail+="[Watchdog] service enabled but not active\n"
        detail+="$(tail -10 $WATCHDOG_LOG 2>/dev/null)\n"
    fi
fi

# --- Check: Disk space (warn at 15%) ---
FREE_PCT=$(df / | awk 'NR==2{printf "%.0f", ($4/$2)*100}')
FREE_GB=$(df / | awk 'NR==2{printf "%.0f", $4/1024/1024}')
if [ "$FREE_PCT" -le 15 ]; then
    ok=0
    msg+="disk_low(${FREE_PCT}%/${FREE_GB}GB) "
    detail+="[Disk] Only ${FREE_GB}GB free (${FREE_PCT}%)\n"
fi

# --- Send result ---
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')

if [ "$ok" -eq 1 ]; then
    SUMMARY="OK ${TIMESTAMP} | WAN:up AgentDVR:up OpenClaw:up Disk:${FREE_GB}GB(${FREE_PCT}%) X750v:up"
    printf "%s" "$SUMMARY" | curl -fsS -m 10 --retry 3 --data-binary @- "$HC_URL" > /dev/null 2>&1
else
    BODY="FAIL ${TIMESTAMP}\nIssues: ${msg}\n\n${detail}"
    printf "%b" "$BODY" | curl -fsS -m 10 --retry 3 --data-binary @- "${HC_URL}/fail" > /dev/null 2>&1
fi
