#!/usr/bin/env python3
"""Tests for the MedStore phone Python layer, run on Linux (the Android side is not run here).

Each engine run is a separate subprocess, like a fresh app start. Nothing is written into the
phone source folder (PYTHONDONTWRITEBYTECODE, temp data folders).
"""
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

MOB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # holds MedStorePhone/, phone_src/, tools/
PY = os.path.join(MOB, "MedStorePhone", "app", "src", "main", "python")
PASS, FAIL = [], []
NEW_PW = "Phone#Store2026"
import re
SECRET_RX = [("Google API key", re.compile(rb"AIza[0-9A-Za-z_\-]{35}")),
             ("private key block", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*[A-Za-z0-9+/=\s]{40,}")),
             ("Google OAuth secret", re.compile(rb"GOCSPX-[0-9A-Za-z_\-]{20,}")),
             ("Google access token", re.compile(rb"ya29\.[0-9A-Za-z_\-]{20,}")),
             ("GitHub token", re.compile(rb"ghp_[0-9A-Za-z]{36}")),
             ("Anthropic key", re.compile(rb"sk-ant-[0-9A-Za-z\-_]{20,}"))]
CODE_EXT = (".py", ".js", ".html", ".css", ".json", ".svg", ".xml", ".gradle", ".kt", ".java", ".properties", ".pro")
AD_RX = re.compile(r"adsense|adsmount|ads_on|ads_pub|ads_slot|adpub|adslot|ad_slot|ad_unit|adunit|doubleclick|"
                   r"googleads|adservice|applovin|unityads|mopub|taboola|outbrain|adnxs|ca-app|\bads\b", re.I)


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("ok   " if cond else "FAIL ") + name + ("" if cond or not detail else "  -> " + detail))


def run_py(code, env_extra, tmp):
    env = dict(os.environ, PYTHONPATH=PY, PYTHONDONTWRITEBYTECODE="1", MEDSTORE_TEST="1")
    env.update(env_extra)
    p = subprocess.run([sys.executable, "-B", "-c", code], env=env, cwd=tmp, capture_output=True, text=True, timeout=240)
    return p.returncode, p.stdout, p.stderr


def req(port, key, method, path, body=None, token=None, cookie=True):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    headers = {}
    if cookie:
        headers["Cookie"] = "mkey=" + key
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    return r.status, raw


PHASE_A = r'''
import json, os, sys, hashlib
import android_main, phone_backup, license
out = {}
info = json.loads(android_main.start(os.environ["T_DATA"], "MACH-A", "PKT-5"))
port, key = info["port"], info["key"]
out["port"], out["key"], out["version"] = port, key, info["version"]
import server
out["server_version"] = server.APP_VERSION
out["integrity"] = list(license.integrity())
out["machine"] = license.machine_id()
os.environ["MEDSTORE_MACHINE_ID"] = "OTHER-ID"
out["machine_other"] = license.machine_id()
os.environ["MEDSTORE_MACHINE_ID"] = "MACH-A"
out["machine_home_file"] = os.path.exists(os.path.join(os.environ["T_DATA"], ".medstore_machine_id"))
out["tz"] = os.environ.get("TZ")
print("JSON" + json.dumps(out))
'''


def main():
    tmp = tempfile.mkdtemp(prefix="phone_test_")
    dA, dB, dC = (os.path.join(tmp, n) for n in ("dataA", "dataB", "dataC"))
    zipA = os.path.join(tmp, "backup-A.zip")
    try:
        # ---- static checks on the generated phone folder
        index = open(os.path.join(PY, "static", "index.html"), encoding="utf-8").read()
        low = index.lower()
        # every text file of the phone app: Python, static, shim source, Android code, resources, gradle
        code_roots = [os.path.join(MOB, "MedStorePhone"), os.path.join(MOB, "phone_src")]
        phone_text = {}
        for top in code_roots:
            for root, dirs, files in os.walk(top):
                dirs[:] = [d for d in dirs if d not in ("build", ".gradle", ".idea")]
                for f in files:
                    if f.endswith(CODE_EXT):
                        p = os.path.join(root, f)
                        with open(p, encoding="utf-8", errors="replace") as fh:
                            phone_text[os.path.relpath(p, MOB)] = fh.read()
        for bad in ("googlesyndication", "adsbygoogle", "pagead2", "ca-pub", "admob"):
            hits = [n for n, t in phone_text.items() if bad in t.lower()]
            check("no %s in phone code" % bad, not hits, ", ".join(hits))
        check("no serviceworker.register in phone index.html", "serviceworker.register" not in low)
        hits = [n for n, t in phone_text.items() if AD_RX.search(t)]
        check("no ad settings, ad words or ad networks in phone code", not hits, ", ".join(hits))
        check("phone shim tag present", '<script src="/phone_shim.js"></script>' in index)
        check("sw.js not shipped", not os.path.exists(os.path.join(PY, "static", "sw.js")))
        secrets_hit = []
        for root, _d, files in os.walk(PY):
            for f in files:
                data = open(os.path.join(root, f), "rb").read()
                for label, rx in SECRET_RX:
                    if rx.search(data):
                        secrets_hit.append("%s:%s" % (f, label))
        check("no secret patterns in phone python/static", not secrets_hit, ", ".join(secrets_hit))
        check("no pyc / pycache shipped", not any(f.endswith(".pyc") or f == "__pycache__" for r, d, fs in os.walk(PY) for f in fs + d))

        # ---- phase A: start, gate, login, prefs, backup
        for d in (dA,):
            os.makedirs(os.path.join(d, "medphoto"), exist_ok=True)
        code = PHASE_A.replace("json.dumps(out)", "json.dumps(out)")
        rc, so, se = run_py(code, {"T_DATA": dA, "TZ": "PKT-5"}, tmp)
        check("phase A exits cleanly", rc == 0, se[-600:])
        line = [l for l in so.splitlines() if l.startswith("JSON")]
        a = json.loads(line[0][4:]) if line else {}
        check("start returns port and key", bool(a.get("port")) and len(a.get("key", "")) > 20)
        check("version 5.10 matches server", a.get("version") == "5.10" and a.get("server_version") == "5.10")
        check("integrity bypassed on phone (apk)", a.get("integrity") == [True, "apk"], str(a.get("integrity")))
        check("machine id from Android id (not HOME file)", a.get("machine") and a.get("machine") != a.get("machine_other"))
        check("no HOME machine-id file written", a.get("machine_home_file") is False)
        check("timezone env applied", a.get("tz") == "PKT-5")
        port, key = a.get("port"), a.get("key")
        if port:
            # start the server in a long-running process for the HTTP checks
            pass
        check("app data folder created", os.path.isdir(dA))
        # HTTP checks need the server alive: run them in one process that keeps it running
        http_code = r'''
import json, os, sys, time
import android_main, phone_backup
info = json.loads(android_main.start(os.environ["T_DATA"], "MACH-A", "PKT-5"))
print("PORT " + str(info["port"]) + " " + info["key"], flush=True)
ready = os.path.join(os.environ["T_DATA"], "..", "http_done.flag")
while not os.path.exists(ready):
    time.sleep(0.2)
'''
        flag = os.path.join(tmp, "http_done.flag")
        # 5.13: licensing is OFF by default (free software); this phase turns the licence switch ON so the paid rule is still tested
        env = dict(os.environ, PYTHONPATH=PY, PYTHONDONTWRITEBYTECODE="1", MEDSTORE_TEST="1", T_DATA=dA, MEDSTORE_LICENSE="1")
        srv = subprocess.Popen([sys.executable, "-B", "-c", http_code], env=env, cwd=tmp,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        first = []
        while not first or first[0] != "PORT":
            line_ = srv.stdout.readline()
            if not line_:
                break
            first = line_.split()
        port2, key2 = int(first[1]), first[2]
        try:
            s, body = req(port2, key2, "GET", "/", cookie=False)
            check("GET / without app key is refused", s == 403, str(s))
            s, body = req(port2, "wrong-key", "GET", "/")
            check("GET / with wrong key is refused", s == 403, str(s))
            s, body = req(port2, key2, "GET", "/")
            text = body.decode("utf-8", "replace")
            check("GET / with app key serves the app", s == 200 and "phone_shim.js" in text, str(s))
            s, body = req(port2, key2, "POST", "/api/login", {"username": "admin", "password": "admin123"})
            login_js = json.loads(body.decode()) if s == 200 else {}
            tok = login_js.get("token")
            check("login works through the app key", bool(tok), str(s))
            check("first login forces a password change", (login_js.get("user") or {}).get("must_change") == 1)
            s, body = req(port2, key2, "POST", "/api/setup_account",
                          {"password": NEW_PW, "email": "store.owner@example.com"}, token=tok)
            check("first-login account setup (new password and email)", s == 200, str(s) + " " + body[:120].decode("utf-8", "replace"))
            s, body = req(port2, key2, "GET", "/api/me", token=tok)
            check("/api/me as admin", s == 200 and b"admin" in body, str(s))
            # 5.9: payments (JazzCash / EasyPaisa, hisaab, locker) phone engine par bhi chalte hain; tap routes nahi hain
            s, body = req(port2, key2, "GET", "/api/pay/config", token=tok)
            check("payments on phone: config route answers (admin)", s == 200, str(s))
            s, body = req(port2, key2, "GET", "/api/pay/summary", token=tok)
            check("payments on phone: summary route answers (admin)", s == 200, str(s))
            # 5.10: dawai catalog (stock) phone engine par bhi chalta hai; vendor pull (network) ka test yahan nahi
            s, body = req(port2, key2, "GET", "/api/medicine/catalog/info", token=tok)
            check("catalog on phone: info route answers (admin)", s == 200, str(s))
            s, body = req(port2, key2, "GET", "/api/medicine/catalog/suggest?q=pa", token=tok)
            check("catalog on phone: suggest route answers (admin)", s == 200, str(s))
            s, body = req(port2, key2, "GET", "/api/pay/config")
            check("payments on phone: no login gives 401", s == 401, str(s))
            s, body = req(port2, key2, "GET", "/api/settings", token=tok)
            check("payment method is on by default on phone", s == 200 and json.loads(body).get("pay_modes") == "1", str(s))
            s, body = req(port2, key2, "GET", "/api/nfc/status", token=tok)
            check("tap (NFC) routes are gone on phone", s == 404, str(s))
            s, body = req(port2, key2, "POST", "/api/settings", {"hospital_name": "Test Store Phone"}, token=tok)
            check("settings saved", s == 200, str(s))
            s, body = req(port2, key2, "GET", "/api/ui_prefs")
            check("ui_prefs needs login", s == 401, str(s))
            s, body = req(port2, key2, "POST", "/api/ui_prefs",
                          {"theme": "night", "lang:admin": "ur", "fs": "1.2", "bq": "x", "tok": "y", "dev": "z"}, token=tok)
            check("ui_prefs saved", s == 200, str(s))
            s, body = req(port2, key2, "GET", "/api/ui_prefs", token=tok)
            prefs = json.loads(body.decode()) if s == 200 else {}
            check("ui_prefs keeps screen keys only", prefs.get("theme") == "night" and prefs.get("lang:admin") == "ur"
                  and "bq" not in prefs and "tok" not in prefs and "dev" not in prefs, json.dumps(prefs))
            s, body = req(port2, key2, "POST", "/api/update/check", {}, token=tok)
            check("PC update endpoint blocked on phone", s == 404, str(s))
            s, body = req(port2, key2, "GET", "/api/s3/status", token=tok)
            check("PC S3 endpoint blocked on phone", s == 404, str(s))
            s, body = req(port2, key2, "GET", "/api/data/backup", token=tok)
            check("Excel/DB export refused on trial with licence ON (paid rule kept)", s == 402 and b"paid" in body, str(s))
        finally:
            open(flag, "w").close()
            srv.wait(timeout=60)
        # data files for the backup test
        os.makedirs(os.path.join(dA, "invoices", "2026"), exist_ok=True)
        open(os.path.join(dA, "medphoto", "7.jpg"), "wb").write(b"\xff\xd8photo7")
        open(os.path.join(dA, "invoices", "2026", "1.png"), "wb").write(b"\x89PNGinv1")
        open(os.path.join(dA, "pricephoto_9.jpg"), "wb").write(b"price9")
        open(os.path.join(dA, "https_key.pem"), "wb").write(b"-----BEGIN " b"PRIVATE KEY-----x")
        open(os.path.join(dA, "update.zip"), "wb").write(b"zipzip")
        os.makedirs(os.path.join(dA, "backup"), exist_ok=True)
        open(os.path.join(dA, "backup", "old.db"), "wb").write(b"old")

        # ---- backup: changed / unchanged, content checks
        bk_code = r'''
import json, os
import android_main, phone_backup
r1 = json.loads(phone_backup.make_backup(os.environ["T_ZIP"], os.environ["T_DATA"], "MACH-A"))
print("R1 " + json.dumps(r1))
phone_backup.confirm_backup(r1["digest"], os.environ["T_DATA"])
r2 = json.loads(phone_backup.make_backup(os.environ["T_ZIP"], os.environ["T_DATA"], "MACH-A"))
print("R2 " + json.dumps(r2))
'''
        rc, so, se = run_py(bk_code, {"T_DATA": dA, "T_ZIP": zipA}, tmp)
        check("backup run exits cleanly", rc == 0, se[-800:])
        r1 = json.loads([l for l in so.splitlines() if l.startswith("R1 ")][0][3:]) if "R1 " in so else {}
        r2 = json.loads([l for l in so.splitlines() if l.startswith("R2 ")][0][3:]) if "R2 " in so else {}
        check("first backup reports changed", r1.get("changed") is True)
        check("second backup after confirm is unchanged", r2.get("changed") is False, json.dumps(r2))
        check("backup shop name recorded", r1.get("shop") == "Test Store Phone", str(r1.get("shop")))
        with zipfile.ZipFile(zipA) as z:
            names = sorted(z.namelist())
            man = json.loads(z.read("manifest.json"))
            dbbytes = z.read("db/pharmacy.db")
        check("zip has database, manifest and photos", "db/pharmacy.db" in names and "manifest.json" in names
              and "files/medphoto/7.jpg" in names and "files/invoices/2026/1.png" in names and "files/pricephoto_9.jpg" in names, str(names))
        check("zip leaves out keys file, update file, old backups", not any(("https_key" in n or "update.zip" in n or "old.db" in n) for n in names))
        check("manifest lists app version and machine", man.get("app_version") == "5.10" and man.get("machine_id") == "MACH-A")
        import sqlite3
        tmpdb = os.path.join(tmp, "snap-check.db")
        open(tmpdb, "wb").write(dbbytes)
        con = sqlite3.connect(tmpdb)
        val = con.execute("SELECT v FROM settings WHERE k='hospital_name'").fetchone()
        ui = con.execute("SELECT v FROM settings WHERE k='ui_prefs'").fetchone()
        con.close()
        check("backup database has the shop name setting", val and val[0] == "Test Store Phone")
        check("backup database has saved screen preferences", ui and "night" in ui[0])

        # ---- phase C: restore into a brand new folder (new phone), then start and read back
        rs_code = r'''
import json, os
import phone_backup
print("RS " + phone_backup.restore_zip(os.environ["T_ZIP"], os.environ["T_DATA"], "MACH-B"))
'''
        rc, so, se = run_py(rs_code, {"T_DATA": dB, "T_ZIP": zipA}, tmp)
        check("restore into new folder exits cleanly", rc == 0, se[-800:])
        rr = json.loads([l for l in so.splitlines() if l.startswith("RS ")][0][3:]) if "RS " in so else {}
        check("restore reports ok and restart", rr.get("ok") == 1 and rr.get("restart") == 1, json.dumps(rr))
        check("restore staged the database", os.path.exists(os.path.join(dB, "restore_pending.db")))
        check("restored photo bytes match", open(os.path.join(dB, "medphoto", "7.jpg"), "rb").read() == b"\xff\xd8photo7")
        check("restored invoice image in folder", os.path.exists(os.path.join(dB, "invoices", "2026", "1.png")))
        check("keys file never restored", not os.path.exists(os.path.join(dB, "https_key.pem")))
        check("no staging folder left behind", not os.path.exists(os.path.join(dB, "_restore_stage")))

        ck_code = r'''
import json, os, time
import android_main
info = json.loads(android_main.start(os.environ["T_DATA"], "MACH-B", "PKT-5"))
import server
import urllib.request, http.client
port, key = info["port"], info["key"]
conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
conn.request("POST", "/api/login", body=json.dumps({"username": "admin", "password": "Phone#Store2026"}),
             headers={"Cookie": "mkey=" + key, "Content-Type": "application/json"})
tok = json.loads(conn.getresponse().read().decode())["token"]
conn.close()
conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
conn.request("GET", "/api/settings", headers={"Cookie": "mkey=" + key, "Authorization": "Bearer " + tok})
st = json.loads(conn.getresponse().read().decode())
conn.close()
conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
conn.request("GET", "/api/ui_prefs", headers={"Cookie": "mkey=" + key, "Authorization": "Bearer " + tok})
pr = json.loads(conn.getresponse().read().decode())
conn.close()
print("CK " + json.dumps({"shop": st.get("hospital_name"), "theme": pr.get("theme"), "pending_left": os.path.exists(os.path.join(os.environ["T_DATA"], "restore_pending.db"))}))
'''
        rc, so, se = run_py(ck_code, {"T_DATA": dB}, tmp)
        check("restored app starts and serves data", rc == 0 and "CK " in so, se[-800:])
        ck = json.loads([l for l in so.splitlines() if l.startswith("CK ")][0][3:]) if "CK " in so else {}
        check("restored shop name visible after start", ck.get("shop") == "Test Store Phone", json.dumps(ck))
        check("restored screen preferences visible after start", ck.get("theme") == "night", json.dumps(ck))
        check("staged database applied and removed", ck.get("pending_left") is False)

        # ---- negative cases: bad archives must be refused
        def make_zip(path, manifest_override=None, extra=None, db_bytes=None):
            src = zipfile.ZipFile(zipA)
            man = json.loads(src.read("manifest.json"))
            man.update(manifest_override or {})
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("db/pharmacy.db", db_bytes if db_bytes is not None else src.read("db/pharmacy.db"))
                for n in src.namelist():
                    if n.startswith("files/"):
                        z.writestr(n, src.read(n))
                for name, data in (extra or {}).items():
                    z.writestr(name, data)
                z.writestr("manifest.json", json.dumps(man))
            src.close()
        cases = {
            "zip-slip path": dict(extra={"files/../../evil.txt": b"x"}),
            "wrong format": dict(manifest_override={"format": "other"}),
            "newer app version": dict(manifest_override={"app_version": "9.1"}),
            "database checksum mismatch": dict(manifest_override={"db_sha256": "0" * 64}),
            "not a database": dict(db_bytes=b"this is not sqlite" * 300, manifest_override={}),
            "unexpected top-level file": dict(extra={"notes.txt": b"x"}),
        }
        neg_code = r'''
import json, os, sys
import phone_backup
try:
    phone_backup.restore_zip(os.environ["T_ZIP"], os.environ["T_DATA"], "MACH-C")
    print("NEG refused=no")
except Exception as e:
    print("NEG refused=yes " + type(e).__name__ + " " + str(e)[:120])
'''
        for label, kw in cases.items():
            zp = os.path.join(tmp, "bad.zip")
            if os.path.exists(zp):
                os.remove(zp)
            # the db_sha256 override is applied to the manifest, so rebuild it for the 'not a database' case
            if label == "not a database":
                kw = dict(db_bytes=b"this is not sqlite" * 300, manifest_override={"db_sha256": hashlib_sha(b"this is not sqlite" * 300)})
            make_zip(zp, **kw)
            rc, so, se = run_py(neg_code, {"T_DATA": dC, "T_ZIP": zp}, tmp)
            line = [l for l in so.splitlines() if l.startswith("NEG ")]
            check("refused: " + label, bool(line) and "refused=yes" in line[0], (line[0] if line else se[-300:]))
        check("refused archives leave no pending restore", not os.path.exists(os.path.join(dC, "restore_pending.db")))
        check("refused archives leave no staging folder", not os.path.exists(os.path.join(dC, "_restore_stage")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        sys.exit(1)


def hashlib_sha(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


if __name__ == "__main__":
    main()
