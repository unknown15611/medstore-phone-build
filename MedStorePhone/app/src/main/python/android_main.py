"""MedStore phone app: entry point called from Kotlin through Chaquopy (Engine.kt).

- Imports the unchanged MedStore 5.8 server (server.py) with phone settings in the environment.
- Serves the web screens on 127.0.0.1 only, on a random port, and only to requests that carry the
  per-launch key cookie (mkey) that the app's WebView sets. Other apps on the phone get 403.
- Does NOT start the PC-only loops: local/Drive/S3 backup loops (the app backs up to a folder),
  update loop (updates come as a new APK), cloudflared tunnel, folder scanner, hospital link, demo.
"""
import hmac
import json
import os
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

PHONE_APP_VERSION = "5.10"  # must equal server.APP_VERSION (checked by tests_phone.py)
UI_KEYS = {"theme", "hc", "fs", "tl", "tz"}  # per-screen look/zoom settings that follow the user
BLOCKED_PREFIXES = ("/api/update", "/api/google/", "/api/s3/", "/oauth/")  # PC-only features

_STATE = {}


def request_restart():
    """Ask the Android side to relaunch the app (after a restore). Falls back to ending the process."""
    if os.environ.get("MEDSTORE_TEST") == "1":
        print("restart requested (test mode)")
        return
    try:
        from com.qadamtech.medstore import RestartBridge  # Kotlin object in the APK
        RestartBridge.restartApp()
    except Exception as e:  # bridge missing: the app must be opened again by hand
        print("restart bridge missing:", e)
        os._exit(0)


def engine(data_dir, machine_id, tz=""):
    """Import the MedStore server once. Environment must be set before the import."""
    if "server" in _STATE:
        return _STATE["server"]
    os.makedirs(data_dir, exist_ok=True)
    os.environ["MEDSTORE_DATA"] = data_dir
    os.environ["HOME"] = data_dir
    os.environ["MEDSTORE_PHONE"] = "1"
    os.environ["MEDSTORE_NO_HTTPS"] = "1"
    os.environ["MEDSTORE_MACHINE_ID"] = machine_id or "unknown-device"
    if tz:
        os.environ["TZ"] = tz
        try:
            time.tzset()
        except (AttributeError, OSError):
            pass
    import server  # the MedStore 5.8 engine (phone copy)

    def restart_soon():  # replaces the PC version, which ends the process with os._exit
        server.CONN.commit()
        threading.Timer(1.5, request_restart).start()

    server.restart_soon = restart_soon
    _STATE["server"] = server
    return server


def _key_ok(cookie_header):
    key = _STATE.get("key") or ""
    for part in (cookie_header or "").split(";"):
        name, _, val = part.strip().partition("=")
        if name == "mkey" and key and hmac.compare_digest(val, key):
            return True
    return False


def make_handler(server):
    class PhoneHandler(server.H):
        def parse_request(self):
            if not super().parse_request():
                return False
            if not _key_ok(self.headers.get("Cookie", "")):
                self.send_error(403, "MedStore app ke baahar se rasai nahi")
                return False
            return True

        def _handle(self, method):
            path = urlparse(self.path).path
            if path == "/api/ui_prefs":
                return self._ui_prefs(method)
            if path.startswith(BLOCKED_PREFIXES):
                return self._send(404, {"error": "Phone app mein yeh function nahi hai"})
            return super()._handle(method)

        def _ui_prefs(self, method):
            s = _STATE["server"]
            with s.LOCK:
                u = self._user()
            if not u:
                return self._send(401, {"error": "Login karein"})
            if method == "GET":
                with s.LOCK:
                    raw = s._get_raw("ui_prefs") or "{}"
                return self._send(200, raw)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except ValueError:
                return self._send(400, {"error": "Data sahi nahi hai"})
            clean = {}
            for k, v in (body.items() if isinstance(body, dict) else []):
                if isinstance(k, str) and len(k) < 80 and (k in UI_KEYS or k.startswith("lang:")):
                    clean[k] = str(v)[:200]
            with s.LOCK:
                try:
                    cur = json.loads(s._get_raw("ui_prefs") or "{}")
                except ValueError:
                    cur = {}
                cur.update(clean)
                s._put_raw("ui_prefs", json.dumps(cur, ensure_ascii=False))
            return self._send(200, {"ok": 1})

    return PhoneHandler


def start(data_dir, machine_id, tz=""):
    """Start the local web server (once) and the background loops the phone needs.
    Returns JSON: port and key for the WebView, and the app version."""
    s = engine(data_dir, machine_id, tz)
    if "httpd" not in _STATE:
        key = secrets.token_urlsafe(24)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(s))
        _STATE.update(key=key, httpd=httpd, port=httpd.server_address[1])
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        for loop in (s.vpush_loop, s.fbr_loop, s.register_loop, s.sync_loop, s.invoice_worker_loop):   # 5.8: live sync + queued invoice photos
            threading.Thread(target=loop, daemon=True).start()
    return json.dumps({"port": _STATE["port"], "key": _STATE["key"], "version": PHONE_APP_VERSION})
