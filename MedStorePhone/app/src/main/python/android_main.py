"""MedStore phone app: entry point called from Kotlin through Chaquopy (Engine.kt).

- Imports the unchanged MedStore 5.8 server (server.py) with phone settings in the environment.
- Serves the web screens on 127.0.0.1 only, on a random port, and only to requests that carry the
  per-launch key cookie (mkey) that the app's WebView sets. Other apps on the phone get 403.
- Does NOT start the PC-only loops: local/Drive/S3 backup loops (the app backs up to a folder),
  update loop (updates come as a new APK), cloudflared tunnel, folder scanner, hospital link, demo.
- 5.13: first-start store choice (new store / backup / link to a PC) and the app update (new APK).
- 5.14: Google login on the phone, with the same check as the PC (Google token, client ID, software user email).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

PHONE_APP_VERSION = "5.10"  # must equal server.APP_VERSION (checked by tests_phone.py)
UI_KEYS = {"theme", "hc", "fs", "tl", "tz"}  # per-screen look/zoom settings that follow the user
BLOCKED_PREFIXES = ("/api/update", "/api/google/", "/api/s3/", "/oauth/")  # PC-only features

# 5.13: the app reads this small JSON file for a newer APK (same public place as the PC update file):
# {"versionCode": 60005, "versionName": "5.10.5", "apk_url": "https://.../medstore-phone.apk",
#  "sha256": "<64 hex characters>", "notes": "..."}
APP_UPDATE_URL = "https://github.com/unknown15611/medstore-downloads/releases/latest/download/phone-update.json"
APP_UPDATE_TTL = 6 * 3600  # seconds between checks
APK_MAX_BYTES = 200 * 1024 * 1024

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
    _STATE["data_dir"] = data_dir
    import server  # the MedStore 5.8 engine (phone copy)
    server.PHONE_APP = True  # 5.16: sync_config ignores a typed Drive folder path on the phone

    def restart_soon():  # replaces the PC version, which ends the process with os._exit
        server.CONN.commit()
        threading.Timer(1.5, request_restart).start()

    server.restart_soon = restart_soon
    _STATE["server"] = server
    return server


def _testing():
    return os.environ.get("MEDSTORE_TEST") == "1"


def store_state(s):
    """5.13: a phone with no store yet (no medicines, no bills, not set up) shows the first-start choice."""
    with s.LOCK:
        done = s.q("SELECT v FROM settings WHERE k='store_setup_done'", one=True)
        n = s.q("SELECT (SELECT COUNT(*) FROM medicines) + (SELECT COUNT(*) FROM bills) AS n", one=True)
        name = s.q("SELECT v FROM settings WHERE k='hospital_name'", one=True)
    has_data = int((n or {}).get("n") or 0) > 0
    done_ok = bool(done and done.get("v") == "1")
    return {"phone": True, "needs_setup": not (done_ok or has_data), "store": (name or {}).get("v") or ""}


PC_LINK_NOT_READY = ("PC se judna abhi is phone par ready nahi hai. Abhi naya store banayein ya purana backup chunein. "
                     "PC se judne ka kaam agle step mein hoga.")


def store_setup(s, body):
    """5.13: first start. mode "new" = an empty store with a name; mode "pc" = join the store of a PC on the
    same Wi-Fi (the 6-digit code shown in Settings > Live sync on the PC). Works only before the store is set up."""
    if not store_state(s)["needs_setup"]:
        return 409, {"error": "Store pehle se set up hai"}
    mode = str(body.get("mode") or "")
    if mode == "new":
        name = str(body.get("name") or "").strip()
        if not 1 <= len(name) <= 80:
            return 400, {"error": "Store ka naam likhein (80 harf tak)"}
        phone = str(body.get("phone") or "").strip()[:30]
        address = str(body.get("address") or "").strip()[:200]
        with s.LOCK:
            s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('hospital_name',?)", (name,))
            s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('phone',?)", (phone,))
            s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('address',?)", (address,))
            s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('store_setup_done','1')")
            s.audit("setup", "store_new", name[:60])
        return 200, {"ok": 1, "store": name}
    if mode == "pc":
        addr = str(body.get("addr") or "").strip()
        try:
            port = int(body.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9.-]{3,255}", addr) or not 1 <= port <= 65535:
            return 400, {"error": "PC ka address aur port likhein (jaise 192.168.1.10 aur 8443)"}
        if not re.fullmatch(r"\d{6}", code):
            return 400, {"error": "PC par dikhaya gaya 6 digit ka code likhein"}
        with s.LOCK:  # a phone can join a PC only when it is already on sync with a store (see PC_LINK_NOT_READY)
            can_pair = s.SYNC._lan_ready()
        if not can_pair:
            return 409, {"error": PC_LINK_NOT_READY}
        try:  # network work: the DB lock is not held here
            res = s.SYNC.pair_join(addr, port, code, s.lan_own_fp(), s.HTTPS_ACTIVE[0] or 0)
        except s.medsync.PairRefused as e:
            return e.status, {"error": str(e)}
        except s.medsync.SyncError as e:
            return 502, {"error": "PC tak nahi pahunch saka (%s). Address, port aur same Wi-Fi dekhein." % e}
        pc_name = str((res or {}).get("name") or "")[:60]
        with s.LOCK:
            s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('store_setup_done','1')")
            s.audit("setup", "store_pc_link", pc_name)
        return 200, {"ok": 1, "pc": pc_name}
    return 400, {"error": "Setup ka tareeqa (mode) galat hai"}


def _google_gis_client_id():
    """5.14: the Web client ID this APK was built with. Empty = Google login is not set up in this build."""
    return _STATE.get("google_cid") or ""


def google_login(s, body):
    """5.14: Google login on the phone. The Android account picker gives the app a Google ID token, and the app
    sends it here. The check is the PC's own (server.g_login_gis): Google's token check, this APK's client ID,
    expiry, a verified email, and a software user with that email. The answer is the same session token that the
    password login gives. No Google secret and no website domain are needed."""
    if not _google_gis_client_id():
        return 400, {"error": "Google login is phone par abhi set nahi hai. Software dene wale se rabta karein."}
    with s.LOCK:  # g_login_gis expects the request lock held (it releases it during the Google check)
        try:
            out = s.g_login_gis(body.get("credential"))
        except s.ApiError as e:
            return e.code, {"error": e.msg}
    return 200, out


def _safe_apk_url(u):
    if u.startswith("https://"):
        return True
    return _testing() and u.startswith("http://127.0.0.1:")  # tests only


def _update_url():
    if _testing() and os.environ.get("MEDSTORE_APP_UPDATE_URL"):
        return os.environ["MEDSTORE_APP_UPDATE_URL"]
    return APP_UPDATE_URL


def _get_bytes(url, limit, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "MedStore-phone/" + PHONE_APP_VERSION})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file bahut badi hai")
    return data


def app_update_status():
    """5.13: is a newer APK published? Checked at most every APP_UPDATE_TTL seconds (every time in tests)."""
    now = time.time()
    ttl = 0 if _testing() else APP_UPDATE_TTL
    cache = _STATE.get("upd")
    if cache and ttl and now - cache[0] < ttl:
        return cache[1]
    cur = int(_STATE.get("vcode") or 0)
    info = {"current": cur, "available": False}
    try:
        j = json.loads(_get_bytes(_update_url(), 200000).decode("utf-8"))
        latest = int(j.get("versionCode") or 0)
        apk = str(j.get("apk_url") or "").strip()
        sha = str(j.get("sha256") or "").strip().lower()
        if latest > cur and _safe_apk_url(apk) and re.fullmatch(r"[0-9a-f]{64}", sha):
            info.update(available=True, latest=latest, versionName=str(j.get("versionName") or "")[:20],
                        apk_url=apk, sha256=sha, notes=str(j.get("notes") or "")[:400])
    except Exception as e:  # no internet or a bad file: the app keeps working
        info["error"] = "Update check nahi ho saka"
        print("app update check:", e, file=sys.stderr)
    _STATE["upd"] = (now, info)
    return info


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def app_update_fetch():
    """5.13: download the newer APK into the app's own folder and check its SHA-256.
    Android then asks the user to confirm the install."""
    info = app_update_status()
    if not info.get("available"):
        return 409, {"error": "Naya version abhi nahi hai"}
    d = os.path.join(_STATE["data_dir"], "update")
    os.makedirs(d, exist_ok=True)
    final = os.path.join(d, "medstore-%d.apk" % int(info["latest"]))
    if os.path.isfile(final) and _sha256_file(final) == info["sha256"]:
        return 200, {"ok": 1, "path": final, "reused": True}
    part = final + ".part"
    h = hashlib.sha256()
    size = 0
    try:
        req = urllib.request.Request(info["apk_url"], headers={"User-Agent": "MedStore-phone/" + PHONE_APP_VERSION})
        with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > APK_MAX_BYTES:
                    raise ValueError("file bahut badi hai")
                h.update(chunk)
                f.write(chunk)
    except Exception as e:
        _remove(part)
        print("app update download:", e, file=sys.stderr)
        return 502, {"error": "Download nahi hua. Internet dekhein aur dobara try karein."}
    if h.hexdigest() != info["sha256"]:
        _remove(part)
        return 502, {"error": "Download ka checksum match nahi hua. Dobara try karein."}
    os.replace(part, final)
    for name in os.listdir(d):  # keep only the newest APK
        p = os.path.join(d, name)
        if p != final and name.startswith("medstore-") and name.endswith(".apk"):
            _remove(p)
    return 200, {"ok": 1, "path": final, "size": size}


LOCAL_PORT = 8642  # 5.15: the same address on every app start. The WebView keeps the saved login (localStorage) per
                   # address, port included, so a random port made the app ask for the login again on every start.


def _local_server(handler):
    """The app's own web server on 127.0.0.1: the fixed port first; if another program already uses it, a free port
    (then the saved login is asked once). The app key (mkey cookie) is still checked on every request."""
    for port in (LOCAL_PORT, 0):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:
            continue
    raise OSError("127.0.0.1 par koi port khali nahi")


def start(data_dir, machine_id, tz="", version_code=0, google_client_id=""):
    """Start the local web server (once) and the background loops the phone needs.
    version_code is this APK's versionCode (BuildConfig.VERSION_CODE); the app update check compares it.
    google_client_id is this APK's Web client ID (BuildConfig.GOOGLE_WEB_CLIENT_ID); empty = no Google login.
    Returns JSON: port and key for the WebView, and the app version."""
    s = engine(data_dir, machine_id, tz)
    _STATE["data_dir"] = data_dir
    _STATE["vcode"] = int(version_code or 0)
    _STATE["google_cid"] = str(google_client_id or "").strip()
    s.g_gis_client_id = _google_gis_client_id  # 5.14: the PC's Google check uses this APK's own Web client ID
    if "httpd" not in _STATE:
        key = secrets.token_urlsafe(24)
        httpd = _local_server(make_handler(s))
        _STATE.update(key=key, httpd=httpd, port=httpd.server_address[1])
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        for loop in (s.vpush_loop, s.fbr_loop, s.register_loop, s.sync_loop, s.lan_loop, s.invoice_worker_loop):   # 5.8: live sync + queued invoice photos; 5.11: same Wi-Fi link
            threading.Thread(target=loop, daemon=True).start()
    return json.dumps({"port": _STATE["port"], "key": _STATE["key"], "version": PHONE_APP_VERSION})


def app_active(on):
    """5.11: called by the Activity when the app comes to the front (True) or goes to the background (False).
    Sync and the same-Wi-Fi link run only while the app is open (owner's choice). Before the engine starts, nothing to do."""
    s = _STATE.get("server")
    if s is not None:
        s.set_sync_active(bool(on))
    return True


DRIVE_MIRROR = "drive_mirror"  # 5.16: the app's own copy of the chosen Google Drive folder (Android gives Python no path into Drive)


def drive_mirror_dir():
    d = os.path.join(_STATE["data_dir"], DRIVE_MIRROR)
    os.makedirs(d, exist_ok=True)
    return d


def drive_folder_set(on):
    """5.16: the Android side says the Drive folder was chosen (on) or removed (off). The folder the engine uses is always
    the mirror copy in the app's own folder, so no other path on the phone can be set here."""
    s = _STATE["server"]
    value = drive_mirror_dir() if on else ""
    with s.LOCK:
        s.x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_drive_dir',?)", (value,))
    return json.dumps({"ok": 1, "dir": value})


def drive_folder_info():
    """5.16: what the Android side copies: the mirror folder (dir), the store's file prefix in the Drive folder, and this
    phone's own files (copied out to Drive). Before sync is on, the store name saved in Settings is used, so the other
    devices' files can be copied in first (the join check in server.sync_on_folder reads them)."""
    s = _STATE["server"]
    with s.LOCK:
        store = s.SYNC._meta("store_bound") or ""
        if not store:   # not bound yet: the store name saved in Settings decides which files are copied in
            store = (s.SYNC._settings().get("sync_store") or "").strip()
        dev = s.SYNC.dev
    m = s.medsync
    info = {"dir": drive_mirror_dir(), "prefix": "", "own": []}
    if m.valid_store(store):
        info["prefix"] = m.DRIVE_PREFIX + m.drive_safe(store) + "-"
        info["own"] = [m.drive_name(store, dev), m.drive_cat_name(store, dev)]
    return json.dumps(info)


def drive_folder_round():
    """5.16: one sync round now, run by the Android side after it has copied the Drive folder in (the same as the PC's
    'Abhi sync karein'). Returns JSON: ok, on (sync is on for this store), and the folder status (last round, files in and
    out, any error)."""
    s = _STATE.get("server")
    if s is None:
        return json.dumps({"ok": 0, "error": "Software abhi shuru nahi hua"})
    try:
        s.SYNC.cycle_if_on()
    except Exception as e:  # noqa: BLE001 - a folder error goes into the status, not back to Android as an exception
        s.SYNC.note_error(e)
    with s.LOCK:
        on = bool(s.SYNC._on())
    return json.dumps({"ok": 1, "on": on, "folder": s.sync_status_payload().get("folder") or {}})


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
            if path in ("/api/store/state", "/api/store/setup"):  # 5.13: first-start choice
                return self._store(method, path)
            if path in ("/api/app/update", "/api/app/update/fetch"):  # 5.13: app update
                return self._app_update(method, path)
            if path == "/api/phone/google_login":  # 5.14: Google login on the phone
                return self._google(method)
            if path.startswith(BLOCKED_PREFIXES):
                return self._send(404, {"error": "Phone app mein yeh function nahi hai"})
            return super()._handle(method)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                b = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
            except ValueError:
                return None
            return b if isinstance(b, dict) else None

        def _store(self, method, path):
            s = _STATE["server"]
            if path == "/api/store/state" and method == "GET":
                return self._send(200, store_state(s))
            if path == "/api/store/setup" and method == "POST":
                body = self._body()
                if body is None:
                    return self._send(400, {"error": "Data sahi nahi hai"})
                code, out = store_setup(s, body)
                return self._send(code, out)
            return self._send(405, {"error": "Ye kaam is tareeqe se nahi hota"})

        def _app_update(self, method, path):
            if path == "/api/app/update" and method == "GET":
                return self._send(200, app_update_status())
            if path == "/api/app/update/fetch" and method == "POST":
                code, out = app_update_fetch()
                return self._send(code, out)
            return self._send(405, {"error": "Ye kaam is tareeqe se nahi hota"})

        def _google(self, method):
            if method != "POST":
                return self._send(405, {"error": "Ye kaam is tareeqe se nahi hota"})
            body = self._body()
            if body is None:
                return self._send(400, {"error": "Data sahi nahi hai"})
            code, out = google_login(_STATE["server"], body)
            return self._send(code, out)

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
