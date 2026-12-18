#!/bin/bash
# location_reminder.sh
# Fires at every boot — reminds operator to confirm camera zones.
# Sends to BMESS group so whoever is setting up the sale sees it.

TELEGRAM_TOKEN="REBUILD_TELEGRAM_TOKEN_10_END"
TELEGRAM_CHAT="REBUILD_TELEGRAM_CHAT_11_END"
ADDAM_CHAT="REBUILD_BMESS_CHAT_ID_6_END"

# Ping Operator directly first — confirms box is back online
curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
  --data-urlencode "chat_id=${ADDAM_CHAT}" \
  --data-urlencode "text=👁️ Argus is back online." \
  > /dev/null 2>&1

MESSAGE="👁️ Argus is online and ready.

📍 IMPORTANT — before the sale starts, please take 2 minutes to tell me what each camera is watching. This helps me understand the space and alert accurately all day.

Just send me a message like this:

Camera 1 is pointing at the front door and entry hallway
Camera 2 is at the jewelry table and checkout counter
Camera 3 is in the back bedroom with the furniture
Camera 4 is covering the main living room browsing area

For each camera, tell me:
  • What room or area it covers
  • What's in the center of the frame (the main thing it watches)
  • Whether it covers any high-value items like jewelry, silver, or small antiques
  • Any blind spots or areas it can't see

If you're at the same location as last time, just reply: same location

Once you've sent the camera descriptions, also run the baseline check:
  • Start Sale — then immediately send: run baseline
  This lets me learn what normal looks like at this specific site before the doors open.

The better I understand the space, the sharper my eyes. 👁️"

curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
  --data-urlencode "chat_id=${TELEGRAM_CHAT}" \
  --data-urlencode "text=${MESSAGE}" \
  > /tmp/location_reminder.log 2>&1
