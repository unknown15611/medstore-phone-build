"""Folder backup and restore for the MedStore phone app (called from Kotlin BackupManager.kt).

Backup = one zip file, written by the app into the folder the owner chose (Google Drive folder or
any other folder). Contents:
  db/pharmacy.db   consistent snapshot of the whole database: bills, stock, customers, users,
                   licence record, every setting, and the saved screen preferences (ui_prefs)
  files/...        photos and invoice images (invoices/, medphoto/, rxphoto/, pricephoto*)
  manifest.json    format, app version, time, checksums of every entry, shop name
NOT included: the device's own backup state, temporary files, HTTPS certificates or update files.

Restore = validate every entry (names, checksums, database integrity, version), keep a safety copy
of the current database, then stage restore_pending.db. The app restarts and the server applies it
on start, exactly like the PC restore.
"""
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import zipfile

import android_main

FORMAT = "medstore-phone-backup"
FORMAT_VERSION = 1
DB_ENTRY = "db/pharmacy.db"
MANIFEST = "manifest.json"
FILE_DIRS = ("invoices", "medphoto", "rxphoto")
FILE_PREFIXES = ("pricephoto",)
STATE_FILE = "phone_backup_state.json"


def _now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ver(v):
    try:
        return tuple(int(p) for p in str(v or "0").split("."))
    except ValueError:
        return (0,)


def _safe_rel(rel):
    """Only the allowed photo folders, no absolute paths, no '..', no backslashes."""
    if not rel or rel.startswith("/") or "\\" in rel or ":" in rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if parts[0] in FILE_DIRS:
        return len(parts) >= 2
    return len(parts) == 1 and parts[0].startswith(FILE_PREFIXES)


def _collect_files(data_dir):
    out = []
    for d in FILE_DIRS:
        for dp, _dn, fn in os.walk(os.path.join(data_dir, d)):
            for f in sorted(fn):
                full = os.path.join(dp, f)
                out.append((full, os.path.relpath(full, data_dir).replace(os.sep, "/")))
    for f in sorted(os.listdir(data_dir)):
        full = os.path.join(data_dir, f)
        if f.startswith(FILE_PREFIXES) and os.path.isfile(full):
            out.append((full, f))
    return [(full, rel) for full, rel in out if _safe_rel(rel)]


def _read_state(data_dir):
    try:
        with open(os.path.join(data_dir, STATE_FILE), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def make_backup(dest, data_dir, machine_id=""):
    """Write the backup zip to dest. Returns JSON; 'changed' is False when nothing changed since
    the last backup that was confirmed with confirm_backup()."""
    s = android_main.engine(data_dir, machine_id)
    snap = os.path.join(data_dir, "_backup_snapshot.db")
    if os.path.exists(snap):
        os.remove(snap)
    with s.LOCK:  # the same lock the web requests use: the snapshot is consistent
        dst = sqlite3.connect(snap)
        try:
            s.CONN.backup(dst)
        finally:
            dst.close()
        shop = s._get_raw("hospital_name") or ""
    files = _collect_files(data_dir)
    entries = [{"path": rel, "size": os.path.getsize(full), "sha256": _sha(full)} for full, rel in files]
    db_sha = _sha(snap)
    digest = hashlib.sha256(json.dumps([db_sha, entries], sort_keys=True).encode("utf-8")).hexdigest()
    manifest = {
        "format": FORMAT, "format_version": FORMAT_VERSION,
        "app_version": android_main.PHONE_APP_VERSION, "created_at": _now_utc(),
        "machine_id": machine_id, "shop": shop, "db_sha256": db_sha, "files": entries,
    }
    part = dest + ".part"
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(snap, DB_ENTRY)
        for full, rel in files:
            z.write(full, "files/" + rel)
        z.writestr(MANIFEST, json.dumps(manifest, indent=1, ensure_ascii=False))
    os.replace(part, dest)
    os.remove(snap)
    changed = digest != _read_state(data_dir).get("digest")
    return json.dumps({"ok": 1, "changed": changed, "digest": digest, "size": os.path.getsize(dest),
                       "files": len(entries), "shop": shop, "created_at": manifest["created_at"]},
                      ensure_ascii=False)


def confirm_backup(digest, data_dir):
    """Call after the zip was copied to the backup folder successfully."""
    with open(os.path.join(data_dir, STATE_FILE), "w", encoding="utf-8") as fh:
        json.dump({"digest": digest, "at": _now_utc()}, fh)
    return json.dumps({"ok": 1})


def _check_names(names):
    for n in names:
        if n in (DB_ENTRY, MANIFEST):
            continue
        if n.startswith("files/") and _safe_rel(n[len("files/"):]):
            continue
        raise ValueError("Backup mein ajeeb file hai: %s" % n)


def restore_zip(zip_path, data_dir, machine_id=""):
    """Validate and stage a backup. The caller must restart the app afterwards."""
    os.makedirs(data_dir, exist_ok=True)
    stage = os.path.join(data_dir, "_restore_stage")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    try:
        with zipfile.ZipFile(zip_path) as z:
            _check_names(z.namelist())
            man = json.loads(z.read(MANIFEST).decode("utf-8"))
            if man.get("format") != FORMAT or man.get("format_version") != FORMAT_VERSION:
                raise ValueError("Ye MedStore phone ki backup file nahi hai")
            if _ver(man.get("app_version")) > _ver(android_main.PHONE_APP_VERSION):
                raise ValueError("Ye backup naye version (%s) ka hai. Pehle app update karein." % man.get("app_version"))
            staged_db = os.path.join(stage, "pharmacy.db")
            with z.open(DB_ENTRY) as src, open(staged_db, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if _sha(staged_db) != man.get("db_sha256"):
                raise ValueError("Backup file kharab hai (checksum match nahi)")
            chk = sqlite3.connect(staged_db)
            try:
                ok = chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                tables = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                chk.close()
            if not ok or not {"bills", "medicines", "settings"} <= tables:
                raise ValueError("Backup ka database theek nahi")
            staged_files = []
            for item in man.get("files", []):
                rel = item.get("path", "")
                if not _safe_rel(rel):
                    raise ValueError("Backup mein ajeeb path: %s" % rel)
                data = z.read("files/" + rel)
                if hashlib.sha256(data).hexdigest() != item.get("sha256"):
                    raise ValueError("Backup file kharab hai: %s" % rel)
                tmp = os.path.join(stage, "files", *rel.split("/"))
                os.makedirs(os.path.dirname(tmp), exist_ok=True)
                with open(tmp, "wb") as fh:
                    fh.write(data)
                staged_files.append((tmp, rel))
        # safety copy of the current database, then move everything into place
        cur = os.path.join(data_dir, "pharmacy.db")
        safety = ""
        if os.path.exists(cur):
            safety = "pre-restore-%s.db" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            os.makedirs(os.path.join(data_dir, "backup"), exist_ok=True)
            src_c = sqlite3.connect(cur)
            dst_c = sqlite3.connect(os.path.join(data_dir, "backup", safety))
            try:
                src_c.backup(dst_c)
            finally:
                dst_c.close()
                src_c.close()
        for tmp, rel in staged_files:
            target = os.path.join(data_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(tmp, target)
        os.replace(staged_db, os.path.join(data_dir, "restore_pending.db"))
        return json.dumps({"ok": 1, "restart": 1, "shop": man.get("shop", ""),
                           "created_at": man.get("created_at", ""), "files": len(staged_files),
                           "safety_copy": safety}, ensure_ascii=False)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
