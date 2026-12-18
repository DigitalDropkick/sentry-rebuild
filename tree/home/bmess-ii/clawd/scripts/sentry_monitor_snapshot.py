#!/usr/bin/python3
"""Send one small, fresh monitor screenshot to Sentry's configured Telegram owner."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HOME = Path.home()
STATE = HOME / ".openclaw"
OUTBOUND = STATE / "media" / "outbound"
OPENCLAW = HOME / ".npm-global" / "bin" / "openclaw"
MAX_BYTES = 96_000


def owner_id(cfg):
    owners = cfg["commands"]["ownerAllowFrom"]
    channel = cfg["channels"]["telegram"]
    if not isinstance(owners, list) or len(owners) != 1 or channel.get("accounts"):
        raise ValueError("ambiguous owner or account")
    match = re.fullmatch(r"telegram:([1-9][0-9]{4,18})", str(owners[0]))
    allowed = channel.get("allowFrom", [])
    if not match or not isinstance(allowed, list):
        raise ValueError("expected a private Telegram owner")
    dest = match.group(1)
    if not any(str(v) in (dest, "telegram:" + dest, "tg:" + dest) for v in allowed):
        raise ValueError("owner not authorized for direct messages")
    return dest


def run(args, timeout, data=b""):
    return subprocess.run(args, input=data, capture_output=True, check=True,
                          timeout=timeout).stdout


def capture():
    # The user manager already has the local desktop's display and X authority.
    raw = run(["/usr/bin/systemd-run", "--user", "--quiet", "--wait", "--pipe",
               "--collect", "--", "/usr/bin/scrot", "--silent", "--format", "png", "--file", "-"], 12)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("incomplete capture")
    return raw


def encode(raw):
    for side, quality in ((1280, 82), (1120, 73), (960, 65), (768, 55), (640, 45)):
        jpg = run(["/usr/bin/convert", "png:-", "-strip", "-thumbnail",
                   f"{side}x{side}>", "-sampling-factor", "4:2:0",
                   "-quality", str(quality), "jpg:-"], 10, raw)
        if (0 < len(jpg) <= MAX_BYTES and jpg.startswith(b"\xff\xd8")
                and jpg.endswith(b"\xff\xd9")):
            return jpg
    raise ValueError("photo exceeds mobile budget")


def confirmed(result, dest):
    if not isinstance(result, dict) or result.get("channel") != "telegram":
        return False
    if result.get("action") != "send" or result.get("dryRun") is not False:
        return False
    body = result.get("payload")
    if not isinstance(body, dict):
        return False
    for part in (result, body):
        if part.get("error") or part.get("ok") is False or part.get("sentBeforeError"):
            return False
        if part.get("deliveryStatus") in ("failed", "pending", "queued", "unknown"):
            return False
        if "chatId" in part and str(part["chatId"]) != dest:
            return False
    mid = str(body.get("messageId", result.get("messageId", "")))
    return bool(re.fullmatch(r"[1-9][0-9]*", mid)) and str(result.get("messageId", mid)) == mid


def deliver(dest, jpg, stamp):
    # A unique closed file prevents partial reads. Remove it even on failure.
    with tempfile.TemporaryDirectory(dir=OUTBOUND, prefix="monitor-") as work:
        path = Path(work) / "monitor.jpg"
        path.write_bytes(jpg)
        response = run([str(OPENCLAW), "message", "send", "--channel", "telegram",
                        "--target", dest, "--media", str(path), "--message",
                        f"Sentry · Onsite monitor · {stamp}", "--json"], 65)
        if not confirmed(json.loads(response), dest):
            raise ValueError("missing Telegram receipt")


def main():
    if sys.argv[1:] != ["--send-owner"]:
        print("No action. Use --send-owner only for a direct owner request.")
        return 2
    os.umask(0o077)
    step = "owner validation"
    try:
        dest = owner_id(json.loads((STATE / "openclaw.json").read_text()))
        step = "snapshot lock"
        with Path(__file__).open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            step = "desktop capture"
            raw = capture()
            stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
            step = "JPEG compression"
            jpg = encode(raw)
            step = "Telegram upload or receipt"
            deliver(dest, jpg, stamp)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print(f"UNCONFIRMED during {step}. Report by text. Do not resend automatically.")
        return 1
    print(f"CONFIRMED by Telegram message ID. Owner DM, {len(jpg)} bytes, captured {stamp}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
