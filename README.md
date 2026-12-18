# Sentry recovery

Private Digital Dropkick source snapshot from 2026-12-17. Use on an isolated replacement host. The checkout contains 50 sanitized files plus inventory and checks. It cannot restore credentials, recordings, live state or the agent's private instructions on its own.

## Verify the checkout

```bash
python3 rebuild.py
python3 rebuild.py --stage "$HOME/sentry-stage"
```

Use a new destination. The second command writes a private directory of templates. It refuses an existing destination. It never installs packages, starts services or runs captured scripts. The first command checks hashes, inventory, Python compilation, shell syntax and setting references. Hashes cover sanitized files. Review any mismatch before proceeding.

## Bring up a spare system

1. Install Ubuntu 24.04.4 LTS on x86_64. Set the timezone to `America/New_York`. Create `bmess-ii` with home `/home/bmess-ii` and a desktop session. Check storage capacity, video mount paths, retention and hardware acceleration. Keep the old disk intact. Disable external notifications, remote commands and scheduled tasks during testing.
2. Consult `host.json` for selected packages and versions. Begin with the following commands on the spare after configuring approved package sources. Resolve any missing packages before continuing.

   ```bash
   python3 -c 'import json; print(" ".join(x.split("=")[0] for x in json.load(open("host.json"))["packages"]))'
   ```

   Install the listed packages through apt, Python 3.12.3, Node v24.18.0 and the desktop browser. Use the service account's npm prefix `$HOME/.npm-global` for `openclaw@2026.10.1`. Check all interpreter, device, library and display paths against the templates. The package inventory is selective. Check the Python distribution versions under `python_packages` and verify imports of cv2, numpy, requests and PIL. Also check availability of bc for the network usage script.
3. Obtain Agent DVR separately from a trusted distribution. Compare its Agent binary SHA-256 to `agent_sha256` in `host.json`. The XML directory configuration version is 7390. Match the original release or test migration on a disposable copy. Target `/home/bmess-ii/agentdvr`. With services stopped, restore authorized private DVR settings or recreate sources, credentials, storage, schedules, actions and views in the DVR UI. Use `dvr-reference.json` to compare camera object IDs, numeric recording limits, detection and alert settings. This is a reference, not an import file. Check camera IDs against scripts and proxy settings.
4. Reprovision OpenClaw with workspace `/home/bmess-ii/clawd`. Review `openclaw-reference.json` for selected nonsecret settings. Configure model access, local gateway authentication, Telegram pairing, sender and group restrictions from approved records. Recreate workspace instructions and identity from a trusted private source. Keep notifications off until recipient checks pass.
5. Use `config-shapes.json` as an index of private configuration paths and sampled field types. It omits values, dynamic keys and all but the first array item. Do not install it as configuration. Recreate proxy URLs, network assignments, router access and health checks privately. Review every location in `settings.json` on the spare. Replace each marker only in the staged copy using the correct quoting and type. Some markers cover paths. The template uses an explicit shell default for the operator DM identifier. Verify them with the original host before retiring it. Never commit populated settings.

   ```bash
   grep -rIlE 'REBUILD_[A-Z0-9_]+_END' "$HOME/sentry-stage"
   ```

   Resolve every file reported. Review scripts that parse other scripts for credentials. Restrict access to populated files and use an appropriate credential store wherever possible.
6. Map staged `home/`, `etc/` and any `usr/` paths to the corresponding absolute paths after review. Use service-account ownership for home files and root ownership for system files. Preserve executable flags from `manifest.json`. Check unit permissions and required runtime directories. Review user services under `.config/systemd/user` and desktop launchers under `.config/autostart`. User lingering was enabled. Validate units with systemd-analyze on the replacement. Reload the system and user managers there only.
7. Start the DVR and proxy against a test camera. Verify playback of a new recording, timestamps, free space and continuity after restart. Check gateway authentication and a controlled test alert to an approved test recipient. Exercise watchdog recovery on the spare. Check for duplicate alerts or recording gaps across a reboot. Review network repair, deletion, retention and alert scripts before enabling any. Install `schedule/user.crontab` via the service account's crontab after reconciling existing jobs. Never run both hosts with the same bot identity or active camera automations.

## Host-specific checks

Keep both script directories. The camera proxy and disabled alert listener use `clawd`. Tamper detection and the cron watchdog wrapper use `.openclaw/workspace`. The duplicate `sentry_vision_auth.py` in the latter was a symlink on the host. Compare both copies before restoring that link. Check old references to `/home/bmesecurity` and `AgentDVR.service` in inherited scripts, including the scheduled data tracker. The local unit on this system is lowercase. Check the desktop user's UID, display, Xauthority and session bus before enabling the DVR guard timer. Its service is started by the timer and may be idle between checks.

The observed DVR configuration contained four camera entries. This count includes any inactive entries. Rebuild the camera proxy map in `clawd`. Review the separate OpenClaw node and gateway registrations and re-pair the node.

## Observed units

| Unit | Enablement | Runtime |
|---|---|---|
| agentdvr.service | enabled | active |
| bmess-alert-listener.service | disabled | inactive |
| bmess-tamper-alert.service | enabled | active |
| cam-proxy.service | enabled | active |
| dvr-online-guard.service | static | inactive |
| dvr-online-guard.timer | enabled | active |
| openclaw-gateway.service | enabled | active |
| openclaw-node.service | enabled | active |

Runtime is a point-in-time observation. Check the unit definitions and prerequisites before enabling anything.

## Scope and rollback

The tree covers operational scripts, selected units, desktop launchers and the user crontab. Historical batch analysis, one-off migration scripts, backups, private agent documents, media, logs, credentials, databases, network profiles and vendor binaries are excluded. Keep the original host available until private configuration and end-to-end function are verified. To roll back a trial, isolate the spare, stop its services and schedules, and reconnect the original system only after confirming a single active controller.
