#!/usr/bin/env python3
"""MedStore live two-way sync (5.8). Pure stdlib: sqlite3 + urllib.

Design: project doc "instructions-remaining-projects-2026-11-29.md", section 1c.
Sync is OFF until the owner turns it on in Settings (settings key sync_on = 1).

- The local SQLite database stays the source of truth. The app works with no internet; changes
  wait in sync_outbox and go out when a connection exists.
- Every synced row has a random uid. Backups keep it, so a restored PC keeps the same identity.
  Foreign keys travel as uids and are turned back into local ids on arrival.
- Local changes are found with a shadow copy (sync_shadow): the last values this PC sent or applied.
  Triggers only mark a row dirty, so app code is unchanged and an applied remote change never echoes.
- Ops: "ins" (whole row), "upd" (changed columns, last writer wins by a hybrid logical clock),
  "del" (tombstone), and counter deltas for stock (batches.qty). Deltas add up, so two PCs that sell
  from one batch at the same time both count.
- Apply is idempotent by op id. An op whose parent row has not arrived yet is parked and retried.
- Transport: Firestore REST, stores/{store}/ops/{op id}, with a Firebase ID token refreshed from the
  stored refresh token. Users, passwords, licence and device settings never leave the PC.
"""
import datetime
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# (table, foreign keys {column: parent table}, counter columns, columns that stay on this PC)
TABLES = (
    ("suppliers", {}, (), ()),
    ("medicines", {"supplier_id": "suppliers"}, (), ("has_photo",)),
    ("doctors", {}, (), ()),
    ("doctor_payouts", {"doctor_id": "doctors"}, (), ()),
    ("batches", {"medicine_id": "medicines", "supplier_id": "suppliers"}, ("qty",), ()),
    ("bills", {"doctor_id": "doctors"}, (), ("user_id",)),
    ("advances", {"bill_id": "bills"}, (), ()),
    ("inst_plans", {"bill_id": "bills"}, (), ()),
    ("inst_rows", {"plan_id": "inst_plans"}, (), ()),
    ("bill_items", {"bill_id": "bills", "medicine_id": "medicines", "batch_id": "batches"}, (), ()),
    ("bill_returns", {"bill_id": "bills", "bill_item_id": "bill_items", "medicine_id": "medicines",
                      "batch_id": "batches"}, (), ()),
    ("purchases", {"supplier_id": "suppliers", "medicine_id": "medicines", "batch_id": "batches"}, (), ()),
    ("stock_recoveries", {"batch_id": "batches", "medicine_id": "medicines", "supplier_id": "suppliers"}, (), ()),
    ("expenses", {}, (), ("photo",)),
    ("tax_payments", {}, (), ()),
)
ORDER = [t[0] for t in TABLES]
SPEC = {t[0]: {"fk": dict(t[1]), "counters": frozenset(t[2]), "skip": frozenset(t[3])} for t in TABLES}

# Business settings that follow the store. Secrets, licence, backup folders, printers and this PC's
# identity are never listed here.
SETTINGS_SYNC = (
    "hospital_name", "address", "phone", "footer", "timing", "hospital_reg_no", "ntn", "shop_type",
    "sales_tax_pct", "feature_installment", "feature_advance", "feature_staff", "feature_tax_paid",
    "qist_markup", "thermal_fields", "max_discount_seller", "default_margin_pct", "pay_modes",
    "print_refused_strikethrough", "print_status_qr", "seller_sees_cost", "label_size",
    "invoice_edit_by_operator", "invoice_auto_post", "fbr_province", "fbr_hs_code", "fbr_uom",
    "fbr_sale_type", "fbr_rate", "fbr_scenario", "fbr_buyer_name", "fbr_env",
)

OP_TTL_DAYS = 30          # Firestore TTL field expire_at (owner enables the TTL policy once)
APPLIED_KEEP_DAYS = 45    # longer than OP_TTL_DAYS, so an old op can never be applied twice
OVERLAP_SECONDS = 30      # pulls re-read this much before the cursor; duplicates are skipped by op id
PULL_PAGE = 300
PUSH_BATCH = 200
CYCLE_BUDGET = 90         # seconds per push loop
# SQL for "now" in ms (UTC). The change triggers store it, so the HLC of a local write is the time of the edit,
# not the time of the next sync round (an offline PC's older edit must not beat a newer edit from another PC).
NOW_MS = "CAST((julianday('now') - 2440587.5) * 86400000.0 AS INTEGER)"

SYSTEM_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sync_dirty(tbl TEXT, lid INTEGER, edit_ms INTEGER DEFAULT 0, PRIMARY KEY(tbl, lid));
CREATE TABLE IF NOT EXISTS sync_shadow(tbl TEXT, uid TEXT, lid INTEGER, vals TEXT, PRIMARY KEY(tbl, uid));
CREATE INDEX IF NOT EXISTS i_sync_shadow_lid ON sync_shadow(tbl, lid);
CREATE TABLE IF NOT EXISTS sync_clock(tbl TEXT, uid TEXT, col TEXT, hlc TEXT, PRIMARY KEY(tbl, uid, col));
CREATE TABLE IF NOT EXISTS sync_tomb(tbl TEXT, uid TEXT, hlc TEXT, PRIMARY KEY(tbl, uid));
CREATE TABLE IF NOT EXISTS sync_applied(op_id TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS sync_parked(op_id TEXT PRIMARY KEY, body TEXT, tries INTEGER DEFAULT 0, err TEXT DEFAULT '', at TEXT);
CREATE TABLE IF NOT EXISTS sync_outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT UNIQUE, body TEXT, at TEXT);
"""


class SyncError(Exception):
    pass


class _Missing(Exception):
    """A foreign key points at a row that has not arrived yet: park the op."""


def _now_ms():
    return int(time.time() * 1000)


def _iso_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _new_uid():
    return uuid.uuid4().hex


def valid_prefix(p):
    return bool(re.fullmatch(r"[A-Za-z0-9]{1,8}", p or ""))


def valid_store(s):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{2,64}", s or ""))


def fmt_bill_no(prefix, bid):
    """Bill number on the receipt. With a PC prefix (sync on) numbers never clash: PC1-000480."""
    return ("%s-%06d" % (prefix, bid)) if prefix else ("%06d" % bid)


def item_code_trigger_sql():
    """Item code (ITM000001...) for medicines with a blank code. Prefix from sync_meta: PC1-ITM000001."""
    pfx = "COALESCE((SELECT v FROM sync_meta WHERE k='code_prefix'),'')"
    nxt = ("%s || 'ITM' || printf('%%06d', COALESCE((SELECT MAX(CAST(SUBSTR(item_code, LENGTH(%s)+4) AS INTEGER)) "
           "FROM medicines WHERE item_code LIKE %s || 'ITM%%'),0)+1)") % (pfx, pfx, pfx)
    return [
        "DROP TRIGGER IF EXISTS med_item_code_ins",
        "CREATE TRIGGER med_item_code_ins AFTER INSERT ON medicines "
        "WHEN NEW.item_code IS NULL OR TRIM(NEW.item_code)='' "
        "BEGIN UPDATE medicines SET item_code=" + nxt + " WHERE id=NEW.id; END",
        "DROP TRIGGER IF EXISTS med_item_code_upd",
        "CREATE TRIGGER med_item_code_upd AFTER UPDATE OF item_code ON medicines "
        "WHEN NEW.item_code IS NULL OR TRIM(NEW.item_code)='' "
        "BEGIN UPDATE medicines SET item_code=" + nxt + " WHERE id=NEW.id; END",
    ]


def _ts_string(sec):
    dt = datetime.datetime.fromtimestamp(sec, datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + ("%06dZ" % dt.microsecond)


def _parse_ts(s):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?Z?$", str(s or ""))
    if not m:
        return 0.0
    frac = (m.group(7) or "0")[:6].ljust(6, "0")
    dt = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)),
                           int(m.group(5)), int(m.group(6)), tzinfo=datetime.timezone.utc)
    return dt.timestamp() + int(frac) / 1e6


def _stamp_parts(s):
    try:
        return int(s[:13]), int(s[14:20])
    except (TypeError, ValueError):
        return 0, 0


def _http(method, url, body=None, headers=None, timeout=25):
    """(status, parsed JSON or text). Network trouble raises SyncError (never includes secrets)."""
    data = None
    hdr = dict(headers or {})
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body).encode("utf-8")
            hdr.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SyncError("network: %s" % type(e).__name__)
    try:
        parsed = json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        parsed = raw[:300].decode("utf-8", "replace")
    return status, parsed


class Tokens:
    """Firebase ID token from the stored refresh token (securetoken). Refreshes before it expires."""

    def __init__(self, api_key, refresh_token, base="https://securetoken.googleapis.com/v1", on_refresh=None):
        self.api_key = api_key
        self.refresh_token = refresh_token
        self.base = base.rstrip("/")
        self.on_refresh = on_refresh
        self.id_token = ""
        self.exp = 0.0

    def get(self, force=False):
        if force or not self.id_token or time.time() > self.exp - 120:
            self._refresh()
        return self.id_token

    def _refresh(self):
        if not self.refresh_token:
            raise SyncError("sign-in needed")
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.refresh_token}).encode()
        st, j = _http("POST", "%s/token?key=%s" % (self.base, urllib.parse.quote(self.api_key, safe="")), body,
                      {"Content-Type": "application/x-www-form-urlencoded"})
        if st >= 300 or not isinstance(j, dict) or "id_token" not in j:
            raise SyncError("token refresh failed (HTTP %s)" % st)
        self.id_token = j["id_token"]
        self.exp = time.time() + float(j.get("expires_in") or 3600)
        nr = j.get("refresh_token")
        if nr and nr != self.refresh_token:
            self.refresh_token = nr
            if self.on_refresh:
                self.on_refresh(nr)


def sign_in_google(api_key, google_id_token, request_uri="http://localhost",
                   base="https://identitytoolkit.googleapis.com/v1"):
    """Google ID token -> Firebase session (refresh token + uid). Used once per PC."""
    body = {"postBody": "id_token=%s&providerId=google.com" % urllib.parse.quote(google_id_token, safe=""),
            "requestUri": request_uri, "returnSecureToken": True, "returnIdpCredential": False}
    st, j = _http("POST", "%s/accounts:signInWithIdp?key=%s" % (base.rstrip("/"),
                                                              urllib.parse.quote(api_key, safe="")), body)
    if st >= 300 or not isinstance(j, dict) or "refreshToken" not in j:
        raise SyncError("sign-in failed (HTTP %s)" % st)
    return {"id_token": j.get("idToken", ""), "refresh_token": j["refreshToken"], "uid": j.get("localId", "")}


class Transport:
    """Firestore REST. Ops live at stores/{store}/ops/{op id}; received_at is set by the server."""

    def __init__(self, project, store, tokens, base="https://firestore.googleapis.com/v1", retries=4,
                 sleep=time.sleep):
        self.tokens = tokens
        self.base = base.rstrip("/")
        self.root = "projects/%s/databases/(default)/documents" % project
        self.store_path = "%s/stores/%s" % (self.root, store)
        self.retries = retries
        self.sleep = sleep

    def _call(self, method, url, body):
        tok = self.tokens.get()
        attempt, refreshed = 0, False
        while True:
            st, data = _http(method, url, body, {"Authorization": "Bearer " + tok})
            if st == 401 and not refreshed:
                tok = self.tokens.get(force=True)
                refreshed = True
                continue
            if (st == 429 or st >= 500) and attempt < self.retries:
                attempt += 1
                self.sleep(min(60, 2 ** attempt))
                continue
            if st >= 300:
                raise SyncError("firestore HTTP %s" % st)
            return data

    def commit_ops(self, ops, dev):
        """ops: list of (op_id, body json text). Writing the same op id twice is harmless."""
        exp = _ts_string(time.time() + OP_TTL_DAYS * 86400)
        writes = []
        for op_id, body in ops:
            writes.append({
                "update": {"name": "%s/ops/%s" % (self.store_path, op_id),
                           "fields": {"body": {"stringValue": body}, "dev": {"stringValue": dev},
                                      "expire_at": {"timestampValue": exp}}},
                "updateTransforms": [{"fieldPath": "received_at", "setToServerValue": "REQUEST_TIME"}],
            })
        self._call("POST", "%s/%s:commit" % (self.base, self.root), {"writes": writes})

    def ensure_store(self, owner_uid):
        """Store document with its owner. The security rules allow the owner's ops only."""
        doc = {"name": self.store_path, "fields": {"owner": {"stringValue": owner_uid}}}
        self._call("POST", "%s/%s:commit" % (self.base, self.root), {"writes": [{"update": doc}]})

    def iter_ops(self, since_ts, page=PULL_PAGE):
        """Yields pages (lists) of {name, op_id, body, received_at}, oldest first."""
        url = "%s/%s:runQuery" % (self.base, self.store_path)
        start = None
        while True:
            sq = {"from": [{"collectionId": "ops"}],
                  "where": {"fieldFilter": {"field": {"fieldPath": "received_at"}, "op": "GREATER_THAN_OR_EQUAL",
                                            "value": {"timestampValue": since_ts}}},
                  "orderBy": [{"field": {"fieldPath": "received_at"}, "direction": "ASCENDING"},
                              {"field": {"fieldPath": "__name__"}, "direction": "ASCENDING"}],
                  "limit": page}
            if start:
                sq["startAt"] = {"values": [{"timestampValue": start[0]}, {"referenceValue": start[1]}],
                                 "before": False}
            rows = self._call("POST", url, {"structuredQuery": sq})
            docs = [r["document"] for r in rows if isinstance(r, dict) and "document" in r] \
                if isinstance(rows, list) else []
            out = []
            for d in docs:
                f = d.get("fields") or {}
                try:
                    out.append({"name": d["name"], "op_id": d["name"].rsplit("/", 1)[1],
                                "body": f["body"]["stringValue"], "received_at": f["received_at"]["timestampValue"]})
                except (KeyError, TypeError, IndexError):
                    continue
            if out:
                yield out
            if len(docs) < page or not out:
                return
            start = (out[-1]["received_at"], out[-1]["name"])


class Engine:
    def __init__(self, conn, lock, device_id, prefix="", log=None):
        self.c = conn
        self.lock = lock
        self.dev = device_id
        self.prefix = prefix or ""
        self.log = log or (lambda msg: None)
        self.cols = {}
        self.ms, self.cnt = 0, 0
        self.transport = None
        self.transport_key = None
        self.errors = 0
        self.last_error = ""
        self.last_push = ""
        self.last_pull = ""
        self.cycles = 0           # completed rounds (status shows it; tests and the UI wait on it)
        self._cycle_lock = threading.Lock()

    # ------------------------------------------------------------------ setup
    def install(self):
        """Creates sync tables, uid columns, change triggers and the item-code triggers. Idempotent."""
        c = self.c
        c.executescript(SYSTEM_SCHEMA)
        for t in ORDER:
            names = [r[1] for r in c.execute("PRAGMA table_info(%s)" % t)]
            if "uid" not in names:
                c.execute("ALTER TABLE %s ADD COLUMN uid TEXT" % t)
        if "origin" not in [r[1] for r in c.execute("PRAGMA table_info(bills)")]:
            c.execute("ALTER TABLE bills ADD COLUMN origin TEXT DEFAULT ''")
        if "edit_ms" not in [r[1] for r in c.execute("PRAGMA table_info(sync_dirty)")]:   # DBs made before 5.8 final
            c.execute("ALTER TABLE sync_dirty ADD COLUMN edit_ms INTEGER DEFAULT 0")
        for t in ORDER:
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_%s_uid ON %s(uid)" % (t, t))
            c.execute("UPDATE %s SET uid=lower(hex(randomblob(16))) WHERE uid IS NULL" % t)
        self._install_triggers()
        # The seeded walk-in doctor gets the same uid on every PC (until this PC joins a store),
        # so sync does not create a second "walk-in" on each PC.
        c.execute("UPDATE doctors SET uid='walkin-1' WHERE id=1 AND name='Walk-in / No Doctor' AND uid<>'walkin-1' "
                  "AND NOT EXISTS (SELECT 1 FROM sync_meta WHERE k='store_bound')")
        self._set_meta("code_prefix", self.code_prefix())
        self._load_clock()
        self.cols = {}
        for t in ORDER:
            names = [r[1] for r in c.execute("PRAGMA table_info(%s)" % t)]
            self.cols[t] = [n for n in names if n not in ("id", "uid") and n not in SPEC[t]["skip"]]
        c.commit()

    def _install_triggers(self):
        c = self.c
        on = "(SELECT v FROM settings WHERE k='sync_on')='1'"
        for t in ORDER:
            for suffix in ("ins", "upd", "del"):
                c.execute("DROP TRIGGER IF EXISTS sy_%s_%s" % (t, suffix))
            c.execute("CREATE TRIGGER sy_%s_ins AFTER INSERT ON %s BEGIN "
                      "UPDATE %s SET uid=lower(hex(randomblob(16))) WHERE id=NEW.id AND uid IS NULL; "
                      "INSERT INTO sync_dirty(tbl, lid, edit_ms) SELECT '%s', NEW.id, %s WHERE %s "
                      "ON CONFLICT(tbl, lid) DO UPDATE SET edit_ms=excluded.edit_ms; END" % (t, t, t, t, NOW_MS, on))
            c.execute("CREATE TRIGGER sy_%s_upd AFTER UPDATE ON %s WHEN %s BEGIN "
                      "INSERT INTO sync_dirty(tbl, lid, edit_ms) VALUES('%s', NEW.id, %s) "
                      "ON CONFLICT(tbl, lid) DO UPDATE SET edit_ms=excluded.edit_ms; END" % (t, t, on, t, NOW_MS))
            c.execute("CREATE TRIGGER sy_%s_del AFTER DELETE ON %s WHEN %s BEGIN "
                      "INSERT INTO sync_dirty(tbl, lid, edit_ms) VALUES('%s', OLD.id, %s) "
                      "ON CONFLICT(tbl, lid) DO UPDATE SET edit_ms=excluded.edit_ms; END" % (t, t, on, t, NOW_MS))
        for ddl in item_code_trigger_sql():
            c.execute(ddl)

    def code_prefix(self):
        return (self.prefix + "-") if self.prefix else ""

    def set_device(self, prefix):
        """Caller holds the lock and commits. The prefix is device-local and never synced."""
        self.prefix = prefix or ""
        self._set_meta("code_prefix", self.code_prefix())

    def resume(self):
        """Caller holds the lock and commits. Sync was off for a while, so edits made then were never marked.
        The next flush checks every row and every shadow entry and sends only the real differences."""
        self._set_meta("boot_done", "")

    def join_baseline(self):
        """Caller holds the lock and commits. This PC joins a store that already has data. Its own rows and settings
        (defaults or old values) become the baseline: they are NOT sent, so they cannot overwrite the store. The
        store's values arrive with the first pull; from then on only real changes are sent."""
        c = self.c
        for t in ORDER:
            cur = c.execute("SELECT * FROM %s" % t)
            names = [d[0] for d in cur.description]
            for r in cur.fetchall():
                row = dict(zip(names, r))
                if row.get("uid"):
                    self._shadow_put(t, row["uid"], row["id"], self._snapshot(t, row))
        for k in SETTINGS_SYNC:
            r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
            self._shadow_put("settings", k, 0, {"v": r[0] if r else None})
        c.execute("DELETE FROM sync_dirty")

    # ------------------------------------------------------------------ small helpers
    def _rows(self, sql, args=()):
        cur = self.c.execute(sql, args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def _meta(self, k):
        r = self.c.execute("SELECT v FROM sync_meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def _set_meta(self, k, v):
        self.c.execute("INSERT OR REPLACE INTO sync_meta(k,v) VALUES(?,?)", (k, v))

    def _on(self):
        """Sync chalta hai sirf jab on ho AUR is PC ka prefix ho (bina prefix ke bill number aapas mein takra sakte hain)."""
        r = self.c.execute("SELECT v FROM settings WHERE k='sync_on'").fetchone()
        return bool(r) and r[0] == "1" and valid_prefix(self.prefix)

    def _is_demo(self, t, lid):
        return self.c.execute("SELECT 1 FROM demo_rows WHERE tbl=? AND rid=?", (t, lid)).fetchone() is not None

    def _fetch(self, t, lid):
        cur = self.c.execute("SELECT * FROM %s WHERE id=?" % t, (lid,))
        r = cur.fetchone()
        if r is None:
            return None
        return dict(zip([d[0] for d in cur.description], r))

    def _uid_of(self, parent, lid):
        if lid is None or self._is_demo(parent, lid):
            return None
        r = self.c.execute("SELECT uid FROM %s WHERE id=?" % parent, (lid,)).fetchone()
        return r[0] if r else None

    def _lid_of(self, parent, uid):
        if uid is None:
            return None
        if self._tomb(parent, uid) is not None:
            return None
        r = self.c.execute("SELECT id FROM %s WHERE uid=?" % parent, (uid,)).fetchone()
        if r is None:
            raise _Missing()
        return r[0]

    def _snapshot(self, t, row):
        fk = SPEC[t]["fk"]
        out = {}
        for k in self.cols[t]:
            v = row.get(k)
            out[k] = self._uid_of(fk[k], v) if k in fk else v
        return out

    def _shadow_get(self, t, uid):
        r = self.c.execute("SELECT vals FROM sync_shadow WHERE tbl=? AND uid=?", (t, uid)).fetchone()
        return json.loads(r[0]) if r else None

    def _shadow_put(self, t, uid, lid, vals):
        self.c.execute("INSERT OR REPLACE INTO sync_shadow(tbl,uid,lid,vals) VALUES(?,?,?,?)",
                       (t, uid, lid, json.dumps(vals, sort_keys=True, separators=(",", ":"))))

    def _clock_get(self, t, uid, col):
        r = self.c.execute("SELECT hlc FROM sync_clock WHERE tbl=? AND uid=? AND col=?", (t, uid, col)).fetchone()
        return r[0] if r else ""

    def _clock_set(self, t, uid, cols, hlc):
        self.c.executemany("INSERT OR REPLACE INTO sync_clock(tbl,uid,col,hlc) VALUES(?,?,?,?)",
                           [(t, uid, col, hlc) for col in cols])

    def _tomb(self, t, uid):
        r = self.c.execute("SELECT hlc FROM sync_tomb WHERE tbl=? AND uid=?", (t, uid)).fetchone()
        return r[0] if r else None

    def _tomb_put(self, t, uid, hlc):
        cur = self._tomb(t, uid)
        if cur is None or cur < hlc:
            self.c.execute("INSERT OR REPLACE INTO sync_tomb(tbl,uid,hlc) VALUES(?,?,?)", (t, uid, hlc))

    # ------------------------------------------------------------------ clock (hybrid logical clock)
    def _load_clock(self):
        self.ms, self.cnt = 0, 0
        v = self._meta("hlc")
        if v:
            try:
                a, b = v.split(".")
                self.ms, self.cnt = int(a), int(b)
            except ValueError:
                pass

    def _save_clock(self):
        self._set_meta("hlc", "%d.%d" % (self.ms, self.cnt))

    def _stamp(self, edit_ms=0):
        """HLC for a local write. edit_ms: when the row really changed (sync_dirty); 0 means now."""
        if edit_ms:
            return "%013d.%06d.%s" % (int(edit_ms), 0, self.dev)
        pt = _now_ms()
        if pt > self.ms:
            self.ms, self.cnt = pt, 0
        else:
            self.cnt += 1
        return "%013d.%06d.%s" % (self.ms, self.cnt, self.dev)

    def merge(self, remote):
        rms, rcnt = _stamp_parts(remote)
        pt = _now_ms()
        if pt > self.ms and pt > rms:
            self.ms, self.cnt = pt, 0
        elif rms > self.ms:
            self.ms, self.cnt = rms, rcnt + 1
        elif self.ms > rms:
            self.cnt += 1
        else:
            self.cnt = max(self.cnt, rcnt) + 1

    # ------------------------------------------------------------------ local changes -> ops
    def _emit(self, t, uid, kind, hlc, c=None, d=None):
        op = {"v": 1, "id": uuid.uuid4().hex, "dev": self.dev, "hlc": hlc, "k": kind, "t": t, "u": uid}
        if c is not None:
            op["c"] = c
        if d:
            op["d"] = d
        body = json.dumps(op, sort_keys=True, separators=(",", ":"))
        now = _iso_now()
        self.c.execute("INSERT INTO sync_outbox(op_id, body, at) VALUES(?,?,?)", (op["id"], body, now))
        self.c.execute("INSERT OR IGNORE INTO sync_applied(op_id, at) VALUES(?,?)", (op["id"], now))
        if kind == "del":
            self._tomb_put(t, uid, hlc)
        return op

    def _emit_row(self, t, lid, edit_ms=0):
        c = self.c
        if self._is_demo(t, lid):
            return 0
        row = self._fetch(t, lid)
        sh = c.execute("SELECT uid, vals FROM sync_shadow WHERE tbl=? AND lid=?", (t, lid)).fetchone()
        old_uid = sh[0] if sh else None
        if row is None:
            if old_uid:
                self._emit(t, old_uid, "del", self._stamp(edit_ms))
                c.execute("DELETE FROM sync_shadow WHERE tbl=? AND uid=?", (t, old_uid))
                return 1
            return 0
        uid = row.get("uid")
        if not uid:
            uid = _new_uid()
            c.execute("UPDATE %s SET uid=? WHERE id=?" % t, (uid, lid))
        n = 0
        if old_uid and old_uid != uid:
            self._emit(t, old_uid, "del", self._stamp(edit_ms))
            c.execute("DELETE FROM sync_shadow WHERE tbl=? AND uid=?", (t, old_uid))
            n += 1
            old_uid = None
        spec = SPEC[t]
        cur = self._snapshot(t, row)
        if old_uid is None:
            hlc = self._stamp(edit_ms)
            self._emit(t, uid, "ins", hlc, c=cur)
            self._shadow_put(t, uid, lid, cur)
            self._clock_set(t, uid, [k for k in cur if k not in spec["counters"]], hlc)
            return n + 1
        old = self._shadow_get(t, uid) or {}
        changed, deltas = {}, {}
        for k, v in cur.items():
            if k in spec["counters"]:
                d = (v or 0) - (old.get(k) or 0)
                if abs(d) > 1e-9:
                    deltas[k] = round(d, 6)
            elif k not in old or old.get(k) != v:
                changed[k] = v
        if not changed and not deltas:
            return n
        hlc = self._stamp(edit_ms)
        self._emit(t, uid, "upd", hlc, c=changed or None, d=deltas or None)
        self._shadow_put(t, uid, lid, cur)
        if changed:
            self._clock_set(t, uid, list(changed), hlc)
        return n + 1

    def _emit_settings(self):
        c = self.c
        n = 0
        marks = ",".join("?" * len(SETTINGS_SYNC))
        cur = {r[0]: r[1] for r in c.execute("SELECT k, v FROM settings WHERE k IN (%s)" % marks,
                                             SETTINGS_SYNC).fetchall()}
        for k in SETTINGS_SYNC:
            v = cur.get(k)
            sh = self._shadow_get("settings", k)
            if sh is None and v is None:
                continue
            if sh is not None and sh.get("v") == v:
                continue
            hlc = self._stamp()
            self._emit("settings", k, "upd", hlc, c={"v": v})
            self._shadow_put("settings", k, 0, {"v": v})
            self._clock_set("settings", k, ["v"], hlc)
            n += 1
        return n

    def flush_local(self):
        """Caller holds the lock. Turns local changes into outbox ops. Returns how many ops were made."""
        if not self._on():
            return 0
        c = self.c
        if self._meta("boot_done") != "1":
            for t in ORDER:
                c.execute("INSERT OR IGNORE INTO sync_dirty(tbl, lid) SELECT '%s', id FROM %s" % (t, t))
                # rows deleted while sync was off still have a shadow entry: they are checked too (tombstone)
                c.execute("INSERT OR IGNORE INTO sync_dirty(tbl, lid) SELECT tbl, lid FROM sync_shadow WHERE tbl=?", (t,))
            self._set_meta("boot_done", "1")
        n = 0
        for t in ORDER:
            marks = c.execute("SELECT lid, edit_ms FROM sync_dirty WHERE tbl=? ORDER BY lid", (t,)).fetchall()
            c.execute("DELETE FROM sync_dirty WHERE tbl=?", (t,))
            for lid, edit_ms in marks:
                n += self._emit_row(t, lid, edit_ms or 0)
        n += self._emit_settings()
        self._save_clock()
        c.commit()
        return n

    # ------------------------------------------------------------------ remote ops -> local rows
    def _apply_one(self, op):
        c = self.c
        op_id = op.get("id")
        if not op_id:
            return "bad"
        if c.execute("SELECT 1 FROM sync_applied WHERE op_id=?", (op_id,)).fetchone():
            c.execute("DELETE FROM sync_parked WHERE op_id=?", (op_id,))
            c.commit()
            return "dup"
        self.merge(op.get("hlc") or "")
        try:
            t = op.get("t")
            if t == "settings":
                res = self._apply_setting(op)
            elif t in SPEC and op.get("k") == "ins":
                res = self._apply_ins(op)
            elif t in SPEC and op.get("k") == "upd":
                res = self._apply_upd(op)
            elif t in SPEC and op.get("k") == "del":
                res = self._apply_del(op)
            else:
                res = "bad"
            c.execute("INSERT OR IGNORE INTO sync_applied(op_id, at) VALUES(?,?)", (op_id, _iso_now()))
            c.execute("DELETE FROM sync_parked WHERE op_id=?", (op_id,))
            c.commit()
            return res
        except _Missing:
            c.rollback()
            self._park(op, "waiting for a row that has not arrived")
            return "parked"
        except Exception as e:  # a bad op must never stop the others
            c.rollback()
            self._park(op, "%s: %s" % (type(e).__name__, str(e)[:160]))
            return "error"

    def _park(self, op, err):
        body = json.dumps(op, sort_keys=True, separators=(",", ":"))
        self.c.execute("INSERT OR REPLACE INTO sync_parked(op_id, body, tries, err, at) VALUES(?,?,"
                       "COALESCE((SELECT tries FROM sync_parked WHERE op_id=?),0)+1,?,?)",
                       (op["id"], body, op["id"], err, _iso_now()))
        self.c.commit()

    def _apply_ins(self, op):
        c = self.c
        t, uid, hlc = op["t"], op["u"], op["hlc"]
        spec = SPEC[t]
        data = op.get("c") or {}
        tomb = self._tomb(t, uid)
        if tomb is not None:
            if tomb >= hlc:
                return "skip"
            c.execute("DELETE FROM sync_tomb WHERE tbl=? AND uid=?", (t, uid))
        if c.execute("SELECT 1 FROM %s WHERE uid=?" % t, (uid,)).fetchone():
            return self._apply_upd({"t": t, "u": uid, "hlc": hlc, "c": data, "k": "upd"})
        cols, vals = [], []
        for k in self.cols[t]:
            if k not in data:
                continue
            v = data[k]
            if k in spec["fk"]:
                v = self._lid_of(spec["fk"][k], v)
            cols.append(k)
            vals.append(v)
        if t == "bills":   # cashier: users do not sync, so the local user is found by name
            r = c.execute("SELECT id FROM users WHERE username=?", (data.get("user_name"),)).fetchone()
            cols.append("user_id")
            vals.append(r[0] if r else None)
        cols.append("uid")
        vals.append(uid)
        cur = c.execute("INSERT INTO %s(%s) VALUES(%s)" % (t, ",".join(cols), ",".join("?" * len(cols))), vals)
        lid = cur.lastrowid
        row = self._fetch(t, lid)
        self._shadow_put(t, uid, lid, self._snapshot(t, row))
        self._clock_set(t, uid, [k for k in self.cols[t] if k not in spec["counters"]], hlc)
        return "ok"

    def _apply_upd(self, op):
        c = self.c
        t, uid, hlc = op["t"], op["u"], op["hlc"]
        spec = SPEC[t]
        if self._tomb(t, uid) is not None:     # delete wins: an update never brings a deleted row back
            return "skip"
        row = c.execute("SELECT id FROM %s WHERE uid=?" % t, (uid,)).fetchone()
        if row is None:
            raise _Missing()
        lid = row[0]
        shadow = self._shadow_get(t, uid)
        if shadow is None:     # first sight: the local row is the baseline (flush ran before this batch)
            shadow = self._snapshot(t, self._fetch(t, lid))
        sets, params, clocks = [], [], []
        new_shadow = dict(shadow)
        for k, v in (op.get("c") or {}).items():
            if k not in self.cols[t] or k in spec["counters"]:
                continue
            if self._clock_get(t, uid, k) >= hlc:
                continue
            lv = self._lid_of(spec["fk"][k], v) if k in spec["fk"] else v
            sets.append("%s=?" % k)
            params.append(lv)
            clocks.append(k)
            new_shadow[k] = v
        for k, dv in (op.get("d") or {}).items():
            if k not in spec["counters"]:
                continue
            sets.append("%s=ROUND(COALESCE(%s,0)+?,6)" % (k, k))
            params.append(dv)
            new_shadow[k] = round((shadow.get(k) or 0) + dv, 6)
        if sets:
            c.execute("UPDATE %s SET %s WHERE id=?" % (t, ", ".join(sets)), params + [lid])
        if clocks:
            self._clock_set(t, uid, clocks, hlc)
        self._shadow_put(t, uid, lid, new_shadow)
        return "ok"

    def _apply_del(self, op):
        c = self.c
        t, uid, hlc = op["t"], op["u"], op["hlc"]
        tomb = self._tomb(t, uid)
        if tomb is not None and tomb >= hlc:
            return "skip"
        self._tomb_put(t, uid, hlc)
        row = c.execute("SELECT id FROM %s WHERE uid=?" % t, (uid,)).fetchone()
        if row:
            c.execute("DELETE FROM sync_shadow WHERE tbl=? AND uid=?", (t, uid))
            c.execute("DELETE FROM %s WHERE id=?" % t, (row[0],))
        return "ok"

    def _apply_setting(self, op):
        c = self.c
        k, hlc = op["u"], op["hlc"]
        v = (op.get("c") or {}).get("v")
        if k not in SETTINGS_SYNC:
            return "skip"
        if self._clock_get("settings", k, "v") >= hlc:
            return "skip"
        if v is None:
            c.execute("DELETE FROM settings WHERE k=?", (k,))
        else:
            c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, v))
        self._shadow_put("settings", k, 0, {"v": v})
        self._clock_set("settings", k, ["v"], hlc)
        return "ok"

    def _retry_parked(self):
        progress = True
        while progress:
            progress = False
            for op_id, body in self.c.execute("SELECT op_id, body FROM sync_parked ORDER BY at, op_id").fetchall():
                try:
                    op = json.loads(body)
                except ValueError:
                    self.c.execute("DELETE FROM sync_parked WHERE op_id=?", (op_id,))
                    continue
                if self._apply_one(op) == "ok":
                    progress = True

    def _seen(self, op_id):
        return bool(self.c.execute("SELECT 1 FROM sync_applied WHERE op_id=? UNION SELECT 1 FROM sync_parked "
                                   "WHERE op_id=?", (op_id, op_id)).fetchone())

    def _prune(self):
        cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=APPLIED_KEEP_DAYS))
        self.c.execute("DELETE FROM sync_applied WHERE at < ?", (cutoff.strftime("%Y-%m-%d %H:%M:%S"),))

    # ------------------------------------------------------------------ transport + cycle
    def ensure_transport(self, S):
        project = (S.get("sync_project") or "").strip()
        key = (S.get("sync_api_key") or "").strip()
        store = (S.get("sync_store") or "").strip()
        refresh = (S.get("sync_refresh") or "").strip()
        if not (project and key and store and refresh and valid_store(store)):
            self.transport = None
            return None
        sig = (project, key, store, refresh)
        if self.transport is None or self.transport_key != sig:
            tokens = Tokens(key, refresh,
                            base=os.environ.get("MEDSTORE_TOKEN_BASE") or "https://securetoken.googleapis.com/v1",
                            on_refresh=self._save_refresh)
            self.transport = Transport(project, store, tokens,
                                       base=os.environ.get("MEDSTORE_FIRESTORE_BASE")
                                       or "https://firestore.googleapis.com/v1")
            self.transport_key = sig
        return self.transport

    def _save_refresh(self, token):
        with self.lock:
            self.c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_refresh',?)", (token,))
            self.c.commit()

    def _settings(self):
        return {r[0]: r[1] for r in self.c.execute("SELECT k, v FROM settings WHERE k LIKE 'sync_%'").fetchall()}

    def push(self):
        if self.transport is None:
            return 0
        sent, t0 = 0, time.time()
        while time.time() - t0 < CYCLE_BUDGET:
            with self.lock:
                rows = self.c.execute("SELECT op_id, body FROM sync_outbox ORDER BY seq LIMIT ?",
                                      (PUSH_BATCH,)).fetchall()
            if not rows:
                break
            self.transport.commit_ops(rows, self.dev)
            with self.lock:
                self.c.executemany("DELETE FROM sync_outbox WHERE op_id=?", [(r[0],) for r in rows])
                self.c.commit()
            sent += len(rows)
            if len(rows) < PUSH_BATCH:
                break
        if sent:
            self.last_push = _iso_now()
        return sent

    def pull(self):
        if self.transport is None:
            return 0
        cur = self._meta("pull_cursor")
        since = _ts_string(0)
        if cur:
            try:
                since = _ts_string(_parse_ts(json.loads(cur)["ts"]) - OVERLAP_SECONDS)
            except (ValueError, KeyError, TypeError):
                since = _ts_string(0)
        total = 0
        for page in self.transport.iter_ops(since):
            fresh = []
            with self.lock:
                for d in page:
                    if self._seen(d["op_id"]):
                        continue
                    try:
                        fresh.append(json.loads(d["body"]))
                    except ValueError:
                        continue
            with self.lock:
                if fresh:
                    self.flush_local()
                    for op in sorted(fresh, key=lambda o: (o.get("hlc") or "", o.get("id") or "")):
                        self._apply_one(op)
                    total += len(fresh)
                self._set_meta("pull_cursor", json.dumps({"ts": page[-1]["received_at"], "name": page[-1]["name"]}))
                self.c.commit()
        with self.lock:
            self._retry_parked()
            self.c.commit()
        self.last_pull = _iso_now()
        return total

    def cycle(self):
        """One round: local changes -> outbox, push, pull and apply. Only one round runs at a time."""
        if not self._cycle_lock.acquire(blocking=False):
            return False
        try:
            with self.lock:
                self.flush_local()
                self._prune()
                self.c.commit()
            self.push()
            self.pull()
            with self.lock:
                self.flush_local()
            self.errors = 0
            self.last_error = ""
            self.cycles += 1
            return True
        finally:
            self._cycle_lock.release()

    def cycle_if_on(self):
        with self.lock:
            if not self._on():
                return False
            S = self._settings()
        if self.ensure_transport(S) is None:
            return False
        return self.cycle()

    def note_error(self, e):
        self.errors += 1
        msg = "%s: %s" % (type(e).__name__, str(e)[:200])
        if msg != self.last_error:      # offline ke waqt har 15 second ki ek hi line na chhape
            self.log("sync: %s" % msg)
        self.last_error = msg

    # ------------------------------------------------------------------ enabling
    def enable_check(self, store):
        """Error text, or '' when this PC may turn sync on for the store."""
        if not valid_prefix(self.prefix):
            return "Pehle is PC ka naam (prefix) likhein, jaise PC1 ya PC2 (sirf harf aur numbers, 8 tak)."
        bound = self._meta("store_bound") or ""
        if bound:
            return "" if bound == store else "Is database ka sync store '%s' hai. Naya store alag database se chalayein." % bound
        local = sum(self.c.execute("SELECT COUNT(*) FROM %s WHERE id NOT IN (SELECT rid FROM demo_rows WHERE tbl='%s')"
                                   % (t, t)).fetchone()[0] for t in ("medicines", "bills"))
        if local:
            if self.transport is None:
                return ""     # cannot look at the store yet; the first real cycle checks again
            try:
                if next(self.transport.iter_ops(_ts_string(0), page=1), None):
                    return ("Store pehle se sync ho chuka hai. Is PC par pehle store ka backup wapas lein "
                            "(naya PC), phir sync on karein.")
            except SyncError:
                return "Firebase se jawab nahi aaya. Internet dekh kar dobara koshish karein."
        return ""

    def bind_store(self, store):
        """Caller holds the lock and commits."""
        if not self._meta("store_bound"):
            self._set_meta("store_bound", store)

    def status(self, S):
        with self.lock:
            outbox = self.c.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
            parked = self.c.execute("SELECT COUNT(*) FROM sync_parked").fetchone()[0]
            bound = self._meta("store_bound") or ""
            stuck = [r[0] for r in self.c.execute("SELECT err FROM sync_parked ORDER BY at DESC LIMIT 3").fetchall()]
        return {
            "on": (S.get("sync_on") == "1"),
            "prefix": self.prefix,
            "device": self.dev[:8],
            "store": S.get("sync_store") or "",
            "store_bound": bound,
            "configured": bool(S.get("sync_project") and S.get("sync_api_key") and S.get("sync_store")),
            "signed_in": bool(S.get("sync_refresh")),
            "outbox": outbox,
            "parked": parked,
            "parked_reasons": stuck,
            "last_push": self.last_push,
            "last_pull": self.last_pull,
            "last_error": self.last_error,
            "cycles": self.cycles,
        }


def load_device(path):
    """(device_id, prefix). Kept outside the database, so backups never copy one PC's identity to another."""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    if not re.fullmatch(r"[0-9a-f]{16,64}", str(d.get("device_id") or "")):
        d["device_id"] = uuid.uuid4().hex
        d.setdefault("prefix", "")
        save_device(path, d)
    p = str(d.get("prefix") or "")
    return d["device_id"], (p.upper() if valid_prefix(p) else "")


def save_device(path, d):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    os.replace(tmp, path)
