#!/usr/bin/env python3
"""
Camera snapshot proxy — runs on each agent box (Argus, Sentry, Ranger).
Grabs RTSP frames locally (where cameras are reachable) and serves them
to the SOC dashboard on SER9 over Tailscale.

Usage: python3 cam-proxy.py
Port:  8788 (hardcoded, no external deps)
"""
import http.server
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse, parse_qs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cam-proxy")

# Load camera config from local TOOLS.md or env
# Falls back to reading from a simple JSON config file
CONFIG_FILE = Path('/home/bmess-ii/clawd/cam-proxy-config.json')

# Cache: cam_id -> (timestamp, jpeg_bytes)
_cache: dict[str, tuple[float, bytes]] = {}
CACHE_TTL = 5.0  # seconds
_lock = threading.Lock()


def load_cameras() -> dict:
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            return json.load(f)
    return {}


def grab_frame(rtsp_url: str, timeout: float = 8.0) -> bytes | None:
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        tmp = f.name
    try:
        result = subprocess.run(
            ["ffmpeg", "-rtsp_transport", "tcp",
             "-i", rtsp_url,
             "-frames:v", "1", "-q:v", "3",
             "-f", "image2", "-y", tmp],
            timeout=timeout,
            capture_output=True,
        )
        p = Path(tmp)
        if p.exists() and p.stat().st_size > 1000:
            return p.read_bytes()
        return None
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg timeout for %s", rtsp_url.split("@")[-1])
        return None
    except Exception as e:
        log.error("ffmpeg error: %s", e)
        return None
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log.info(fmt % args)

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","service":"cam-proxy"}')
            return

        if parsed.path == "/snap":
            cam_id = params.get("id", [None])[0]
            cameras = load_cameras()

            if not cam_id or cam_id not in cameras:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(f"Unknown camera: {cam_id}".encode())
                return

            rtsp_url = cameras[cam_id]
            now = time.monotonic()

            with _lock:
                if cam_id in _cache:
                    ts, data = _cache[cam_id]
                    if now - ts < CACHE_TTL:
                        self._send_jpeg(data)
                        return

            data = grab_frame(rtsp_url)
            if data:
                with _lock:
                    _cache[cam_id] = (now, data)
                self._send_jpeg(data)
            else:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"Camera unavailable")
            return

        self.send_response(404)
        self.end_headers()

    def _send_jpeg(self, data: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=3")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    port = int(os.environ.get("CAM_PROXY_PORT", "8788"))
    cameras = load_cameras()
    log.info("Camera proxy starting on port %d with %d cameras", port, len(cameras))
    for cid, url in cameras.items():
        log.info("  cam %s → %s", cid, url.split("@")[-1])
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()
