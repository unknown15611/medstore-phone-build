#!/usr/bin/env python3
"""Medical Store Software - Phase 1 server (pure Python, no extra installs).
Run:  python server.py     then open  http://localhost:8080
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subprocess, sqlite3, json, re, hashlib, secrets, socket, threading, time, datetime, shutil, math, calendar
import traceback
import base64, difflib, zipfile, csv, io, gzip, urllib.request, urllib.parse
import medsync   # live two-way sync (5.8): medsync.py, same folder (pure stdlib)
import intel     # 5.8: photo ka local OCR (Windows, bina account ke) + invoice parser: intel.py, same folder (pure stdlib)
import bkcrypt   # 5.8: encrypted backup folder ki files: bkcrypt.py, same folder (pure stdlib)
import code128   # 5.8: Code 128 barcode (labels): code128.py, same folder (pure stdlib)
import localai  # 5.9: offline matcher, classifier, nuskha parser (localai.py, same folder)
import hwlinks  # 5.9: scanner TCP / COM input aur label printer COM output: hwlinks.py, same folder (pure stdlib)
import payhub   # 5.9: payments (JazzCash/EasyPaisa request, card/bank ref, hisaab, locker): payhub.py, same folder (pure stdlib)


import license as LIC  # phone build: plain import
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode
from html import escape

APP_VERSION = "5.10"
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("MEDSTORE_DATA") or os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)
DB_PATH = os.path.join(DATA, "pharmacy.db")
STATIC = os.path.join(BASE, "static")
PORT = int(os.environ.get("PORT", "8080"))
LOCK = threading.RLock()
# 5.15: logins survive a restart. SESS maps sha256(token) -> {"uid", "seen"} and is saved to sessions.json
# (the token itself is never saved). A login unused for 30 days ends; each use refreshes it.
SESS_FILE = os.path.join(DATA, "sessions.json")
SESS_IDLE = 30 * 86400
SESS_LOCK = threading.RLock()


def _tok_key(tok):
    return hashlib.sha256(str(tok or "").encode("utf-8")).hexdigest()


def sess_save():
    """Logins disk par likhte hain (token ki jagah uska hash). Pehle temp file, phir replace: adhoori file nahi banti."""
    tmp = SESS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "sessions": SESS}, f)
        try:
            os.chmod(tmp, 0o600)   # sirf is user ko padh sakta hai (Windows par asar nahi karta)
        except OSError:
            pass
        os.replace(tmp, SESS_FILE)
    except OSError as e:
        print("logins save nahi hue:", e)


def sess_load():
    """Restart par saved logins wapas lete hain. File na ho ya kharab ho to khali (ek dafa dobara login)."""
    try:
        with open(SESS_FILE, encoding="utf-8") as f:
            raw = (json.load(f) or {}).get("sessions") or {}
        now = time.time()
        return {k: v for k, v in raw.items()
                if isinstance(v, dict) and v.get("uid") and now - float(v.get("seen") or 0) <= SESS_IDLE}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


SESS = sess_load()


def sess_add(tok, uid):
    with SESS_LOCK:
        SESS[_tok_key(tok)] = {"uid": int(uid), "seen": time.time()}
        sess_save()


def sess_uid(tok):
    """Token ka user id, ya None (login nahi, ya 30 din se istemal nahi hua)."""
    if not tok:
        return None
    k = _tok_key(tok)
    with SESS_LOCK:
        v = SESS.get(k)
        if not v:
            return None
        now = time.time()
        if now - float(v.get("seen") or 0) > SESS_IDLE:
            del SESS[k]
            sess_save()
            return None
        if now - float(v.get("seen") or 0) > 300:   # istemal par time refresh; har request par file nahi likhi jaati
            v["seen"] = now
            sess_save()
        return v.get("uid")


def sess_drop(tok):
    """Logout: is token ka login khatam."""
    if not tok:
        return
    with SESS_LOCK:
        if SESS.pop(_tok_key(tok), None) is not None:
            sess_save()

ALL_PERMS = ["bill", "view_all_bills", "cancel_bill", "edit_payment", "see_profit", "see_cost", "stock",
             "suppliers", "invoices", "doctors", "reports", "users", "settings", "audit", "staff"]
ROLE_PERMS = {
    "admin": ALL_PERMS,
    "seller": ["bill"],
    "stocker": ["stock", "suppliers", "invoices", "see_cost"],
}

DEFAULT_SETTINGS = {
    "hospital_name": "My Hospital Pharmacy", "remote_link": "", "store_slug": "", "hospital_reg_no": "", "address": "", "phone": "",
    "stock_view": "list", "share_contact": "0", "share_medicine": "0", "feature_installment": "0",
    "feature_advance": "0", "feature_staff": "0", "feature_tax_paid": "0", "sales_tax_pct": "0", "reg_contact": "0", "internet_cutoff": "0", "shop_type": "pharmacy", "qist_markup": json.dumps({"3": 0, "6": 0, "12": 0}),
    "timing": "", "logo": "", "footer": "Shukriya! Get well soon.", "printer_ip": "", "label_printer": "browser", "label_printer_ip": "", "label_size": "50x25", "label_opts": '{"barcode": 1, "qr": 1, "name": 1, "price": 1, "expiry": 0}',
    "printer_cols": "32", "max_discount_seller": "10", "backup_dir": "",
    "scanner_tcp_port": "0", "scanner_com": "", "scanner_baud": "9600", "label_link": "browser", "label_printer_com": "",
    "label_printer_baud": "9600", "unstock_sell": "1", "gemini_routes": "{}",
    "tabs_hidden": "", "live_backup": "1", "lock_folders": "1", "extra_devices": "0", "gemini_key": "", "google_client_id": "", "google_client_secret": "", "google_gis_client_id": "", "gemini_model": "gemini-2.5-flash", "invoice_edit_by_operator": "1", "invoice_auto_post": "1",
    "update_url": "", "auto_update": "1", "default_margin_pct": "", "franchise_enabled": "0", "public_url": "", "pay_modes": "1", "mic_input": "1", "print_refused_strikethrough": "1", "print_status_qr": "0", "seller_sees_cost": "1", "local_backup": "1", "drive_backup": "1", "fbr_verify": "0", "fbr_pos_id": "", "fbr_token": "", "fbr_env": "sandbox",
    "fbr_province": "Punjab", "fbr_hs_code": "3004.9099", "fbr_uom": "Numbers, pieces, units",
    "fbr_sale_type": "Exempt goods", "fbr_rate": "Exempt", "fbr_scenario": "SN006", "fbr_buyer_name": "Walk-in Customer", "ntn": "", "scan_inbox": "",
    "smtp_host": "smtp.gmail.com", "smtp_port": "587", "smtp_user": "", "smtp_pass": "", "smtp_from": "",
    "hospital_link_enabled": "0", "hospital_url": "", "hospital_key": "",
    "thermal_fields": json.dumps({
        "hospital": 1, "logo": 1, "billno": 1, "datetime": 1, "doctor": 1, "item_rows": 1,
        "discount": 1, "total": 1, "paid": 1, "footer": 1, "mr": 0, "patient": 0, "batch": 0,
        "expiry": 0, "address": 0, "timing": 0, "phone": 0, "doctor_mobile": 0, "doctor_timing": 0,
        "operator": 1, "note": 0}),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, name TEXT, salt TEXT, pw TEXT,
  role TEXT, perms TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS inst_plans(id INTEGER PRIMARY KEY, bill_id INTEGER UNIQUE, created TEXT, by_user TEXT, cnt INTEGER, interval_days INTEGER, start_date TEXT);
CREATE TABLE IF NOT EXISTS inst_rows(id INTEGER PRIMARY KEY, plan_id INTEGER, seq INTEGER, due_date TEXT, amount REAL, paid REAL DEFAULT 0, status TEXT DEFAULT 'pending');
CREATE INDEX IF NOT EXISTS i_inst ON inst_rows(plan_id, seq);
CREATE TABLE IF NOT EXISTS advances(id INTEGER PRIMARY KEY, cust TEXT, cust_name TEXT DEFAULT '', mobile TEXT DEFAULT '', kind TEXT, amount REAL, bill_id INTEGER, ts TEXT, user TEXT, note TEXT DEFAULT '', pm TEXT DEFAULT 'cash');
CREATE INDEX IF NOT EXISTS i_adv_cust ON advances(cust);
CREATE TABLE IF NOT EXISTS staff(id INTEGER PRIMARY KEY, name TEXT, phone TEXT DEFAULT '', job TEXT DEFAULT '', salary REAL DEFAULT 0, active INTEGER DEFAULT 1, created TEXT, user TEXT);
CREATE TABLE IF NOT EXISTS staff_att(id INTEGER PRIMARY KEY, staff_id INTEGER, day TEXT, status TEXT, user TEXT, ts TEXT, UNIQUE(staff_id, day));
CREATE TABLE IF NOT EXISTS staff_adj(id INTEGER PRIMARY KEY, staff_id INTEGER, day TEXT, kind TEXT, amount REAL, note TEXT DEFAULT '', user TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS staff_pay(id INTEGER PRIMARY KEY, staff_id INTEGER, month TEXT, amount REAL, day TEXT, expense_id INTEGER, user TEXT, ts TEXT, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS staff_docs(id INTEGER PRIMARY KEY, staff_id INTEGER, kind TEXT, name TEXT, mime TEXT, data BLOB, ts TEXT, user TEXT);
CREATE INDEX IF NOT EXISTS i_staff_docs ON staff_docs(staff_id);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS suppliers(id INTEGER PRIMARY KEY, name TEXT, phone TEXT, address TEXT, hospital TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS medicines(id INTEGER PRIMARY KEY, name TEXT, generic TEXT, barcode TEXT, unit TEXT,
  min_stock REAL DEFAULT 0, supplier_id INTEGER, controlled INTEGER DEFAULT 0, rx_only INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS i_med_name ON medicines(name);
CREATE INDEX IF NOT EXISTS i_med_bar ON medicines(barcode);
CREATE TABLE IF NOT EXISTS stock_recoveries(id INTEGER PRIMARY KEY, ts TEXT, batch_id INTEGER, medicine_id INTEGER, supplier_id INTEGER,
  qty REAL, cost REAL, amount REAL, note TEXT, user TEXT);
CREATE TABLE IF NOT EXISTS rx_photos(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, file TEXT, mime TEXT, bill_id INTEGER,
  patient TEXT, mr_no TEXT, doctor TEXT, extracted TEXT);
CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, medicine_id INTEGER, batch_no TEXT, expiry TEXT,
  cost REAL, price REAL, qty REAL, supplier_id INTEGER, created TEXT);
CREATE INDEX IF NOT EXISTS i_bat_med ON batches(medicine_id);
CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY, ts TEXT, supplier_id INTEGER, invoice_no TEXT,
  medicine_id INTEGER, batch_id INTEGER, qty REAL, cost REAL, user TEXT);
CREATE TABLE IF NOT EXISTS doctors(id INTEGER PRIMARY KEY, name TEXT, reg_no TEXT, mobile TEXT, email TEXT,
  hospital TEXT, timing TEXT, discount_pct REAL DEFAULT 0, share_pct REAL DEFAULT 0, share_on TEXT DEFAULT 'sale',
  shortcut TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS bills(id INTEGER PRIMARY KEY, bill_no TEXT, client_id TEXT UNIQUE, ts TEXT, user_id INTEGER, user_name TEXT,
  doctor_id INTEGER, doctor_name TEXT, mr_no TEXT, patient TEXT, subtotal REAL, discount_pct REAL, discount_amt REAL,
  total REAL, cost REAL, share_pct REAL, doctor_share REAL, profit_after_discount REAL, net_profit REAL,
  paid REAL, status TEXT, pay_method TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS i_bill_ts ON bills(ts);
CREATE TABLE IF NOT EXISTS bill_items(id INTEGER PRIMARY KEY, bill_id INTEGER, medicine_id INTEGER, batch_id INTEGER,
  name TEXT, batch_no TEXT, expiry TEXT, qty REAL, price REAL, cost REAL);
CREATE TABLE IF NOT EXISTS unstock_log(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, medicine_id INTEGER, bill_id INTEGER, bill_item_id INTEGER,
  qty REAL, rate REAL, status TEXT DEFAULT 'OPEN', adjusted REAL DEFAULT 0, adjusted_ts TEXT DEFAULT '', adjust_batch_id INTEGER DEFAULT 0, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_images(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, filename TEXT, mime TEXT,
  path TEXT, supplier_id INTEGER, status TEXT DEFAULT 'new', extracted TEXT, invoice_no TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, day TEXT, category TEXT, amount REAL, vehicle TEXT DEFAULT '', payee TEXT DEFAULT '', ref_no TEXT DEFAULT '', note TEXT DEFAULT '', user TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS i_exp_day ON expenses(day);
CREATE TABLE IF NOT EXISTS bill_returns(id INTEGER PRIMARY KEY, bill_id INTEGER, bill_item_id INTEGER, medicine_id INTEGER,
  batch_id INTEGER, qty REAL, amount REAL, reason TEXT, user TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS i_bret_bill ON bill_returns(bill_id);
CREATE TABLE IF NOT EXISTS fbr_ret(id INTEGER PRIMARY KEY, bill_id INTEGER, items TEXT, status TEXT, invoice_no TEXT, error TEXT, tries INTEGER DEFAULT 0, last TEXT);
CREATE TABLE IF NOT EXISTS day_close(day TEXT PRIMARY KEY, opening REAL, expected REAL, counted REAL, diff REAL, note TEXT, user TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS i_bi_bill ON bill_items(bill_id);
CREATE TABLE IF NOT EXISTS tax_payments(id INTEGER PRIMARY KEY, day TEXT, amount REAL, challan TEXT DEFAULT '', note TEXT DEFAULT '', user TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS i_taxp_day ON tax_payments(day);
CREATE INDEX IF NOT EXISTS i_bi_med ON bill_items(medicine_id);
CREATE INDEX IF NOT EXISTS i_bill_status ON bills(status);
CREATE TABLE IF NOT EXISTS expense_cats(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS demo_rows(tbl TEXT, rid INTEGER, PRIMARY KEY(tbl, rid));
CREATE TABLE IF NOT EXISTS franchises(id INTEGER PRIMARY KEY, name TEXT, code TEXT, owner TEXT, phone TEXT, royalty_pct REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS user_franchise(user_id INTEGER PRIMARY KEY, franchise_id INTEGER);
CREATE TABLE IF NOT EXISTS bill_franchise(bill_id INTEGER PRIMARY KEY, franchise_id INTEGER);
CREATE TABLE IF NOT EXISTS fbr_debit(bill_id INTEGER PRIMARY KEY, status TEXT, invoice_no TEXT, error TEXT, tries INTEGER DEFAULT 0, last TEXT);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, ts TEXT, medicine_id INTEGER, name TEXT, qty REAL, supplier_id INTEGER, status TEXT DEFAULT 'pending', note TEXT, user TEXT);
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, name TEXT, ip TEXT, first TEXT, last TEXT);
CREATE TABLE IF NOT EXISTS vpush(bill_id INTEGER PRIMARY KEY, tries INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pos_log(bill_id INTEGER PRIMARY KEY, pos_no TEXT UNIQUE, dated TEXT);
CREATE TABLE IF NOT EXISTS fbr_log(bill_id INTEGER PRIMARY KEY, status TEXT, invoice_no TEXT, dated TEXT, error TEXT, tries INTEGER DEFAULT 0, last TEXT);
CREATE TABLE IF NOT EXISTS crash_carts(id INTEGER PRIMARY KEY, name TEXT, location TEXT, seal_no TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS crash_par(cart_id INTEGER, medicine_id INTEGER, par REAL, PRIMARY KEY(cart_id, medicine_id));
CREATE TABLE IF NOT EXISTS crash_items(id INTEGER PRIMARY KEY, cart_id INTEGER, medicine_id INTEGER, batch_id INTEGER,
  batch_no TEXT, expiry TEXT, qty REAL, cost REAL);
CREATE TABLE IF NOT EXISTS crash_log(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, cart_id INTEGER, medicine TEXT, change REAL, kind TEXT, note TEXT);
"""


class ApiError(Exception):
    def __init__(self, code, msg):
        self.code, self.msg = code, msg


_PEND_RESTORE = os.path.join(DATA, "restore_pending.db")
if os.path.exists(_PEND_RESTORE):          # restore file pehle se rakhi thi: DB khulne se pehle lagayein
    try:
        _chk = sqlite3.connect(_PEND_RESTORE)
        _ok = _chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        _chk.close()
        if _ok:
            for _sfx in ("-wal", "-shm"):
                if os.path.exists(DB_PATH + _sfx):
                    os.remove(DB_PATH + _sfx)
            os.replace(_PEND_RESTORE, DB_PATH)
            _KD = os.path.join(DATA, "restore_keep_backup_dir.txt")
            if os.path.exists(_KD):            # naye PC par jo backup folder chuna tha, restore ke baad wahi rahe
                with open(_KD, encoding="utf-8") as _f:
                    _keep_dir = _f.read().strip()
                os.remove(_KD)
                _c2 = sqlite3.connect(DB_PATH)
                _c2.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('backup_dir', ?)", (_keep_dir,))
                _c2.commit()
                _c2.close()
        else:
            os.remove(_PEND_RESTORE)
    except Exception:
        pass
CONN = sqlite3.connect(DB_PATH, check_same_thread=False)
CONN.row_factory = sqlite3.Row
CONN.execute("PRAGMA journal_mode=WAL")
CONN.executescript(SCHEMA)
try:
    CONN.execute("ALTER TABLE doctors ADD COLUMN fav INTEGER DEFAULT 1")
    CONN.commit()
except sqlite3.OperationalError:
    pass
for _ddl in ("ALTER TABLE medicines ADD COLUMN svc_kind TEXT DEFAULT ''", "ALTER TABLE expenses ADD COLUMN photo TEXT DEFAULT ''", "ALTER TABLE batches ADD COLUMN quarantine INTEGER DEFAULT 0", "ALTER TABLE batches ADD COLUMN qreason TEXT",
             "ALTER TABLE medicines ADD COLUMN strip_size INTEGER DEFAULT 0", "ALTER TABLE medicines ADD COLUMN box_size INTEGER DEFAULT 0",
             "ALTER TABLE medicines ADD COLUMN is_service INTEGER DEFAULT 0", "ALTER TABLE medicines ADD COLUMN form TEXT DEFAULT ''", "ALTER TABLE medicines ADD COLUMN category TEXT DEFAULT ''", "ALTER TABLE bill_returns ADD COLUMN refund_method TEXT DEFAULT 'cash'",
             "ALTER TABLE bill_items ADD COLUMN unit_name TEXT", "ALTER TABLE bill_items ADD COLUMN unit_factor REAL DEFAULT 1",
             "ALTER TABLE bills ADD COLUMN tax REAL DEFAULT 0",
            "ALTER TABLE bills ADD COLUMN is_test INTEGER DEFAULT 0", "ALTER TABLE medicines ADD COLUMN item_code TEXT DEFAULT ''", "ALTER TABLE medicines ADD COLUMN shelf TEXT DEFAULT ''",
             "ALTER TABLE doctors ADD COLUMN fee_share_pct REAL",
             "CREATE TABLE IF NOT EXISTS bill_a4(bill_id INTEGER PRIMARY KEY, js TEXT)",
             "CREATE TABLE IF NOT EXISTS doctor_payouts(id INTEGER PRIMARY KEY, doctor_id INTEGER, amount REAL, ts TEXT, note TEXT, user TEXT)",
             "ALTER TABLE bills ADD COLUMN mobile TEXT DEFAULT ''",
             "ALTER TABLE bill_items ADD COLUMN refused INTEGER DEFAULT 0",
             "ALTER TABLE bill_items ADD COLUMN refused_reason TEXT",
             "ALTER TABLE bills ADD COLUMN qist_markup REAL DEFAULT 0", "ALTER TABLE bills ADD COLUMN adv_used REAL DEFAULT 0",
             "ALTER TABLE inst_plans ADD COLUMN markup REAL DEFAULT 0", "ALTER TABLE inst_plans ADD COLUMN pct REAL DEFAULT 0",
             "ALTER TABLE inst_plans ADD COLUMN custom INTEGER DEFAULT 0"):
    try:
        CONN.execute(_ddl)
        CONN.commit()
    except sqlite3.OperationalError:
        pass
for _ddl in (
        "CREATE TABLE IF NOT EXISTS hl_state(k TEXT PRIMARY KEY, v TEXT)",
        "CREATE TABLE IF NOT EXISTS ml_lines(external_ref TEXT PRIMARY KEY, mr TEXT, patient TEXT DEFAULT '', admission_id TEXT, medicine TEXT, batch_no TEXT, "
        "qty REAL, unit_price REAL, amount REAL, cleared REAL DEFAULT 0, status TEXT, given_at TEXT, trolley_id TEXT)",
        "CREATE INDEX IF NOT EXISTS i_ml_mr ON ml_lines(mr, status)",
        "CREATE TABLE IF NOT EXISTS ml_instructions(instruction_id TEXT PRIMARY KEY, mr TEXT, received_at TEXT, result TEXT)",
        "CREATE TABLE IF NOT EXISTS hl_outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, ref TEXT UNIQUE, payload TEXT, "
        "state TEXT DEFAULT 'pending', tries INTEGER DEFAULT 0, last_err TEXT, created_at TEXT, sent_at TEXT)",
        "CREATE TABLE IF NOT EXISTS hl_req(request_id TEXT PRIMARY KEY, result TEXT, at TEXT)",
        "ALTER TABLE bills ADD COLUMN admission_id TEXT DEFAULT ''",
        "CREATE TABLE IF NOT EXISTS bill_corrections(id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id INTEGER NOT NULL, bill_no TEXT, at TEXT, user TEXT, "
        "old_paid REAL, new_paid REAL, total REAL, old_status TEXT, new_status TEXT, reason TEXT)",
        "ALTER TABLE crash_carts ADD COLUMN external_id TEXT DEFAULT ''"):
    try:
        CONN.execute(_ddl)
        CONN.commit()
    except sqlite3.OperationalError:
        pass
for _col, _ddl in (("given", "REAL"), ("change_amt", "REAL DEFAULT 0")):   # bill: diya gaya amount aur wapsi
    try:
        CONN.execute("ALTER TABLE bills ADD COLUMN %s %s" % (_col, _ddl))
        CONN.commit()
    except sqlite3.OperationalError:
        pass
for _col, _ddl in (("email", "TEXT"), ("must_change", "INTEGER DEFAULT 0")):
    try:
        CONN.execute("ALTER TABLE users ADD COLUMN %s %s" % (_col, _ddl))
        CONN.commit()
    except sqlite3.OperationalError:
        pass  # column already there
for _tb, _col, _ddl in (("batches", "mrp", "REAL DEFAULT 0"), ("batches", "pack", "TEXT DEFAULT ''"),
                        ("batches", "warranty", "TEXT DEFAULT ''"), ("purchases", "disc_pct", "REAL DEFAULT 0"),
                        ("medicines", "has_photo", "INTEGER DEFAULT 0")):
    try:
        CONN.execute("ALTER TABLE %s ADD COLUMN %s %s" % (_tb, _col, _ddl))
        CONN.commit()
    except sqlite3.OperationalError:
        pass  # column already there
try:
    CONN.execute("ALTER TABLE batches ADD COLUMN hidden INTEGER DEFAULT 0")
    CONN.commit()
except sqlite3.OperationalError:
    pass
# ---- 5.9 (2026-12-06): har dawai ka apna tax %, event label codes (naya code, purana stock), staff ka udhaar
for _tb, _col, _ddl in (("medicines", "tax_pct", "REAL"), ("bills", "tax_rate", "REAL"), ("bill_items", "tax_pct", "REAL"),
                        ("bills", "staff_id", "INTEGER DEFAULT 0"), ("bills", "waived", "REAL DEFAULT 0"), ("bill_items", "ev_code", "TEXT")):
    try:
        CONN.execute("ALTER TABLE %s ADD COLUMN %s %s" % (_tb, _col, _ddl))
        CONN.commit()
    except sqlite3.OperationalError:
        pass  # column already there
for _ddl in (
        "CREATE TABLE IF NOT EXISTS label_codes(code TEXT PRIMARY KEY, medicine_id INTEGER, name TEXT DEFAULT '', price REAL, "
        "old_price REAL, expiry TEXT DEFAULT '', event TEXT DEFAULT '', active INTEGER DEFAULT 1, created TEXT, user TEXT)",
        "CREATE INDEX IF NOT EXISTS i_label_codes_med ON label_codes(medicine_id, active)",
        "CREATE TABLE IF NOT EXISTS staff_pay_groups(id INTEGER PRIMARY KEY, staff_id INTEGER, ts TEXT, user TEXT, "
        "paid REAL DEFAULT 0, waived REAL DEFAULT 0, note TEXT DEFAULT '', active INTEGER DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS staff_pay_alloc(group_id INTEGER, bill_id INTEGER, paid REAL DEFAULT 0, waived REAL DEFAULT 0, "
        "PRIMARY KEY(group_id, bill_id))",
        "CREATE INDEX IF NOT EXISTS i_bills_staff ON bills(staff_id)"):
    try:
        CONN.execute(_ddl)
        CONN.commit()
    except sqlite3.OperationalError:
        pass

# ---- 5.9 (2026-12-07): user/staff ka active band (LEAVE/TEMP/QUIT), user prefs, staff ka naam-pata, unstock, staff att/pay
for _tb, _col, _ddl in (("users", "staff_id", "INTEGER DEFAULT 0"), ("users", "status_kind", "TEXT DEFAULT ''"),
                        ("users", "status_date", "TEXT DEFAULT ''"), ("users", "status_note", "TEXT DEFAULT ''"),
                        ("users", "prefs", "TEXT DEFAULT '{}'"),
                        ("staff", "join_date", "TEXT DEFAULT ''"), ("staff", "leave_date", "TEXT DEFAULT ''"),
                        ("staff", "salary_mode", "TEXT DEFAULT 'monthly'"), ("staff", "daily_wage", "REAL DEFAULT 0"),
                        ("staff", "bank_name", "TEXT DEFAULT ''"), ("staff", "acct_title", "TEXT DEFAULT ''"),
                        ("staff", "acct_no", "TEXT DEFAULT ''"), ("staff", "cnic", "TEXT DEFAULT ''"),
                        ("staff", "status_kind", "TEXT DEFAULT ''"), ("staff", "status_date", "TEXT DEFAULT ''"),
                        ("staff", "status_note", "TEXT DEFAULT ''"),
                        ("staff_att", "src", "TEXT DEFAULT 'manual'"), ("staff_att", "src_user", "TEXT DEFAULT ''"),
                        ("staff_att", "changed_by", "TEXT DEFAULT ''"), ("staff_att", "changed_ts", "TEXT DEFAULT ''"),
                        ("staff_pay", "kind", "TEXT DEFAULT 'SALARY'"), ("staff_pay", "method", "TEXT DEFAULT ''"),
                        ("staff_pay", "acct_no", "TEXT DEFAULT ''"), ("staff_pay", "inv_no", "TEXT DEFAULT ''"),
                        ("bill_items", "unstock_qty", "REAL DEFAULT 0")):
    try:
        CONN.execute("ALTER TABLE %s ADD COLUMN %s %s" % (_tb, _col, _ddl))
        CONN.commit()
    except sqlite3.OperationalError:
        pass  # column already there
# One-time guess of dosage form for medicines saved before the form field existed.
# Uses only clear name keywords; unclear names stay blank for the owner to set.
_FG_RULES = [
    ("Saman (hospital supplies)", r"syringe|glove|cotton|bandage|dressing|needle|cannul|catheter|gauze|plaster|surgical"),
    ("Injection", r"\binj|injection|vial|\bamp\b|ampoule|infusion"),
    ("Inhaler", r"inhaler|rotacap|diskus|turbuhaler"),
    ("Ointment / Cream", r"cream|ointment|\bgel\b|paste"),
    ("Sachet / Powder", r"sachet|powder|granule"),
    ("Drops", r"\bdrops?\b"),
    ("Syrup", r"syrup|suspension|\bsusp\b|elixir"),
    ("Capsule", r"capsule|\bcaps?\b"),
    ("Tablet", r"\btabs?\b|tablet"),
]
try:
    if not CONN.execute("SELECT 1 FROM settings WHERE k='form_guess_done'").fetchone():
        import re as _fg_re
        for _r in CONN.execute("SELECT id, name FROM medicines WHERE form IS NULL OR form=''").fetchall():
            _nm = (_r["name"] or "").lower()
            for _fname, _pat in _FG_RULES:
                if _fg_re.search(_pat, _nm):
                    CONN.execute("UPDATE medicines SET form=? WHERE id=?", (_fname, _r["id"]))
                    break
        CONN.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('form_guess_done','1')")
        CONN.commit()
except sqlite3.OperationalError:
    pass
# 5.9: payment method ab default mein chalu hai (owner ki maang). Ek dafa purani saved '0' bhi hatati hai taake default lage.
try:
    if not CONN.execute("SELECT 1 FROM settings WHERE k='pay_default_59'").fetchone():
        CONN.execute("DELETE FROM settings WHERE k='pay_modes'")
        CONN.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('pay_default_59','1')")
        CONN.commit()
except sqlite3.OperationalError:
    pass
try:
    CONN.execute("ALTER TABLE bills ADD COLUMN pay_ref TEXT DEFAULT ''")
    CONN.commit()
except sqlite3.OperationalError:
    pass

# Live sync (5.8): medsync.py. Device id aur PC ka prefix ek alag file mein hain (backup mein nahi jate).
# Item code (ITM000001, ya prefix ke saath PC1-ITM000001) ke trigger medsync.install() banata hai.
# Install sync off ho to bhi chalta hai (sirf dirty mark karta hai), isliye ye hamesha chalta hai.
SYNC_DEVICE_PATH = os.path.join(DATA, "sync_device.json")
_sync_dev, _sync_prefix = medsync.load_device(SYNC_DEVICE_PATH)
SYNC = medsync.Engine(CONN, LOCK, _sync_dev, _sync_prefix, log=lambda m: print(m, file=sys.stderr), device_path=SYNC_DEVICE_PATH)
SYNC.install()
# Bills jo is PC par bani (ya sync se pehle ki) unka origin is PC ki id: FBR, audit aur sync sirf apne bills par.
CONN.execute("UPDATE bills SET origin=? WHERE COALESCE(origin,'')=''", (SYNC.dev,))
CONN.commit()
# Purani dawaiyon mein jin ka item code khaali hai, unhe trigger wahi code deta hai (ek ek karke)
for _r in CONN.execute("SELECT id FROM medicines WHERE item_code IS NULL OR TRIM(item_code)='' ORDER BY id").fetchall():
    CONN.execute("UPDATE medicines SET item_code=item_code WHERE id=?", (_r[0],))
CONN.commit()

PAY_METHODS = {"cash": "Cash", "card": "Card", "jazzcash": "JazzCash", "easypaisa": "Easypaisa", "bank": "Bank transfer", "online": "Online"}


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return datetime.date.today().strftime("%Y-%m-%d")


def q(sql, args=(), one=False):
    rows = [dict(r) for r in CONN.execute(sql, args).fetchall()]
    if one:
        return rows[0] if rows else None
    return rows


def x(sql, args=()):
    cur = CONN.execute(sql, args)
    CONN.commit()
    return cur.lastrowid


def audit(user, action, detail=""):
    x("INSERT INTO audit(ts,user,action,detail) VALUES(?,?,?,?)", (now(), user, action, detail))


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100000).hex()


def settings():
    s = dict(DEFAULT_SETTINGS)
    for r in q("SELECT k,v FROM settings"):
        s[r["k"]] = r["v"]
    return s


def seed():
    if not q("SELECT 1 FROM users LIMIT 1"):
        salt = secrets.token_hex(8)
        x("INSERT INTO users(username,name,salt,pw,role,perms,must_change) VALUES(?,?,?,?,?,?,?)",
          ("admin", "Admin", salt, hash_pw("admin123", salt), "admin", json.dumps(ALL_PERMS), 0 if os.environ.get("MEDSTORE_KEEP_ADMIN") == "1" else 1))
    for r_ in q("SELECT id, salt, pw FROM users"):  # anyone still on the factory password must change it
        if os.environ.get("MEDSTORE_DEMO") != "1" and os.environ.get("MEDSTORE_KEEP_ADMIN") != "1" and hash_pw("admin123", r_["salt"]) == r_["pw"]:
            x("UPDATE users SET must_change=1 WHERE id=?", (r_["id"],))
    if not q("SELECT 1 FROM doctors LIMIT 1"):
        x("INSERT INTO doctors(id,name,discount_pct,share_pct,shortcut,uid) VALUES(1,?,0,0,?,'walkin-1')",
          ("Walk-in / No Doctor", "F1"))


seed()


# ---------------------------------------------------------------- helpers
def has(u, perm):
    return u["role"] == "admin" or perm in u["perms"]


def need(u, perm):
    if not has(u, perm):
        raise ApiError(403, "Aapko is kaam ki ijazat nahi hai")


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def norm_expiry(e):
    e = (e or "").strip()
    if not e:
        raise ApiError(400, "Expiry date zaroori hai")
    m = re.match(r"^(\d{1,2})[/-](\d{4})$", e)
    if m:
        y, mo = int(m.group(2)), int(m.group(1))
    else:
        m = re.match(r"^(\d{4})-(\d{1,2})(?:-(\d{1,2}))?$", e)
        if not m:
            raise ApiError(400, "Expiry ka format MM/YYYY ya YYYY-MM-DD hona chahiye")
        y, mo = int(m.group(1)), int(m.group(2))
        if m.group(3):
            return "%04d-%02d-%02d" % (y, mo, int(m.group(3)))
    if mo < 1 or mo > 12:
        raise ApiError(400, "Expiry ka mahina galat hai")
    nxt = datetime.date(y + (mo == 12), (mo % 12) + 1, 1)
    return (nxt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")


def shape_batch(b, u, seller_cost=False):
    out = {"id": b["id"], "batch_no": b["batch_no"], "expiry": b["expiry"], "price": b["price"], "qty": b["qty"]}
    for _k in ("mrp", "pack", "warranty"):
        try:
            out[_k] = b[_k]
        except (IndexError, KeyError):
            pass
    if has(u, "see_cost") or has(u, "see_profit") or (seller_cost and has(u, "bill")):
        out["cost"] = b["cost"]
    return out


# ---------------- tiny QR encoder (byte mode, ECC level M, versions 1-10) - used for the FBR invoice QR ----------------
_QR_EC = {1: (10, 1, 16), 2: (16, 1, 28), 3: (26, 1, 44), 4: (18, 2, 32), 5: (24, 2, 43), 6: (16, 4, 27), 7: (18, 4, 31), 8: (22, 2, 38), 9: (22, 3, 36), 10: (26, 4, 43)}
# version: (ec codewords per block, blocks [group1 only for simplicity handled below], data codewords per block) - see _QR_BLOCKS for exact layout
_QR_BLOCKS = {1: [(1, 16)], 2: [(1, 28)], 3: [(1, 44)], 4: [(2, 32)], 5: [(2, 43)], 6: [(4, 27)], 7: [(4, 31)], 8: [(2, 38), (2, 39)], 9: [(3, 36), (2, 37)], 10: [(4, 43), (1, 44)]}
_QR_ECLEN = {1: 10, 2: 16, 3: 26, 4: 18, 5: 24, 6: 16, 7: 18, 8: 22, 9: 22, 10: 26}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_v = 1
for _i in range(255):
    _GF_EXP[_i] = _v
    _GF_LOG[_v] = _i
    _v <<= 1
    if _v & 0x100:
        _v ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_remainder(data, n):
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, _GF_EXP[i])
        gen = nxt
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(n):
            rem[i] ^= _gf_mul(gen[i + 1], f)
    return rem


def qr_matrix(text, min_version=2):
    data = text.encode("utf-8")
    ver = None
    for v in range(min_version, 11):
        cap = sum(n * d for n, d in _QR_BLOCKS[v])
        if len(data) + 2 <= cap:
            ver = v
            break
    if ver is None:
        raise ValueError("QR text too long")
    cap = sum(n * d for n, d in _QR_BLOCKS[ver])
    bits = "0100" + format(len(data), "08b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, cap * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    cw = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = [0xEC, 0x11]
    while len(cw) < cap:
        cw.append(pad[(len(cw) - len(bits) // 8) % 2])
    blocks, pos = [], 0
    for n, d in _QR_BLOCKS[ver]:
        for _ in range(n):
            blocks.append(cw[pos:pos + d])
            pos += d
    ecs = [_rs_remainder(b, _QR_ECLEN[ver]) for b in blocks]
    final = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                final.append(b[i])
    for i in range(_QR_ECLEN[ver]):
        for e in ecs:
            final.append(e[i])
    size = 17 + 4 * ver
    M = [[None] * size for _ in range(size)]

    def put(r, c, v):
        if 0 <= r < size and 0 <= c < size:
            M[r][c] = v
    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                inside = 0 <= r <= 6 and 0 <= c <= 6
                v = inside and (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4))
                put(r0 + r, c0 + c, 1 if v else 0)
    al = _QR_ALIGN[ver]
    for r in al:
        for c in al:
            if (r < 8 and c < 8) or (r < 8 and c > size - 9) or (r > size - 9 and c < 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, 1 if max(abs(dr), abs(dc)) != 1 else 0)
    for i in range(8, size - 8):
        put(6, i, 1 if i % 2 == 0 else 0)
        put(i, 6, 1 if i % 2 == 0 else 0)
    put(size - 8, 8, 1)
    reserved = [[M[r][c] is not None for c in range(size)] for r in range(size)]
    for i in range(9):
        for (r, c) in ((8, i), (i, 8)):
            if M[r][c] is None:
                M[r][c] = 0
                reserved[r][c] = True
    for i in range(8):
        for (r, c) in ((8, size - 1 - i), (size - 1 - i, 8)):
            if M[r][c] is None:
                M[r][c] = 0
                reserved[r][c] = True
    if ver >= 7:
        raise ValueError("version info not implemented")
    bitstream = "".join(format(b, "08b") for b in final)
    path = []
    c, up = size - 1, True
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for cc in (c, c - 1):
                if not reserved[r][cc] and M[r][cc] is None:
                    path.append((r, cc))
        up = not up
        c -= 2
    masks = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
             lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
             lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0]

    def fmt_bits(mask):
        d = (0 << 3) | mask  # ECC level M = 00
        v = d << 10
        g = 0x537
        for i in range(14, 9, -1):
            if v >> i & 1:
                v ^= g << (i - 10)
        return ((d << 10) | v) ^ 0x5412

    best = None
    for mi, mf in enumerate(masks):
        A = [row[:] for row in M]
        for i, (r, c) in enumerate(path):
            bit = int(bitstream[i]) if i < len(bitstream) else 0
            A[r][c] = bit ^ (1 if mf(r, c) else 0)
        f = fmt_bits(mi)
        for i in range(15):
            b = f >> i & 1
            if i < 6:
                A[i][8] = b
            elif i < 8:
                A[i + 1][8] = b
            else:
                A[size - 15 + i][8] = b
            if i < 8:
                A[8][size - 1 - i] = b
            elif i < 9:
                A[8][15 - i] = b
            else:
                A[8][14 - i] = b
        A[size - 8][8] = 1
        pen = 0
        for line in A + [list(col) for col in zip(*A)]:
            run = 1
            for k in range(1, size):
                if line[k] == line[k - 1]:
                    run += 1
                else:
                    pen += run - 2 if run >= 5 else 0
                    run = 1
            pen += run - 2 if run >= 5 else 0
        if best is None or pen < best[0]:
            best = (pen, A)
    return best[1]


def qr_svg(text, px=4):
    try:
        m = qr_matrix(text)
    except ValueError:
        m = qr_matrix(text[:70])
    n = len(m)
    rects = "".join('<rect x="%d" y="%d" width="1" height="1"/>' % (c + 4, r + 4) for r in range(n) for c in range(n) if m[r][c])
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" shape-rendering="crispEdges">'
            '<rect width="100%%" height="100%%" fill="#fff"/><g fill="#000">%s</g></svg>') % (n + 8, n + 8, (n + 8) * px, (n + 8) * px, rects)


# ---------------------------------------------------------------- item labels (dawai ke stickers)
LABEL_SIZES = {"40x25": (40, 25), "50x25": (50, 25), "60x40": (60, 40)}          # mm: chaurai x unchai
LABEL_FONTS = {"40x25": (7, 9, 7), "50x25": (8, 10, 8), "60x40": (10, 14, 10)}  # pt: naam, item code, price
TSPL_FONTS = {"40x25": ("1", "2", "1"), "50x25": ("2", "3", "2"), "60x40": ("3", "4", "3")}  # TSPL font
TSPL_FW = {"1": 8, "2": 12, "3": 16, "4": 24}    # font ki chaurai (dots, 203 dpi)
TSPL_FH = {"1": 12, "2": 20, "3": 24, "4": 32}   # font ki unchai (dots)
LABEL_PORT = 9100


def label_size_of(S):
    v = (S.get("label_size") or "").strip()
    return v if v in LABEL_SIZES else "50x25"


def label_rows(ids):
    """Jin dawaiyon ke label chahiye, wahi tarteeb se (active hon, service na hon)."""
    ids = [int(i) for i in ids if str(i).isdigit()][:300]
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    rows = q("SELECT m.id, m.name, m.item_code, (SELECT MIN(price) FROM batches WHERE medicine_id=m.id AND qty>0 "
             "AND COALESCE(quarantine,0)=0) AS price, (SELECT MIN(expiry) FROM batches WHERE medicine_id=m.id AND qty>0 "
             "AND COALESCE(quarantine,0)=0) AS expiry FROM medicines m WHERE m.id IN (%s) AND COALESCE(m.active,1)=1 "
             "AND COALESCE(m.is_service,0)=0" % ph, ids)
    pos = {i: n for n, i in enumerate(ids)}
    return sorted(rows, key=lambda r: pos.get(r["id"], 0))


def label_exp_norm(s):
    """Expiry ko 'YYYY-MM' mein badalta hai: MM/YYYY, MM-YYYY, YYYY-MM, YYYY-MM-DD. Samajh na aaye to jaisa likha wahi."""
    s = str(s or "").strip()[:20]
    if not s:
        return ""
    m_ = re.match(r"^(\d{1,2})\s*[/.-]\s*(\d{4})$", s)
    if m_ and 1 <= int(m_.group(1)) <= 12:
        return "%s-%02d" % (m_.group(2), int(m_.group(1)))
    m_ = re.match(r"^(\d{4})-(\d{1,2})(?:-\d{1,2})?$", s)
    if m_ and 1 <= int(m_.group(2)) <= 12:
        return "%s-%02d" % (m_.group(1), int(m_.group(2)))
    return s


def label_money_txt(v):
    p = float(v)
    return "Rs " + ("%d" % p if p == int(p) else "%.2f" % p)


def label_text(r):
    """Label par chhapne wali chizen: naam, code (barcode/QR isi ka hai), price (purana kata hua + naya), expiry."""
    code = str(r.get("code") or r.get("item_code") or "").strip()
    price = label_money_txt(r["price"]) if r.get("price") not in (None, "") else ""
    old = ""
    if price and r.get("old_price") not in (None, "") and abs(float(r["old_price"]) - float(r["price"])) > 0.004:
        old = label_money_txt(r["old_price"])
    exp = ""
    e_ = str(r.get("expiry") or "").strip()
    m_ = re.match(r"^(\d{4})-(\d{2})", e_)
    if m_:
        exp = "Exp %s/%s" % (m_.group(2), m_.group(1))
    elif e_:
        exp = "Exp " + e_[:20]
    return {"name": str(r.get("name") or "").strip(), "code": code, "price": price, "old": old, "exp": exp}


def _is_on(v):
    """Form ya JSON se aaya tick (1, true, yes, on)."""
    return str(v).strip().lower() in ("1", "true", "yes", "on")


LABEL_OPTS_KEYS = ("barcode", "qr", "name", "price", "expiry")


def label_opts_of(v, S=None):
    """Label par kya chhapna hai (barcode, qr, name, price, expiry): request ki chunao, warna Settings ka default."""
    o = {"barcode": 1, "qr": 1, "name": 1, "price": 1, "expiry": 0}
    src = v
    if isinstance(src, str):
        try:
            src = json.loads(src) if src.strip() else None
        except ValueError:
            src = None
    if not isinstance(src, dict) and S is not None:
        try:
            src = json.loads(S.get("label_opts") or "{}")
        except (ValueError, TypeError):
            src = None
    if isinstance(src, dict):
        for k in LABEL_OPTS_KEYS:
            if k in src:
                o[k] = 1 if str(src[k]).lower() in ("1", "true", "yes", "on") else 0
    return o


def label_opts_save(o, raw):
    """Jo chunao print ke saath aaye wahi agle label ka default ban jaye (Settings mein label_opts)."""
    if raw:
        try:
            x("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", ("label_opts", json.dumps(o)))
        except Exception:
            pass


def label_bar_h(size):
    """Barcode ki unchai (mm): label ki unchai ka lagbhag 30%, 4 se 9 mm ke beech."""
    return min(9.0, max(4.0, LABEL_SIZES[size][1] * 0.3))


def label_plan(size, o, code):
    """Layout: QR ka size (mm; 0 = QR nahi) aur barcode ki bar-line (dots; None = barcode nahi).
    Barcode ko pehle jagah milti hai: agar QR saath ho to QR chhota ho jata hai (9 mm tak); 9 mm se chhota QR nahi chhapta.
    Barcode sirf ASCII code par (Urdu/other letters par QR)."""
    w, h = LABEL_SIZES[size]
    qr_max = min(h - 4, w * 0.28) if (o.get("qr") and code) else 0
    want_bar = bool(o.get("barcode") and code and code128.code128_clean(code) == code)
    mods = (sum(code128.code128_modules(code)) + 4) if want_bar else 0   # 2 + 2 module ka quiet zone
    bar2 = mods * 2 / 8.0                                                # sab se patli bar-line (2 dots) ki chaurai, mm
    if want_bar and bar2 <= w - 4.4:
        qr_mm = min(qr_max, w - 4.4 - bar2) if qr_max else 0            # 4.4 = padding + gap + thoda bachav
        if qr_mm < 9:
            qr_mm = 0
    else:
        qr_mm = qr_max
    avail = w - 2 - ((qr_mm + 1.2) if qr_mm else 0) - 1
    nd = None
    if want_bar:
        for n in (4, 3, 2):                                              # bar ki line (dots; 203 dpi par 8 dots = 1 mm)
            if mods * n / 8.0 <= avail:
                nd = n
                break
    return qr_mm, nd


def label_sheet_html(rows, copies, size, opts=None):
    """Browser se chhapai ke liye page. Printer driver mein label ka size wahi rakhein. opts: kya kya chhapna hai.
    Price: purana (kata hua) aur naya saath; expiry alag. Har row ki apni copies ho sakti hain (row ka 'copies')."""
    o = opts or label_opts_of(None)
    w, h = LABEL_SIZES[size]
    f_name, f_code, f_price = LABEL_FONTS[size]
    bar_h = label_bar_h(size)
    parts = []
    for r in rows:
        t = label_text(r)
        qr_mm, nd = label_plan(size, o, t["code"])
        qr_html = ("<div class=q style='width:%.1fmm;height:%.1fmm'>%s</div>" % (qr_mm, qr_mm, qr_svg(t["code"], 2))) if qr_mm else ""
        body = ""
        if o.get("name"):
            body += "<div class=n>%s</div>" % escape(t["name"])
        if nd:
            body += "<div class=b>%s</div>" % code128.code128_svg(t["code"], nd / 8.0, bar_h, quiet=2)[0]
        if (nd or qr_mm) and t["code"]:
            body += "<div class=c>%s</div>" % escape(t["code"])
        pl = []
        if o.get("price") and t["price"]:
            pl.append(("<s>%s</s> %s" % (escape(t["old"]), escape(t["price"]))) if t["old"] else escape(t["price"]))
        if o.get("expiry") and t["exp"]:
            pl.append(escape(t["exp"]))
        if pl:
            body += "<div class=p>%s</div>" % " | ".join(pl)
        n_ = max(1, min(50, int(num(r.get("copies"), copies) or copies)))
        parts.append(("<div class=l>%s<div class=t>%s</div></div>" % (qr_html, body)) * n_)
    css = ("@page{size:%dmm %dmm;margin:0}*{box-sizing:border-box}"
           "body{margin:0;font-family:Arial,Helvetica,sans-serif;color:#000;background:#fff}"
           ".l{width:%dmm;height:%dmm;padding:1mm;display:flex;align-items:center;overflow:hidden;page-break-after:always;break-after:page}"
           ".l:last-child{page-break-after:auto;break-after:auto}"
           ".q{flex:none}.q svg{width:100%%;height:100%%;display:block}"
           ".t{margin-left:1.2mm;min-width:0;flex:1;line-height:1.15;overflow:hidden}"
           ".b{margin:.4mm 0;line-height:0}.b svg{display:block}"
           ".n{font-size:%dpt;font-weight:bold;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
           ".c{font-size:%dpt;font-weight:bold;letter-spacing:.3px;white-space:nowrap}"
           ".p{font-size:%dpt;white-space:nowrap}s{color:#000}") % (w, h, w, h, f_name, f_code, f_price)
    return ("<!doctype html><meta charset=utf-8><title>Labels</title><style>%s</style>"
            "<body onload='window.print()'>%s</body>") % (css, "".join(parts))


def tspl_text(s):
    return re.sub(r"[^\x20-\x7e]", "?", str(s)).replace('"', "'")


def tspl_price_cmds(x0, y, font, old, new, exp, maxw):
    """Price ki line (TSPL): purana price line se kata hua, naya price saath, phir expiry.
    Jagah kam ho to pehle expiry, phir purana price hata diya jata hai (naya price hamesha rehta hai)."""
    fw, fh = TSPL_FW[font], TSPL_FH[font]

    def parts_of(o_, n_, e_):
        ps = []
        if o_:
            ps.append((o_, True))
        if n_:
            ps.append((n_, False))
        if e_:
            ps.append((e_, False))
        return ps

    def width(ps):
        return sum(len(t_) * fw for t_, _ in ps) + fw * max(0, len(ps) - 1)

    ps = parts_of(old, new, exp)
    if width(ps) > maxw and exp:
        ps = parts_of(old, new, "")
    if width(ps) > maxw and old:
        ps = parts_of("", new, "")
    if width(ps) > maxw:
        cut = max(1, maxw // fw)
        ps = [(t_[:cut], s_) for t_, s_ in ps]
    cmds, cx = [], x0
    for i_, (t_, strike) in enumerate(ps):
        if i_:
            cx += fw
        cmds.append('TEXT %d,%d,"%s",0,1,1,"%s"' % (cx, y, font, tspl_text(t_)))
        if strike:
            cmds.append("BAR %d,%d,%d,2" % (cx, y + fh // 2, len(t_) * fw))
        cx += len(t_) * fw
    return cmds


def tspl_labels(rows, copies, size, opts=None):
    """Network label printer ki TSPL commands (TSC, Xprinter jaisi). 203 dpi par 1 mm = 8 dots. opts: kya kya chhapna hai.
    Row ka apna 'copies' ho to wahi, warna copies."""
    o = opts or label_opts_of(None)
    w, h = LABEL_SIZES[size]
    W, H = w * 8, h * 8
    f_name, f_code, f_price = TSPL_FONTS[size]
    bar_d = int(label_bar_h(size) * 8)
    gap = 6
    out = []
    for r in rows:
        t = label_text(r)
        qr_mm, nd = label_plan(size, o, t["code"])
        lines = ["SIZE %d mm,%d mm" % (w, h), "GAP 2 mm,0 mm", "DIRECTION 1", "CLS"]
        qx, qd = 8, int(qr_mm * 8)
        tx = qx + qd + 12 if qd else qx
        seq = []     # (kind, font, data): naam, barcode, code (likha hua), price line - sirf wahi jo chunay gaye hon
        if o.get("name"):
            seq.append(("t", f_name, t["name"]))
        if nd:
            seq.append(("b", None, t["code"]))
        if (nd or qd) and t["code"]:
            seq.append(("t", f_code, t["code"]))
        show_p = bool(o.get("price") and t["price"])
        show_e = bool(o.get("expiry") and t["exp"])
        if show_p or show_e:
            seq.append(("p", f_price, (t["old"] if show_p else "", t["price"] if show_p else "", t["exp"] if show_e else "")))
        hts = [bar_d if k == "b" else TSPL_FH[f] for k, f, _ in seq]
        y = max(0, (H - (sum(hts) + gap * max(0, len(seq) - 1))) // 2)
        for (k, f, dat), ht in zip(seq, hts):
            if k == "b":
                lines.append(code128.code128_tspl(dat, tx, y, narrow=nd, height=ht))
            elif k == "p":
                old_, new_, exp_ = dat
                lines.extend(tspl_price_cmds(tx, y, f, old_, new_, exp_, W - tx - 6))
            else:
                n_ = max(4, (W - tx - 6) // TSPL_FW[f])
                lines.append('TEXT %d,%d,"%s",0,1,1,"%s"' % (tx, y, f, tspl_text(dat)[:n_]))
            y += ht + gap
        if qd:
            qy = (H - qd) // 2
            cell = max(2, min(10, qd // len(qr_matrix(t["code"]))))
            lines.append('QRCODE %d,%d,"L",%d,"A",0,"%s"' % (qx, qy, cell, tspl_text(t["code"])))
        lines.append("PRINT 1,%d" % max(1, min(50, int(num(r.get("copies"), copies) or copies))))
        out.append("\r\n".join(lines) + "\r\n")
    return "".join(out).encode("ascii", "replace")


def label_event_code(med, name, price, old, exp, event, u):
    """Event code: EV + item code ke number + -nn. Wahi details (naam, price, purana price, expiry, event) wala
    active code pehle se ho to wahi (naya nahi banta). Stock wahi rehta hai: code scan par naya price, purana stock."""
    same = q("SELECT code FROM label_codes WHERE medicine_id=? AND active=1 AND name=? AND COALESCE(price,-1)=? "
             "AND COALESCE(old_price,-1)=? AND COALESCE(expiry,'')=? AND COALESCE(event,'')=? ORDER BY created DESC LIMIT 1",
             (med["id"], name, -1.0 if price is None else float(price), -1.0 if old is None else float(old), exp or "", event), one=True)
    if same:
        return same["code"]
    digits = (re.sub(r"\D", "", str(med.get("item_code") or "")) or str(med["id"]))[-8:]
    n = int(q("SELECT COUNT(*) AS c FROM label_codes WHERE medicine_id=?", (med["id"],), one=True)["c"]) + 1
    while True:
        code = "EV%s-%02d" % (digits, n)
        if not q("SELECT 1 FROM label_codes WHERE code=?", (code,), one=True) and \
                not q("SELECT 1 FROM medicines WHERE item_code=?", (code,), one=True):
            break
        n += 1
    x("INSERT INTO label_codes(code,medicine_id,name,price,old_price,expiry,event,active,created,user) VALUES(?,?,?,?,?,?,?,1,?,?)",
      (code, med["id"], name, price, old, exp or "", event, now(), u["username"]))
    audit(u["username"], "label_event_code", "%s -> %s (%s, Rs %s)" % (med["name"], code, event, price))
    return code


def label_build(u, body):
    """Chhapai ki list (5.9): har dawai ka naam, code, price (purana bhi), expiry aur copies.
    Sale/event ka tick: naya event code (EV...) us label par; stock wahi rehta hai, scan par naya price cart mein."""
    rows = label_rows(body.get("ids") or [])
    if not rows:
        raise ApiError(400, "Koi dawai nahi chuni")
    edits = body.get("edits") if isinstance(body.get("edits"), dict) else {}
    req_copies = min(max(int(num(body.get("copies"), 1)), 1), 50)     # copies jo chhapai form ne bheje (row ka apna na ho to)
    out = []
    for r in rows:
        e = edits.get(str(r["id"]))
        if not isinstance(e, dict):
            e = {}
        name = " ".join(str(e.get("name") or r["name"] or "").split())[:80] or r["name"]
        price = r["price"]
        if str(e.get("price", "")).strip() != "":
            price = round(max(num(e.get("price")), 0.0), 2)
        old = None
        if str(e.get("old_price", "")).strip() != "":
            old = round(max(num(e.get("old_price")), 0.0), 2)
            if old <= 0:
                old = None
        exp = r["expiry"] or ""
        if str(e.get("expiry", "")).strip() != "":
            exp = label_exp_norm(e.get("expiry"))
        copies = min(max(int(num(e.get("copies"), req_copies)), 1), 50)
        code = str(r["item_code"] or "")
        if _is_on(e.get("event")):
            if not price or price <= 0:
                raise ApiError(400, "%s: event code ke liye naya price likhein (0 se zyada)" % name)
            ev_name = " ".join(str(e.get("event_name") or "").split())[:40] or "Sale"
            code = label_event_code(r, name, price, old, exp, ev_name, u)
        out.append({"id": r["id"], "name": name, "code": code, "price": price, "old_price": old,
                    "expiry": exp, "copies": copies})
    return out


# 5.9: chhapai ka job: label list ek token ke saath (1 ghante tak); browser ka print page aur TSPL dono isi se
LABEL_JOBS = {}


def label_job_put(payload):
    t_ = time.time()
    for k_ in [k_ for k_, v_ in LABEL_JOBS.items() if v_["exp"] < t_]:
        LABEL_JOBS.pop(k_, None)
    tok = secrets.token_urlsafe(12)
    LABEL_JOBS[tok] = dict(payload, exp=t_ + 3600)
    return tok


def label_job_get(tok):
    v_ = LABEL_JOBS.get(str(tok or ""))
    if not v_ or v_["exp"] < time.time():
        return None
    return v_


def label_send(ip, data):
    with socket.create_connection((ip, LABEL_PORT), timeout=5) as s:
        s.sendall(data)


def vendor_brand():
    """Software maker's name and support number (from vendor_info.json)."""
    try:
        v = json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    ph = re.sub(r"\D", "", v.get("whatsapp") or "")
    if ph.startswith("92") and len(ph) == 12:
        ph = "0" + ph[2:]
    return (v.get("owner") or "").strip(), (ph if ph.isdigit() and len(ph) >= 10 else "")


def shape_bill(b, u, items=None):
    b = dict(b)
    if not has(u, "see_profit"):
        for k in ("cost", "profit_after_discount", "net_profit", "doctor_share", "share_pct"):
            b.pop(k, None)
    if items is not None:
        its = []
        for i in items:
            i = dict(i)
            if not has(u, "see_cost"):
                i.pop("cost", None)
            its.append(i)
        b["items"] = its
    return b


# ---------------------------------------------------------------- business logic
def bill_tax_pct(st):
    """Bill par sales tax ka %. FBR chalu ho to FBR ka rate (e.g. 18%). FBR band ho to Settings ka sales_tax_pct,
    sirf tab jab 'Tax paid' (sales tax) switch on ho: switch band to non-FBR bills par tax 0."""
    if fbr_enabled(st):
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*%", st.get("fbr_rate") or "")
        return float(m.group(1)) if m else 0.0
    if st.get("feature_tax_paid") != "1":
        return 0.0
    return min(100.0, max(0.0, float(num(st.get("sales_tax_pct"), 0) or 0)))


def to_paisa(v):
    """Rupaye ko paisa (integer) mein badalta hai, aadha paisa upar (half-up). index.html ke toPaisa() se bilkul same."""
    return int(math.floor(float(v or 0) * 100 + 0.5))


# 5.9: baqaya = total - wasooli (paid) - staff ki chhoot (waived). Staff ke udhaar bills par chhoot lagti hai; baaqi bills par waived 0.
DUE_SQL = "(total-COALESCE(paid,0)-COALESCE(waived,0))"


def bill_due(b):
    """Bill ka baqaya (Rs). Cancelled bill ka baqaya 0."""
    if b.get("status") == "CANCELLED":
        return 0.0
    return round(max((b.get("total") or 0) - (b.get("paid") or 0) - (b.get("waived") or 0), 0.0), 2)


def settled(total, paid, waived=0.0):
    """Bill chuk gayi? wasooli + staff ki chhoot >= total (1 paisa ka farq chhod kar, rounding ke liye)."""
    return to_paisa((paid or 0) + (waived or 0)) >= to_paisa(total or 0) - 1


def pct_paisa(total_rs, pct):
    """Total (Rs) ka pct% (Rs, 2 decimal, paisa mein half-up). Sales tax aur qist markup dono isi se; index.html pctPaisa() bhi same."""
    return math.floor(to_paisa(total_rs) * float(pct or 0) / 100 + 0.5) / 100


def _norm_name(v):
    return " ".join(str(v or "").lower().split())


def _norm_mob(v):
    dg = re.sub(r"\D", "", str(v or ""))
    return dg[-10:] if len(dg) >= 7 else ""


def _same_patient(b, mr, name, mob):
    """Kya purani bill b isi patient ki hai? MR / naam / mobile mein se koi ek mile; MR dono taraf ho aur alag ho to alag patient."""
    bmr, bnm, bmb = str(b["mr_no"] or "").strip().lower(), _norm_name(b["patient"]), _norm_mob(b["mobile"] if "mobile" in b.keys() else "")
    mr = str(mr or "").strip().lower()
    name, mob = _norm_name(name), _norm_mob(mob)
    if mr and bmr and mr != bmr:
        return False
    if mob and bmb and mob != bmb:
        return False
    return bool((mr and bmr and mr == bmr) or (name and bnm and name == bnm) or (mob and bmb and mob == bmb))


def patient_dues(mr, name, mob):
    rows = q("SELECT * FROM bills WHERE status='DUE' AND " + DUE_SQL + ">0.009 AND COALESCE(staff_id,0)=0 AND "
             "(COALESCE(mr_no,'')<>'' OR COALESCE(patient,'')<>'' OR COALESCE(mobile,'')<>'') ORDER BY ts, id LIMIT 500")
    out = []
    for b in rows:
        if _same_patient(b, mr, name, mob):
            out.append({"id": b["id"], "bill_no": b["bill_no"], "ts": b["ts"], "patient": b["patient"], "mr_no": b["mr_no"],
                        "mobile": b["mobile"] or "", "total": b["total"], "paid": b["paid"] or 0,
                        "due": bill_due(b)})
    return out


def check_collect(d):
    """Purani bills ki wasooli (collect) pehle check: koi galti ho to nayi bill banti hi nahi."""
    out = []
    seen = set()
    for it in (d.get("collect") or [])[:50]:
        try:
            bid, amt = int(it.get("bill_id")), round(float(it.get("amount")), 2)
        except (TypeError, ValueError):
            raise ApiError(400, "Purani bill ki raqam sahi nahi")
        if bid in seen:
            raise ApiError(400, "Ek purani bill do dafa nahi aa sakti")
        seen.add(bid)
        ob = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not ob or ob["status"] != "DUE":
            raise ApiError(400, "Purani bill baqaya nahi rahi ya mili nahi")
        if amt <= 0:
            raise ApiError(400, "Purani bill ki raqam 0 se zyada honi chahiye")
        if ob.get("staff_id"):
            raise ApiError(400, "Bill %s staff ka udhaar hai: wasooli Staff dues mein karein" % ob["bill_no"])
        due = bill_due(ob)
        if amt > due + 0.005:
            raise ApiError(400, "Bill %s ka baqaya Rs %g hai, us se zyada nahi le sakte" % (ob["bill_no"], due))
        if not _same_patient(ob, d.get("mr_no"), d.get("patient"), d.get("mobile")):
            raise ApiError(400, "Bill %s is patient ki nahi hai" % ob["bill_no"])
        out.append((ob, amt))
    return out


def apply_collect(u, new_no, coll):
    res = []
    for ob, amt in coll:
        paid = round((ob["paid"] or 0) + amt, 2)
        st = "PAID" if settled(ob["total"], paid, ob.get("waived")) else "DUE"
        x("UPDATE bills SET paid=?, status=? WHERE id=?", (paid, st, ob["id"]))
        audit(u["username"], "bill_payment", "%s +%g (paid %g of %g) naye bill %s ke saath" % (ob["bill_no"], amt, paid, ob["total"], new_no))
        vmark(ob["id"])
        res.append({"bill_id": ob["id"], "bill_no": ob["bill_no"], "paid": paid, "status": st})
    return res


# ---------------------------------------------------------------- qist (installment) aur advance
def qist_pct(count, st=None):
    """Qist ka markup %: setting 'qist_markup' ({"3": 5, "6": 12}) mein count se kam ya barabar sab se bara slab."""
    try:
        mp = json.loads((st or settings()).get("qist_markup") or "{}")
    except ValueError:
        mp = {}
    best = None
    for k_, v_ in (mp.items() if isinstance(mp, dict) else []):
        try:
            kk, vv = int(k_), float(v_)
        except (TypeError, ValueError):
            continue
        if kk <= count and vv >= 0 and (best is None or kk > best[0]):
            best = (kk, vv)
    return best[1] if best else 0.0


def qist_count(body):
    rows = body.get("rows")
    if isinstance(rows, list) and rows:
        return len(rows)
    return int(num(body.get("count")))


def qist_rows(body, remaining):
    """Qistein: (1) khud likhi tareekh aur raqam, ya (2) barabar taqseem (count, interval_days, start_date).
    Qistein ka jod hamesha baqaya ke barabar hona lazmi hai. Return: (rows, custom, interval)."""
    rows_in = body.get("rows")
    if isinstance(rows_in, list) and rows_in:
        rows = []
        for r_ in rows_in:
            if not isinstance(r_, dict):
                raise ApiError(400, "Qist ki row sahi nahi hai")
            try:
                due = datetime.datetime.strptime(str(r_.get("due_date") or "")[:10], "%Y-%m-%d").date()
            except ValueError:
                raise ApiError(400, "Har qist ki tareekh sahi likhein (YYYY-MM-DD)")
            amt = round(num(r_.get("amount")), 2)
            if amt <= 0:
                raise ApiError(400, "Har qist ki raqam zero se zyada honi chahiye")
            rows.append((due, amt))
        if len(rows) < 2 or len(rows) > 60:
            raise ApiError(400, "Qist ki tadad 2 se 60 ke beech ho")
        jod = round(sum(a for _, a in rows), 2)
        if abs(jod - remaining) > 0.01:
            raise ApiError(400, "Qistein ka jod Rs %g hai, lekin baqaya Rs %g hai. Dono barabar karein" % (jod, remaining))
        rows[-1] = (rows[-1][0], round(rows[-1][1] + (remaining - jod), 2))   # paise ka farq akhri qist mein
        rows.sort(key=lambda r_: r_[0])
        return rows, True, 0
    cnt = qist_count(body)
    if cnt < 2 or cnt > 60:
        raise ApiError(400, "Qist ki tadad 2 se 60 ke beech ho")
    interval = int(num(body.get("interval_days")))
    if interval not in (7, 14, 30):
        raise ApiError(400, "Waqfa 7 (hafta), 14 (2 hafte) ya 30 (mahina) din ka chunein")
    try:
        start = datetime.datetime.strptime(str(body.get("start_date") or ""), "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "Pehli qist ki tareekh sahi likhein (YYYY-MM-DD)")
    base = round(remaining / cnt, 2)
    amounts = [base] * (cnt - 1) + [round(remaining - base * (cnt - 1), 2)]
    return [(start + datetime.timedelta(days=interval * i), amt) for i, amt in enumerate(amounts)], False, interval


def insert_plan(cur, bid, by_user, rows, custom, interval, markup, pct):
    start = min(d_ for d_, _ in rows)
    cur.execute("INSERT INTO inst_plans(bill_id,created,by_user,cnt,interval_days,start_date,markup,pct,custom) VALUES(?,?,?,?,?,?,?,?,?)",
                (bid, now(), by_user, len(rows), interval, start.isoformat(), markup, pct, 1 if custom else 0))
    pid = cur.lastrowid
    for i, (due, amt) in enumerate(rows, 1):
        cur.execute("INSERT INTO inst_rows(plan_id,seq,due_date,amount,paid,status) VALUES(?,?,?,?,0,'pending')",
                    (pid, i, due.isoformat(), amt))
    return pid


def cust_key(mobile="", patient=""):
    """Advance ki pehchan: mobile (akhri 10 digit), warna mareez ka naam. Dono khali ho to advance nahi."""
    m_ = _norm_mob(mobile)
    if m_:
        return "m:" + m_
    p_ = " ".join(str(patient or "").split()).lower()[:80]
    return ("n:" + p_) if p_ else ""


def adv_balance(key):
    if not key:
        return 0.0
    r_ = q("SELECT COALESCE(SUM(CASE WHEN kind='deposit' THEN amount ELSE -amount END),0) v FROM advances WHERE cust=?", (key,), one=True)
    return round(r_["v"] or 0.0, 2)


# ---- 5.9 unstock: stock se zyada bikri (overflow). Overflow bina stock ke bika: unstock_log mein OPEN row banti hai.
# Naya stock aate hi purane OPEN rows FIFO se katte hain (ADJUSTED). Bill cancel par OPEN rows CANCELLED.
def unstock_pending(mid):
    """Dawai ki wo quantity jo bik gayi par stock mein nahi thi aur abhi tak naye stock se nahi kati gayi."""
    r_ = q("SELECT COALESCE(SUM(qty-COALESCE(adjusted,0)),0) s FROM unstock_log WHERE medicine_id=? AND status='OPEN'", (mid,), one=True)
    return round(num(r_["s"]), 4)


def unstock_cut_fifo(mid, incoming, batch_id, user):
    """Naye stock (incoming) mein se purane OPEN overflow katna (FIFO, ID ke hisaab se). Batch ki qty yahan nahi
    badalti: caller batch mein (incoming - cut) likhta hai. Returns (cut, pending_left); cut = min(pending, incoming).
    Agar poora incoming kat jaye to batch qty 0 ke saath bhi banta hai (batch ka record rehta hai)."""
    pend = unstock_pending(mid)
    take = round(min(pend, max(0.0, num(incoming))), 4)
    if take <= 0:
        return 0.0, pend
    left, ts = take, now()
    for r_ in q("SELECT id, qty, COALESCE(adjusted,0) adjusted FROM unstock_log WHERE medicine_id=? AND status='OPEN' ORDER BY id", (mid,)):
        step = min(num(r_["qty"]) - num(r_["adjusted"]), left)
        if step <= 0:
            continue
        adj = round(num(r_["adjusted"]) + step, 4)
        st_ = "ADJUSTED" if adj >= num(r_["qty"]) - 1e-9 else "OPEN"
        CONN.execute("UPDATE unstock_log SET adjusted=?, adjusted_ts=?, adjust_batch_id=?, status=? WHERE id=?",
                     (adj, ts, batch_id or 0, st_, r_["id"]))
        left = round(left - step, 4)
        if left <= 0:
            break
    CONN.commit()
    cut = round(take - max(left, 0.0), 4)
    audit(user, "unstock_cut", "dawai %s: naye stock se %g kata, baaqi %g" % (mid, cut, round(pend - cut, 4)))
    return cut, round(pend - cut, 4)


def unstock_return_part(bill_item_id, amount):
    """Bill ki wapsi: overflow ka hissa jo abhi naye stock se nahi kata gaya, OPEN row se ghatta hai (stock mein nahi jorta)."""
    left = round(num(amount), 4)
    for r_ in q("SELECT id, qty, COALESCE(adjusted,0) adjusted FROM unstock_log WHERE bill_item_id=? AND status='OPEN' ORDER BY id",
                (bill_item_id,)):
        take = min(num(r_["qty"]) - num(r_["adjusted"]), left)
        if take <= 0:
            continue
        new_qty = round(num(r_["qty"]) - take, 4)
        left = round(left - take, 4)
        if new_qty - num(r_["adjusted"]) <= 1e-9:   # kuch baaqi nahi: kuch kata ja chuka ho to ADJUSTED, warna CANCELLED
            st_ = "ADJUSTED" if num(r_["adjusted"]) > 0 else "CANCELLED"
        else:
            st_ = "OPEN"
        CONN.execute("UPDATE unstock_log SET qty=?, status=?, note=? WHERE id=?", (new_qty, st_, "bill return", r_["id"]))
        if left <= 0:
            break


def unstock_list(qs):
    """GET /api/unstock: range (ts ki tareekh) aur status ke mutabiq rows (500 tak). open_qty = sab OPEN rows ka baaqi
    (range se bahar bhi); sold_qty = wahi rows ka qty ka total (range + status)."""
    f_ = (qs.get("from", [today()])[0] or today())[:10]
    t_ = (qs.get("to", [today()])[0] or today())[:10]
    stt = (qs.get("status", ["ALL"])[0] or "ALL").upper()
    if stt not in ("OPEN", "ADJUSTED", "ALL"):
        raise ApiError(400, "Status OPEN, ADJUSTED ya ALL hona chahiye")
    cond, args = "substr(ul.ts,1,10) BETWEEN ? AND ?", [f_, t_]
    if stt != "ALL":
        cond += " AND ul.status=?"
        args.append(stt)
    rows = q("SELECT ul.id, ul.ts, substr(ul.ts,1,10) AS day, ul.user, ul.medicine_id, COALESCE(m.name,'') AS name, "
             "COALESCE(m.generic,'') AS generic, ul.qty, ul.rate, COALESCE(b.bill_no,'') AS bill_no, ul.bill_id, ul.status, "
             "COALESCE(ul.adjusted,0) AS adjusted, COALESCE(ul.adjusted_ts,'') AS adjusted_ts "
             "FROM unstock_log ul LEFT JOIN medicines m ON m.id=ul.medicine_id LEFT JOIN bills b ON b.id=ul.bill_id "
             "WHERE " + cond + " ORDER BY ul.id DESC LIMIT 500", args)
    sold = q("SELECT COALESCE(SUM(ul.qty),0) s FROM unstock_log ul WHERE " + cond, args, one=True)["s"]
    open_ = q("SELECT COALESCE(SUM(qty-COALESCE(adjusted,0)),0) s FROM unstock_log WHERE status='OPEN'", one=True)["s"]
    return {"rows": rows, "open_qty": round(num(open_), 4), "sold_qty": round(num(sold), 4)}


def doctor_find_or_make(u, name):
    """POST /api/bills ka doctor_name: wahi naam (bina case ke) list mein ho to wahi doctor; nahi to naya (sirf naam)
    banta hai. Kuch bhi ghalat ho to None: sale phir bhi banti hai (naam bill par likh diya jata hai)."""
    nm = str(name or "").strip()[:80]
    if not nm:
        return None
    try:
        ex_ = q("SELECT * FROM doctors WHERE LOWER(TRIM(name))=LOWER(?) AND COALESCE(active,1)=1 ORDER BY id LIMIT 1", (nm,), one=True)
        if ex_:
            return ex_
        did_ = x("INSERT INTO doctors(name) VALUES(?)", (nm,))
        audit(u["username"], "doctor_auto", nm)
        return q("SELECT * FROM doctors WHERE id=?", (did_,), one=True)
    except Exception:
        return None


def create_bill(u, d, trusted_ts=False):
    need(u, "bill")
    guard()
    cid = d.get("client_id")
    if cid:
        ex = q("SELECT id FROM bills WHERE client_id=?", (cid,), one=True)
        if ex:
            return get_bill(u, ex["id"])
    items = d.get("items") or []
    if not items:
        raise ApiError(400, "Bill mein koi medicine nahi hai")
    coll = check_collect(d)
    adm = str(d.get("admission_id") or "").strip()[:40]
    if adm:
        if not hl_on():
            adm = ""        # link band ho to hospital ka admission sirf nazar-andaz (MedStore akela chalta rahe)
        elif not str(d.get("mr_no") or "").strip():
            raise ApiError(400, "Hospital patient ke liye MR number lazmi hai (sirf admission_id kafi nahi)")
    if all(it.get("refused") for it in items):
        raise ApiError(400, "Saari dawaiyan refuse hain - bill ke liye kam az kam ek dawai rakhein")
    st = settings()
    # 5.9: doctor_name (doctor_id nahi bheja): naam se doctor dhoondhna, na ho to naya banana. Ghalat hone par bhi sale nahi rukti.
    dn_ = str(d.get("doctor_name") or "").strip()[:80]
    dr_ = doctor_find_or_make(u, dn_) if (dn_ and not num(d.get("doctor_id"))) else None
    doc = dr_ or q("SELECT * FROM doctors WHERE id=?", (d.get("doctor_id") or 1,), one=True) or \
        q("SELECT * FROM doctors WHERE id=1", one=True)
    allow_unstock = (st.get("unstock_sell") or "1") != "0"   # 5.9: stock se zyada bikri (overflow) chalu hai ya nahi
    lines, subtotal, cost = [], 0.0, 0.0
    rlines = []  # items the customer refused: recorded for history, no stock/total effect
    taken = {}
    fixed_by_line = []
    line_tax = []     # 5.9: har line ka apna tax % (dawai ki setting; None = store ka default), lines ke saath saath
    line_ev = []      # 5.9: event code (EV...) wali line: bill_items.ev_code mein jata hai
    line_over = []    # 5.9: har line ka overflow (stock se zyada bika hissa, base unit): bill_items.unstock_qty
    for it in items:
        if it.get("refused"):
            rb = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?",
                   (it.get("batch_id"),), one=True)
            if rb:
                rf = max(1.0, num(it.get("factor"), 1))
                rlines.append((rb, num(it.get("qty")) * rf, num(it.get("price"), rb["price"] * rf) / rf, rf,
                               str(it.get("unit") or "")[:12], str(it.get("refused_reason") or "")[:100]))
            continue
        b = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?",
              (it.get("batch_id"),), one=True)
        if not b:
            raise ApiError(400, "Batch nahi mila")
        factor = max(1.0, num(it.get("factor"), 1))
        qty = num(it.get("qty")) * factor
        if qty <= 0:
            raise ApiError(400, "Quantity galat hai: " + b["name"])
        prev_taken_ = taken.get(b["id"], 0)
        taken[b["id"]] = prev_taken_ + qty
        if taken[b["id"]] > b["qty"] + 1e-9 and not allow_unstock:
            raise ApiError(400, "%s (batch %s) ka stock kam hai, maujood: %g" % (b["name"], b["batch_no"], b["qty"]))
        # 5.9 unstock: batch mein jitna hai utna hi ghatega; baaqi overflow hai. Ek hi batch ki lines line order mein
        # ghatti hain, is liye overflow baad wali lines par padta hai (prev_taken_ = pehle wali lines ka total).
        deduct_ = min(qty, max(0.0, num(b["qty"]) - prev_taken_))
        over_ = round(max(0.0, qty - deduct_), 4)
        if b["expiry"] < today():
            raise ApiError(400, "%s (batch %s) expire ho chuki hai" % (b["name"], b["batch_no"]))
        price = num(it.get("price"), b["price"] * factor) / factor
        b = dict(b)
        svc_fixed = None
        _ms = q("SELECT is_service, tax_pct FROM medicines WHERE id=?", (b["medicine_id"],), one=True)
        line_tax.append(_ms["tax_pct"] if _ms else None)
        line_over.append(over_)
        evc_ = str(it.get("ev_code") or "").strip()[:40]
        if evc_ and not q("SELECT 1 FROM label_codes WHERE code=? AND medicine_id=? AND active=1", (evc_, b["medicine_id"]), one=True):
            raise ApiError(400, "%s ka event code band ho chuka hai. Dawai dobara scan ya stock se chunein" % b["name"])
        line_ev.append(evc_ or None)
        if _ms and _ms["is_service"]:
            # Service/doctor fee: sale ke waqt "items cost" aur "doctor share" (Rs) khud likhe ja sakte hain
            if str(it.get("svc_cost", "")).strip() != "":
                b["cost"] = max(0.0, num(it.get("svc_cost"))) / qty
            if str(it.get("doc_share", "")).strip() != "":
                svc_fixed = max(0.0, num(it.get("doc_share")))
        fixed_by_line.append(svc_fixed)
        if price <= 0:
            raise ApiError(400, "%s ki bechne ki price abhi nahi lagi. Stock > 'Price lagana baqi' se price lagayein" % b["name"])
        lines.append((b, qty, price, factor, str(it.get("unit") or "")[:12]))
        subtotal += qty * price
        cost += qty * b["cost"]
    disc_pct = max(0.0, num(d.get("discount_pct")))
    disc_extra = max(0.0, num(d.get("discount_amt")))
    if u["role"] != "admin":
        maxd = num(st.get("max_discount_seller"), 100)
        eff = (subtotal * disc_pct / 100 + disc_extra) * 100 / subtotal if subtotal else 0
        if eff > maxd + 1e-9:
            raise ApiError(403, "Aap sirf %g%% tak discount de sakte hain" % maxd)
    disc_amt = round(subtotal * disc_pct / 100 + disc_extra, 2)
    if disc_amt > subtotal:
        raise ApiError(400, "Discount bill se zyada hai")
    total = round(subtotal - disc_amt, 2)
    qreq = d.get("qist") if isinstance(d.get("qist"), dict) else None
    if qreq and st.get("feature_installment") != "1":
        raise ApiError(403, "Qist ka feature band hai (Settings mein chalu karein)")
    qmk_pct = qist_pct(qist_count(qreq), st) if qreq else 0.0
    qmarkup = pct_paisa(total, qmk_pct)
    total_m = round(total + qmarkup, 2)          # qist ka markup bill ki qeemat mein shamil: FBR ko poori qeemat jaye
    dflt_pct = bill_tax_pct(st)
    tax_base = sum(qty_ * price_ for (b_, qty_, price_, f_, u_) in lines)
    if tax_base > 0 and any(p_ is not None for p_ in line_tax):
        # 5.9: dawai wise tax: bill ka weighted % (har line ki raqam x uska %); sirf tab jab koi dawai ka apna % ho
        rate_v = round(sum(qty_ * price_ * (dflt_pct if p_ is None else p_)
                           for (b_, qty_, price_, f_, u_), p_ in zip(lines, line_tax)) / tax_base, 6)
    else:
        rate_v = dflt_pct
    tax = pct_paisa(total_m, rate_v)
    share_pct = num(d.get("share_pct"), doc["share_pct"])
    fee_raw = 0.0
    fixed_share = 0.0
    fixed_raw = 0.0
    fixed_cost = 0.0
    for (b_, qty_, price_, f_, u_), fx_ in zip(lines, fixed_by_line):
        mk = q("SELECT svc_kind, is_service FROM medicines WHERE id=?", (b_["medicine_id"],), one=True)
        if fx_ is not None:
            fixed_share += fx_
            fixed_raw += qty_ * price_
            fixed_cost += qty_ * b_["cost"]
        elif mk and mk["is_service"] and mk["svc_kind"] == "fee":
            fee_raw += qty_ * price_
    fee_part = round(fee_raw * (total / subtotal), 2) if subtotal else 0.0
    fsp = doc.get("fee_share_pct") if hasattr(doc, "get") else None
    fee_pct = share_pct if fsp is None else num(fsp)
    fixed_part = round(fixed_raw * (total / subtotal), 2) if subtotal else 0.0
    med_total = total - fee_part - fixed_part
    base = med_total if doc["share_on"] == "sale" else max(med_total - (cost - fixed_cost), 0)
    share = round(base * share_pct / 100 + fee_part * fee_pct / 100 + fixed_share, 2)
    pad = round(total_m - cost, 2)
    net = round(pad - share, 2)
    total_t = round(total_m + tax, 2)
    paid = num(d.get("paid"), total_t)
    status = "PAID" if to_paisa(paid) >= to_paisa(total_t) - 1 else "DUE"   # 1 paisa ka farq (rounding) PAID hi mana jaye
    adv_req = round(max(0.0, num(d.get("adv_use"))), 2)     # paid mein advance ka hissa (customer ki pesgi raqam)
    adv_used, adv_key = 0.0, ""
    if adv_req > 0:
        if st.get("feature_advance") != "1":
            raise ApiError(403, "Advance ka feature band hai (Settings mein chalu karein)")
        adv_key = cust_key(d.get("mobile"), d.get("patient"))
        if not adv_key:
            raise ApiError(400, "Advance ke liye mobile ya mareez ka naam likhein")
        adv_bal = adv_balance(adv_key)
        if adv_req > adv_bal + 0.005:
            raise ApiError(400, "Advance ka balance kam hai (Rs %g)" % adv_bal)
        adv_used = round(min(adv_req, max(paid, 0.0), total_t), 2)
    qplan = None
    if qreq:
        if status == "PAID" or total_t - paid <= 0.005:
            raise ApiError(400, "Is bill par baqaya nahi, qist nahi banegi")
        qplan = qist_rows(qreq, round(total_t - paid, 2))
    ts = now()
    bts = ts
    if trusted_ts and d.get("ts"):  # only the built-in demo-data tool may set a bill time
        bts = d["ts"]
    elif d.get("offline_ts"):  # a bill saved on a phone while the server was unreachable
        try:
            ot = datetime.datetime.strptime(str(d["offline_ts"]), "%Y-%m-%d %H:%M:%S")
            nw = datetime.datetime.now()
            if nw - datetime.timedelta(hours=72) <= ot <= nw + datetime.timedelta(minutes=5):
                bts = str(d["offline_ts"])
        except ValueError:
            pass
    given_v = None   # patient ne jitna diya (paisay wapas karne se pehle); paid hamesha net rahega
    try:
        if d.get("given") not in (None, ""):
            given_v = round(float(d.get("given")), 2)
    except (TypeError, ValueError):
        given_v = None
    paid_store = total_t if status == "PAID" else paid
    coll_v = round(sum(num(c_.get("amount")) for c_ in (d.get("collect") or []) if isinstance(c_, dict)), 2)
    change_v = round(max((given_v or 0) - (paid_store - adv_used) - coll_v, 0), 2) if (given_v is not None and status == "PAID") else 0.0
    cur = CONN.cursor()
    try:
        # Naya doctor jo sirf is bill ke liye hai (list mein save nahi): walk-in (id 1) ke saath naam alag likha jata hai
        once_name = str(d.get("doctor_name_once") or "").strip()[:80] if doc["id"] == 1 else ""
        if doc["id"] == 1 and dn_ and not dr_ and not num(d.get("doctor_id")) and not once_name:
            once_name = dn_   # 5.9: naam se doctor nahi bana (kuch ghalat hua): naam bill par likh diya jata hai
        cur.execute("""INSERT INTO bills(client_id,ts,user_id,user_name,doctor_id,doctor_name,mr_no,patient,subtotal,
            discount_pct,discount_amt,total,cost,share_pct,doctor_share,profit_after_discount,net_profit,paid,status,pay_method,note,given,change_amt)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cid, bts, u["id"], u["username"], doc["id"], once_name or doc["name"], d.get("mr_no", ""),
                     d.get("patient", ""), round(subtotal, 2), disc_pct, disc_amt, total_t, round(cost, 2),
                     share_pct, share, pad, net, paid_store, status,
                     d.get("pay_method", "cash") if d.get("pay_method", "cash") in PAY_METHODS else "cash", d.get("note", ""),
                     given_v, change_v))
        bid = cur.lastrowid
        bno = medsync.fmt_bill_no(SYNC.prefix, bid)   # sync par PC ka prefix: PC1-000480 (do PC ke number nahi takrate)
        if adv_used > 0:
            cur.execute("UPDATE bills SET adv_used=? WHERE id=?", (adv_used, bid))
            cur.execute("INSERT INTO advances(cust,cust_name,mobile,kind,amount,bill_id,ts,user,note,pm) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (adv_key, str(d.get("patient") or "").strip()[:80], _norm_mob(d.get("mobile")), "use", adv_used, bid, now(), u["username"], bno, "adv"))
        if qplan:
            cur.execute("UPDATE bills SET qist_markup=? WHERE id=?", (qmarkup, bid))
            insert_plan(cur, bid, u["username"], qplan[0], qplan[1], qplan[2], qmarkup, qmk_pct)
        if (d.get("pay_ref") or "").strip():
            cur.execute("UPDATE bills SET pay_ref=? WHERE id=?", (str(d["pay_ref"]).strip()[:40], bid))
        if adm:
            cur.execute("UPDATE bills SET admission_id=? WHERE id=?", (adm, bid))
        if _norm_mob(d.get("mobile")):
            cur.execute("UPDATE bills SET mobile=? WHERE id=?", (re.sub(r"[^0-9+]", "", str(d["mobile"]))[:16], bid))
        cur.execute("UPDATE bills SET bill_no=?, tax=?, tax_rate=?, origin=? WHERE id=?", (bno, tax, rate_v, SYNC.dev, bid))
        sid_ = int(num(d.get("staff_id"), 0) or 0)   # 5.9: udhaar (DUE) bill kisi staff ke naam: staff dues mein jati hai
        if sid_ and status == "DUE" and q("SELECT 1 FROM staff WHERE id=?", (sid_,), one=True):
            cur.execute("UPDATE bills SET staff_id=? WHERE id=?", (sid_, bid))
        if d.get("rx_id"):   # nuskha ki photo is bill se judi
            cur.execute("UPDATE rx_photos SET bill_id=? WHERE id=?", (bid, int(num(d.get("rx_id")))))
        for (b, qty, price, factor, unit), lt_, ev_, ov_ in zip(lines, line_tax, line_ev, line_over):
            cur.execute("""INSERT INTO bill_items(bill_id,medicine_id,batch_id,name,batch_no,expiry,qty,price,cost,unit_name,unit_factor,tax_pct,ev_code,unstock_qty)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (bid, b["medicine_id"], b["id"], b["name"], b["batch_no"], b["expiry"], qty, price, b["cost"], unit, factor, lt_, ev_, ov_))
            bi_id_ = cur.lastrowid
            cur.execute("UPDATE batches SET qty=qty-? WHERE id=?", (round(qty - ov_, 4), b["id"]))   # sirf batch mein tha utna ghatao
            if ov_ > 0:   # 5.9: overflow ki OPEN row (naya stock aane par FIFO se katega)
                cur.execute("INSERT INTO unstock_log(ts,user,medicine_id,bill_id,bill_item_id,qty,rate,status,adjusted,adjusted_ts,adjust_batch_id,note) "
                            "VALUES(?,?,?,?,?,?,?,'OPEN',0,'',0,'')",
                            (now(), u["username"], b["medicine_id"], bid, bi_id_, ov_, price))
        for b, qty, price, factor, unit, why in rlines:
            cur.execute("""INSERT INTO bill_items(bill_id,medicine_id,batch_id,name,batch_no,expiry,qty,price,cost,unit_name,unit_factor,refused,refused_reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?)""",
                        (bid, b["medicine_id"], b["id"], b["name"], b["batch_no"], b["expiry"], qty, price, b["cost"], unit, factor, why))
        CONN.commit()
    except Exception:
        CONN.rollback()
        raise
    audit(u["username"], "bill_create", "bill %s total %g discount %g" % (bno, total_t, disc_amt)
          + (" qist %d markup %g" % (len(qplan[0]), qmarkup) if qplan else "") + (" advance %g" % adv_used if adv_used else ""))
    collected = apply_collect(u, bno, coll) if coll else []
    if adm:
        hl_enqueue_dispense(bid)
    fbr_enqueue(bid)
    franchise_tag(u, bid)
    vmark(bid)
    out = get_bill(u, bid)
    if collected:
        out["collected"] = collected
    return out


def get_bill(u, bid):
    b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
    if not b:
        raise ApiError(404, "Bill nahi mila")
    if not has(u, "view_all_bills") and b["user_id"] != u["id"]:
        raise ApiError(403, "Ye bill aap nahi dekh sakte")
    items = q("SELECT i.*, COALESCE((SELECT m.shelf FROM medicines m WHERE m.id=i.medicine_id),'') AS shelf FROM bill_items i WHERE i.bill_id=?", (bid,))
    out = shape_bill(b, u, items)
    out["due"] = bill_due(b)
    if b.get("staff_id"):
        sn_ = q("SELECT name FROM staff WHERE id=?", (b["staff_id"],), one=True)
        out["staff_name"] = sn_["name"] if sn_ else ""
    out["corrections"] = q("SELECT at,user,old_paid,new_paid,total,old_status,new_status,reason FROM bill_corrections WHERE bill_id=? ORDER BY id", (bid,))
    pl = q("SELECT pos_no FROM pos_log WHERE bill_id=?", (bid,), one=True)
    if not pl:
        pos_assign(bid)
        pl = q("SELECT pos_no FROM pos_log WHERE bill_id=?", (bid,), one=True)
    if pl:
        out["pos_no"] = pl["pos_no"]
    f = q("SELECT status, invoice_no FROM fbr_log WHERE bill_id=?", (bid,), one=True)
    if f:
        out["fbr_status"], out["fbr_invoice_no"] = f["status"], f["invoice_no"]
    return out


def cancel_bill(u, bid, reason):
    need(u, "cancel_bill")
    b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
    if not b:
        raise ApiError(404, "Bill nahi mila")
    if b["status"] == "CANCELLED":
        raise ApiError(400, "Bill pehle se cancel hai")
    if b["status"] == "TEST":
        raise ApiError(400, "Ye TEST bill hai: isay Delete karein")
    for it in q("SELECT * FROM bill_items WHERE bill_id=? AND COALESCE(refused,0)=0", (bid,)):
        # 5.9: stock se nikla hissa wapas (overflow stock se nahi nikla tha, use wapas nahi jorte)
        CONN.execute("UPDATE batches SET qty=qty+? WHERE id=?", (num(it["qty"]) - num(it.get("unstock_qty")), it["batch_id"]))
    CONN.execute("UPDATE unstock_log SET status='CANCELLED', note='bill cancel' WHERE bill_id=? AND status='OPEN'", (bid,))   # 5.9
    CONN.execute("UPDATE bills SET status='CANCELLED', note=COALESCE(note,'')||? WHERE id=?",
                 (" [CANCELLED: %s]" % reason, bid))
    CONN.commit()
    audit(u["username"], "bill_cancel", "bill %s total %g reason: %s" % (b["bill_no"], b["total"], reason))
    vmark(bid)
    fbr_debit_enqueue(bid)


def bill_return(u, bid, items, reason, refund_method="cash"):
    """Paid bill se kuch dawaiyan wapas: stock wapas, refund record. Bill ka total nahi badalta (FBR ke liye)."""
    need(u, "cancel_bill")
    b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
    if not b:
        raise ApiError(404, "Bill nahi mila")
    if b["status"] == "CANCELLED":
        raise ApiError(400, "Ye bill cancel ho chuka hai")
    ratio = ((b["total"] - (b.get("qist_markup") or 0)) / b["subtotal"]) if b["subtotal"] else 1.0
    plan = []
    for it in items:
        try:
            iid, qty = int(it.get("id")), float(it.get("qty") or 0)
        except (TypeError, ValueError):
            raise ApiError(400, "Qty sahi nahi hai")
        if qty <= 0:
            continue
        row = q("SELECT * FROM bill_items WHERE id=? AND bill_id=?", (iid, bid), one=True)
        if not row:
            raise ApiError(400, "Ye item is bill mein nahi hai")
        if row.get("refused"):
            raise ApiError(400, "%s: ye dawai customer ne pehle hi refuse ki thi" % row["name"])
        done = q("SELECT COALESCE(SUM(qty),0) s FROM bill_returns WHERE bill_item_id=?", (iid,), one=True)["s"]
        left = row["qty"] - done
        if qty > left + 1e-9:
            raise ApiError(400, "%s: sirf %g wapas ho sakti hain" % (row["name"], round(left, 3)))
        plan.append((row, qty))
    if not plan:
        raise ApiError(400, "Koi item chuna nahi gaya")
    refund = 0.0
    method = "card" if refund_method == "card" else "cash"
    for row, qty in plan:
        amt = round(qty * row["price"] * ratio, 2)
        refund += amt
        # 5.9 unstock: pehle overflow wapas (wo stock se nahi nikla tha): batch mein nahi jorte, OPEN row se ghatate hain
        done_before_ = num(q("SELECT COALESCE(SUM(qty),0) s FROM bill_returns WHERE bill_item_id=?", (row["id"],), one=True)["s"])
        over_back_ = min(qty, max(0.0, num(row.get("unstock_qty")) - done_before_))
        CONN.execute("INSERT INTO bill_returns(bill_id,bill_item_id,medicine_id,batch_id,qty,amount,reason,user,ts,refund_method) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (bid, row["id"], row["medicine_id"], row["batch_id"], qty, amt, reason, u["username"], now(), method))
        if qty - over_back_ > 1e-9:
            CONN.execute("UPDATE batches SET qty=qty+? WHERE id=?", (round(qty - over_back_, 4), row["batch_id"]))
        if over_back_ > 1e-9:
            unstock_return_part(row["id"], over_back_)
    fbr_on = bool(q("SELECT 1 FROM fbr_log WHERE bill_id=? AND status='done'", (bid,), one=True)) and fbr_enabled(settings())
    rid = None
    if fbr_on:
        rid = x("INSERT INTO fbr_ret(bill_id,items,status,tries) VALUES(?,?,'pending',0)",
                (bid, json.dumps({str(r["id"]): qty for r, qty in plan})))
    CONN.commit()
    if rid:
        threading.Thread(target=fbr_ret_submit, args=(rid,), daemon=True).start()
    audit(u["username"], "bill_return", "bill %s refund %.2f: %s" % (b["bill_no"], refund, reason))
    return {"ok": 1, "refund": round(refund, 2)}


def day_summary(day):
    s = q("SELECT COUNT(*) n, COALESCE(SUM(total),0) sales, "
          "COALESCE(SUM(CASE WHEN COALESCE(pay_method,'cash')='cash' THEN paid-COALESCE(adv_used,0) ELSE 0 END),0) cash, "
          "COALESCE(SUM(CASE WHEN pay_method='card' THEN paid-COALESCE(adv_used,0) ELSE 0 END),0) card, "
          "COALESCE(SUM(CASE WHEN COALESCE(pay_method,'cash') NOT IN ('cash','card') THEN paid-COALESCE(adv_used,0) ELSE 0 END),0) other, COALESCE(SUM(adv_used),0) adv_used "
          "FROM bills WHERE date(ts)=? AND status NOT IN ('CANCELLED','TEST')", (day,), one=True)
    refunds = q("SELECT COALESCE(SUM(amount),0) v FROM bill_returns WHERE date(ts)=? AND COALESCE(refund_method,'cash')<>'card'", (day,), one=True)["v"]
    card_refunds = q("SELECT COALESCE(SUM(amount),0) v FROM bill_returns WHERE date(ts)=? AND refund_method='card'", (day,), one=True)["v"]
    exp = q("SELECT COALESCE(SUM(amount),0) v FROM expenses WHERE day=?", (day,), one=True)["v"]
    adv_in = q("SELECT COALESCE(SUM(amount),0) v FROM advances WHERE kind='deposit' AND COALESCE(pm,'cash')='cash' AND date(ts)=?", (day,), one=True)["v"]
    adv_out = q("SELECT COALESCE(SUM(amount),0) v FROM advances WHERE kind='refund' AND COALESCE(pm,'cash')='cash' AND date(ts)=?", (day,), one=True)["v"]
    saved = q("SELECT * FROM day_close WHERE day=?", (day,), one=True)
    prev = q("SELECT counted FROM day_close WHERE day<? AND counted IS NOT NULL ORDER BY day DESC LIMIT 1", (day,), one=True)
    opening = saved["opening"] if saved else (prev["counted"] if prev else 0)
    out = {"day": day, "bills": s["n"], "sales": round(s["sales"], 2), "cash": round(s["cash"], 2), "card": round(s["card"], 2),
           "other": round(s["other"], 2), "refunds": round(refunds, 2), "card_refunds": round(card_refunds, 2), "card_net": round(s["card"] - card_refunds, 2), "expenses": round(exp, 2),
           "opening": round(opening or 0, 2), "counted": saved["counted"] if saved else None,
           "expected": saved["expected"] if saved else None, "diff": saved["diff"] if saved else None,
           "adv_in": round(adv_in, 2), "adv_out": round(adv_out, 2), "adv_used": round(s["adv_used"], 2)}
    out["expected_now"] = round((opening or 0) + s["cash"] - refunds - exp + adv_in - adv_out, 2)
    return out


def day_save(u, body):
    need(u, "reports")
    day = str(body.get("day") or today())[:10]
    sm = day_summary(day)
    opening = num(body.get("opening"))
    counted = num(body.get("counted"))
    expected = round(opening + sm["cash"] - sm["refunds"] - sm["expenses"] + sm["adv_in"] - sm["adv_out"], 2)
    diff = round(counted - expected, 2)
    CONN.execute("INSERT OR REPLACE INTO day_close(day,opening,expected,counted,diff,note,user,ts) VALUES(?,?,?,?,?,?,?,?)",
                 (day, opening, expected, counted, diff, str(body.get("note") or "")[:200], u["username"], now()))
    CONN.commit()
    audit(u["username"], "day_close", "%s expected %.2f counted %.2f diff %.2f" % (day, expected, counted, diff))
    return dict(sm, opening=opening, counted=counted, expected=expected, diff=diff)


FORM_UNITS = ["Tablet", "Capsule", "Syrup", "Drops", "Injection", "Ointment / Cream", "Sachet / Powder", "Inhaler", "Saman (hospital supplies)", "Other"]
FORM_UNIT = {"Tablet": "Tab", "Capsule": "Cap", "Syrup": "Bottle", "Drops": "Bottle", "Injection": "Vial", "Ointment / Cream": "Tube",
             "Sachet / Powder": "Sachet", "Inhaler": "Inhaler", "Saman (hospital supplies)": "Piece", "Other": "pc"}


def set_shelf(u, mid, shelf):
    """Dawai ki shelf / rack ki jagah (jaise A-3). Badlne par audit mein purani aur nayi jagah likhi jati hai."""
    old = q("SELECT name, COALESCE(shelf,'') AS sh FROM medicines WHERE id=?", (mid,), one=True)
    if not old:
        raise ApiError(400, "Dawai nahi mili")
    new = " ".join(str(shelf or "").split())[:40]
    if new != old["sh"]:
        x("UPDATE medicines SET shelf=? WHERE id=?", (new, mid))
        audit(u["username"], "shelf_change", "%s: %s -> %s" % (old["name"], old["sh"] or "-", new or "-"))
    return new


def search_medicines(u, qs):
    text = (qs.get("q", [""])[0]).strip()
    show_all = qs.get("all", ["0"])[0] == "1"
    sort_price = qs.get("sort", [""])[0] == "price"  # sort by price ascending (formula search)
    args, where = [], "m.active=1"
    kind = qs.get("kind", [""])[0]
    if kind == "saman":
        where += " AND m.form=?"
        args.append("Saman (hospital supplies)")
    elif kind == "dawai":
        where += " AND COALESCE(m.form,'')<>?"
        args.append("Saman (hospital supplies)")
    svc_f = qs.get("svc", [""])[0]   # 5.9: "1" = sirf service / doctor fee, "0" = sirf dawaiyan (bill ke mode ke mutabiq)
    if svc_f == "1":
        where += " AND COALESCE(m.is_service,0)=1"
    elif svc_f == "0":
        where += " AND COALESCE(m.is_service,0)=0"
    if text:   # 5.9: event label ka naya code bhi (barcode/QR/item number ki tarah) dawai dhoondta hai
        where += (" AND (m.name LIKE ? OR m.generic LIKE ? OR m.barcode LIKE ? OR m.item_code=? OR m.id IN (SELECT medicine_id FROM batches WHERE batch_no=? AND batch_no<>'')"
                  " OR m.id IN (SELECT medicine_id FROM label_codes WHERE code=? AND active=1))")
        args += ["%" + text + "%", "%" + text + "%", "%" + text + "%", text, text, text]
    order = "(m.barcode=? OR m.item_code=?) DESC, " + ("(SELECT MIN(price) FROM batches WHERE medicine_id=m.id AND qty>0) ASC, m.name" if sort_price else "m.name")
    rows = q("SELECT m.*, COALESCE((SELECT SUM(qty) FROM batches WHERE medicine_id=m.id AND COALESCE(quarantine,0)=0),0) AS total_qty "
             "FROM medicines m WHERE " + where + " ORDER BY " + order + " LIMIT 200", args + [text, text])
    out = []
    sc = settings().get("seller_sees_cost") != "0"
    for m in rows:
        if show_all:
            bs = q("SELECT * FROM batches WHERE medicine_id=? AND (qty>0 OR COALESCE(hidden,0)=0) ORDER BY expiry, id", (m["id"],))
        else:  # selling: expired batches are never offered
            bs = q("SELECT * FROM batches WHERE medicine_id=? AND qty>0 AND expiry>=? AND COALESCE(quarantine,0)=0 ORDER BY expiry, id", (m["id"], today()))
        if not show_all and not bs:
            continue
        m["batches"] = [shape_batch(b, u, sc) for b in bs]
        if text:   # 5.9: event code mila to uski naam / price (purana stock wahi, batch wahi)
            ev_ = q("SELECT code, name, price, old_price, event FROM label_codes WHERE code=? AND medicine_id=? AND active=1",
                    (text, m["id"]), one=True)
            if ev_:
                m["ev_code"], m["ev_name"], m["ev_price"] = ev_["code"], ev_["name"] or "", ev_["price"]
                m["ev_old"], m["ev_event"] = ev_["old_price"], ev_["event"] or ""
        out.append(m)
        if len(out) >= 40 and not show_all:
            break
    return out


def purchase(u, d):
    need(u, "stock")
    guard()
    if (settings().get("shop_type") or "pharmacy") == "mobile" and str(d.get("imeis") or "").strip():
        ims = imei_list(d.get("imeis"))
        if not ims:
            raise ApiError(400, "IMEI likhein")
        if len(set(ims)) != len(ims):
            raise ApiError(400, "IMEI list mein dohraya hua IMEI hai")
        for im in ims:
            if not re.fullmatch(r"\d{15}", im):
                raise ApiError(400, "IMEI 15 digits ka hona chahiye (%s)" % im)
            if q("SELECT 1 FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.batch_no=? AND m.id=? AND b.qty>0",
                 (im, d.get("medicine_id")), one=True):
                raise ApiError(400, "Ye IMEI (%s) pehle se stock mein hai" % im)
        out, cut_tot = None, 0.0
        for im in ims:
            out = purchase_core(u, dict(d, batch_no=im, qty=1, imeis=None))
            cut_tot += out.get("unstock_cut_done", 0)
        return dict(out or {}, count=len(ims), unstock_cut_done=round(cut_tot, 4))
    return purchase_core(u, d)


def service_batch(mid, price=0.0):
    """Procedures / services have no stock or expiry: one permanent batch that never runs out."""
    b = q("SELECT id FROM batches WHERE medicine_id=? AND batch_no='SERVICE'", (mid,), one=True)
    if b:
        if price > 0:
            x("UPDATE batches SET price=?, qty=1000000000, hidden=0 WHERE id=?", (price, b["id"]))
        return b["id"]
    return x("INSERT INTO batches(medicine_id,batch_no,expiry,cost,price,qty,created) VALUES(?,?,?,?,?,?,?)",
             (mid, "SERVICE", "2099-12-31", 0, price, 1000000000, now()))


def imei_list(s):
    """Mobile: IMEI kisi bhi separator (space, comma, new line) se alag hote hain."""
    return [t for t in re.split(r"[\s,;]+", str(s or "").strip()) if t]


def purchase_core(u, d):
    mid = d.get("medicine_id")
    med = q("SELECT * FROM medicines WHERE id=?", (mid,), one=True)
    if not med:
        raise ApiError(400, "Medicine chunein")
    qty, cost, price = num(d.get("qty")), num(d.get("cost")), num(d.get("price"))
    fac = max(1.0, num(d.get("factor"), 1))  # qty / cost / price were typed per box or strip: store per tablet
    if fac > 1:
        qty, cost, price = qty * fac, cost / fac, price / fac
    disc = min(max(num(d.get("disc_pct")), 0.0), 100.0)   # distributor ka line discount: stock ki cost net par
    if disc > 0:
        cost = cost * (1 - disc / 100.0)
    mrp = max(num(d.get("mrp")), 0.0)
    pack = str(d.get("pack") or "").strip()[:40]
    warranty = str(d.get("warranty") or "").strip()[:60]
    if qty < 0 or price < 0:         # quantity 0 bhi theek hai (medicine pehle daal lein, stock baad mein aa jayega)
        raise ApiError(400, "Quantity ya price galat hai (minus nahi ho sakti)")
    if price == 0 and mrp > 0:   # bina price ke: printed MRP hi sale price bane
        price = mrp
    if price == 0:  # selling price can be set later (manual / scan / photo); optional automatic margin
        mg = num(settings().get("default_margin_pct"))
        if mg > 0 and cost > 0:
            price = round(cost * (1 + mg / 100.0), 2)
    batch_no = (d.get("batch_no") or "").strip()
    if not batch_no:
        raise ApiError(400, "Batch number zaroori hai")
    stype = settings().get("shop_type") or "pharmacy"
    if stype == "mobile":   # mobile: har phone ka IMEI alag batch, quantity 1
        if not re.fullmatch(r"\d{15}", batch_no):
            raise ApiError(400, "Mobile: IMEI 15 digits ka hona chahiye (%s)" % batch_no)
        if qty != 1:
            raise ApiError(400, "Mobile mein har IMEI ki quantity 1 hoti hai")
    exp = norm_expiry(d.get("expiry")) if (stype != "mobile" or str(d.get("expiry") or "").strip()) else "2099-12-31"
    ex = q("SELECT * FROM batches WHERE medicine_id=? AND batch_no=? ORDER BY hidden, id", (mid, batch_no), one=True)
    if ex and stype == "mobile" and num(ex["qty"]) > 0:
        raise ApiError(400, "Ye IMEI (%s) pehle se stock mein hai" % batch_no)
    # 5.9 unstock: pehle se bikri overflow is naye stock se katta hai (FIFO). Batch mein sirf baaqi (net_) jata hai;
    # net_ 0 bhi ho sakta hai: tab bhi batch ka record banta hai. Missing unstock_cut = on.
    cut_on = d.get("unstock_cut") is None or flag_on(d.get("unstock_cut"))
    take_ = round(min(unstock_pending(mid), max(0.0, qty)), 4) if cut_on else 0.0
    net_ = round(qty - take_, 4)
    if ex:   # wahi batch number dobara: naya batch nahi banta, quantity usi mein jud jati hai
        old_q, old_c = num(ex["qty"]), num(ex["cost"])
        new_c = round((old_q * old_c + net_ * cost) / (old_q + net_), 4) if (old_q + net_) > 0 and cost > 0 and old_q > 0 else (cost or old_c)
        x("UPDATE batches SET qty=qty+?, cost=?, price=CASE WHEN ?>0 THEN ? ELSE price END, hidden=0, "
          "mrp=CASE WHEN ?>0 THEN ? ELSE mrp END, pack=CASE WHEN ?<>'' THEN ? ELSE pack END, "
          "warranty=CASE WHEN ?<>'' THEN ? ELSE warranty END WHERE id=?",
          (net_, new_c, price, price, mrp, mrp, pack, pack, warranty, warranty, ex["id"]))
        bid = ex["id"]
    else:
        bid = x("INSERT INTO batches(medicine_id,batch_no,expiry,cost,price,qty,supplier_id,created,mrp,pack,warranty) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (mid, batch_no, exp, cost, price, net_, d.get("supplier_id"), now(), mrp, pack, warranty))
    # 5.9: batch ban / merge ho gaya; ab purane OPEN overflow rows is batch ki id ke saath katte hain (FIFO)
    if take_ > 0:
        cut_done, pend_left = unstock_cut_fifo(mid, qty, bid, u["username"])
    else:
        cut_done, pend_left = 0.0, unstock_pending(mid)
    x("INSERT INTO purchases(ts,supplier_id,invoice_no,medicine_id,batch_id,qty,cost,user,disc_pct) VALUES(?,?,?,?,?,?,?,?,?)",
      (now(), d.get("supplier_id"), d.get("invoice_no", ""), mid, bid, net_, cost, u["username"], disc))
    audit(u["username"], "stock_in", "%s batch %s qty %g cost %g%s" % (med["name"], batch_no, net_, cost,
                                                                     (" (unstock kata %g)" % cut_done) if cut_done else ""))
    return {"batch_id": bid, "unstock_cut_done": cut_done, "unstock_pending_left": pend_left}


def stock_recover(u, d):
    """Vasooli / wapsi: stock ka kuch hissa wapas (expiry, damage, supplier ne liya) aur rakam wasool. Supplier zaroori nahi."""
    need(u, "stock")
    guard()
    b = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?", (d.get("batch_id"),), one=True)
    if not b:
        raise ApiError(404, "Batch nahi mila")
    qty, amt = num(d.get("qty")), num(d.get("amount"))
    if qty <= 0:
        raise ApiError(400, "Wapsi ki quantity likhein")
    if qty > num(b["qty"]) + 1e-9:
        raise ApiError(400, "Is batch mein sirf %g hain" % num(b["qty"]))
    if amt < 0:
        raise ApiError(400, "Vasooli ki rakam galat hai")
    note = str(d.get("note") or "").strip()
    if not note:
        raise ApiError(400, "Wajah likhna zaroori hai (expiry, damage, supplier ne wapas liya...)")
    sup = d.get("supplier_id") or None
    if sup and not q("SELECT 1 FROM suppliers WHERE id=?", (sup,), one=True):
        raise ApiError(400, "Supplier nahi mila")
    x("UPDATE batches SET qty=qty-? WHERE id=?", (qty, b["id"]))
    rid = x("INSERT INTO stock_recoveries(ts,batch_id,medicine_id,supplier_id,qty,cost,amount,note,user) VALUES(?,?,?,?,?,?,?,?,?)",
            (now(), b["id"], b["medicine_id"], sup, qty, num(b["cost"]), amt, note, u["username"]))
    audit(u["username"], "stock_recover", "%s batch %s qty %g vasooli %g: %s" % (b["name"], b["batch_no"], qty, amt, note))
    return {"id": rid, "left": round(num(b["qty"]) - qty, 4)}


def stock_recoveries_list(u):
    need(u, "stock")
    return q("""SELECT r.*, m.name AS medicine, b.batch_no, s.name AS supplier
                FROM stock_recoveries r LEFT JOIN medicines m ON m.id=r.medicine_id
                LEFT JOIN batches b ON b.id=r.batch_id LEFT JOIN suppliers s ON s.id=r.supplier_id
                ORDER BY r.id DESC LIMIT 300""")


def adjust(u, d):
    need(u, "stock")
    guard()
    b = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?",
          (d.get("batch_id"),), one=True)
    if not b:
        raise ApiError(404, "Batch nahi mila")
    new = num(d.get("new_qty"), -1)
    if new < 0:
        raise ApiError(400, "Nayi quantity galat hai")
    reason = (d.get("reason") or "").strip()
    if not reason:
        raise ApiError(400, "Wajah likhna zaroori hai (damage, ginti, wapsi...)")
    x("UPDATE batches SET qty=? WHERE id=?", (new, b["id"]))
    audit(u["username"], "stock_adjust", "%s batch %s: %g -> %g (%s)" % (b["name"], b["batch_no"], b["qty"], new, reason))


EXP_CATS = ["Zakat", "Sadaqah / Donation", "FBR Tax / Income tax", "Car - Petrol/Fuel", "Car - Maintenance", "Bike - Petrol/Fuel",
            "Bike - Maintenance", "Store Maintenance / Marammat", "Rent", "Bijli / Gas / Pani bill", "Salary", "Other"]


def exp_cats():
    return EXP_CATS + [r["name"] for r in q("SELECT name FROM expense_cats ORDER BY name") if r["name"] not in EXP_CATS]


def expense_report(qs):
    f = qs.get("from", [today()[:8] + "01"])[0]
    t = qs.get("to", [today()])[0]
    cat = (qs.get("cat", [""])[0] or "").strip()
    w, a = "day BETWEEN ? AND ?", [f, t]
    if cat:
        w += " AND category=?"
        a.append(cat)
    rows = q("SELECT id,day,category,amount,vehicle,payee,ref_no,note,user,ts,(photo<>'' AND photo IS NOT NULL) has_photo FROM expenses WHERE " + w + " ORDER BY day DESC, id DESC", tuple(a))
    by = q("SELECT category, COUNT(*) n, SUM(amount) total FROM expenses WHERE day BETWEEN ? AND ? GROUP BY category ORDER BY total DESC", (f, t))
    tot = sum(r["total"] or 0 for r in by)
    sm = report_summary({"from": [f], "to": [t]})["totals"]
    return {"from": f, "to": t, "rows": rows, "by": by, "total": tot, "sales": sm["sales"], "net_profit": sm["net_profit"],
            "after_expenses": (sm["net_profit"] or 0) - tot, "cats": exp_cats()}


def exceptions_report(qs):
    """Cancelled bills, rejected (refused) medicines aur due (udhaar) bills: din, doctor aur bill ke hisaab se."""
    f = qs.get("from", [today()[:8] + "01"])[0]
    t = qs.get("to", [today()])[0]
    canc = q("SELECT bill_no, substr(ts,1,10) day, ts, doctor_name, patient, total, note FROM bills "
             "WHERE status='CANCELLED' AND date(ts) BETWEEN ? AND ? ORDER BY ts DESC LIMIT 500", (f, t))
    rej = q("SELECT b.bill_no, substr(b.ts,1,10) day, b.doctor_name, b.patient, i.name, i.qty, i.price, "
            "COALESCE(i.refused_reason,'') reason FROM bill_items i JOIN bills b ON b.id=i.bill_id "
            "WHERE COALESCE(i.refused,0)=1 AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts) BETWEEN ? AND ? "
            "ORDER BY b.ts DESC LIMIT 500", (f, t))
    due = q("SELECT bill_no, substr(ts,1,10) day, ts, doctor_name, patient, total, paid, (total-paid-COALESCE(waived,0)) due FROM bills "
            "WHERE status NOT IN ('CANCELLED','TEST') AND total-paid-COALESCE(waived,0)>0.009 AND date(ts) BETWEEN ? AND ? ORDER BY ts DESC LIMIT 500", (f, t))
    def by_day(rows, amt):
        d = {}
        for r in rows:
            x = d.setdefault(r["day"], {"day": r["day"], "count": 0, "value": 0.0})
            x["count"] += 1
            x["value"] = round(x["value"] + float(amt(r) or 0), 2)
        return sorted(d.values(), key=lambda z: z["day"], reverse=True)
    def by_doc(rows, amt):
        d = {}
        for r in rows:
            k = r["doctor_name"] or "(bina doctor)"
            x = d.setdefault(k, {"doctor": k, "count": 0, "value": 0.0})
            x["count"] += 1
            x["value"] = round(x["value"] + float(amt(r) or 0), 2)
        return sorted(d.values(), key=lambda z: z["value"], reverse=True)
    rej_val = lambda r: float(r["qty"] or 0) * float(r["price"] or 0)
    canc_items = q("SELECT i.name, i.qty, i.price FROM bill_items i JOIN bills b ON b.id=i.bill_id "
                   "WHERE b.status='CANCELLED' AND date(b.ts) BETWEEN ? AND ? AND COALESCE(i.refused,0)=0", (f, t))
    def by_med(rows, qty, val):
        d = {}
        for r in rows:
            x = d.setdefault(r["name"], {"medicine": r["name"], "qty": 0, "value": 0.0})
            x["qty"] += float(qty(r) or 0)
            x["value"] = round(x["value"] + float(val(r) or 0), 2)
        return sorted(d.values(), key=lambda z: z["value"], reverse=True)
    return {
        "from": f, "to": t,
        "cancelled": {"rows": [dict(r) for r in canc], "by_day": by_day(canc, lambda r: r["total"]),
                      "by_med": by_med(canc_items, lambda r: r["qty"], lambda r: float(r["qty"] or 0) * float(r["price"] or 0)),
                      "by_doctor": by_doc(canc, lambda r: r["total"]), "total": round(sum(r["total"] or 0 for r in canc), 2)},
        "rejected": {"rows": [dict(r) for r in rej], "by_day": by_day(rej, rej_val),
                     "by_med": by_med(rej, lambda r: r["qty"], rej_val),
                     "by_doctor": by_doc(rej, rej_val), "total": round(sum(rej_val(r) for r in rej), 2)},
        "due": {"rows": [dict(r) for r in due], "by_day": by_day(due, lambda r: r["due"]),
                "by_doctor": by_doc(due, lambda r: r["due"]), "total": round(sum(r["due"] or 0 for r in due), 2)},
    }


def report_summary(qs):
    f = qs.get("from", [today()])[0]
    t = qs.get("to", [today()])[0]
    cond = "status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ?"
    tot = q("SELECT COUNT(*) bills, COALESCE(SUM(subtotal),0) subtotal, COALESCE(SUM(discount_amt),0) discount, "
            "COALESCE(SUM(total),0) sales, COALESCE(SUM(cost),0) cost, COALESCE(SUM(doctor_share),0) doctor_share, "
            "COALESCE(SUM(profit_after_discount),0) profit, COALESCE(SUM(net_profit),0) net_profit, "
            "COALESCE(SUM(total-paid-COALESCE(waived,0)),0) due FROM bills WHERE " + cond, (f, t), one=True)
    tot["expenses"] = (q("SELECT COALESCE(SUM(amount),0) a FROM expenses WHERE day BETWEEN ? AND ?", (f, t), one=True) or {"a": 0})["a"]
    tot["after_expenses"] = round((tot["net_profit"] or 0) - tot["expenses"], 2)
    # Sales tax (FBR): bills ka tax; net sale = sale - tax. "Tax paid" entries alag table mein: profit ya kharch par asar nahi
    tot["tax"] = round((q("SELECT COALESCE(SUM(tax),0) a FROM bills WHERE " + cond, (f, t), one=True) or {"a": 0})["a"] or 0, 2)
    rets_all = return_rows(f, t)                      # item wapsi: wapsi ka tax tax se ghatata hai (credit)
    tot["return_amt"] = round(sum(r_["amount"] for r_ in rets_all), 2)
    tot["return_tax"] = round(sum(r_["tax"] for r_ in rets_all), 2)
    tot["tax_net"] = round(tot["tax"] - tot["return_tax"], 2)
    tot["net_sales"] = round((tot["sales"] or 0) - tot["tax"] - (tot["return_amt"] - tot["return_tax"]), 2)
    tp = q("SELECT id, day, amount, challan, note, user FROM tax_payments WHERE day BETWEEN ? AND ? ORDER BY day DESC, id DESC", (f, t))
    tot["tax_paid"] = round(sum(r["amount"] or 0 for r in tp), 2)
    tot["tax_balance"] = round(tot["tax_net"] - tot["tax_paid"], 2)
    all_tax = (q("SELECT COALESCE(SUM(tax),0) a FROM bills WHERE status NOT IN ('CANCELLED','TEST')", one=True) or {"a": 0})["a"] or 0
    all_paid = (q("SELECT COALESCE(SUM(amount),0) a FROM tax_payments", one=True) or {"a": 0})["a"] or 0
    all_ret = (q("SELECT COALESCE(SUM(ROUND(r.amount*COALESCE(b.tax,0)/b.total,2)),0) a FROM bill_returns r "
                 "JOIN bills b ON b.id=r.bill_id WHERE COALESCE(b.total,0)>0", one=True) or {"a": 0})["a"] or 0
    tot["tax_all_balance"] = round(all_tax - all_ret - all_paid, 2)
    # Mahine-wise sales tax: bills ka tax, us mahine mein jama kiya (Tax paid entries), aur baqi
    tmon = {}

    def _tm(k):
        return tmon.setdefault(k, {"month": k, "bills": 0, "tax": 0.0, "returned": 0.0, "paid": 0.0})
    for r_ in q("SELECT substr(ts,1,7) m, COUNT(*) bills, COALESCE(SUM(tax),0) tax FROM bills WHERE " + cond + " GROUP BY m", (f, t)):
        _tm(r_["m"]).update(bills=r_["bills"], tax=round(r_["tax"] or 0, 2))
    for r_ in q("SELECT substr(day,1,7) m, COALESCE(SUM(amount),0) a FROM tax_payments WHERE day BETWEEN ? AND ? GROUP BY m", (f, t)):
        _tm(r_["m"])["paid"] = round(r_["a"] or 0, 2)
    for r_ in q("SELECT substr(r.ts,1,7) m, COALESCE(SUM(ROUND(r.amount*COALESCE(b.tax,0)/b.total,2)),0) rt FROM bill_returns r "
                "JOIN bills b ON b.id=r.bill_id WHERE date(r.ts) BETWEEN ? AND ? AND COALESCE(b.total,0)>0 GROUP BY m", (f, t)):
        _tm(r_["m"])["returned"] = round(r_["rt"] or 0, 2)
    tax_months = []
    for k_ in sorted(tmon):
        v_ = tmon[k_]
        v_["balance"] = round(v_["tax"] - v_["returned"] - v_["paid"], 2)
        tax_months.append(v_)
    days = q("SELECT date(ts) day, COUNT(*) bills, SUM(total) sales, SUM(net_profit) net_profit FROM bills WHERE " +
             cond + " GROUP BY date(ts) ORDER BY day", (f, t))
    top = q("SELECT i.name, SUM(i.qty) qty, SUM(i.qty*i.price) amount FROM bill_items i JOIN bills b ON b.id=i.bill_id "
            "WHERE b.status NOT IN ('CANCELLED','TEST') AND date(b.ts) BETWEEN ? AND ? GROUP BY i.name ORDER BY qty DESC LIMIT 15", (f, t))
    meth = q("SELECT COALESCE(NULLIF(pay_method,''),'cash') m, COUNT(*) bills, COALESCE(SUM(paid),0) received FROM bills WHERE " + cond +
             " GROUP BY m ORDER BY received DESC", (f, t))
    for r in meth:
        r["label"] = PAY_METHODS.get(r["m"], r["m"])
    hq = {r["h"]: r for r in q("SELECT CAST(strftime('%H', ts) AS INTEGER) h, COUNT(*) bills, COALESCE(SUM(total),0) sales FROM bills WHERE " +
                               cond + " GROUP BY h", (f, t))}
    hours = [{"h": h, "bills": (hq.get(h) or {}).get("bills", 0), "sales": (hq.get(h) or {}).get("sales", 0)} for h in range(24)]
    WD = ["Itwar", "Peer", "Mangal", "Budh", "Jumerat", "Jumma", "Hafta"]
    wq = {int(r["w"]): r for r in q("SELECT CAST(strftime('%w', ts) AS INTEGER) w, COUNT(*) bills, COALESCE(SUM(total),0) sales FROM bills WHERE " +
                                    cond + " GROUP BY w", (f, t))}
    # Hafta: Peer se shuru (Pakistani order), Itwar aakhir mein
    weekdays = [{"label": WD[(d) % 7], "bills": (wq.get(d) or {}).get("bills", 0), "sales": (wq.get(d) or {}).get("sales", 0)}
                for d in [1, 2, 3, 4, 5, 6, 0]]
    mq = {int(r["d"]): r for r in q("SELECT CAST(strftime('%d', ts) AS INTEGER) d, COUNT(*) bills, COALESCE(SUM(total),0) sales FROM bills WHERE " +
                                    cond + " GROUP BY d", (f, t))}
    monthdays = [{"day": d, "bills": (mq.get(d) or {}).get("bills", 0), "sales": (mq.get(d) or {}).get("sales", 0)} for d in range(1, 32)]
    # Doctor-wise: har doctor ki din (hafte) ke hisaab se sale, aur discount %
    dd = q("SELECT COALESCE(NULLIF(doctor_name,''),'(bina doctor)') dn, CAST(strftime('%w', ts) AS INTEGER) w, "
           "COALESCE(SUM(total),0) sales, COALESCE(SUM(discount_amt),0) disc, COALESCE(SUM(subtotal),0) sub, COUNT(*) bills "
           "FROM bills WHERE " + cond + " GROUP BY dn, w ORDER BY dn", (f, t))
    docs = {}
    for r_ in dd:
        d_ = docs.setdefault(r_["dn"], {"name": r_["dn"], "days": {}, "sales": 0, "disc": 0, "sub": 0, "bills": 0})
        d_["days"][int(r_["w"])] = round(r_["sales"] or 0, 2)
        d_["sales"] += r_["sales"] or 0; d_["disc"] += r_["disc"] or 0; d_["sub"] += r_["sub"] or 0; d_["bills"] += r_["bills"] or 0
    doctor_days = []
    for d_ in sorted(docs.values(), key=lambda x: x["name"].lower()):
        doctor_days.append({"name": d_["name"], "bills": d_["bills"],
                            "days": [d_["days"].get(w, 0) for w in [1, 2, 3, 4, 5, 6, 0]],
                            "sales": round(d_["sales"], 2), "disc_pct": round(d_["disc"] / d_["sub"] * 100, 1) if d_["sub"] else 0})
    return {"from": f, "to": t, "totals": tot, "days": days, "top": top, "by_method": meth, "hours": hours,
            "weekdays": weekdays, "monthdays": monthdays, "doctor_days": doctor_days, "tax_payments": tp,
            "tax_months": tax_months}


def return_rows(f, t, user=None):
    """Item wapsi (bill_return) ki list: dawai, batch, qty, raqam, wapsi ka tax, refund ka tareeqa, kis operator ne li.
    Wapsi ka tax = raqam x bill ka tax / bill ka total (bill ka total wapsi par nahi badalta)."""
    sql_ = ("SELECT r.ts, r.bill_id, b.bill_no, COALESCE(it.name,'') name, COALESCE(it.batch_no,'') batch, r.qty, r.amount, "
            "COALESCE(r.refund_method,'cash') refund, COALESCE(r.reason,'') reason, COALESCE(r.user,'') user, "
            "CASE WHEN COALESCE(b.total,0)>0 THEN ROUND(r.amount*COALESCE(b.tax,0)/b.total,2) ELSE 0 END tax "
            "FROM bill_returns r JOIN bills b ON b.id=r.bill_id LEFT JOIN bill_items it ON it.id=r.bill_item_id "
            "WHERE date(r.ts) BETWEEN ? AND ?")
    args = [f, t]
    if user is not None:
        sql_ += " AND r.user=?"
        args.append(user)
    rows = q(sql_ + " ORDER BY r.id", tuple(args))
    for r_ in rows:
        r_["amount"] = round(r_["amount"] or 0, 2)
        r_["tax"] = round(r_["tax"] or 0, 2)
    return rows


def operator_report(qs):
    """Har operator (jis ne bill banaya) ka alag hisaab: sale, tax, cash, baqi, cancel aur wapsi, sab usi ke naam par."""
    f = qs.get("from", [today()])[0]
    t = qs.get("to", [today()])[0]
    cond = "status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ?"
    ops = {}

    def op(name):
        name = (name or "").strip() or "(naam nahi)"
        return ops.setdefault(name, {"user": name, "bills": 0, "subtotal": 0.0, "discount": 0.0, "sales": 0.0, "tax": 0.0,
                                     "paid": 0.0, "cash": 0.0, "due": 0.0, "cancelled": 0, "cancel_amt": 0.0,
                                     "returns": 0, "return_amt": 0.0, "cash_return": 0.0, "return_tax": 0.0})
    for r_ in q("SELECT user_name u, COUNT(*) n, COALESCE(SUM(subtotal),0) sub, COALESCE(SUM(discount_amt),0) disc, "
                "COALESCE(SUM(total),0) sales, COALESCE(SUM(tax),0) tax, COALESCE(SUM(paid),0) paid, "
                "COALESCE(SUM(CASE WHEN COALESCE(NULLIF(pay_method,''),'cash')='cash' THEN paid ELSE 0 END),0) cash, "
                "COALESCE(SUM(total-paid-COALESCE(waived,0)),0) due FROM bills WHERE " + cond + " GROUP BY u", (f, t)):
        op(r_["u"]).update(bills=r_["n"], subtotal=round(r_["sub"], 2), discount=round(r_["disc"], 2),
                           sales=round(r_["sales"], 2), tax=round(r_["tax"], 2), paid=round(r_["paid"], 2),
                           cash=round(r_["cash"], 2), due=round(r_["due"], 2))
    for r_ in q("SELECT user_name u, COUNT(*) n, COALESCE(SUM(total),0) amt FROM bills WHERE status='CANCELLED' "
                "AND date(ts) BETWEEN ? AND ? GROUP BY u", (f, t)):
        op(r_["u"]).update(cancelled=r_["n"], cancel_amt=round(r_["amt"], 2))
    rets = return_rows(f, t)
    for r_ in rets:
        o_ = op(r_["user"])
        o_["returns"] += 1
        o_["return_amt"] = round(o_["return_amt"] + r_["amount"], 2)
        o_["return_tax"] = round(o_["return_tax"] + r_["tax"], 2)
        if r_["refund"] != "card":
            o_["cash_return"] = round(o_["cash_return"] + r_["amount"], 2)
    rows = sorted(ops.values(), key=lambda o: o["user"].lower())
    for o in rows:
        o["cash_net"] = round(o["cash"] - o["cash_return"], 2)
        o["net_sales"] = round(o["sales"] - o["return_amt"], 2)
        o["net_tax"] = round(o["tax"] - o["return_tax"], 2)
    keys = ("bills", "subtotal", "discount", "sales", "tax", "paid", "cash", "due", "cancelled", "cancel_amt",
            "returns", "return_amt", "return_tax", "cash_return", "cash_net", "net_sales", "net_tax")
    totals = {k: round(sum(o[k] for o in rows), 2) for k in keys}
    return {"from": f, "to": t, "operators": rows, "totals": totals, "returns": rets}


def operator_print_html(user, qs, S):
    """Ek operator ki alag report (A4 par chhapne ke liye): summary, bills, wapsi, cancel, aur dastakhat ki jagah."""
    rep = operator_report(qs)
    f, t = rep["from"], rep["to"]
    o = next((x for x in rep["operators"] if x["user"] == user), None) or \
        {"user": user, "bills": 0, "subtotal": 0, "discount": 0, "sales": 0, "tax": 0, "paid": 0, "cash": 0, "due": 0,
         "cancelled": 0, "cancel_amt": 0, "returns": 0, "return_amt": 0, "return_tax": 0, "cash_return": 0,
         "cash_net": 0, "net_sales": 0, "net_tax": 0}
    bills = q("SELECT bill_no, ts, COALESCE(patient,'') patient, total, tax, paid, COALESCE(waived,0) waived, status, "
              "COALESCE(NULLIF(pay_method,''),'cash') pm FROM bills WHERE user_name=? AND date(ts) BETWEEN ? AND ? "
              "AND status<>'TEST' ORDER BY id", (user, f, t))
    rets = return_rows(f, t, user)
    bill_html = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td>"
        "<td class=n>%s</td><td>%s</td><td>%s</td></tr>"
        % (escape(b["bill_no"] or ""), escape((b["ts"] or "")[:16]), escape(b["patient"]), money(b["total"]),
           money(b["tax"]), money(b["paid"]), money((b["total"] or 0) - (b["paid"] or 0) - (b["waived"] or 0)),
           escape(PAY_METHODS.get(b["pm"], b["pm"])), escape(b["status"] or ""))
        for b in bills) or "<tr><td colspan=9>Is muddat mein koi bill nahi</td></tr>"
    ret_html = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td class=n>%g</td><td class=n>%s</td><td class=n>%s</td><td>%s</td><td>%s</td></tr>"
        % (escape((r_["ts"] or "")[:16]), escape(r_["bill_no"] or ""), escape(r_["name"]), r_["qty"] or 0,
           money(r_["amount"]), money(r_["tax"]), escape("Card" if r_["refund"] == "card" else "Cash"),
           escape(r_["reason"]))
        for r_ in rets) or "<tr><td colspan=8>Is muddat mein koi wapsi nahi</td></tr>"
    cards = [("Bills (cancel ke baghair)", o["bills"]), ("Sale", money(o["sales"])), ("Discount", money(o["discount"])),
             ("Tax (FBR)", money(o["tax"])), ("Bill ke waqt mila", money(o["paid"])), ("Cash mein mila", money(o["cash"])),
             ("Cash wapsi", money(o["cash_return"])), ("Cash net (drawer)", money(o["cash_net"])),
             ("Baqi (udhaar)", money(o["due"])), ("Cancel", "%s (%s)" % (o["cancelled"], money(o["cancel_amt"]))),
             ("Wapsi (return)", "%s (%s)" % (o["returns"], money(o["return_amt"]))),
             ("Wapsi ka tax (credit)", money(o["return_tax"])), ("Net tax (wapsi ke baad)", money(o["net_tax"])),
             ("Net sale (wapsi ke baad)", money(o["net_sales"]))]
    cards_html = "".join("<div><small>%s</small><b>%s</b></div>" % (escape(a), escape(str(b_))) for a, b_ in cards)
    css = ("@page{size:A4;margin:12mm}body{font-family:Arial,Helvetica,sans-serif;color:#111;font-size:12px;margin:0}"
           "h2{margin:0 0 2px;font-size:17px}.sub{color:#444;margin-bottom:8px}"
           ".cards{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}.cards div{border:1px solid #bbb;padding:5px 8px;min-width:140px}"
           ".cards small{display:block;color:#555}.cards b{font-size:13px}"
           "table{width:100%;border-collapse:collapse;margin-top:6px}th,td{border:1px solid #bbb;padding:3px 5px;text-align:left}"
           "th{background:#f0f0f0}td.n{text-align:right}h3{font-size:13px;margin:12px 0 2px}"
           ".note{color:#444;font-size:11px;margin-top:8px}.sig{display:flex;justify-content:space-between;margin-top:36px}"
           ".sig div{border-top:1px solid #333;width:40%;padding-top:3px;text-align:center}")
    return ("<!doctype html><meta charset=utf-8><title>Operator report</title><style>%s</style>"
            "<body onload='window.print()'><h2>%s</h2>"
            "<div class=sub>Operator ki report: <b>%s</b> &middot; Muddat: %s se %s &middot; Chhapi: %s</div>"
            "<div class=cards>%s</div>"
            "<h3>Bills</h3><table><tr><th>Bill</th><th>Waqt</th><th>Mareez</th><th class=n>Total</th><th class=n>Tax</th>"
            "<th class=n>Mila</th><th class=n>Baqi</th><th>Tareeqa</th><th>Status</th></tr>%s</table>"
            "<h3>Item wapsi (returns)</h3><table><tr><th>Waqt</th><th>Bill</th><th>Dawai</th><th class=n>Qty</th>"
            "<th class=n>Raqam</th><th class=n>Tax</th><th>Tareeqa</th><th>Wajah</th></tr>%s</table>"
            "<div class=note>Sale mein cancel shamil nahi. Wapsi alag dikhai gayi hai. Tax sirf us waqt hota hai jab FBR "
            "invoicing on ho. Bills us operator ke naam par jisne bill banaya; wapsi us operator ke naam par jisne wapsi ki (cash us ne diya).</div>"
            "<div class=sig><div>Operator ke dastakhat</div><div>Supervisor / malik ke dastakhat</div></div></body>") % (
        css, escape(S.get("hospital_name", "") or "Medical Store"), escape(user), f, t, now(), cards_html, bill_html, ret_html)


def patient_medicines_report(qs):
    """Dawai list: admitted (hospital ki trolley lines, ml_lines) aur OPD (MR number wale bills; admission wale bills
    is mein nahi, kyunki wo hospital ledger mein hain). Sirf padhta hai; kuch nahi badalta."""
    f = (qs.get("from", [today()])[0] or today())[:10]
    t = (qs.get("to", [today()])[0] or today())[:10]
    mr = (qs.get("mr", [""])[0] or "").strip()[:30].lower()
    src = (qs.get("src", ["all"])[0] or "all").strip().lower()
    if src not in ("all", "ipd", "opd"):
        src = "all"
    rows = []
    if src in ("all", "ipd"):
        for r in q("SELECT mr, patient, admission_id, medicine, batch_no, qty, amount, given_at, status FROM ml_lines "
                   "WHERE date(given_at) BETWEEN ? AND ? ORDER BY given_at, external_ref", (f, t)):
            if mr and str(r["mr"] or "").strip().lower() != mr:
                continue
            rows.append({"src": "ipd", "date": str(r["given_at"] or "")[:10], "mr": str(r["mr"] or ""),
                         "patient": str(r["patient"] or ""), "medicine": str(r["medicine"] or ""),
                         "batch": str(r["batch_no"] or ""), "qty": round(float(r["qty"] or 0), 2),
                         "amount": round(float(r["amount"] or 0), 2), "ref": str(r["admission_id"] or ""),
                         "status": str(r["status"] or "")})
    if src in ("all", "opd"):
        sql = ("SELECT b.bill_no, b.ts, b.mr_no, b.patient, bi.name, bi.batch_no, bi.qty, bi.price, "
               "COALESCE((SELECT SUM(br.qty) FROM bill_returns br WHERE br.bill_item_id=bi.id),0) AS ret_qty "
               "FROM bill_items bi JOIN bills b ON b.id=bi.bill_id LEFT JOIN medicines m ON m.id=bi.medicine_id "
               "WHERE COALESCE(b.mr_no,'')<>'' AND COALESCE(b.admission_id,'')='' "
               "AND COALESCE(b.status,'') NOT IN ('CANCELLED','TEST') AND COALESCE(m.is_service,0)=0 "
               "AND date(b.ts) BETWEEN ? AND ? ORDER BY b.ts, b.id, bi.id")
        for r in q(sql, (f, t)):
            if mr and str(r["mr_no"] or "").strip().lower() != mr:
                continue
            net = round(float(r["qty"] or 0) - float(r["ret_qty"] or 0), 2)
            if net <= 0:
                continue
            rows.append({"src": "opd", "date": str(r["ts"] or "")[:10], "mr": str(r["mr_no"] or ""),
                         "patient": str(r["patient"] or ""), "medicine": str(r["name"] or ""),
                         "batch": str(r["batch_no"] or ""), "qty": net,
                         "amount": round(net * float(r["price"] or 0), 2), "ref": str(r["bill_no"] or ""),
                         "status": ""})
    totals = {"ipd": round(sum(x["amount"] for x in rows if x["src"] == "ipd"), 2),
              "opd": round(sum(x["amount"] for x in rows if x["src"] == "opd"), 2), "rows": len(rows)}
    return {"from": f, "to": t, "src": src, "mr": mr, "rows": rows[:5000], "totals": totals,
            "truncated": len(rows) > 5000}


def report_doctors(qs):
    f = qs.get("from", [today()])[0]
    t = qs.get("to", [today()])[0]
    rows = q("SELECT doctor_id, doctor_name, COUNT(*) bills, SUM(total) sales, SUM(discount_amt) discount, "
             "SUM(doctor_share) share FROM bills WHERE status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ? "
             "GROUP BY doctor_id ORDER BY sales DESC", (f, t))
    for r in rows:
        r["paid_out"] = (q("SELECT COALESCE(SUM(amount),0) a FROM doctor_payouts WHERE doctor_id=? AND date(ts) BETWEEN ? AND ?", (r["doctor_id"], f, t), one=True) or {"a": 0})["a"]
        r["balance"] = round((r["share"] or 0) - r["paid_out"], 2)
        r["medicines"] = q("SELECT i.name, SUM(i.qty) qty, SUM(i.qty*i.price) amount FROM bill_items i "
                           "JOIN bills b ON b.id=i.bill_id WHERE b.doctor_id=? AND b.status NOT IN ('CANCELLED','TEST') "
                           "AND date(b.ts) BETWEEN ? AND ? GROUP BY i.name ORDER BY qty DESC LIMIT 10",
                           (r["doctor_id"], f, t))
    return rows


def doctor_share_secs(f, t):
    """Doctor wise: pehle doctor ki saari bills, uska JAMA, phir agle doctor ki bills."""
    bills = q("SELECT COALESCE(doctor_id,0) did, COALESCE(NULLIF(doctor_name,''),'(bina doctor)') dn, bill_no, substr(ts,1,16) ts, "
              "COALESCE(patient,'') patient, total, discount_amt, doctor_share FROM bills "
              "WHERE status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ? ORDER BY dn, ts, id", (f, t))
    groups = {}
    for b in bills:
        groups.setdefault((b["did"], b["dn"]), []).append(b)
    detail, summ = [], []
    for (did, dn), items in sorted(groups.items(), key=lambda kv: kv[0][1].lower()):
        rr = lambda v: round(v or 0, 2)
        for b in items:
            detail.append([dn, b["bill_no"], b["ts"], b["patient"], rr(b["total"]), rr(b["discount_amt"]), rr(b["doctor_share"])])
        sale = sum(b["total"] or 0 for b in items); share = sum(b["doctor_share"] or 0 for b in items)
        paid = (q("SELECT COALESCE(SUM(amount),0) a FROM doctor_payouts WHERE doctor_id=? AND date(ts) BETWEEN ? AND ?", (did, f, t), one=True) or {"a": 0})["a"] if did else 0
        detail.append(["%s - JAMA" % dn, len(items), "", "", rr(sale), rr(sum(b["discount_amt"] or 0 for b in items)), rr(share)])
        detail.append(["", "", "", "", "", "", ""])
        summ.append([dn, len(items), rr(sale), rr(share), rr(paid), rr(share - paid)])
    summ.append(["JAMA", sum(r[1] for r in summ), rr(sum(r[2] for r in summ)), rr(sum(r[3] for r in summ)), rr(sum(r[4] for r in summ)), rr(sum(r[5] for r in summ))])
    return [("Doctor summary", ["Doctor", "Bills", "Sale (Rs)", "Doctor share (Rs)", "Ada kiya (Rs)", "Baqi share (Rs)"], summ),
            ("Doctor wise bills", ["Doctor", "Bill", "Time", "Patient", "Sale (Rs)", "Discount (Rs)", "Doctor share (Rs)"], detail)]


def alerts():
    low = q("SELECT m.id, m.name, m.min_stock, COALESCE(SUM(b.qty),0) qty FROM medicines m LEFT JOIN batches b "
            "ON b.medicine_id=m.id WHERE m.active=1 GROUP BY m.id HAVING qty <= m.min_stock AND m.min_stock>0 ORDER BY m.name")
    lim = (datetime.date.today() + datetime.timedelta(days=90)).strftime("%Y-%m-%d")
    exp = q("SELECT m.name, b.batch_no, b.expiry, b.qty FROM batches b JOIN medicines m ON m.id=b.medicine_id "
            "WHERE b.qty>0 AND b.expiry<=? ORDER BY b.expiry", (lim,))
    for e in exp:
        e["expired"] = e["expiry"] < today()
    return {"low_stock": low, "expiry": exp}


# ---------------------------------------------------------------- xlsx / pdf export (stdlib only)
def _xcol(i):
    r = ""
    i += 1
    while i:
        i, m = divmod(i - 1, 26)
        r = chr(65 + m) + r
    return r


def xlsx_bytes(sheets):
    """sheets: [(name, headers, rows)] -> .xlsx bytes"""
    from xml.sax.saxutils import escape as xe
    out = io.BytesIO()
    z = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED)
    n = len(sheets)
    z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' +
               "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(n)) + "</Types>")
    z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' +
               "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (xe(re.sub(r"[\\/*?:\[\]]", "", sh[0])[:30] or "Sheet"), i + 1, i + 1) for i, sh in enumerate(sheets)) + "</sheets></workbook>")
    z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
               "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1) for i in range(n)) + "</Relationships>")
    for i, (name, headers, rows) in enumerate(sheets):
        rx = []
        for ri, row in enumerate([headers] + list(rows)):
            cells = []
            for ci, v in enumerate(row):
                ref = "%s%d" % (_xcol(ci), ri + 1)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    cells.append('<c r="%s"><v>%s</v></c>' % (ref, repr(float(v)) if isinstance(v, float) else v))
                else:
                    cells.append('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, xe(str(v if v is not None else ""))))
            rx.append('<row r="%d">%s</row>' % (ri + 1, "".join(cells)))
        z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>' % "".join(rx))
    z.close()
    return out.getvalue()


def pdf_bytes(title, sections):
    """sections: [(heading, headers, rows)] or (heading, None, [text lines]) -> simple A4 PDF (Latin text)"""
    def esc_(t):
        t = str(t if t is not None else "").encode("latin-1", "replace").decode("latin-1")
        return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    W, H, M = 595, 842, 40
    pages, cur, y = [], [], H - M

    def newpage():
        nonlocal cur, y
        if cur:
            pages.append(cur)
        cur, y = [], H - M

    def line(txt, size=9, bold=False, x=M):
        nonlocal y
        if y < M + size:
            newpage()
        cur.append("BT /%s %d Tf %d %d Td (%s) Tj ET" % ("F2" if bold else "F1", size, x, y, esc_(txt)))
        y -= size + 4
    line(title, 15, True)
    line("Generated: %s" % now(), 8)
    y -= 6
    for head, headers, rows in sections:
        line(head, 11, True)
        if headers is None:
            for t in rows:
                for chunk in [t[i:i + 100] for i in range(0, max(len(t), 1), 100)]:
                    line(chunk)
            y -= 6
            continue
        ncol = len(headers)
        cw = (W - 2 * M) // max(ncol, 1)
        line("".join("") or "", 2)
        def put_row(vals, bold):
            nonlocal y
            if y < M + 10:
                newpage()
            for ci, v in enumerate(vals):
                txt = str(v if v is not None else "")
                if isinstance(v, float):
                    txt = "%.2f" % v
                mx = max(4, cw // 5)
                cur.append("BT /%s 8 Tf %d %d Td (%s) Tj ET" % ("F2" if bold else "F1", M + ci * cw, y, esc_(txt[:mx])))
            y -= 12
        put_row(headers, True)
        for r in rows:
            put_row(r, False)
        y -= 8
    if cur:
        pages.append(cur)
    objs = []
    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join("%d 0 R" % (5 + 2 * i) for i in range(len(pages)))
    objs.append("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)))
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    for i, pg in enumerate(pages):
        objs.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>" % (W, H, 6 + 2 * i))
        data = "\n".join(pg)
        objs.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(data.encode("latin-1")), data))
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (i + 1, o)).encode("latin-1")
    xr = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode()
    for o in offs:
        out += ("%010d 00000 n \n" % o).encode()
    out += ("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xr)).encode()
    return bytes(out)


def month_report_sections(u, qs):
    f = qs.get("from", [today()[:8] + "01"])[0]
    t = qs.get("to", [today()])[0]
    qq = {"from": [f], "to": [t]}
    prof = has(u, "see_profit")
    sm = report_summary(qq)
    docs = report_doctors(qq)
    tot = sm["totals"]
    secs = []
    srows = [["Period", "%s to %s" % (f, t)], ["Bills", tot["bills"]], ["Sales (Rs)", round(tot["sales"], 2)],
             ["Discount (Rs)", round(tot["discount"], 2)], ["Unpaid / due (Rs)", round(tot["due"], 2)]]
    if prof:
        srows += [["Doctor share (Rs)", round(tot["doctor_share"], 2)], ["Net profit (Rs)", round(tot["net_profit"], 2)]]
    secs.append(("Summary", ["Item", "Value"], srows))
    dh = ["Doctor", "Bills", "Sales (Rs)", "Discount (Rs)"] + (["Doctor share (Rs)"] if prof else [])
    secs.append(("Doctor-wise sales", dh, [[d["doctor_name"], d["bills"], round(d["sales"] or 0, 2), round(d["discount"] or 0, 2)] +
                                           ([round(d["share"] or 0, 2)] if prof else []) for d in docs]))
    secs.append(("Doctor-wise medicines (top 10 each)", ["Doctor", "Medicine", "Qty", "Amount (Rs)"],
                 [[d["doctor_name"], m["name"], m["qty"], round(m["amount"], 2)] for d in docs for m in d["medicines"]]))
    secs.append(("Day-wise sales", ["Date", "Bills", "Sales (Rs)"], [[d["day"], d["bills"], round(d["sales"] or 0, 2)] for d in sm["days"]]))
    secs.append(("Top medicines", ["Medicine", "Qty", "Amount (Rs)"], [[m["name"], m["qty"], round(m["amount"], 2)] for m in sm["top"]]))
    secs.append(("Payment methods", ["Method", "Bills", "Received (Rs)"], [[m["label"], m["bills"], round(m["received"], 2)] for m in sm["by_method"]]))
    return f, t, secs


def tax_filler_secs(f, t):
    """Sales tax return bharne ke liye (Excel, 2 sheets). Sheet 1: mahine wise hisaab (return ke figures, Tax paid, baqi).
    Sheet 2: bill wise list (backup). Patient ka naam is file mein nahi jata."""
    rr = lambda v: round(v or 0, 2)
    cond = "status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ?"
    bills = q("SELECT bill_no, date(ts) day, substr(ts,1,7) mon, total, COALESCE(tax,0) tax, status FROM bills WHERE " + cond + " ORDER BY ts, id", (f, t))
    rets = q("SELECT substr(r.ts,1,7) mon, COALESCE(SUM(r.amount),0) amt, COALESCE(SUM(ROUND(r.amount*COALESCE(b.tax,0)/b.total,2)),0) tx "
             "FROM bill_returns r JOIN bills b ON b.id=r.bill_id WHERE date(r.ts) BETWEEN ? AND ? AND COALESCE(b.total,0)>0 GROUP BY mon", (f, t))
    paid = q("SELECT substr(day,1,7) mon, COALESCE(SUM(amount),0) a FROM tax_payments WHERE day BETWEEN ? AND ? GROUP BY mon", (f, t))
    months = {}

    def row(k):
        return months.setdefault(k, {"bills": 0, "sale": 0.0, "tax": 0.0, "ret": 0.0, "rtax": 0.0, "paid": 0.0})
    for b in bills:
        x = row(b["mon"])
        x["bills"] += 1
        x["sale"] += (b["total"] or 0) - (b["tax"] or 0)
        x["tax"] += b["tax"] or 0
    for r_ in rets:
        x = row(r_["mon"])
        x["ret"] += r_["amt"] or 0
        x["rtax"] += r_["tx"] or 0
    for p_ in paid:
        row(p_["mon"])["paid"] += p_["a"] or 0
    body = []
    for k in sorted(months):
        x = months[k]
        net = x["tax"] - x["rtax"]
        body.append([k, x["bills"], rr(x["sale"]), rr(x["tax"]), rr(x["ret"]), rr(x["rtax"]), rr(net), rr(x["paid"]), rr(net - x["paid"])])
    if body:
        body.append(["JAMA"] + [rr(sum(r_[i] for r_ in body)) if i != 1 else sum(r_[1] for r_ in body) for i in range(1, 9)])
    head = ["Mahina", "Bills", "Sale tax ke baghair (Rs)", "Tax (Rs)", "Wapsi (Rs, tax samet)", "Wapsi ka tax credit (Rs)", "Net tax (Rs)", "Tax paid (Rs)", "Baqi (Rs)"]
    blist = [[b["day"], b["bill_no"], rr((b["total"] or 0) - (b["tax"] or 0)), rr(b["tax"]), rr(b["total"]), b["status"]] for b in bills]
    return [("1 Mahina wise hisaab", head, body),
            ("2 Bill wise", ["Tareekh", "Bill", "Sale tax ke baghair (Rs)", "Tax (Rs)", "Kul (Rs)", "Status"], blist)]


def export_file(fmt, name, title, secs):
    if fmt == "xlsx":
        return ("download", name + ".xlsx", xlsx_bytes([(h, hd, rows) if hd is not None else (h, ["Text"], [[x] for x in rows]) for h, hd, rows in secs]),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return ("download", name + ".pdf", pdf_bytes(title, secs), "application/pdf")


# ---------------------------------------------------------------- printing
def thermal_fields(st):
    try:
        f = json.loads(st.get("thermal_fields") or "{}")
    except ValueError:
        f = {}
    base = json.loads(DEFAULT_SETTINGS["thermal_fields"])
    base.update(f)
    return base


def thermal_bill_ov(b, ov):
    """A4 form ki values (mareez, MR, doctor) thermal bill par bhi: bill ki copy mein lagti hain."""
    ov = ov or {}
    nb = dict(b)
    if ov.get("pat"):
        nb["patient"] = ov["pat"]
    if ov.get("mr"):
        nb["mr_no"] = ov["mr"]
    if ov.get("dn"):
        nb["doctor_name"] = ov["dn"]
    return nb


def receipt_text(b, items, st, doc, ov=None):
    b = thermal_bill_ov(b, ov)
    f = thermal_fields(st)
    cols = int(num(st.get("printer_cols"), 32))
    line = "-" * cols
    out = []
    fb = fbr_enabled(st)
    c = lambda s: s[:cols].center(cols)
    if f["hospital"]:
        out.append(c(st["hospital_name"]))
    sub = " | ".join(x for x in ((st.get("address") if f["address"] else ""), (st.get("timing") if f["timing"] else ""),
                                 ("Tel: " + st["phone"]) if f["phone"] and st.get("phone") else "") if x)
    for k in range(0, len(sub), cols):
        out.append(c(sub[k:k + cols]))
    out.append(line)
    l1 = []
    if f["billno"]:
        l1.append("Bill #" + b["bill_no"])
    if f["datetime"]:
        l1.append(fmt_time(b["ts"]))
    if f["operator"]:
        l1.append("By:" + b["user_name"])
    l2 = []
    if f["doctor"] and (b["doctor_id"] != 1 or (ov or {}).get("dn")):
        l2.append("Dr:" + b["doctor_name"])
    if f["doctor_mobile"] and doc and doc.get("mobile"):
        l2.append("Tel:" + doc["mobile"])
    if b["mr_no"]:          # MR aur mareez ka naam: likha ho to hamesha chhapega
        l2.append("MR:" + b["mr_no"])
    if b["patient"]:
        l2.append("Pt:" + b["patient"])
    for ls in (l1, l2):
        txt = " ".join(ls)
        for k in range(0, len(txt), cols):
            out.append(txt[k:k + cols])
    out.append(line)
    for i in items:
        qt, rate, amt = item_disp(i)
        right = "%.2f" % amt
        out.append(i["name"][:cols])
        left = "%s x %g" % (qt, round(rate, 2))
        out.append(left[:cols - len(right) - 1].ljust(cols - len(right)) + right)
    out.append(line)
    row = lambda l, r: l.ljust(cols - len(r)) + r
    if f["discount"] and b["discount_amt"]:
        out.append(row("Discount", "-%.2f" % b["discount_amt"]))
    if b.get("tax"):
        out.append(row("Tax", "%.2f" % b["tax"]))
    if f["total"]:
        out.append(row("TOTAL", "%.2f" % b["total"]))
    if f["paid"]:
        pm = ""
        if st.get("pay_modes") == "1":
            pm = PAY_METHODS.get(b.get("pay_method") or "cash", "Cash") + ((" #" + b["pay_ref"]) if b.get("pay_ref") else "") + " "
        out.append(row(pm + "Paid", "%.2f" % b["paid"]))
        if (b.get("change_amt") or 0) > 0 and b.get("given") is not None:
            out.append(row("Diya", "%.2f" % b["given"]))
            out.append(row("Wapsi", "%.2f" % b["change_amt"]))
        if b["status"] == "DUE":
            out.append(row("Baqi", "%.2f" % (b["total"] - b["paid"])))
    out.append(c("*** %s ***" % {"PAID": "PAID", "DUE": "UNPAID", "CANCELLED": "CANCELLED"}.get(b["status"], b["status"])))
    if b.get("pos_no"):
        out.append(c(("POS No: " if fb else "Invoice No: ") + b["pos_no"]))
    if fb and b.get("fbr_invoice_no"):
        out.append(line)
        out.append(c("FBR Invoice No:"))
        out.append(c(b["fbr_invoice_no"]))
        out.append("\x01QR" + b["fbr_invoice_no"] + "\x01")
    elif fb and b.get("fbr_status") in ("pending", "failed", "sending", "check"):
        out.append(c("FBR number baad mein"))
    if str(st.get("print_status_qr", "0")) == "1":
        out.append("\x01QR" + status_text(b) + "\x01")
    if f["footer"]:
        out.append(line)
        out.append(c(st["footer"]))
    vn, vp = vendor_brand()
    if vn:
        out.append(c(vn + ((" " + vp) if vp else "")))
    return "\n".join(out)


def _escpos_qr(txt):
    d = txt.encode("ascii", "replace")
    n = len(d) + 3
    return (b"\x1ba\x01\x1d(k\x04\x00\x31\x41\x32\x00" + b"\x1d(k\x03\x00\x31\x43\x05" + b"\x1d(k\x03\x00\x31\x45\x31"
            + b"\x1d(k" + bytes([n & 255, n >> 8]) + b"\x31\x50\x30" + d + b"\x1d(k\x03\x00\x31\x51\x30\x1ba\x00\n")


def raw_print(ip, text):
    parts = re.split("\x01QR(.*?)\x01", text)
    data = b"\x1b@"
    for i, part in enumerate(parts):
        data += _escpos_qr(part) if i % 2 else part.encode("cp437", "replace")
    data += b"\n\n\x1dV\x42\x03"   # short feed, then partial cut: less blank paper
    with socket.create_connection((ip, 9100), timeout=5) as s:
        s.sendall(data)


def scan_printers():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        mine = s.getsockname()[0]
        s.close()
    except OSError:
        mine = "192.168.1.1"
    pre = ".".join(mine.split(".")[:3])
    found, lk = [], threading.Lock()

    def probe(i):
        ip = "%s.%d" % (pre, i)
        try:
            with socket.create_connection((ip, 9100), timeout=0.4):
                with lk:
                    found.append(ip)
        except OSError:
            pass
    ths = [threading.Thread(target=probe, args=(i,)) for i in range(1, 255)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return {"network": pre + ".x", "printers": sorted(found)}


def money(v):
    return "%.2f" % v


def vmark(bid):
    try:
        CONN.execute("INSERT OR REPLACE INTO vpush(bill_id,tries) VALUES(?,0)", (bid,))
        CONN.commit()
    except Exception:
        pass


def vstore_key():
    k = _get_raw("vstore_key")
    if not k:
        k = secrets.token_hex(12)
        _put_raw("vstore_key", k)
    return k


def verify_online():
    return bool(reg_url()) and settings().get("verify_online") != "0"


def vpush_run():
    """Send pending bills (code, number, total, paid/unpaid) to the owner's Google Apps Script so anyone can verify a bill online."""
    if not verify_online():
        return
    st = lic_status()
    name = (settings().get("hospital_name") or "")[:60]
    for r in q("SELECT bill_id FROM vpush ORDER BY bill_id LIMIT 30"):
        b = q("SELECT * FROM bills WHERE id=?", (r["bill_id"],), one=True)
        if not b:
            x("DELETE FROM vpush WHERE bill_id=?", (r["bill_id"],))
            continue
        try:
            res = reg_call({"action": "billput", "machine": st["machine_id"], "key": vstore_key(), "hospital": name,
                            "code": verify_code(b), "bill": b["bill_no"], "total": "%.2f" % b["total"],
                            "paid": "%.2f" % (b["paid"] or 0), "status": b["status"], "ts": b["ts"][:16],
                            "inv": ((q("SELECT pos_no FROM pos_log WHERE bill_id=?", (b["id"],), one=True) or {}).get("pos_no") or "")})
        except Exception:
            return  # offline: try again later
        if res.get("ok"):
            x("DELETE FROM vpush WHERE bill_id=?", (r["bill_id"],))
        else:
            x("UPDATE vpush SET tries=tries+1 WHERE bill_id=?", (r["bill_id"],))
            if res.get("why") == "key":
                return


def vpush_loop():
    time.sleep(45)
    while True:
        try:
            with LOCK:
                vpush_run()
        except Exception as e:
            print("Verify push:", getattr(e, "msg", e))
        time.sleep(30)


def verify_code(b):
    sec = _get_raw("verify_secret")
    if not sec:
        sec = secrets.token_hex(16)
        _put_raw("verify_secret", sec)
    d = hashlib.sha256(("%s|%s|%s|%s" % (sec, b["bill_no"], b["ts"][:19], "%.2f" % float(b["total"]))).encode()).hexdigest()[:10].upper()
    return d[:5] + "-" + d[5:]


def fmt_time(ts, date=True):
    """'2026-11-07 16:41:05' -> '07-Nov-26 04:41 PM'"""
    try:
        d = datetime.datetime.strptime(str(ts)[:16], "%Y-%m-%d %H:%M")
        return d.strftime("%d-%b-%y %I:%M %p" if date else "%I:%M %p")
    except ValueError:
        return str(ts)[:16]


def item_disp(i):
    """(qty text, unit rate, amount) shown per box / strip / tablet exactly as it was sold"""
    f = i.get("unit_factor") or 1
    qd = i["qty"] / f
    u = (i.get("unit_name") or "").strip()
    qt = ("%g" % round(qd, 3)) + ((" " + u) if u else "")
    return qt, i["price"] * f, i["qty"] * i["price"]


def status_base():
    u_ = (os.environ.get("MEDSTORE_PUBLIC_URL") or settings().get("public_url") or "").strip().rstrip("/")
    if u_.startswith("http"):
        return u_
    ou = _oracle_url()
    if ou.startswith("https://"):    # QR hamesha public domain par (localhost/LAN nahi)
        return ou
    return "http://%s:%d" % (lan_ip(), PORT)   # domain na ho to sirf wahi wifi; localhost kabhi nahi


def status_text(b):
    """Bill QR ka matan: seedha status text (Oracle ya internet ki zaroorat nahi). Print ke waqt ka status."""
    stat = {"PAID": "PAID", "DUE": "UNPAID", "CANCELLED": "CANCELLED"}.get(b["status"], b["status"])
    total, paid = float(b["total"] or 0), float(b.get("paid") or 0)
    due = 0 if b["status"] == "CANCELLED" else max(total - paid - float(b.get("waived") or 0), 0)
    return "Bill %s | %s | Invoice %s | Total %.2f | Paid %.2f | Due %.2f" % (
        b["bill_no"], stat, b.get("pos_no") or b["bill_no"], total, paid, due)


def verify_block(b, st, px=3):
    # Sirf QR (user ki ijazat par). Ijazat na ho to kuch nahi, developer ki info neeche aati hai.
    if str(st.get("print_status_qr", "0")) != "1":
        return ""
    return "<div class=c>%s</div>" % qr_svg(status_text(b), px)


def page_thermal(b, items, st, doc, ov=None):
    b = thermal_bill_ov(b, ov)
    f = thermal_fields(st)
    fb = fbr_enabled(st)
    h = ["<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Bill %s</title>" % b["bill_no"],
         "<style>@page{size:auto;margin:0}body{font:11px/1.12 Arial,sans-serif;margin:0 auto;padding:1mm 2mm 0;width:100%%;max-width:76mm;box-sizing:border-box;color:#000}"
         ".c{text-align:center}.r{display:flex;justify-content:space-between;gap:4px}hr{border:0;border-top:1px dashed #000;margin:2px 0}"
         "table{width:100%%;margin:0 auto;border-collapse:collapse;table-layout:auto}td,th{border:1px solid #000;padding:1px 2px;font-size:11px;overflow-wrap:anywhere;word-break:break-word;white-space:normal;vertical-align:top;text-align:center}td:first-child,th:first-child{width:50%%}th{font-weight:bold}.n{text-align:right;white-space:nowrap;overflow-wrap:normal}"
         "img{max-width:40%%;max-height:40px}.box{border:2px solid #000;font-weight:bold;text-align:center;margin:2px 0}</style><body onload='window.print()'>"]
    if f["logo"] and st.get("logo"):
        h.append("<div class=c><img src='%s'></div>" % escape(st["logo"], True))
    if f["hospital"]:
        h.append("<div class=c><b>%s</b></div>" % escape(st["hospital_name"]))
    sub = " | ".join(x for x in ((st.get("address") if f["address"] else ""), (st.get("timing") if f["timing"] else ""),
                                 ("Tel: " + st["phone"]) if f["phone"] and st.get("phone") else "") if x)
    if sub:
        h.append("<div class=c style='font-size:10px'>%s</div>" % escape(sub))
    h.append("<hr>")
    l1 = []
    if f["billno"]:
        l1.append("Bill #%s" % b["bill_no"])
    if f["datetime"]:
        l1.append(fmt_time(b["ts"]))
    if f["operator"]:
        l1.append("By: %s" % b["user_name"])
    if l1:
        h.append("<div>%s</div>" % escape("  |  ".join(l1)))
    l2 = []
    if f["doctor"] and (b["doctor_id"] != 1 or (ov or {}).get("dn")):
        l2.append("Dr: %s" % b["doctor_name"])
    if f["doctor_mobile"] and doc and doc.get("mobile"):
        l2.append("Dr Tel: %s" % doc["mobile"])
    if f["doctor_timing"] and doc and doc.get("timing"):
        l2.append("Dr Time: %s" % doc["timing"])
    if b["mr_no"]:          # MR aur mareez ka naam: likha ho to hamesha chhapega
        l2.append("MR: %s" % b["mr_no"])
    if b["patient"]:
        l2.append("Pt: %s" % b["patient"])
    if l2:
        h.append("<div>%s</div>" % escape("  |  ".join(l2)))
    show_refused = str(st.get("print_refused_strikethrough", "1")) == "1"
    h.append("<hr><table><tr><th>Medicine</th><th class=n>Qty</th><th class=n>Rate</th><th class=n>Amt</th></tr>")
    for i in items:
        qt, rate, amt = item_disp(i)
        refused = i.get("refused")
        if refused and not show_refused:
            continue  # skip refused items if user chose to hide them
        if refused:
            r_rsn = (" [%s]" % i["refused_reason"]) if i.get("refused_reason") else ""
            h.append("<tr style='text-decoration:line-through;color:#888'><td>%s%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>"
                     % (escape(i["name"]), escape(r_rsn), escape(qt), money(rate), money(amt)))
        else:
            h.append("<tr><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (escape(i["name"]), escape(qt), money(rate), money(amt)))
    h.append("</table>")
    tl = []
    if f["discount"] and b["discount_amt"]:
        tl.append("Discount -%s" % money(b["discount_amt"]))
    if b.get("tax"):
        tl.append("Tax %s" % money(b["tax"]))
    if tl:
        h.append("<div class=r><span>%s</span></div>" % escape("  |  ".join(tl)))
    if f["total"]:
        h.append("<div class=r style='font-size:13px'><b>TOTAL</b><b>%s</b></div>" % money(b["total"]))
    if f["paid"]:
        row = []
        if st.get("pay_modes") == "1":
            row.append(PAY_METHODS.get(b.get("pay_method") or "cash", "Cash") + ((" #" + b["pay_ref"]) if b.get("pay_ref") else ""))
        row.append("Paid " + money(b["paid"]))
        if (b.get("change_amt") or 0) > 0 and b.get("given") is not None:
            row.append("Diya " + money(b["given"]) + "  |  Wapsi " + money(b["change_amt"]))
        if b["status"] == "DUE":
            row.append("Baqi " + money(b["total"] - b["paid"] - (b.get("waived") or 0)))
        h.append("<div>%s</div>" % escape("  |  ".join(row)))
    if b["status"] == "DUE":
        h.append("<div class='box' style='font-size:20px'>UNPAID</div>")
    elif b["status"] == "CANCELLED":
        h.append("<div class='box' style='font-size:20px'>CANCELLED</div>")
    elif b["status"] == "PAID":
        h.append("<div class=box>PAID</div>")
    if b.get("pos_no"):
        h.append("<div class=c>%s <b>%s</b></div>" % ("POS No:" if fb else "Invoice No:", escape(b["pos_no"])))
    if fb and b.get("fbr_invoice_no"):
        h.append("<hr><div class=c>FBR Invoice No:<br><b>%s</b><br>%s</div>" % (escape(b["fbr_invoice_no"]), qr_svg(b["fbr_invoice_no"], 3)))
    elif fb and b.get("fbr_status") in ("pending", "failed", "sending", "check"):
        h.append("<div class=c style='font-size:10px'>FBR invoice number baad mein (internet aane par)</div>")
    h.append(verify_block(b, st, 2))
    if f["footer"]:
        h.append("<hr><div class=c>%s</div>" % escape(st["footer"]))
    vn, vp = vendor_brand()
    if vn:
        h.append("<div class=c style='font-size:9px;margin-top:2px'>%s%s</div>" % (escape(vn), (" " + escape(vp)) if vp else ""))
    return "".join(h)


def page_a4(b, items, st, doc, ov=None):
    doc = doc or {}
    ov = ov or {}
    if ov.get("pat"):
        b = dict(b, patient=ov["pat"])
    if ov.get("mr"):
        b = dict(b, mr_no=ov["mr"])
    if ov.get("hphone"):
        st = dict(st, phone=ov["hphone"])
    fb = fbr_enabled(st)
    show_refused = str(st.get("print_refused_strikethrough", "1")) == "1"
    rows = ""
    for n, i in enumerate(items):
        qt, rate, amt = item_disp(i)
        refused = i.get("refused")
        if refused and not show_refused:
            continue
        style = " style='text-decoration:line-through;color:#888'" if refused else ""
        rsn = (" [%s]" % i["refused_reason"]) if refused and i.get("refused_reason") else ""
        rows += "<tr%s><td>%d</td><td>%s%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
            style, n + 1, escape(i["name"]), escape(rsn), escape(qt), money(rate), money(amt))
    logo = "<img src='%s' style='max-height:70px'>" % escape(st["logo"], True) if st.get("logo") else ""
    mark = {"PAID": ("PAID", "#1a7f37"), "DUE": ("UNPAID", "#b42318"), "CANCELLED": ("CANCELLED", "#b42318")}.get(b["status"])
    paid_mark = ("<div class=stamp style='color:%s;border-color:%s'>%s</div>" % (mark[1], mark[1], mark[0])) if mark else ""
    taxrow = ("<div><span>Tax</span><span>%s</span></div>" % money(b["tax"])) if b.get("tax") else ""
    if fb and b.get("fbr_invoice_no"):
        fbr = "<div style='text-align:right'>FBR Invoice No: <b>%s</b><br>%s</div>" % (escape(b["fbr_invoice_no"]), qr_svg(b["fbr_invoice_no"], 3))
    elif fb and b.get("fbr_status") in ("pending", "failed", "sending", "check"):
        fbr = "<div style='text-align:right;font-size:11px'>FBR invoice number baad mein (internet aane par)</div>"
    else:
        fbr = ""
    return """<!doctype html><meta charset=utf-8><title>Bill %(no)s</title>
<style>@page{size:A4;margin:12mm}body{font:13px Arial,sans-serif;color:#000;position:relative}
.top{display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #000;padding-bottom:8px}
h1{margin:0;font-size:22px}table{width:100%%;border-collapse:collapse;margin-top:12px}
th,td{border:1px solid #444;padding:5px 7px;text-align:left}th{background:#eee}.n{text-align:right}
.meta{display:flex;justify-content:space-between;margin-top:10px;gap:20px}.meta div{flex:1;line-height:1.6}
.tot{margin-left:auto;width:260px;margin-top:10px}.tot div{display:flex;justify-content:space-between;padding:3px 0}
.sig{display:flex;justify-content:space-between;margin-top:70px;gap:20px}
.sig div{flex:1;border-top:1px solid #000;text-align:center;padding-top:4px;margin:0 10px}
.stamp{position:fixed;top:38%%;left:8%%;font-size:150px;font-weight:bold;
padding:0 20px;transform:rotate(-30deg);opacity:.16;border:12px solid;z-index:0;pointer-events:none}</style><body onload='window.print()'>
<div class=top><div><h1>%(hosp)s</h1><div>%(addr)s</div><div>Tel: %(phone)s &nbsp; Timing: %(timing)s</div>
<div>PHC No: %(hreg)s</div></div><div>%(logo)s</div></div>
%(paid)s
<div class=meta><div><b>Bill #:</b> %(no)s<br>%(posno)s<b>Date/Time:</b> %(ts)s<br>%(mrline)s<b>Patient:</b> %(pat)s<br><b>Patient mobile:</b> %(pmob)s</div>
<div><b>Doctor:</b> %(dn)s<br><b>Mobile:</b> %(dmob)s<br>
<b>Email:</b> %(dmail)s<br><b>Doctor Timing:</b> %(dtime)s</div></div>
<table><tr><th>#</th><th>Medicine</th><th class=n>Qty</th><th class=n>Rate</th><th class=n>Amount</th></tr>%(rows)s</table>
<div class=tot><div><span>Sub Total</span><span>%(sub)s</span></div><div><span>Discount</span><span>-%(disc)s</span></div>%(tax)s
<div><b>Net Total</b><b>%(tot)s</b></div><div><span>Paid</span><span>%(paidamt)s</span></div>%(payrow)s<div><span>Status</span><b>%(status)s</b></div></div>
<div class=sig><div>Doctor Signature &amp; Stamp</div><div>Hospital Stamp</div><div>Pharmacist / Cashier (%(user)s)</div></div>
%(fbr)s%(verify)s<p style='font-size:12px'>%(note)s</p><p style='margin-top:30px;font-size:11px'>%(footer)s</p><p style='font-size:9px;color:#666;text-align:center'>%(vend)s</p></body>""" % {
        "fbr": fbr, "tax": taxrow,
        "payrow": ("<div><span>Payment</span><span>%s</span></div>" % escape(PAY_METHODS.get(b.get("pay_method") or "cash", "Cash") + ((" #" + b["pay_ref"]) if b.get("pay_ref") else ""))) if st.get("pay_modes") == "1" else "",
        "posno": ("Invoice No: <b>%s</b><br>" % escape(b["pos_no"])) if b.get("pos_no") else "",
        "vend": (lambda v: ("Software: " + escape(v[0]) + ((" | Tel: " + escape(v[1])) if v[1] else "")) if v[0] else "")(vendor_brand()),
        "no": b["bill_no"], "ts": fmt_time(b["ts"]), "mrline": ("<b>MR No:</b> %s<br>" % escape(ov.get("mr") or b["mr_no"])) if (ov.get("mr") or b.get("mr_no")) else "", "pat": escape(ov.get("pat") or b["patient"] or "-"),
        "dn": escape(ov.get("dn") or (b["doctor_name"] if b["doctor_id"] != 1 else "-")), "pmob": escape(ov.get("pmob") or "-"), "note": escape(ov.get("note") or ""), "dreg": escape(doc.get("reg_no") or "-"),
        "dmob": escape(doc.get("mobile") or "-"), "dmail": escape(doc.get("email") or "-"),
        "dtime": escape(ov.get("dtime") or doc.get("timing") or "-"), "hosp": escape(st["hospital_name"]), "addr": escape(st["address"]),
        "phone": escape(ov.get("hphone") or st["phone"]), "timing": escape(st["timing"]), "hreg": escape(st["hospital_reg_no"] or "-"),
        "logo": logo, "paid": paid_mark, "rows": rows, "sub": money(b["subtotal"]), "disc": money(b["discount_amt"]),
        "tot": money(b["total"]), "paidamt": money(b["paid"]), "status": b["status"], "user": escape(b["user_name"]),
        "footer": escape(st["footer"]), "verify": verify_block(b, st, 3)}


# ---------------------------------------------------------------- backup
# 5.8: backup folder (Settings > Backup folder) ki files admin login ke password se encrypt hoti hain (.mbk).
# Key sirf memory mein rehti hai (admin login / password badalne par banti hai). Password kisi file mein nahi likha jata.
BK_LOCK = threading.Lock()
BK = {"salt": b"", "master": b""}
BK_NOTE = {"msg": ""}


def bk_unlock(password):
    salt = os.urandom(16)
    master = bkcrypt.derive_master(password or "", salt)
    with BK_LOCK:
        BK["salt"], BK["master"] = salt, master
        BK_NOTE["msg"] = ""


def bk_locked():
    with BK_LOCK:
        return not BK["master"]


def db_bytes():
    """Database ki poori copy (SQLite file ki bytes), LOCK ke saath taake copy theek bane."""
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dst = sqlite3.connect(tmp)
        with LOCK:
            CONN.backup(dst)
        dst.close()
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        os.remove(tmp)


INST_FILE = os.path.join(DATA, "install_id.txt")
_INST = {"v": ""}


def inst_id():
    """Is installation ka chhota ID (8 hex). Backup folder ki files ke naam mein jata hai, taake do PC ki files ek dusre ko overwrite na karein."""
    if _INST["v"]:
        return _INST["v"]
    v = ""
    try:
        with open(INST_FILE, encoding="utf-8") as f:
            v = f.read().strip()
    except OSError:
        v = ""
    if len(v) != 8 or any(c not in "0123456789abcdef" for c in v):
        v = secrets.token_hex(4)
        try:
            os.makedirs(DATA, exist_ok=True)
            with open(INST_FILE, "w", encoding="utf-8") as f:
                f.write(v)
        except OSError:
            pass
    _INST["v"] = v
    return v


def db_has_data():
    """Khali (naya) software backup folder mein kuch nahi likhta: purani PC ki backup us se overwrite na ho jaye."""
    with LOCK:
        r = CONN.execute("SELECT (SELECT COUNT(*) FROM medicines) + (SELECT COUNT(*) FROM bills)").fetchone()
    return bool(r and r[0])


def bk_prune(folder):
    """Folder mein purani files: pharmacy-*.mbk ki 60 aur before-restore ki 20 nayi rakhte hain (disk na bhar jaye)."""
    try:
        files = [os.path.join(folder, f) for f in os.listdir(folder)]
        for prefix, keep in (("pharmacy-", 60), ("before-restore", 20)):
            group = sorted((f for f in files if os.path.basename(f).startswith(prefix) and f.endswith(".mbk")), key=os.path.getmtime)
            for f in group[:-keep]:
                os.remove(f)
    except Exception as e:
        print("Backup folder prune:", e)


def bk_copy_to_folder(folder, name, plain):
    """Backup folder mein encrypted copy (naam mein installation ID). Admin login nahi hua to note chhod dein
    (password ke bina encrypt nahi hota). Khali database ki copy nahi likhi jati."""
    try:
        with BK_LOCK:
            salt, master = BK["salt"], BK["master"]
        if not master:
            BK_NOTE["msg"] = "Backup folder ki copy ke liye admin login karein (folder ki file admin password se lock hoti hai)."
            return False
        if not db_has_data():
            if os.path.isdir(folder) and any(f.lower().endswith(".mbk") for f in os.listdir(folder)):
                BK_NOTE["msg"] = "Is folder mein pehle ki backup hai. Naya software abhi khali hai: 'Backup folder se latest wapas lein' dabayein."
            return False
        base, ext = os.path.splitext(name)
        name = "%s-%s%s" % (base, inst_id(), ext)
        blob = bkcrypt.encrypt_with_master(plain, master, salt)
        os.makedirs(folder, exist_ok=True)
        tmp = os.path.join(folder, name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(blob)
        os.replace(tmp, os.path.join(folder, name))
        bk_prune(folder)
        BK_NOTE["msg"] = ""
        return True
    except Exception as e:
        BK_NOTE["msg"] = "Backup folder mein likh nahi saka: %s" % e
        print("Backup folder error:", folder, e)
        return False


def backup(force=False):
    if not force and settings().get("local_backup") == "0":
        return
    try:
        d = os.path.join(DATA, "backup")
        os.makedirs(d, exist_ok=True)
        bd = (settings().get("backup_dir") or "").strip()
        plain = db_bytes()
        try:   # DATA/backup: plain .db (ye folder DATA ke andar hai)
            with open(os.path.join(d, "pharmacy-%s.db" % today()), "wb") as f:
                f.write(plain)
        except Exception as e:
            print("Backup error:", d, e)
        if bd:
            bk_copy_to_folder(bd, "pharmacy-%s.mbk" % today(), plain)
        old = sorted(os.listdir(d))[:-30]
        for f in old:
            os.remove(os.path.join(d, f))
    except Exception as e:
        print("Backup error:", e)


def live_backup_loop():
    """Near real-time copy: whenever data changed, refresh backup/live.db (and the extra backup folder) within ~2 seconds."""
    last = -1
    while True:
        time.sleep(2)
        try:
            with LOCK:
                if settings().get("live_backup") == "0" or CONN.total_changes == last:
                    continue
                last = CONN.total_changes
                plain = db_bytes()
                bd_ = (settings().get("backup_dir") or "").strip()
                t_ = os.path.join(DATA, "backup")
                try:
                    os.makedirs(t_, exist_ok=True)
                    tmp = os.path.join(t_, "live.tmp")
                    with open(tmp, "wb") as f:
                        f.write(plain)
                    os.replace(tmp, os.path.join(t_, "live.db"))
                except Exception as e:
                    print("Live backup:", t_, e)
                    traceback.print_exc()
                    _log_live_error("%s: %s" % (t_, e))
            # Folder ki copy LOCK se bahar likhi jati hai: slow ya band network drive se app nahi rukta
            if bd_:
                bk_copy_to_folder(bd_, "live.mbk", plain)
        except Exception as e:
            print("Live backup:", e)
            traceback.print_exc()
            _log_live_error(str(e))


def _log_live_error(msg):
    """Pura error (traceback) data\\live_backup_error.txt mein likhta hai taake malik bhej sake."""
    try:
        with open(os.path.join(DATA, "live_backup_error.txt"), "a", encoding="utf-8") as f:
            f.write("%s | %s\n%s\n" % (now(), msg, traceback.format_exc()))
    except Exception:
        pass


def lock_folders():
    """Keep data and backup folders private to this Windows user / SYSTEM / Administrators (others cannot open, copy or delete)."""
    try:
        if settings().get("lock_folders") == "0":
            return
        dirs = [DATA, os.path.join(DATA, "backup")] + ([settings()["backup_dir"]] if settings().get("backup_dir") else [])
        for d in dirs:
            os.makedirs(d, exist_ok=True)
            if os.name == "nt":
                kw = {"creationflags": 0x08000000, "capture_output": True, "timeout": 20}
                me = os.environ.get("USERNAME") or ""
                if me:
                    subprocess.run(["icacls", d, "/inheritance:r", "/grant:r", "%s:(OI)(CI)F" % me, "SYSTEM:(OI)(CI)F", "Administrators:(OI)(CI)F"], **kw)
                subprocess.run(["attrib", "+h", d], **kw)
            else:
                os.chmod(d, 0o700)
    except Exception as e:
        print("Folder lock:", e)


def backup_loop():
    """Local daily copy har ~6 ghante; Google Drive par har 15 minute (sirf jab data badla ho)."""
    n, last_tc, s3_tc = 0, -1, -1
    while True:
        if n % 24 == 0:
            try:
                with LOCK:
                    backup()
            except Exception as e:
                print("backup error:", e)
        n += 1
        try:
            with LOCK:
                tc = CONN.total_changes
                skip = settings().get("drive_backup") == "0" or not _get_raw("g:refresh")
            if not skip and tc != last_tc:
                drive_backup(force=True)
                last_tc = tc
        except Exception as e:
            print("drive backup error:", e)
        try:   # doosra cloud (S3): sirf jab data badla ho; error ho to billing nahi rukti
            with LOCK:
                tc2 = CONN.total_changes
                s3_on = settings().get("s3_on") == "1"
            if s3_on and tc2 != s3_tc and s3_backup_safe():
                s3_tc = tc2
        except Exception as e:
            print("s3 backup error:", e)
        time.sleep(900)



class unlocked:
    """Release the global lock during slow network calls so billing never freezes."""
    def __enter__(self):
        try:
            LOCK.release()
            self.rel = True
        except RuntimeError:
            self.rel = False

    def __exit__(self, *a):
        if self.rel:
            LOCK.acquire()


class unlocked_all(unlocked):
    """Like unlocked, but frees every level this thread holds (sync_config runs inside the handler's LOCK too)."""
    def __enter__(self):
        self.state = LOCK._release_save()     # threading.RLock: (count, owner), restored in __exit__
        self.rel = True

    def __exit__(self, *a):
        LOCK._acquire_restore(self.state)


# ---------------------------------------------------------------- license guard
def _get_raw(k):
    r = q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    return r["v"] if r else None


def _put_raw(k, v):
    x("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, v))


# 5.13: the software is free for everyone for now. Trial, unlock code, expiry and the register stay in the code;
# MEDSTORE_LICENSE=1 turns them back on (later the owner's admin panel can do that for each copy).
LICENSE_ON = os.environ.get("MEDSTORE_LICENSE") == "1"


def lic_status():
    LIC._EMAIL[0] = (_get_raw("license_email") or "").strip().lower()
    st = LIC.status(_get_raw, _put_raw)
    st["version"] = APP_VERSION
    st["configured"] = LIC.vendor_public() is not None
    st["register"] = {"enabled": bool(reg_url()), "last": _get_raw("reg_sent") or ""}
    try:
        st["vendor"] = json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8"))
    except (OSError, ValueError):
        st["vendor"] = {}
    if not LICENSE_ON:   # free software: full mode, no trial, expiry or register
        st.update(state="licensed", mode="full", reason="", expires=None, days_left=None, free=True)
        st["register"] = {"enabled": False, "last": ""}
    return st


def _run_quiet(cmd):
    try:
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        return subprocess.run(cmd, capture_output=True, text=True, timeout=8, **kw).stdout
    except Exception:
        return ""


def network_id():
    """Stable id of the local network (hash of the router's MAC address); falls back to the public IP."""
    reg = reg_url()
    if os.environ.get("MEDSTORE_NET") and reg.startswith("http://"):  # test hook, only against a local test server
        return os.environ["MEDSTORE_NET"]
    gw = mac = ""
    try:
        if os.name == "nt":
            for ln in _run_quiet(["route", "print", "-4", "0.0.0.0"]).splitlines():
                p_ = ln.split()
                if len(p_) >= 3 and p_[0] == "0.0.0.0" and p_[1] == "0.0.0.0" and re.match(r"^\d+\.\d+\.\d+\.\d+$", p_[2]):
                    gw = p_[2]
                    break
            if gw:
                m = re.search(r"([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})", _run_quiet(["arp", "-a", gw]))
                mac = m.group(1).lower() if m else ""
        elif sys.platform == "darwin":   # 5.9: macOS mein /proc nahi hota: route aur arp se gateway ka MAC
            for ln in _run_quiet(["route", "-n", "get", "default"]).splitlines():
                p_ = ln.split()
                if len(p_) >= 2 and p_[0] == "gateway:" and re.match(r"^\d+\.\d+\.\d+\.\d+$", p_[1]):
                    gw = p_[1]
                    break
            if gw:
                m = re.search(r"((?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2})", _run_quiet(["arp", "-n", gw]))
                if m:
                    mac = "-".join(x.zfill(2) for x in m.group(1).split(":")).lower()   # Windows/Linux jaisa format
        else:
            for ln in open("/proc/net/route").read().splitlines()[1:]:
                f = ln.split()
                if f[1] == "00000000":
                    gw = ".".join(str(int(f[2][i:i + 2], 16)) for i in (6, 4, 2, 0))
                    break
            for ln in open("/proc/net/arp").read().splitlines()[1:]:
                f = ln.split()
                if f[0] == gw and f[3] != "00:00:00:00:00:00":
                    mac = f[3].lower().replace(":", "-")
    except Exception:
        mac = ""
    if mac:
        return hashlib.sha256(("gw|" + mac).encode()).hexdigest()[:16]
    try:
        ip = fetch_url("https://api.ipify.org", limit=64).decode().strip()
        if re.match(r"^[0-9a-fA-F:.]{3,45}$", ip):
            return hashlib.sha256(("ip|" + ip).encode()).hexdigest()[:16]
    except Exception:
        pass
    return ""


def book_key(code, hosp):
    """A pre-issued key is booked on the owner's register the first time: it works on one network only
    (the main PC plus any PC of that same network that activates it). Needs internet for the first activation."""
    if not reg_url():
        return  # owner has not set up the register: old behaviour (binds to the first PC, works offline)
    k = LIC._parse_key(code)
    if not k:
        return
    net = network_id()
    if not net:
        raise ApiError(400, "Network pehchana nahi ja saka. Pehli dafa key lagane ke liye internet chalta hona zaroori hai")
    try:
        r = reg_call({"action": "book", "serial": k[2], "net": net, "machine": LIC.machine_id(), "hospital": (hosp or k[0])[:60]})
    except (urllib.error.URLError, OSError, ValueError):
        raise ApiError(400, "Pehli dafa key lagane ke liye internet lazmi hai. Internet chala kar dobara koshish karein")
    if not r or not r.get("ok"):
        raise ApiError(400, "Registration server ne jawab nahi diya. Thori der baad dobara koshish karein")
    if not r.get("allowed"):
        if r.get("why") == "pc":
            raise ApiError(400, "Ye key is network ke ek PC par pehle se lagi hui hai. Ek network par sirf ek PC ko license chahiye: "
                                "baqi PC us PC ko browser se (remote) use karein. PC badalna ho to software dene wale se rabta karein")
        raise ApiError(400, "Ye key doosre network par lag chuki hai, is network par nahi chalegi. Naya key ya madad ke liye software dene wale se rabta karein")


def apply_license_code(who, code, email="", allow_reduce=False):
    """Validate and store an unlock code / key (Machine ID ya Gmail ke liye). Raises ApiError with a Roman-Urdu message."""
    email = (email or "").strip().lower()
    if email:
        if "@" not in email:
            raise ApiError(400, "Gmail sahi likhein (jaise name@gmail.com)")
        _put_raw("license_email", email)
    LIC._EMAIL[0] = (_get_raw("license_email") or "").strip().lower()
    pk = LIC._parse_key(code)
    if pk:
        book_key(code, pk[0])
    try:
        full = LIC.resolve(code, LIC.machine_id(), _get_raw, _put_raw, activate=True)
    except ValueError:
        raise ApiError(400, "Ye licence pehle kisi aur PC par lag chuka hai, ye is PC par nahi chalega. Naye PC ke liye owner se naya code (Machine ID wala) mangwayein")
    if full is None:
        raise ApiError(400, "Ye code is Gmail / PC ke liye sahi nahi hai. Wohi Gmail likhein jis ke liye code bana tha, aur code dobara check karein")
    hosp, exp = full
    if exp is not None and exp < today():
        raise ApiError(400, "Is code ki muddat %s ko khatam ho chuki hai. Naya code mangwayein" % exp)
    try:
        cur = LIC.resolve(_get_raw("license_code"), LIC.machine_id(), _get_raw, _put_raw)
    except ValueError:
        cur = None
    if not allow_reduce and cur and cur[1] is None and exp is not None:
        raise ApiError(400, "Is PC par pehle se lifetime license hai, chhoti muddat wala code nahi lagega")
    if not allow_reduce and cur and cur[1] and exp and exp < cur[1]:
        raise ApiError(400, "Is PC par pehle se zyada muddat wala code laga hua hai (%s tak)" % cur[1])
    _put_raw("license_code", code)
    audit(who, "license_unlocked", "%s | %s" % (hosp, exp or "lifetime"))
    return hosp, exp


REQ = threading.local()


def device_limit():
    st = lic_status()
    if st.get("pcs") == "unlimited":
        return 10 ** 6
    base = st.get("pcs") if isinstance(st.get("pcs"), int) else 2
    return base + max(0, int(num(settings().get("extra_devices"))))


def check_device(user):
    dev = (getattr(REQ, "dev", "") or "").strip()[:40]
    ip = getattr(REQ, "ip", "") or ""
    if not dev:
        return
    ex = q("SELECT id FROM devices WHERE id=?", (dev,), one=True)
    if ex:
        x("UPDATE devices SET last=?, ip=? WHERE id=?", (now(), ip, dev))
        return
    if ip in ("127.0.0.1", "::1") and False:
        pass
    n = q("SELECT COUNT(*) c FROM devices", one=True)["c"]
    if n >= device_limit() and ip not in ("127.0.0.1", "::1"):
        raise ApiError(403, "Is licence par sirf %d device (PC/phone) chal sakte hain. Admin Settings > Devices se purani device hata kar jagah banayein, ya zyada devices ka licence len." % device_limit())
    x("INSERT INTO devices(id,name,ip,first,last) VALUES(?,?,?,?,?)", (dev, (getattr(REQ, "ua", "") or "")[:60], ip, now(), now()))


def guard():
    st = lic_status()
    if st.get("mode") == "export":
        raise ApiError(402, "Ye 'sirf export / view' licence hai: purana data dekhna aur export chalta hai, naye bill/stock band hain. Poora licence lagane ke liye software dene wale se rabta karein.")
    if st["state"] == "expired":
        if st.get("reason") == "integrity":
            raise ApiError(402, "Software ki files badli hui hain, isliye naye bill/stock band hain. "
                                "Asli installer dobara chalayein ya software dene wale se rabta karein. "
                                "Purana data dekhna, export aur backup chalta hai.")
        if st.get("reason") == "clock":
            raise ApiError(402, "PC ki tareekh peeche ki gayi lagti hai. Sahi tareekh lagayein ya software dene wale se rabta karein.")
        if st.get("reason") == "license":
            raise ApiError(402, "License ki muddat (%s) khatam ho gayi. Renew ka naya code daalein (Settings > License). "
                                "Purana data dekhna, export aur backup abhi bhi chalta hai." % st.get("expires"))
        raise ApiError(402, "Trial khatam ho gaya. Unlock code daalein (Settings > License). "
                            "Purana data dekhna, export aur backup abhi bhi chalta hai.")


# ---------------------------------------------------------------- supplier invoices (photo / scan)
INV_DIR = os.path.join(DATA, "invoices")


def sniff(raw):
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg", ".jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", ".png"
    if raw[:4] == b"%PDF":
        return "application/pdf", ".pdf"
    return None, None


MED_DIR = os.path.join(DATA, "medphoto")      # dawa ki photo: <medicine_id>.jpg ya .png
RX_DIR = os.path.join(DATA, "rxphoto")        # nuskha ki photo: <rx_id>.<ext>
OFF_BASE = "https://world.openfoodfacts.org"  # barcode se photo (khane / cosmetics wali cheezon ke liye)
OBF_BASE = "https://world.openbeautyfacts.org"
_UA = {"User-Agent": "QadamMedStore/5.5"}
RX_PROMPT = (
    "You are reading a doctor's prescription (nuskha) photographed in Pakistan (may be handwritten, skewed). "
    "Return ONLY JSON: {\"patient\": string|null, \"mr_no\": string|null, \"doctor\": string|null, \"date\": \"YYYY-MM-DD\"|null, "
    "\"items\": [{\"name\": string (medicine name as written), \"qty\": number|null (quantity only if written), "
    "\"dose\": string|null (e.g. 1+0+1, 1-0-1, BD, TDS), \"instructions\": string|null (e.g. after food, for 5 days)}]}. "
    "Use null for anything not written. Never guess names or quantities. Do not add medicines that are not on the prescription.")


def med_photo_save(mid, raw):
    mime, ext = sniff(raw)
    if mime not in ("image/jpeg", "image/png"):
        raise ApiError(400, "Sirf JPG ya PNG photo chalegi")
    if len(raw) > 5 * 1024 * 1024:
        raise ApiError(400, "Photo 5MB se bari hai")
    os.makedirs(MED_DIR, exist_ok=True)
    for e in (".jpg", ".png"):
        old = os.path.join(MED_DIR, "%d%s" % (mid, e))
        if os.path.exists(old):
            os.remove(old)
    open(os.path.join(MED_DIR, "%d%s" % (mid, ext)), "wb").write(raw)
    x("UPDATE medicines SET has_photo=1 WHERE id=?", (mid,))


def med_photo_upload(u, d):
    need(u, "stock")
    guard()
    mid = int(num(d.get("medicine_id")))
    if not q("SELECT 1 FROM medicines WHERE id=?", (mid,), one=True):
        raise ApiError(404, "Medicine nahi mili")
    try:
        raw = base64.b64decode(d.get("data") or "")
    except Exception:
        raise ApiError(400, "Photo sahi nahi hai")
    med_photo_save(mid, raw)
    audit(u["username"], "med_photo", "medicine %d photo upload" % mid)
    return {"ok": 1}


def med_photo_get(u, mid):
    if not (has(u, "stock") or has(u, "bill")):
        raise ApiError(403, "Is photo ko dekhne ka haq nahi")
    for e, mime in ((".jpg", "image/jpeg"), (".png", "image/png")):
        p = os.path.join(MED_DIR, "%d%s" % (mid, e))
        if os.path.exists(p):
            return ("file", mime, open(p, "rb").read())
    raise ApiError(404, "Photo nahi hai")


def med_photo_auto(u, d):
    """Barcode se photo: pehle Open Food Facts, phir Open Beauty Facts. Google ya kisi aur site se nahi."""
    need(u, "stock")
    guard()
    mid = int(num(d.get("medicine_id")))
    m = q("SELECT id, barcode FROM medicines WHERE id=?", (mid,), one=True)
    if not m:
        raise ApiError(404, "Medicine nahi mili")
    bc = re.sub(r"\D", "", m["barcode"] or "")
    if not bc:
        raise ApiError(400, "Pehle is cheez ka barcode likhein; photo barcode se hi milti hai")
    for label, base in (("Open Food Facts", os.environ.get("MEDSTORE_OFF_BASE") or OFF_BASE),
                        ("Open Beauty Facts", os.environ.get("MEDSTORE_OBF_BASE") or OBF_BASE)):
        try:
            j = json.loads(fetch_url(base + "/api/v2/product/%s.json" % bc, 512 * 1024, headers=_UA).decode("utf-8"))
        except ApiError as e:
            if e.code == 503:
                raise
            continue
        except Exception:
            continue
        p = j.get("product") if isinstance(j, dict) and j.get("status") == 1 else None
        url = (p or {}).get("image_front_url") or (p or {}).get("image_url") or ""
        if not url:
            continue
        try:
            raw = fetch_url(url, 5 * 1024 * 1024, headers=_UA)
        except ApiError as e:
            if e.code == 503:
                raise
            continue
        except Exception:
            continue
        if sniff(raw)[0] not in ("image/jpeg", "image/png"):
            continue
        med_photo_save(mid, raw)
        audit(u["username"], "med_photo_auto", "medicine %d photo from %s" % (mid, label))
        return {"ok": 1, "source": label}
    raise ApiError(404, "Barcode %s ki photo Open Food Facts / Open Beauty Facts par nahi mili (ya internet nahi)" % bc)


def rx_backup_copy(path, rid, who):
    """Nuskha ki photo ki copy backup folder mein: DATA/backup/nuskha aur (agar Settings mein set ho) backup_dir/nuskha."""
    dirs = [os.path.join(DATA, "backup", "nuskha")]
    bd = (settings().get("backup_dir") or "").strip()
    if bd:
        dirs.append(os.path.join(bd, "nuskha"))
    name = "nuskha-%d-%s%s" % (rid, time.strftime("%Y%m%d-%H%M%S"), os.path.splitext(path)[1])
    done = []
    for dd in dirs:
        try:
            os.makedirs(dd, exist_ok=True)
            shutil.copyfile(path, os.path.join(dd, name))
            done.append(dd)
        except OSError as e:
            audit(who, "rx_backup_fail", "rx %d %s: %s" % (rid, dd, e))
    return done


def rx_extract(u, d):
    """Nuskha ki photo: AI se patient, MR, doctor aur dawaiyan; stock se mel. Bill banne par photo bill se judti hai."""
    need(u, "bill")
    guard()
    try:
        raw = base64.b64decode(d.get("data") or "")
    except Exception:
        raise ApiError(400, "Photo sahi nahi hai")
    mime, ext = sniff(raw)
    if not mime or len(raw) > 15 * 1024 * 1024:
        raise ApiError(400, "Sirf JPG, PNG ya PDF (15MB tak) chalegi")
    os.makedirs(RX_DIR, exist_ok=True)
    rid = x("INSERT INTO rx_photos(ts,user,file,mime) VALUES(?,?,?,?)", (now(), u["username"], "", mime))
    path = os.path.join(RX_DIR, "%d%s" % (rid, ext))
    open(path, "wb").write(raw)
    x("UPDATE rx_photos SET file=? WHERE id=?", (path, rid))
    try:
        data = gemini_extract(settings(), path, mime, prompt=RX_PROMPT, job="rx_read")
    except Exception:
        x("DELETE FROM rx_photos WHERE id=?", (rid,))
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    if not isinstance(data, dict):
        data = {}
    rx_backup_copy(path, rid, u["username"])
    meds = q("SELECT id, name FROM medicines WHERE active=1 AND COALESCE(is_service,0)=0")
    low = [m["name"].lower() for m in meds]
    items = []
    for it in (data.get("items") or []):
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        qv = it.get("qty")
        row = {"name": name, "qty": num(qv) if qv not in (None, "") else 0,
               "dose": str(it.get("dose") or "")[:60], "instructions": str(it.get("instructions") or "")[:120],
               "match_id": None, "match_name": "", "in_stock": 0}
        mt = difflib.get_close_matches(name.lower(), low, n=1, cutoff=0.55)
        if mt:
            m = meds[low.index(mt[0])]
            row["match_id"], row["match_name"] = m["id"], m["name"]
            row["in_stock"] = num((q("SELECT SUM(qty) AS t FROM batches WHERE medicine_id=? AND qty>0", (m["id"],), one=True) or {}).get("t"))
        items.append(row)
    out = {"rx_id": rid, "patient": str(data.get("patient") or ""), "mr_no": str(data.get("mr_no") or ""),
           "doctor": str(data.get("doctor") or ""), "date": str(data.get("date") or ""), "items": items}
    x("UPDATE rx_photos SET patient=?, mr_no=?, doctor=?, extracted=? WHERE id=?",
      (out["patient"], out["mr_no"], out["doctor"], json.dumps(out), rid))
    audit(u["username"], "rx_extract", "rx %d lines %d" % (rid, len(items)))
    return out


# ---------------------------------------------------------------- 5.9 W2b: nuskha scan (photo ya likha hua text) + same salt
RX_LOCAL_MIN = 0.45   # local (likha hua / OCR) line ka match itna mazboot ho to Gemini ki zaroorat nahi
RX_MATCH_MIN = 0.35   # is se kam score wali line "stock mein nahi mili" shumar hogi


def salt_key(generic):
    g = str(generic or "").strip()
    return localai.norm(g) if g else ""


def rx_stock_rows():
    """Active, service nahi wali dawaiyan. stock = batches ki baqi qty (expiry ka mahina guzra na ho)."""
    mon = today()[:7]
    rows = q("SELECT m.id, m.name, COALESCE(m.generic,'') AS generic, "
             "(SELECT COALESCE(SUM(b.qty),0) FROM batches b WHERE b.medicine_id=m.id AND b.qty>0 AND substr(b.expiry,1,7)>=?) AS stock, "
             "(SELECT MIN(b.price) FROM batches b WHERE b.medicine_id=m.id AND b.qty>0 AND substr(b.expiry,1,7)>=?) AS price "
             "FROM medicines m WHERE m.active=1 AND COALESCE(m.is_service,0)=0 ORDER BY m.name", (mon, mon))
    for r in rows:
        r["stock"] = round(num(r.get("stock")), 2)
        r["price"] = round(num(r.get("price")), 2)
        r["salt"] = salt_key(r.get("generic"))
    return rows


def rx_line_qty(ln):
    """Nuskha ki line ki miqdar: likhi hui qty; warna (per_day x days); warna 1."""
    try:
        v = float(ln.get("qty") or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v <= 0 and ln.get("per_day") and ln.get("days"):
        v = float(localai.frequency_qty(ln.get("per_day"), ln.get("days")) or 0)
    return max(1, int(round(v))) if v > 0 else 1


def rx_match_lines(lines, rows=None):
    """Nuskha ki har line ko stock ki dawai se milana (localai.best_matches). Match mil jaye lekin stock 0 ho to usi
    salt (generic) ki stock wali dawai ★ (star) ke saath lagti hai; alternatives mein wo sab jo stock mein hain."""
    rows = rows if rows is not None else rx_stock_rows()
    names = [("%s %s" % (r["name"], r["generic"])).strip() for r in rows]
    by_salt = {}
    for r in rows:
        if r["salt"]:
            by_salt.setdefault(r["salt"], []).append(r)

    def pick(r, score):
        return {"id": r["id"], "name": r["name"], "generic": r["generic"], "stock": r["stock"],
                "price": r["price"], "star": False, "alternatives": [], "score": round(score, 2)}

    out = []
    for ln in lines:
        text = str(ln.get("name") or ln.get("raw") or "").strip()
        hits = localai.best_matches(text, names, k=5, min_score=RX_MATCH_MIN) if (text and names) else []
        match = None
        if hits:
            score, idx = hits[0]
            best = rows[idx]
            match = pick(best, score)
            if best["stock"] <= 0 and best["salt"]:
                alts = sorted((r for r in by_salt.get(best["salt"], []) if r["id"] != best["id"] and r["stock"] > 0),
                              key=lambda r: (-r["stock"], r["name"]))
                if alts:
                    match = pick(alts[0], score)
                    match["star"] = True
                    match["alternatives"] = [{"id": r["id"], "name": r["name"], "stock": r["stock"], "price": r["price"]}
                                             for r in alts[:20]]
        out.append({"raw": str(ln.get("raw") or text)[:200], "name": str(ln.get("name") or "")[:120],
                    "strength": str(ln.get("strength") or ""), "form": str(ln.get("form") or ""),
                    "frequency": str(ln.get("frequency") or ""), "per_day": ln.get("per_day"),
                    "days": ln.get("days"), "qty": rx_line_qty(ln), "match": match})
    return out


def rx_lines_from_gemini(items):
    """Gemini ke items (name, dose, qty) ko nuskha line ki shakal mein."""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        dose = str(it.get("dose") or "").strip()
        try:
            qn = float(it.get("qty")) if it.get("qty") not in (None, "") else 0.0
        except (TypeError, ValueError):
            qn = 0.0
        out.append({"raw": (name + " " + dose).strip()[:200], "name": name[:120], "strength": "", "form": "",
                    "frequency": "", "per_day": None, "days": None, "qty": qn})
    return out


def rx_scan(u, d):
    """POST /api/rx/scan {data: base64 photo, text: likha hua}. Likha hua text > local OCR (Windows, offline) >
    Gemini (agar key hai aur local se mazboot match na mile). Jo mila: dawaiyan stock se milayi hui."""
    if not (has(u, "bill") or has(u, "stock")):
        raise ApiError(403, "Nuskha scan ki ijazat nahi")
    guard()
    S_ = settings()
    typed = str(d.get("text") or "").strip()[:4000]
    data = str(d.get("data") or "").strip()
    rid, path, mime = None, None, ""
    if data:
        if data.startswith("data:") and "," in data:
            data = data.split(",", 1)[1]
        try:
            raw = base64.b64decode(data)
        except (ValueError, TypeError):
            raise ApiError(400, "Photo sahi nahi hai")
        mime, ext = sniff(raw)
        if mime not in ("image/jpeg", "image/png") or len(raw) > 12 * 1024 * 1024:
            raise ApiError(400, "Sirf JPG ya PNG photo (12 MB tak) chalegi")
        os.makedirs(RX_DIR, exist_ok=True)
        rid = x("INSERT INTO rx_photos(ts,user,file,mime) VALUES(?,?,?,?)", (now(), u["username"], "", mime))
        path = os.path.join(RX_DIR, "%d%s" % (rid, ext))
        open(path, "wb").write(raw)
        x("UPDATE rx_photos SET file=? WHERE id=?", (path, rid))
        rx_backup_copy(path, rid, u["username"])
    if not (typed or path):
        raise ApiError(400, "Nuskha ki photo lein ya likh dein")
    rows = rx_stock_rows()
    lines, source, note = [], "", ""
    if typed:
        lines, source = rx_match_lines(localai.parse_rx_lines(typed), rows), "text"
    elif path and intel.ocr_available():
        ocr = ""
        try:
            with unlocked():
                ocr = intel.ocr_image_text(path) or ""
        except Exception:
            note = "Local OCR chal nahi saka"
        if ocr.strip():
            lines, source = rx_match_lines(localai.parse_rx_lines(ocr), rows), "local"
    good = any(ln["match"] and ln["match"]["score"] >= RX_LOCAL_MIN for ln in lines)
    if path and not typed and not good and (S_.get("gemini_key") or "").strip():
        try:
            res = gemini_extract(S_, path, mime, prompt=RX_PROMPT, job="rx_read")
            items = res.get("items") if isinstance(res, dict) else None
            g_lines = rx_match_lines(rx_lines_from_gemini(items), rows)
            if g_lines:
                lines, source = g_lines, "gemini"
        except ApiError as e:
            note = str(e.msg)
    if lines:
        miss = sum(1 for ln in lines if not ln["match"])
        msg = ("%d dawai stock mein nahi mili" % miss) if miss else ""
    else:
        msg = "Nuskha mein koi dawai nahi padhi gayi. Saaf photo lein, ya 'Nuskha type karein' se likh dein"
        if note:
            msg += ". " + note
    if rid:
        x("UPDATE rx_photos SET extracted=? WHERE id=?",
          (json.dumps({"source": source, "lines": lines}, ensure_ascii=False)[:60000], rid))
    audit(u["username"], "rx_scan", "src %s lines %d" % (source or "-", len(lines)))
    return {"ok": 1 if lines else 0, "source": source, "photo_id": rid, "lines": lines, "message": msg}


def rx_alternatives(u, d):
    """POST /api/rx/alternatives {medicine_id}: usi salt (generic) ki dawaiyan; stock wali pehle."""
    if not (has(u, "bill") or has(u, "stock")):
        raise ApiError(403, "Ijazat nahi")
    mid = int(num(d.get("medicine_id")))
    m = q("SELECT id, name, COALESCE(generic,'') AS generic FROM medicines WHERE id=?", (mid,), one=True)
    if not m:
        raise ApiError(404, "Dawai nahi mili")
    key = salt_key(m["generic"])
    rows = [r for r in rx_stock_rows() if key and r["salt"] == key]
    rows.sort(key=lambda r: (r["stock"] <= 0, -r["stock"], r["name"]))
    return {"salt": m["generic"], "rows": [{"id": r["id"], "name": r["name"], "generic": r["generic"],
                                            "stock": r["stock"], "price": r["price"]} for r in rows[:30]]}


def scan_classify(u, d):
    """POST /api/scan/classify {text}: likhe hue ya OCR text ko rx / pack / invoice / other mein pehchanana (offline)."""
    if not (has(u, "bill") or has(u, "stock")):
        raise ApiError(403, "Ijazat nahi")
    return localai.classify_text(str(d.get("text") or "")[:6000])


def rx_photo_get(u, rid):
    need(u, "bill")
    r = q("SELECT * FROM rx_photos WHERE id=?", (rid,), one=True)
    if not r or not r["file"] or not os.path.exists(r["file"]):
        raise ApiError(404, "Nuskha photo nahi mili")
    return ("file", r["mime"] or "application/octet-stream", open(r["file"], "rb").read())


def invoice_store(user, filename, raw, supplier_id=None, inv_id=None):
    mime, ext = sniff(raw)
    if not mime:
        raise ApiError(400, "Sirf JPG, PNG ya PDF file chalti hai")
    if len(raw) > 15 * 1024 * 1024:
        raise ApiError(400, "File 15MB se bari hai")
    sub = os.path.join(INV_DIR, datetime.date.today().strftime("%Y%m"))
    os.makedirs(sub, exist_ok=True)
    if inv_id:
        old = q("SELECT * FROM invoice_images WHERE id=?", (inv_id,), one=True)
        if not old:
            raise ApiError(404, "Invoice nahi mili")
        if old["extracted"] and any(e.get("posted") for e in (json.loads(old["extracted"]).get("lines", []) or [])):
            raise ApiError(400, "Is invoice ki kuch lines stock mein chadh chuki hain, is liye nayi photo nahi lag sakti")
        if old["path"] and os.path.exists(old["path"]):  # old photo is kept, never overwritten
            os.rename(old["path"], old["path"] + ".old%d" % int(time.time()))
        path = os.path.join(sub, "%d%s" % (inv_id, ext))
        open(path, "wb").write(raw)
        x("UPDATE invoice_images SET path=?, mime=?, filename=?, status='new', extracted=NULL, ts=? WHERE id=?",
          (path, mime, filename, now(), inv_id))
        audit(user, "invoice_retake", "invoice %d" % inv_id)
        return inv_id
    iid = x("INSERT INTO invoice_images(ts,user,filename,mime,supplier_id,status) VALUES(?,?,?,?,?,'new')",
            (now(), user, filename, mime, supplier_id))
    path = os.path.join(sub, "%d%s" % (iid, ext))
    open(path, "wb").write(raw)
    x("UPDATE invoice_images SET path=? WHERE id=?", (path, iid))
    audit(user, "invoice_upload", "invoice %d %s" % (iid, filename))
    return iid


def invoice_upload(u, d):
    try:
        raw = base64.b64decode(d.get("data") or "")
    except Exception:
        raise ApiError(400, "File sahi nahi hai")
    return {"id": invoice_store(u["username"], d.get("filename", "invoice"), raw, d.get("supplier_id"), d.get("replace_id"))}


def scan_photo(u, d):
    """Phone camera se invoice ki photo: PC ki invoice list mein jati hai, phir PC ki queue use khud parh kar stock mein
    chadhati hai (AI ya local reader se). Phone par error sirf tab aata hai jab photo hi kharab ho."""
    try:
        raw = base64.b64decode(str(d.get("data") or "").split(",")[-1])
    except Exception:
        raise ApiError(400, "Photo sahi nahi aayi, dobara kheenchein")
    if not raw:
        raise ApiError(400, "Photo khali hai, dobara kheenchein")
    iid = invoice_store(u["username"] + " (phone)", str(d.get("filename") or "phone-invoice.jpg")[:120], raw)
    return {"ok": 1, "id": iid, "status": "new",
            "message": "Invoice PC par pohanch gayi. Khud parh kar stock mein chadh jayegi (AI ya internet na ho to baad mein)."}


def invoice_row(iid):
    r = q("SELECT * FROM invoice_images WHERE id=?", (iid,), one=True)
    if not r:
        raise ApiError(404, "Invoice nahi mili")
    return r


GEMINI_PROMPT = (
    "You are reading a medicine supplier or distributor invoice / cash memo from Pakistan. It may be a photo (skewed, folded, "
    "cut off at the edge) or a scan, and the column layout differs between suppliers (for example Muller & Phipps, handwritten bills). "
    "Return ONLY JSON: {\"invoice_no\": string|null, \"date\": \"YYYY-MM-DD\"|null, \"supplier\": string|null, "
    "\"lines\": [{\"name\": string, \"pack\": string|null, \"batch_no\": string|null, \"expiry\": \"MM/YYYY\"|null, "
    "\"qty\": number, \"cost\": number|null, \"discount_pct\": number|null, \"amount\": number|null, \"tax_amount\": number|null, "
    "\"mrp\": number|null, \"barcode\": string|null}]}. "
    "Rules: one object per product row; skip header rows, totals, tax summaries, bank details, signatures and stamps. "
    "name = the product name exactly as printed, without the serial number at the start of the row. "
    "pack = the strength or pack text printed under or beside the name (for example 10GM, 250, 10S, 30s, 2X7, 10x10). "
    "batch_no and expiry are often printed together in one column, e.g. \"MP2456 JUL/2031\": split them, batch_no = \"MP2456\", expiry = \"07/2031\". "
    "Month names: JAN=01 ... DEC=12, so JUL/2031 is 07/2031. A date printed as 15/07/2031 gives expiry \"07/2031\". "
    "cost = the purchase rate per unit (columns named TP, Rate, Trade Price or Purchase Rate), before discount and before tax; never the value that includes taxes. "
    "qty = the quantity column, not an amount. "
    "amount = the line gross amount after discount and before tax (column Gross Amount, Amount or Total; for Muller & Phipps it is the GROSS AMOUNT column). "
    "discount_pct = the discount percent printed; if only a discount amount is printed, discount_pct = discount amount / gross amount x 100 (2 decimals); 0 if the discount column is zero. "
    "tax_amount = sales tax, advance tax or further tax printed on that row (not part of cost), else null. "
    "mrp = the maximum retail price per unit, only if it is printed on this invoice. "
    "Pakistani dates are DD/MM/YYYY, so 02/12/2026 means 2026-12-02. "
    "If the page says Continued on next page, return only the rows printed on this page. "
    "Use null for anything not printed on the invoice. Never invent batch numbers or expiry dates. Keep medicine names exactly as printed.")


def gemini_extract(S, path, mime, prompt=None, job=None):
    key = (S.get("gemini_key") or "").strip()
    if not key:
        raise ApiError(400, "Settings mein Gemini key daalein, ya lines khud likh lein")
    body = {"contents": [{"parts": [{"text": prompt or GEMINI_PROMPT},
                                    {"inline_data": {"mime_type": mime, "data": base64.b64encode(open(path, "rb").read()).decode()}}]}],
            "generationConfig": {"response_mime_type": "application/json", "temperature": 0}}
    try:
        resp = gemini_route(S, job, body) if job else gemini_post(S, body)
        text = resp["candidates"][0]["content"]["parts"][0]["text"]
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
        return json.loads(text)
    except urllib.error.HTTPError as e:
        raise ApiError(502, "Gemini ne mana kiya (%s). Key ya limit check karein" % e.code)
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Internet ya Gemini tak rabta nahi hua. Baad mein dobara try karein")
    except (KeyError, IndexError, ValueError):
        raise ApiError(502, "Photo se data samajh nahi aaya. Saaf photo dobara lein")


# ---------------------------------------------------------------- AI questions (Gemini) on the shop's own numbers
AI_SYSTEM = (
    "You are the data analyst of a Pakistani hospital pharmacy. You get a JSON snapshot of the shop's own numbers "
    "(no patient names) and a question. Answer ONLY from this data; if the data cannot answer, say so plainly. "
    "Answer in the same language and script as the question (Roman Urdu stays Roman Urdu). Be short and practical: "
    "give the reason with the numbers (dates, medicine names, amounts in Rs), then at most 3 clear suggestions. "
    "For stock suggestions use the 30-day sales rate: reorder = about 14-21 days of sales minus current stock. "
    "Never invent figures. This is decision support, not medical advice.")


def ai_context():
    t = datetime.date.today()
    d60 = (t - datetime.timedelta(days=60)).strftime("%Y-%m-%d")
    d30 = (t - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    ok = "status NOT IN ('CANCELLED','TEST')"
    ctx = {"today": today(), "weekday": t.strftime("%A"), "currency": "Rs"}
    ctx["daily_sales_last_60_days"] = q(
        "SELECT date(ts) day, COUNT(*) bills, ROUND(SUM(total)) sales, ROUND(SUM(net_profit)) net_profit FROM bills "
        "WHERE %s AND date(ts)>=? GROUP BY date(ts) ORDER BY day" % ok, (d60,))
    ctx["hourly_sales_last_30_days"] = q(
        "SELECT CAST(strftime('%%H', ts) AS INTEGER) hour, COUNT(*) bills, ROUND(SUM(total)) sales FROM bills "
        "WHERE %s AND date(ts)>=? GROUP BY hour ORDER BY hour" % ok, (d30,))
    ctx["top_medicines_last_30_days"] = q(
        "SELECT i.name, SUM(i.qty) qty, ROUND(SUM(i.qty*i.price)) amount FROM bill_items i JOIN bills b ON b.id=i.bill_id "
        "WHERE b.%s AND date(b.ts)>=? GROUP BY i.name ORDER BY qty DESC LIMIT 30" % ok, (d30,))
    ctx["doctors_last_30_days"] = q(
        "SELECT doctor_name, COUNT(*) bills, ROUND(SUM(total)) sales, ROUND(SUM(discount_amt)) discount, ROUND(SUM(doctor_share)) share "
        "FROM bills WHERE %s AND date(ts)>=? GROUP BY doctor_id ORDER BY sales DESC LIMIT 15" % ok, (d30,))
    m1 = today()[:8] + "01"
    ctx["doctor_medicines_this_month"] = [
        {"doctor": r["doctor_name"], "medicine": r["name"], "qty": r["qty"], "amount": r["amount"]} for r in q(
            "SELECT b.doctor_name, i.name, SUM(i.qty) qty, ROUND(SUM(i.qty*i.price)) amount FROM bill_items i JOIN bills b ON b.id=i.bill_id "
            "WHERE b.%s AND date(b.ts)>=? GROUP BY b.doctor_id, i.name ORDER BY b.doctor_name, qty DESC LIMIT 150" % ok, (m1,))]
    ctx["stock_vs_sales"] = q(
        "SELECT m.name, m.min_stock, COALESCE((SELECT SUM(qty) FROM batches WHERE medicine_id=m.id AND COALESCE(quarantine,0)=0),0) stock, "
        "COALESCE((SELECT SUM(i.qty) FROM bill_items i JOIN bills b ON b.id=i.bill_id WHERE i.medicine_id=m.id AND b.%s "
        "AND date(b.ts)>=?),0) sold_30d FROM medicines m WHERE m.active=1 ORDER BY sold_30d DESC LIMIT 60" % ok, (d30,))
    a = alerts()
    ctx["low_stock"] = [{"name": r["name"], "qty": r["qty"], "min": r["min_stock"]} for r in a["low_stock"][:30]]
    ctx["expiring_or_expired"] = [{"name": e["name"], "batch": e["batch_no"], "expiry": e["expiry"], "qty": e["qty"],
                                   "expired": e["expired"]} for e in a["expiry"][:30]]
    return ctx


GEMINI_DEFAULT = "gemini-2.5-flash"


# ---------------------------------------------------------------- internet cutoff (Settings > Internet cutoff)
import ipaddress
REMOTE_HDRS = ("X-Forwarded-For", "CF-Connecting-IP", "X-Real-IP", "True-Client-IP", "Forwarded", "Via")


def is_lan_host(h):
    """LAN, loopback, .local naam ya private IP: haan. Bahar ka IP ya domain: nahi."""
    h = (h or "").strip().strip("[]").lower().split("%")[0]
    if h in ("localhost", "") or h.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def cutoff_on():
    """Settings > Internet cutoff ON hai?"""
    with LOCK:
        r = q("SELECT v FROM settings WHERE k='internet_cutoff'", one=True)
    return bool(r) and r["v"] == "1"


def cut_off_for(url):
    """Internet band ON ho aur ye call bahar ke host par jaati ho: True (LAN ki call chalti rehti hai)."""
    if not cutoff_on():
        return False
    u = str(url or "")
    if "://" not in u:
        u = "http://" + u
    host = urlparse(u).hostname or ""
    return not (host and is_lan_host(host))


def net_guard(url):
    """Bahar ki call se pehle: band ho to ApiError."""
    if cut_off_for(url):
        raise ApiError(503, "Internet band hai (Settings > Internet cutoff ON). Ye kaam internet ke bina nahi hota.")


def request_is_remote(ip, headers):
    """Proxy/tunnel ke headers hon, ya IP LAN ka na ho: bahar se aayi request."""
    if any(headers.get(h) for h in REMOTE_HDRS):
        return True
    return not is_lan_host(ip)


LAN_BLOCK_HDRS = ("cf-ray", "cf-connecting-ip", "x-forwarded-for")


def request_is_lan(ip, headers):
    """5.9 lan: client IP private ya loopback ho AUR koi Cloudflare/proxy header na ho (tunnel par false)."""
    try:
        addr = ipaddress.ip_address(str(ip or "").strip().strip("[]").split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if not (addr.is_private or addr.is_loopback):
        return False
    names = {str(k).lower() for k in (headers.keys() if headers is not None else ())}
    return not (names & set(LAN_BLOCK_HDRS))


def gemini_base():
    return os.environ.get("MEDSTORE_GEMINI_BASE") or "https://generativelanguage.googleapis.com"


def gemini_models(S):
    net_guard(gemini_base())
    key = (S.get("gemini_key") or "").strip()
    if not key:
        raise ApiError(400, "Pehle Gemini key daalein")
    req = urllib.request.Request(gemini_base() + "/v1beta/models?pageSize=100", headers={"x-goog-api-key": key})
    try:
        with unlocked():
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise ApiError(502, "Gemini key theek nahi ya Google ne mana kiya (%s)" % e.code)
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Internet nahi hai")
    out = []
    for m in data.get("models", []):
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        nm = m["name"].replace("models/", "")
        low = nm.lower()
        if any(w in low for w in ("embedding", "aqa", "imagen", "veo", "tts", "image", "live", "native-audio", "robotics", "computer-use", "learnlm")):
            continue
        if "flash-lite" in low or "flash-8b" in low:
            tag, rank = "Free - sab se zyada limit (tez, sasta)", 0
        elif "flash" in low:
            tag, rank = "Free (rozana limit), zyada istemal par paid", 1
        elif "pro" in low:
            tag, rank = "Zyada tar PAID (free mein bohat kam)", 3
        elif "gemma" in low:
            tag, rank = "Free (open model)", 2
        else:
            tag, rank = "Pata nahi - Google ki price list dekhein", 4
        out.append({"name": nm, "label": m.get("displayName") or nm, "tag": tag, "rank": rank, "preview": "preview" in low or "exp" in low})
    out.sort(key=lambda r: (r["rank"], r["preview"], r["name"]))
    return out


GEMINI_BUSY = (429, 500, 502, 503, 504)   # model busy / high demand / free limit: dusra model try karein


# ---------------------------------------------------------------- 5.9 W2b: har kaam (job) ka apna Gemini model order
GEMINI_ROUTE_DEFAULT = {
    "rx_read": ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"],
    "pack_read": ["gemini-2.5-flash", "gemini-flash-latest"],
    "invoice_read": ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"],
    "ai_ask": ["gemini-2.5-flash", "gemini-flash-latest"],
}
GEMINI_REFUSE = ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "OTHER")


def gemini_route_models(S, job):
    """Settings 'gemini_routes' (JSON, jaise {"rx_read": ["gemini-2.5-flash", ...]}); khali ho to GEMINI_ROUTE_DEFAULT."""
    lst = None
    try:
        allr = json.loads(S.get("gemini_routes") or "{}")
        if isinstance(allr, dict):
            lst = allr.get(job)
    except (ValueError, TypeError):
        lst = None
    if not isinstance(lst, list) or not any(str(m or "").strip() for m in lst):
        lst = GEMINI_ROUTE_DEFAULT.get(job) or []
    out = []
    for m in lst:
        m = str(m or "").strip()[:80]
        if m and m not in out:
            out.append(m)
    return out


def gemini_refused(res):
    """Model ne jawab nahi diya (khali, ya safety wajah se band) to agla model try hota hai."""
    try:
        c = (res.get("candidates") or [None])[0] or {}
        txt = "".join(str(p.get("text") or "") for p in ((c.get("content") or {}).get("parts") or []))
        return (not txt.strip()) or str(c.get("finishReason") or "").upper() in GEMINI_REFUSE
    except (AttributeError, TypeError, IndexError):
        return True


def gemini_route(S, job, body):
    """Har kaam ka apna model order. Busy / 5xx / 404 par gemini_post khud agla model chalata hai (silent fallback).
    Model jawab de magar khali ya SAFETY wajah se band ho to usi ke AGLE model par jata hai (jo model jawab de chuka
    wo dobara nahi poochha jata). Akhri nakami caller ke error mein jaati hai."""
    rest = gemini_route_models(S, job)
    if not rest:
        return gemini_post(S, body)
    while True:
        info = {}
        res = gemini_post(S, body, route=rest, info=info)
        if not gemini_refused(res):
            return res
        used = info.get("model")
        if used not in rest or rest.index(used) + 1 >= len(rest):
            return res
        rest = rest[rest.index(used) + 1:]


def gemini_post(S, body, route=None, info=None):
    """generateContent. (1) Saved model 404 (band/naam badla) ho to Flash models baari baari, phir Google ki live list.
    (2) Model busy (503 high demand, 429 limit, 5xx) ho to dusre model par chala jata hai, aur list khatam hone par
    thori der baad 2 round tak dobara koshish. Busy wajah se model Settings mein nahi badalta (agli dafa pehle wahi try hoga)."""
    net_guard(gemini_base())
    key = (S.get("gemini_key") or "").strip()
    first = (route or [None])[0]
    saved = (first or S.get("gemini_model") or GEMINI_DEFAULT).strip()
    extra = [m for m in (route or [])[1:] if m and m != saved]
    order = [saved] + extra + [m for m in ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-lite") if m != saved and m not in extra]
    tried, live_done, saw404, last404, last_busy = set(), False, False, None, None
    rounds, total, i = 0, 0, 0
    while True:
        if i >= len(order):
            if last_busy is None or rounds >= 2:
                break
            rounds += 1
            tried, i = set(), 0
            with unlocked():
                time.sleep(2 * rounds)
            continue
        model = order[i]
        i += 1
        if model in tried:
            continue
        tried.add(model)
        total += 1
        if total > 14:
            break
        url = "%s/v1beta/models/%s:generateContent" % (gemini_base(), model)
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with unlocked():
                with urllib.request.urlopen(req, timeout=90) as r:
                    res = json.loads(r.read().decode())
            if route is None and saw404 and model != saved:
                x("INSERT OR REPLACE INTO settings(k,v) VALUES('gemini_model',?)", (model,))
            if info is not None:      # kis model ne jawab diya (gemini_route refusal par agla model isi se chalata hai)
                info["model"] = model
            return res
        except urllib.error.HTTPError as e:
            if e.code == 404:
                saw404, last404 = True, model
                if not live_done:          # ek dafa Google ki list se naye chalne wale models shamil karein
                    live_done = True
                    try:
                        for m in gemini_models(S):
                            if m["rank"] <= 1 and not m["preview"] and m["name"] not in order:
                                order.append(m["name"])
                    except ApiError:
                        pass
                continue
            if e.code in GEMINI_BUSY:
                last_busy = (e.code, model)
                continue
            try:
                msg = json.loads(e.read().decode()).get("error", {}).get("message", "")
            except Exception:
                msg = ""
            msg = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "***", msg)[:220]
            hint = {400: "Key galat ya request theek nahi", 401: "Key galat hai", 403: "Key ko is service ki ijazat nahi (Google AI Studio se nayi key banayein, Gmail wali)"}.get(e.code, "Google ne mana kiya")
            raise ApiError(502, "Gemini (%s): %s. %s" % (e.code, hint, msg))
    if last_busy is not None:
        raise ApiError(502, "Gemini ke models abhi busy hain (%s, %s). Thori der baad dobara koshish karein." % (last_busy[0], last_busy[1]))
    raise ApiError(502, "Gemini (404): koi model nahi chala (aakhri try: %s). Settings mein 'Models dekhein' dabayein aur list se model chunein." % (last404 or saved))


def gemini_text(S, system, user_text, history=None, job=None):
    """history=[{"role":"user"|"model","text":"..."},...] earlier turns newest-last"""
    key = (S.get("gemini_key") or "").strip()
    if not key:
        raise ApiError(400, "Pehle Settings mein Gemini key daalein (aistudio.google.com se free)")
    contents = []
    for h in (history or []):
        contents.append({"role": h["role"], "parts": [{"text": str(h["text"])}]})
    contents.append({"role": "user", "parts": [{"text": user_text}]})
    body = {"system_instruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.2}}
    try:
        resp = gemini_route(S, job, body) if job else gemini_post(S, body)
        cands = resp.get("candidates") or []
        if not cands:
            why = (resp.get("promptFeedback") or {}).get("blockReason") or "unknown"
            raise ApiError(502, "Gemini ne jawab nahi diya (wajah: %s). Sawal ko thora badal kar dobara poochein" % why)
        parts = (cands[0].get("content") or {}).get("parts") or []
        txt = "".join(p.get("text", "") for p in parts).strip()
        if not txt:
            raise ApiError(502, "Gemini ne khali jawab diya (%s). Dobara try karein" % (cands[0].get("finishReason") or "khali"))
        return txt
    except ApiError:
        raise
    except urllib.error.HTTPError as e:
        raise ApiError(502, "Gemini ne mana kiya (%s). %s" % (e.code, "Free limit khatam ho gayi, thori der baad try karein" if e.code == 429 else "Key ya model check karein (Settings > Gemini model dropdown)"))
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Internet ya Gemini tak rabta nahi hua. Baad mein dobara try karein")
    except (KeyError, IndexError, ValueError):
        raise ApiError(502, "Gemini ka jawab samajh nahi aaya. Sawal thoda badal kar dobara poochein")


def _oracle_url():
    env_u = (os.environ.get("MEDSTORE_ORACLE_URL") or "").strip().rstrip("/")   # sirf tests / khas setup ke liye
    if env_u:
        return env_u
    try:
        return (json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8")).get("oracle_url") or "").strip().rstrip("/")
    except (OSError, ValueError):
        return ""


def _link_file():
    return os.environ.get("MEDSTORE_LINK_FILE") or os.path.join(BASE, "pc_link.txt")   # MEDSTORE_LINK_FILE: sirf tests


def _link_code():
    try:
        return open(_link_file(), encoding="utf-8").read().strip()
    except OSError:
        return ""


def _oracle_call(path, obj):
    base = _oracle_url()
    if not base:
        raise ApiError(400, "Oracle ka link vendor_info.json mein nahi hai")
    net_guard(base)
    req = urllib.request.Request(base + path, data=json.dumps(obj).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error") or ""
        except Exception:
            msg = ""
        raise ApiError(400, msg or "Oracle ne mana kiya (%s)" % e.code)
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Oracle server tak internet se rabta nahi hua")



# ---------------------------------------------------------------- Oracle band ho to (online link server)
ORACLE_DOWN_MSG = ("Oracle (online link server) abhi jawab nahi de raha. Google ke liye Settings > Google account mein "
                   "apna Google Client ID aur Client Secret bhar dein, ya Oracle wapas aane par dobara koshish karein.")
LOGIN_ORACLE_DOWN_MSG = ("Oracle abhi band hai, is liye Google se login nahi ho sakta. Username aur password se login karein "
                         "(ye Oracle ke bina chalta hai).")
ORACLE_HEALTH = {"at": 0.0, "up": None}     # Oracle ki aakhri jaanch; 2 minute tak yaad rakhte hain (Oracle par bojh kam)


def _tunnel_log_path():
    return os.environ.get("MEDSTORE_TUNNEL_LOG") or os.path.join(BASE, "tunnel_log.txt")


def current_tunnel_url():
    """Qadam MedStore.bat ke Cloudflare tunnel ka abhi ka link (tunnel_log.txt se). Nahi mila to ''."""
    try:
        txt = open(_tunnel_log_path(), encoding="utf-8", errors="replace").read()
    except OSError:
        return ""
    found = re.findall(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", txt)
    return found[-1] if found else ""


def oracle_up():
    """Oracle chal raha hai? True / False. None = pata nahi (Oracle ka link nahi, ya Internet band hai)."""
    base_u = _oracle_url()
    if not base_u or cut_off_for(base_u):
        return None
    if ORACLE_HEALTH["up"] is not None and time.time() - ORACLE_HEALTH["at"] < 120:
        return ORACLE_HEALTH["up"]
    up = False
    try:
        with unlocked():
            with urllib.request.urlopen(base_u + "/gw/health", timeout=6) as r:
                up = r.status == 200
    except Exception:
        up = False
    ORACLE_HEALTH.update(at=time.time(), up=up)
    return up


def outside_info():
    """Bahar ke logon ke liye link. Oracle chal raha ho to purana duckdns link. Band ho to Settings ka 'Bahar ka link'
    (pakka), warna Cloudflare ka abhi wala link (PC restart par badal jata hai)."""
    up = oracle_up()
    try:
        remote = (settings().get("remote_link") or "").strip().rstrip("/")
    except Exception:
        remote = ""
    direct = current_tunnel_url()
    if up is True:
        share, advice = _oracle_url(), "Oracle chal raha hai: bahar ke logon ko ye (duckdns) link dein."
    elif remote:
        share, advice = remote, "Ye Settings ka 'Bahar ka link' hai: bahar ke logon ko ye pakka link dein."
    elif direct:
        share = direct
        advice = ("Ye Cloudflare link hai, PC restart par badal jata hai. Pakka link ke liye Settings > Bahar ka link "
                  "mein apna https address likhein.")
    else:
        share = ""
        advice = "Abhi bahar ka koi link nahi chal raha. Qadam MedStore.bat chalayein (Cloudflare link ban jayega)."
    if up is False:
        advice = "Oracle abhi band hai. " + advice
    return {"oracle_up": up, "share": share, "direct": direct, "remote_link": remote, "advice": advice}


def ai_ask(u, question, history=None):
    """history=[{"role":"user"|"model","text":"..."},...] from client for multi-turn"""
    need(u, "see_profit")
    question = (question or "").strip()
    if len(question) < 3:
        raise ApiError(400, "Sawal likhein")
    ctx = ai_context()
    hist_in = list(history or [])[-12:]  # last 6 exchanges max
    if not hist_in:
        # first turn: include full data context
        user_msg = "DATA:\n%s\n\nQUESTION:\n%s" % (json.dumps(ctx, separators=(",", ":")), question[:600])
    else:
        # follow-up: append data to first user msg if missing
        first_u = next((i for i, h in enumerate(hist_in) if h["role"] == "user"), None)
        if first_u is not None and not hist_in[first_u]["text"].startswith("DATA:"):
            hist_in[first_u] = dict(hist_in[first_u],
                text="DATA:\n%s\n\nQUESTION:\n%s" % (json.dumps(ctx, separators=(",", ":")), hist_in[first_u]["text"][:400]))
        user_msg = question[:600]
    text = gemini_text(settings(), AI_SYSTEM, user_msg, history=hist_in, job="ai_ask")
    audit(u["username"], "ai_ask", question[:100])
    return {"answer": text}


# --------------- data import via Gemini ---------------
IMPORT_SYSTEM = (
    "You are a data-import assistant for a pharmacy management system. "
    "The user will paste raw data (CSV, Excel text, old software export, plain list, etc.) "
    "and tell you what it contains (medicines, doctors, suppliers, or stock). "
    "Return ONLY valid JSON — no markdown, no explanation — matching the requested target_type schema. "
    "Schema for medicines: [{name,generic,barcode,unit,min_stock,strip_size,box_size},...] "
    "Schema for doctors: [{name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct},...] "
    "Schema for suppliers: [{name,phone,address,email},...] "
    "Schema for stock: [{name,batch_no,expiry(YYYY-MM),cost,price,qty,supplier},...] "
    "Guess missing fields from context. barcode only if clearly present. "
    "strip_size = tablets per strip (e.g.10), box_size = tablets per box (e.g.100). "
    "Return empty array [] if data cannot be parsed."
)


def import_via_gemini(u, raw_text, target_type):
    need_admin(u)
    return import_ai_rows(raw_text, target_type)


def import_ai_rows(raw_text, target_type):
    """Gemini se file ki lines (dict list). Admin ka import aur purane software ki auto file, dono yahin se."""
    if target_type not in ("medicines", "doctors", "suppliers", "stock"):
        raise ApiError(400, "target_type galat hai")
    if not raw_text or len(raw_text.strip()) < 5:
        raise ApiError(400, "Data khali hai")
    prompt = "TARGET_TYPE: %s\n\nRAW_DATA:\n%s" % (target_type, raw_text[:8000])
    raw = gemini_text(settings(), IMPORT_SYSTEM, prompt)
    # strip optional markdown fences
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
    try:
        rows = json.loads(raw)
    except (ValueError, TypeError):
        raise ApiError(502, "Gemini ka jawab JSON nahi tha. Dobara try karein ya data format thoda saaf karein")
    if not isinstance(rows, list):
        raise ApiError(502, "Gemini ne list nahi di. Dobara try karein")
    return {"rows": rows, "count": len(rows)}


def import_apply(u, target_type, rows):
    """Actually save imported rows into the database."""
    need_admin(u)
    guard()
    saved, skipped = 0, 0
    if target_type == "medicines":
        for r in rows:
            nm = (r.get("name") or "").strip()
            if not nm:
                skipped += 1; continue
            exists = q("SELECT id FROM medicines WHERE name=? AND active=1", (nm,), one=True)
            if exists:
                skipped += 1; continue
            mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,strip_size,box_size) VALUES(?,?,?,?,?,?,?)",
                    (nm, r.get("generic",""), r.get("barcode") or None, r.get("unit",""),
                     int(num(r.get("min_stock",0))), int(num(r.get("strip_size",0))), int(num(r.get("box_size",0)))))
            saved += 1
    elif target_type == "doctors":
        for r in rows:
            nm = (r.get("name") or "").strip()
            if not nm:
                skipped += 1; continue
            if q("SELECT id FROM doctors WHERE name=? AND active=1", (nm,), one=True):
                skipped += 1; continue
            x("INSERT INTO doctors(name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,active) VALUES(?,?,?,?,?,?,?,?,?,1)",
              (nm, r.get("reg_no",""), r.get("mobile",""), r.get("email",""), r.get("hospital",""),
               r.get("timing",""), num(r.get("discount_pct",0)), num(r.get("share_pct",0)), "sale"))
            saved += 1
    elif target_type == "suppliers":
        for r in rows:
            nm = (r.get("name") or "").strip()
            if not nm:
                skipped += 1; continue
            if q("SELECT id FROM suppliers WHERE name=?", (nm,), one=True):
                skipped += 1; continue
            x("INSERT INTO suppliers(name,phone,address,email) VALUES(?,?,?,?)",
              (nm, r.get("phone",""), r.get("address",""), r.get("email","")))
            saved += 1
    elif target_type == "stock":
        for r in rows:
            nm = (r.get("name") or "").strip()
            if not nm:
                skipped += 1; continue
            med = q("SELECT id FROM medicines WHERE name=? AND active=1", (nm,), one=True)
            if not med:
                mid = x("INSERT INTO medicines(name) VALUES(?)", (nm,))
            else:
                mid = med["id"]
            qty, cost, price = num(r.get("qty",0)), num(r.get("cost",0)), num(r.get("price",0))
            if qty <= 0:
                skipped += 1; continue
            batch_no = (r.get("batch_no") or "IMPORT").strip()
            exp = "2099-12-31"
            try:
                exp = norm_expiry(str(r.get("expiry") or ""))
            except (ApiError, ValueError):
                pass
            x("INSERT INTO batches(medicine_id,batch_no,expiry,cost,price,qty,created) VALUES(?,?,?,?,?,?,?)",
              (mid, batch_no, exp, cost, price, qty, now()))
            x("INSERT INTO purchases(ts,medicine_id,batch_id,qty,cost,user,invoice_no) SELECT ?,?,id,?,?,'import','' FROM batches WHERE medicine_id=? AND batch_no=? ORDER BY id DESC LIMIT 1",
              (now(), mid, qty, cost, mid, batch_no))
            saved += 1
    audit(u["username"], "import_apply", "%s: %d saved %d skipped" % (target_type, saved, skipped))
    return {"saved": saved, "skipped": skipped}


_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def loose_expiry(s):
    """Supplier invoice ki expiry ko MM/YYYY banata hai: JUL/2031, JUL-31, July 2031 -> 07/2031; 07/2031, 07/31 -> 07/2031;
    2031-07 aur 2031-07-15 jaise hain waise (norm_expiry inhe samajhta hai). Samajh na aaye to khali string:
    line review mein jati hai (expiry nahi parhi)."""
    t = re.sub(r"\s+", " ", str(s or "")).strip().lower()
    if not t:
        return ""
    m = re.fullmatch(r"([a-z]{3,9})\.?\s*[/\-. ]?\s*(\d{4}|\d{2})", t)
    if m and m.group(1)[:3] in _MONTHS:
        mo, yy = _MONTHS.index(m.group(1)[:3]) + 1, m.group(2)
    else:
        m = re.fullmatch(r"(\d{1,2})\s*[/\-.]\s*(\d{4}|\d{2})", t)
        if not m:
            return t if re.fullmatch(r"\d{4}-\d{1,2}(?:-\d{1,2})?", t) else ""
        mo, yy = int(m.group(1)), m.group(2)
    if not 1 <= mo <= 12:
        return ""
    return "%02d/%s" % (mo, yy if len(yy) == 4 else "20" + yy)


_UNIT_WORDS = {"mg", "gm", "g", "ml", "mcg", "iu", "x"}


def _name_nums(s):
    return set(re.findall(r"\d+(?:\.\d+)?", str(s or "")))


def _name_words(s):
    t = re.sub(r"\d+(?:\.\d+)?\s*(?:mg|gm|g|ml|mcg|iu|%)?", " ", str(s or "").lower())
    return {w for w in re.findall(r"[a-z]{2,}", t) if w not in _UNIT_WORDS}


def same_medicine(inv_name, inv_pack, stored_name):
    """Kya invoice ki line dukaan ki wahi dawai hai? Lafz aur strength dono milne chahiye.
    'TRAVOCORT CREAM' + pack 10GM = 'Travocort Cream 10gm': haan. 'Novex Brufen' / 'Novex Brufen Forte': nahi.
    'Panadol 500mg' / 'Panadol 250mg': nahi. Strength naam ya pack mein saaf ho to hi match hota hai."""
    a = re.sub(r"\s+", " ", str(inv_name or "")).strip().lower()
    b = re.sub(r"\s+", " ", str(stored_name or "")).strip().lower()
    if not a or not b:
        return False
    if not (_name_nums(a) <= _name_nums(b) and _name_nums(b) <= (_name_nums(a) | _name_nums(inv_pack))):
        return False
    if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.92:
        return True
    wa, wb = _name_words(a), _name_words(b)
    return bool(wa) and wa == wb


INV_QUEUE_MSG = ("Invoice queue mein rakh li gayi. AI ya internet wapas aate hi khud parh kar stock mein chadh jayegi "
                 "(ya review mein dikhegi). Chahein to lines khud bhi likh sakte hain.")
INV_BUSY_MSG = "Ye invoice abhi parhi ja rahi hai. Thori der baad khud stock mein chadh jayegi."
INV_RETRY_SEC = 300      # queue: ek photo par dobara koshish har 5 minute baad
INV_MAX_TRIES = 12       # ... aur 1 ghante mein band (AI ki key ka bekaar kharcha na ho; button se phir chal sakti hai)
INV_BUSY = set()         # invoice ids par abhi kaam chal raha hai: UI aur queue ek hi photo ko dobara na parhen
INV_NEXT, INV_TRIES = {}, {}
INV_SYS = {"username": "queue", "role": "admin", "perms": []}   # background queue ka user (audit mein "queue")


def inv_busy_call(iid, fn, *a):
    """Ek invoice par ek waqt ek hi kaam: UI aur queue dono ek photo ko dobara nahi parhte, is liye stock mein entry dohri nahi hoti."""
    if iid in INV_BUSY:
        return {"queued": True, "busy": True, "message": INV_BUSY_MSG, "status": "busy", "auto": False, "added": [],
                "pending": [], "lines": [], "total": 0}
    INV_BUSY.add(iid)
    try:
        return fn(*a)
    finally:
        INV_BUSY.discard(iid)


def invoice_read(r):
    """Photo se invoice ka data. (1) Settings ki Gemini key, agar hai aur AI chal raha ho. (2) Is PC ka local OCR
    (Windows, bina account ke) aur rule parser. Dono nakam hon to (None, ''), aur invoice queue mein chali jati hai."""
    S_ = settings()
    if (S_.get("gemini_key") or "").strip():
        try:
            res = gemini_extract(S_, r["path"], r["mime"], job="invoice_read")
            if isinstance(res, dict) and res.get("lines"):
                return res, "gemini"
        except Exception as e:
            print("Invoice AI:", e)
    try:
        with unlocked():     # OCR ka subprocess: is dauran billing na ruke
            res = intel.local_invoice(r["path"], r["mime"])
        if isinstance(res, dict) and res.get("lines"):
            return res, "local"
    except Exception as e:
        print("Invoice local reader:", e)
    return None, ""


def invoice_extract(u, iid):
    r = invoice_row(iid)
    if r["status"] == "posted":
        raise ApiError(400, "Ye invoice pehle hi stock mein chadh chuki hai")
    if r["extracted"] and any(e.get("posted") for e in (json.loads(r["extracted"]).get("lines", []) or [])):
        raise ApiError(400, "Is invoice ki kuch lines stock mein chadh chuki hain, is liye dobara nahi parha ja sakta. Baqi lines review se likhein")
    data, source = invoice_read(r)
    if not data:   # AI aur local reader dono nahi chale: photo queue mein, user ko error nahi dikhta
        if not r["extracted"]:
            x("UPDATE invoice_images SET status='queued' WHERE id=?", (iid,))
        return {"queued": True, "status": "queued" if not r["extracted"] else r["status"], "source": "", "invoice_no": "",
                "date": "", "supplier": "", "lines": [], "message": INV_QUEUE_MSG}
    meds = q("SELECT id, name FROM medicines WHERE active=1")
    low = [m["name"].lower() for m in meds]
    lines = []
    for ln in (data.get("lines") or []):
        name = str(ln.get("name") or "").strip()
        if not name:
            continue
        qty, cost, amt = num(ln.get("qty")), num(ln.get("cost")), ln.get("amount")
        dpc = min(max(num(ln.get("discount_pct")), 0.0), 100.0)
        net = cost * (1 - dpc / 100.0)
        item = {"name": name, "qty": qty, "cost": cost, "batch_no": str(ln.get("batch_no") or "").strip(), "expiry": "",
                "mrp": num(ln.get("mrp")), "barcode": re.sub(r"\s", "", str(ln.get("barcode") or "")),
                "pack": str(ln.get("pack") or "")[:40], "disc_pct": dpc,
                "check": bool(amt) and qty > 0 and cost > 0 and abs(qty * net - num(amt)) > max(1.0, 0.02 * num(amt))}
        if not qty or not cost:
            item["check"] = True
        ex0 = loose_expiry(ln.get("expiry"))
        try:
            item["expiry"] = norm_expiry(ex0) if ex0 else ""
        except ApiError:
            item["expiry"] = ""
        mt = difflib.get_close_matches(name.lower(), low, n=1, cutoff=0.6)
        if mt:
            m = meds[low.index(mt[0])]
            item["match_id"], item["match_name"] = m["id"], m["name"]
        lines.append(item)
    out = {"invoice_no": data.get("invoice_no") or "", "date": data.get("date") or "", "supplier": data.get("supplier") or "", "lines": lines,
           "source": source}
    x("UPDATE invoice_images SET extracted=?, status='extracted' WHERE id=?", (json.dumps(out), iid))
    audit(u["username"], "invoice_extract", "invoice %d lines %d" % (iid, len(lines)))
    return out


def invoice_post(u, iid, d):
    need(u, "invoices")
    guard()
    res = post_invoice_lines(u, iid, d.get("lines") or [], d.get("invoice_no", ""), d.get("supplier_id"), lock_check=True,
                             unstock_cut=(d.get("unstock_cut") is None or flag_on(d.get("unstock_cut"))))
    return {"posted": res["posted"], "unstock_cut_done": res["unstock_cut_done"], "unstock_pending_left": res["unstock_pending_left"]}


def post_invoice_lines(u, iid, lines, invoice_no, supplier_id, lock_check=True, unstock_cut=True):
    """Invoice ki lines stock mein daalna. Jo line chadh jaye wo extracted list mein 'posted' ho jati hai,
    taake dobara chadhne ya adhoori post par double entry na ho. Sab lines chadh jayen to invoice posted hoti hai."""
    r = invoice_row(iid)
    if r["status"] == "posted":
        raise ApiError(400, "Ye invoice pehle hi stock mein chadh chuki hai")
    if not lines:
        raise ApiError(400, "Koi line nahi hai")
    data = json.loads(r["extracted"]) if r["extracted"] else {}
    ext = data.get("lines", []) if isinstance(data, dict) else []
    done_ext = {i for i, e in enumerate(ext) if e.get("posted")}
    supplier_id = supplier_id or r["supplier_id"]
    if lock_check and u["role"] != "admin" and settings().get("invoice_edit_by_operator") == "0" and ext:
        if len(lines) != len(ext) - len(done_ext):
            raise ApiError(403, "Admin ne lines badalna band kiya hua hai")
        for ln in lines:
            ix = ln.get("ext")
            e = ext[ix] if isinstance(ix, int) and 0 <= ix < len(ext) and ix not in done_ext else None
            if not e or abs(num(ln.get("qty")) - e["qty"]) > 1e-9 or abs(num(ln.get("cost")) - e["cost"]) > 1e-9 \
                    or (ln.get("name") or "").strip().lower() not in {e["name"].strip().lower(), str(e.get("match_name") or "").strip().lower()}:
                raise ApiError(403, "Admin ne naam, quantity aur rate badalna band kiya hua hai. Sirf batch aur expiry likh sakte hain")
    # pehle sab check, taake adhoori post na ho
    seen_ext = set()
    for i, ln in enumerate(lines, 1):
        ix0 = ln.get("ext")
        if isinstance(ix0, int):
            if ix0 in done_ext or ix0 in seen_ext:
                raise ApiError(400, "Line %d: ye line pehle hi stock mein chadh chuki hai, ya isi request mein do dafa bheji gayi" % i)
            seen_ext.add(ix0)
        if not (ln.get("medicine_id") or (ln.get("new_name") or "").strip()):
            raise ApiError(400, "Line %d: medicine chunein ya nayi ka naam likhein" % i)
        if not (ln.get("batch_no") or "").strip():
            raise ApiError(400, "Line %d: batch number likhein (invoice par nahi to khud likhein)" % i)
        if (settings().get("shop_type") or "pharmacy") != "mobile" or str(ln.get("expiry") or "").strip():
            norm_expiry(ln.get("expiry"))
        if num(ln.get("qty")) <= 0 or num(ln.get("price")) < 0:
            raise ApiError(400, "Line %d: quantity zaroori hai" % i)
        if (settings().get("shop_type") or "pharmacy") == "mobile" and len(imei_list(ln["batch_no"])) != int(round(num(ln.get("qty")))):
            raise ApiError(400, "Line %d: IMEI ki tadad aur quantity barabar honi chahiye" % i)
    mobile = (settings().get("shop_type") or "pharmacy") == "mobile"
    done = 0
    cut_tot_, touched_ = 0.0, set()   # 5.9: stock se zyada bikri ka hisaab (invoice ki sab lines ka total)
    for ln in lines:
        mid = ln.get("medicine_id")
        if not mid:
            nm = ln["new_name"].strip()
            ex_m = q("SELECT id FROM medicines WHERE LOWER(name)=LOWER(?) AND active=1 ORDER BY id LIMIT 1", (nm,), one=True)
            if ex_m:   # same naam ki dawai pehle se hai (ya isi invoice ki doosri line): nayi dobara nahi banti
                mid = ex_m["id"]
            else:
                bc0 = re.sub(r"\s", "", str(ln.get("barcode") or ""))
                if bc0 and q("SELECT 1 FROM medicines WHERE barcode=?", (bc0,), one=True):
                    bc0 = ""
                mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,supplier_id) VALUES(?,?,?,?,?,?)",
                        (nm, "", bc0 or None, "", 0, supplier_id or None))
        bc = re.sub(r"\s", "", str(ln.get("barcode") or ""))
        if bc and ln.get("medicine_id"):   # barcode: sirf wo jo abhi khali ho aur kisi aur dawa par na ho
            cur_m = q("SELECT barcode FROM medicines WHERE id=?", (mid,), one=True)
            if cur_m and not (cur_m["barcode"] or "").strip() and not q("SELECT 1 FROM medicines WHERE barcode=? AND id<>?", (bc, mid), one=True):
                x("UPDATE medicines SET barcode=? WHERE id=?", (bc, mid))
        touched_.add(mid)
        for bn in (imei_list(ln["batch_no"]) if mobile else [ln["batch_no"].strip()]):
            pc_ = purchase_core(u, {"medicine_id": mid, "batch_no": bn, "expiry": ln["expiry"], "cost": ln.get("cost"),
                                    "price": ln["price"], "qty": 1 if mobile else ln["qty"], "supplier_id": supplier_id,
                                    "invoice_no": invoice_no, "mrp": ln.get("mrp"), "pack": ln.get("pack"),
                                    "disc_pct": ln.get("disc_pct"), "warranty": ln.get("warranty"), "unstock_cut": unstock_cut})
            cut_tot_ += pc_.get("unstock_cut_done", 0)
        done += 1
        ix = ln.get("ext")
        if isinstance(ix, int) and 0 <= ix < len(ext) and ix not in done_ext:
            ext[ix]["posted"] = 1          # line ek dafa stock mein ja chuki: dobara nahi chadhegi
            done_ext.add(ix)
            x("UPDATE invoice_images SET extracted=? WHERE id=?", (json.dumps(data), iid))
    all_done = (not ext) or all(e.get("posted") for e in ext)
    status = "posted" if all_done else "extracted"
    x("UPDATE invoice_images SET status=?, invoice_no=?, supplier_id=? WHERE id=?", (status, invoice_no, supplier_id, iid))
    audit(u["username"], "invoice_post", "invoice %d -> %d lines to stock%s" % (iid, done, "" if all_done else " (baqi lines review mein)"))
    pend_tot_ = round(sum(unstock_pending(m_) for m_ in touched_), 4)   # 5.9: is invoice ki dawaiyon ka baaqi overflow
    return {"posted": done, "status": status, "ext": sorted(done_ext),
            "unstock_cut_done": round(cut_tot_, 4), "unstock_pending_left": pend_tot_}


def invoice_auto(u, iid):
    """Invoice ki photo: AI parhe, phir jo lines pakki hon wo khud stock mein chadh jayen (naye naam par nayi dawai bhi).
    Bechne ki rate na mile to line price 0 par stock mein chadhti hai (rate baad mein likhein). Shak wali line (batch ya
    expiry nahi, rakam ka hisaab nahi, naam nahi milta, MRP se zyada rate, isi invoice ka batch pehle chadh chuka) review
    mein jati hai, wajah ke saath. AI ke liye Settings ki apni Gemini key hi istemal hoti hai."""
    need(u, "invoices")
    guard()
    if (settings().get("invoice_auto_post") or "1") != "1":
        raise ApiError(400, "Invoice se khud stock chadhana band hai (Settings mein chalayein)")
    r = invoice_row(iid)
    if r["status"] == "posted":
        raise ApiError(400, "Ye invoice pehle hi stock mein chadh chuki hai")
    out = invoice_extract(u, iid)
    if out.get("queued"):   # AI ya local reader nahi chala: invoice queue mein, baad mein khud parhi jayegi
        return {"queued": True, "message": out.get("message") or INV_QUEUE_MSG, "auto": False, "added": [], "pending": [],
                "total": 0, "status": out.get("status") or "queued", "invoice_no": "", "price_pending": 0}
    S_ = settings()
    margin = num(S_.get("default_margin_pct"))
    mobile = (S_.get("shop_type") or "pharmacy") == "mobile"
    today_s = today()
    invno = out.get("invoice_no") or r["invoice_no"] or ""
    ready, pending = [], []
    for i, ln in enumerate(out["lines"]):
        name, mid = ln["name"], ln.get("match_id")
        mname = ln.get("match_name") or ""
        why = []
        if ln["check"]:
            why.append("rakam ya quantity ka hisaab nahi milta")
        if not ln["batch_no"].strip():
            why.append("batch number nahi parha")
        if not ln["expiry"]:
            if not mobile:   # mobile phone ke invoice par expiry aksar nahi hoti (manual post mein bhi khali chal jati hai)
                why.append("expiry nahi parhi")
        elif ln["expiry"] < today_s:
            why.append("expire ho chuki hai")
        if not (ln["qty"] > 0 and ln["cost"] > 0):
            why.append("quantity ya rate nahi parha")
        if mobile and ln["batch_no"].strip():
            imeis = imei_list(ln["batch_no"])
            if len(imeis) != int(round(ln["qty"])):
                why.append("IMEI ki tadad quantity se nahi milti")
            elif not all(re.fullmatch(r"\d{15}", t) for t in imeis):
                why.append("IMEI 15 digit ka nahi parha")
        if mid and not same_medicine(name, ln.get("pack"), mname):
            why.append("milti julti dawai: %s (khud check karein)" % mname)
            mid = None
        if mid and invno and q("SELECT 1 FROM purchases p JOIN batches b ON b.id=p.batch_id WHERE p.medicine_id=? AND b.batch_no=? "
                               "AND p.invoice_no=? AND COALESCE(p.supplier_id,0)=COALESCE(?,0)",
                               (mid, ln["batch_no"].strip(), invno, r["supplier_id"]), one=True):
            why.append("ye batch is invoice (%s) ke saath pehle stock mein chadh chuka hai, dobara nahi chadhega" % invno)
        price = None
        if mid:
            lb = q("SELECT price FROM batches WHERE medicine_id=? ORDER BY id DESC LIMIT 1", (mid,), one=True)
            if lb and num(lb["price"]) > 0:
                price = num(lb["price"])
        if price is None and ln["mrp"] > 0:
            price = ln["mrp"]
        if price is None and margin > 0 and ln["cost"] > 0:
            price = round(ln["cost"] * (1 + margin / 100.0), 2)
        price_pending = price is None
        if price_pending:   # bechne ki rate invoice par nahi: stock mein price 0 se chadhta hai (Stock > Price lagana baqi)
            price = 0.0
        elif ln["mrp"] > 0 and price > ln["mrp"] + 0.005:
            why.append("bechne ki rate MRP (%g) se zyada hai" % ln["mrp"])
        elif price < ln["cost"] * (1 - ln["disc_pct"] / 100.0):
            why.append("bechne ki rate khareed se kam hai")
        if why:
            pending.append({"ext": i, "name": name, "batch_no": ln["batch_no"], "qty": ln["qty"], "why": why})
            continue
        ready.append({"ext": i, "name": mname if mid else name, "medicine_id": mid, "new_name": None if mid else name,
                      "batch_no": ln["batch_no"], "expiry": ln["expiry"], "qty": ln["qty"], "cost": ln["cost"], "price": price,
                      "barcode": ln.get("barcode") or "", "mrp": ln.get("mrp") or 0, "pack": ln.get("pack") or "",
                      "disc_pct": ln.get("disc_pct") or 0, "warranty": "", "price_pending": price_pending})
    res = {"posted": 0, "status": "extracted", "ext": []}
    if ready:
        try:
            res = post_invoice_lines(u, iid, ready, out.get("invoice_no") or r["invoice_no"] or "", r["supplier_id"], lock_check=False)
        except ApiError as err:
            # kisi line par stock ne mana kiya (jaise IMEI pehle se stock mein): jo line chadh chuki wo gini jaye.
            # Pehli ruki hui line review mein usi wajah ke saath; baqi usi ke peechhe ruki hui hain.
            now_ext = json.loads(invoice_row(iid)["extracted"] or "{}").get("lines", [])
            done_now = {i for i, e in enumerate(now_ext) if e.get("posted")}
            left = [a for a in ready if a["ext"] not in done_now]
            for k, a in enumerate(left):
                why_t = [err.msg] if k == 0 else ["pehle wali line ki wajah se ruki hui hai (usay theek karke dobara chalayein)"]
                pending.append({"ext": a["ext"], "name": a["name"], "batch_no": a["batch_no"], "qty": a["qty"], "why": why_t})
            ready = [a for a in ready if a["ext"] in done_now]
            res = {"posted": len(done_now), "status": "extracted", "ext": sorted(done_now)}
    byext = {a["ext"]: a for a in ready}
    added = []
    for ix in res["ext"]:
        a = byext.get(ix)
        if a:
            added.append({"name": a["name"], "batch_no": a["batch_no"], "expiry": a["expiry"], "qty": a["qty"],
                          "cost": a["cost"], "price": a["price"], "new": a["medicine_id"] is None,
                          "price_pending": bool(a.get("price_pending"))})
    audit(u["username"], "invoice_auto", "invoice %d: %d line stock mein, %d review mein" % (iid, len(added), len(pending)))
    return {"auto": bool(added), "added": added, "pending": pending, "total": len(out["lines"]),
            "status": invoice_row(iid)["status"], "invoice_no": out.get("invoice_no") or "",
            "price_pending": sum(1 for a in added if a["price_pending"]),
            "unstock_cut_done": res.get("unstock_cut_done", 0), "unstock_pending_left": res.get("unstock_pending_left", 0)}


def invoice_delete(u, iid):
    if u["role"] != "admin":
        raise ApiError(403, "Sirf admin invoice delete kar sakta hai")
    r = invoice_row(iid)
    base = r["path"] or ""
    for f in [base] + [os.path.join(os.path.dirname(base), n) for n in os.listdir(os.path.dirname(base))
                       if base and n.startswith(os.path.basename(base) + ".old")] if base else []:
        try:
            os.remove(f)
        except OSError:
            pass
    x("DELETE FROM invoice_images WHERE id=?", (iid,))
    audit(u["username"], "invoice_delete", "invoice %d %s" % (iid, r["filename"]))


def invoice_worker_loop():
    """Invoice queue: jo photo AI ya local reader se na padhi gayi (internet, key ya OCR nahi tha) wo 'queued' rehti hai.
    Ye loop har 30 second dekhta hai; photo parh jaye to khud stock mein chadh jati hai (Settings ka invoice_auto_post chalu ho to).
    Ek photo par har 5 minute baad, aur 1 ghante tak koshish. Error screen par nahi aata."""
    while True:
        time.sleep(30)
        try:
            with LOCK:
                on = (settings().get("invoice_auto_post") or "1") == "1"
                ids = [r["id"] for r in q("SELECT id FROM invoice_images WHERE status IN ('new','queued') ORDER BY id LIMIT 10")] if on else []
            for iid in ids:
                now_m = time.monotonic()
                if now_m < INV_NEXT.get(iid, 0) or INV_TRIES.get(iid, 0) >= INV_MAX_TRIES:
                    continue
                INV_NEXT[iid] = now_m + INV_RETRY_SEC
                INV_TRIES[iid] = INV_TRIES.get(iid, 0) + 1
                with LOCK:
                    try:
                        res = inv_busy_call(iid, invoice_auto, INV_SYS, iid)
                        if isinstance(res, dict) and not res.get("queued"):
                            INV_TRIES.pop(iid, None)
                    except ApiError as e:
                        print("Invoice queue %d: %s" % (iid, e.msg))
                    except Exception as e:
                        print("Invoice queue %d: %s" % (iid, e))
        except Exception as e:
            print("Invoice queue error:", e)


def scan_loop():
    while True:
        try:
            S = settings()
            d = (S.get("scan_inbox") or "").strip() or os.path.join(DATA, "scan_inbox")
            os.makedirs(os.path.join(d, "done"), exist_ok=True)
            for f in sorted(os.listdir(d)):
                p = os.path.join(d, f)
                if not os.path.isfile(p) or not f.lower().endswith((".jpg", ".jpeg", ".png", ".pdf", ".csv", ".xlsx", ".txt")):
                    continue
                if time.time() - os.path.getmtime(p) < 4:  # scanner may still be writing it
                    continue
                if f.lower().endswith((".csv", ".xlsx", ".txt")):   # 5.8: purane software ki export: khud import, report saath
                    stamp = "%d_%s" % (time.time(), f)
                    try:
                        with LOCK:
                            with open(p, "rb") as fh:
                                rep = auto_import_bytes(INV_SYS, fh.read(), f, True)["report"]
                    except ApiError as e:
                        rep = "%s: import nahi hua. %s" % (f, e.msg)
                    except Exception as e:
                        rep = "%s: import nahi hua (%s)" % (f, e)
                    with open(os.path.join(d, "done", stamp + ".report.txt"), "w", encoding="utf-8") as fh:
                        fh.write(rep)
                    shutil.move(p, os.path.join(d, "done", stamp))
                    continue
                with LOCK:
                    raw = open(p, "rb").read()
                    invoice_store("scanner", f, raw)
                shutil.move(p, os.path.join(d, "done", "%d_%s" % (time.time(), f)))
        except Exception as e:
            print("Scan inbox error:", e)
        time.sleep(10)


# ---------------------------------------------------------------- FBR / audit exports
def csv_bytes(headers, rows):
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return ("﻿" + s.getvalue()).encode("utf-8")


def export_csv(kind, qs):
    f, t = qs.get("from", [today()])[0], qs.get("to", [today()])[0]
    S = settings()
    if kind == "bills":
        rows = q("SELECT bill_no, ts, user_name, doctor_name, mr_no, patient, subtotal, discount_amt, total, paid, status, pay_method, note "
                 "FROM bills WHERE date(ts) BETWEEN ? AND ? ORDER BY id", (f, t))
        h = ["Bill No", "Date Time", "Operator", "Doctor", "MR No", "Patient", "Sub Total", "Discount", "Net Total", "Paid", "Status", "Payment", "Note"]
    elif kind == "items":
        rows = q("SELECT b.bill_no, b.ts, i.name, i.batch_no, i.expiry, i.qty, i.price, i.qty*i.price AS amount, b.status "
                 "FROM bill_items i JOIN bills b ON b.id=i.bill_id WHERE date(b.ts) BETWEEN ? AND ? ORDER BY b.id, i.id", (f, t))
        h = ["Bill No", "Date Time", "Medicine", "Batch", "Expiry", "Qty", "Rate", "Amount", "Bill Status"]
    elif kind == "purchases":
        rows = q("SELECT p.ts, COALESCE(s.name,''), p.invoice_no, m.name, b.batch_no, b.expiry, p.qty, p.cost, p.qty*p.cost AS amount, p.user "
                 "FROM purchases p JOIN medicines m ON m.id=p.medicine_id LEFT JOIN batches b ON b.id=p.batch_id "
                 "LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE date(p.ts) BETWEEN ? AND ? ORDER BY p.id", (f, t))
        h = ["Date Time", "Supplier", "Supplier Invoice", "Medicine", "Batch", "Expiry", "Qty", "Unit Cost", "Amount", "Entered By"]
    else:
        raise ApiError(404, "Aisi report nahi hai")
    data = [list(r.values()) for r in rows]
    head = ["%s | NTN: %s | %s se %s" % (S["hospital_name"], S.get("ntn") or "-", f, t)]
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(head)
    w.writerow(h)
    w.writerows(data)
    return ("download", "%s_%s_%s.xlsx" % (kind, f, t), xlsx_bytes([(kind, h, data)]),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def fbr_audit(qs):
    f, t = qs.get("from", [today()])[0], qs.get("to", [today()])[0]
    # Sync (5.8): har PC apne bills ka audit karta hai (FBR ki queue bhi isi PC par hai). Dusre PC ke bills ki id
    # yahan gap nahi lagti: "missing" wo id hai jo is PC ki database mein kisi bill ne nahi li.
    own = [r["id"] for r in q("SELECT id FROM bills WHERE origin=? ORDER BY id", (SYNC.dev,))]
    missing = []
    if own:
        have = set(r["id"] for r in q("SELECT id FROM bills"))
        missing = [i for i in range(own[0], own[-1] + 1) if i not in have]
    tot = q("SELECT COUNT(*) bills, COALESCE(SUM(CASE WHEN status NOT IN ('CANCELLED','TEST') THEN total END),0) sales, "
            "SUM(status='CANCELLED') cancelled, COALESCE(SUM(CASE WHEN status='CANCELLED' THEN total END),0) cancelled_value, "
            "COALESCE(SUM(discount_amt),0) discount FROM bills WHERE origin=? AND date(ts) BETWEEN ? AND ?", (SYNC.dev, f, t), one=True)
    canc = q("SELECT bill_no, ts, user_name, total, note FROM bills WHERE origin=? AND status='CANCELLED' AND date(ts) BETWEEN ? AND ? ORDER BY id", (SYNC.dev, f, t))
    adj = q("SELECT ts, user, detail FROM audit WHERE action='stock_adjust' AND date(ts) BETWEEN ? AND ? ORDER BY id", (f, t))
    users = q("SELECT user_name, COUNT(*) bills, COALESCE(SUM(discount_amt),0) discount, SUM(status='CANCELLED') cancelled "
              "FROM bills WHERE origin=? AND date(ts) BETWEEN ? AND ? GROUP BY user_id ORDER BY discount DESC", (SYNC.dev, f, t))
    return {"from": f, "to": t, "totals": tot, "missing_bill_ids": missing, "cancelled": canc, "stock_adjustments": adj, "by_user": users}


# ---------------------------------------------------------------- updates (signed, from GitHub release etc.)
def vtuple(v):
    return tuple(int(n) for n in re.findall(r"\d+", str(v)))[:4]


def fetch_url(url, limit=80 * 1024 * 1024, headers=None):
    net_guard(url)
    with unlocked():
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=25) as r:
            data = r.read(limit + 1)
    if len(data) > limit:
        raise ApiError(400, "Update file bohat bari hai")
    return data


def default_update_url():
    try:
        return (json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8")).get("update_url") or "").strip()
    except (OSError, ValueError):
        return ""


def update_manifest(S):
    url = (S.get("update_url") or "").strip() or default_update_url()
    if not url:
        raise ApiError(400, "Settings mein 'Update ka link' daalein")
    pub = LIC.vendor_public()
    if not pub:
        raise ApiError(400, "vendor_public.key maujood nahi")
    urls = [u_ for u_ in re.split(r"[\s,]+", url) if u_.startswith("http")]
    # vendor_info.json "update_mirrors": agar pehla link (jaise GitHub) band ho to doosre links try hote hain
    try:
        extra = json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8")).get("update_mirrors") or []
        urls += [e for e in extra if isinstance(e, str) and e.startswith("http") and e not in urls]
    except (OSError, ValueError):
        pass
    m, src, bad_sig, why = None, None, False, []
    for u_ in urls:
        try:
            cand = json.loads(fetch_url(u_, 1024 * 1024).decode("utf-8"))
            sig = bytes.fromhex(cand.get("sig", "") or "00")
            canon = json.dumps({k: v for k, v in cand.items() if k != "sig"}, sort_keys=True, separators=(",", ":")).encode()
        except urllib.error.HTTPError as e:
            why.append("%s -> HTTP %s%s" % (u_, e.code, " (file ya repo maujood nahi / private hai: update abhi upload nahi hui)" if e.code == 404 else ""))
            continue
        except (urllib.error.URLError, OSError, ValueError) as e:
            why.append("%s -> %s" % (u_, str(getattr(e, "reason", e))[:80]))
            continue
        if LIC.verify(pub, canon, sig):
            m, src = cand, u_
            break
        bad_sig = True
    if m is None:
        if bad_sig:
            raise ApiError(400, "Update ka dastakhat sahi nahi, isliye install nahi hogi")
        raise ApiError(502, "Update ka link nahi khula. " + " | ".join(why) if why else "Update ka link nahi khula (internet ya link check karein)")
    if m.get("base") and src and not src.startswith((m["base"] or "~")[:30]):
        m["base"] = src.rsplit("/", 1)[0] + "/"   # mirror se aaya to files bhi usi mirror se (hash phir bhi signed manifest se check hota hai)
    return m


def update_check(S):
    m = update_manifest(S)
    return {"current": APP_VERSION, "latest": m["version"], "available": vtuple(m["version"]) > vtuple(APP_VERSION),
            "type": m.get("type", "minor"), "auto": bool(m.get("auto")), "notes": m.get("notes", "")}


ALLOWED_TOP = ("server.py", "license.py", "server.pyc", "license.pyc", "MANUAL.md", "START.bat", "Qadam MedStore.bat", "start.sh", "run_hidden.vbs", "vendor_info.json", "integrity.sig", "pc_agent.py", "REMOTE_ON.bat", "REMOTE_AUTO.bat", "cloudflared.exe")


def program_backup(tag):
    d = os.path.join(DATA, "backup")
    os.makedirs(d, exist_ok=True)
    zp = os.path.join(d, "program-%s.zip" % tag)
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ALLOWED_TOP:
            if os.path.exists(os.path.join(BASE, f)):
                z.write(os.path.join(BASE, f), f)
        for root, _, files in os.walk(STATIC):
            for fn in files:
                full = os.path.join(root, fn)
                z.write(full, os.path.relpath(full, BASE).replace("\\", "/"))
    return zp


def extract_program(zp):
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        for n in names:
            if n.startswith("/") or ".." in n.split("/") or ":" in n or not (n in ALLOWED_TOP or n.startswith("static/") or n.startswith("dl/")):
                raise ApiError(400, "Update file mein ghalat cheez hai: " + n)
        for n in names:
            if n.endswith("/"):
                continue
            dst = os.path.join(BASE, *n.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".new"
            with open(tmp, "wb") as fh:
                fh.write(z.read(n))
            os.replace(tmp, dst)
            # source <-> compiled: never leave a stale twin that would run instead of the new file
            twin = {"server.py": "server.pyc", "server.pyc": "server.py", "license.py": "license.pyc", "license.pyc": "license.py"}.get(n)
            if twin and os.path.exists(os.path.join(BASE, twin)):
                os.remove(os.path.join(BASE, twin))
    LIC.reset_integrity_cache()


def restart_soon():
    CONN.commit()
    threading.Timer(1.5, lambda: os._exit(5)).start()  # Qadam MedStore.bat starts the server again


def keep_current_copy():
    """Restore se pehle maujooda data ki alag copy (before-restore-TIME). Aaj ki purani backup file ko overwrite nahi karta,
    taake naye PC par khali data kisi purani file ko na mitaye."""
    try:
        cur = db_bytes()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        d = os.path.join(DATA, "backup")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "pharmacy-before-restore-%s.db" % stamp), "wb") as f:
            f.write(cur)
        bd = (settings().get("backup_dir") or "").strip()
        if bd:
            bk_copy_to_folder(bd, "before-restore-%s.mbk" % stamp, cur)
    except Exception as e:
        print("Pre-restore copy error:", e)


def restore_db_bytes(raw, who, what):
    """Backup (.db) ko restore_pending.db mein rakhta hai; startup par data badal jata hai. Pehle maujooda data ka backup."""
    if len(raw) < 4096 or raw[:16] != b"SQLite format 3\x00":
        raise ApiError(400, "Ye Qadam MedStore ki backup (.db) file nahi hai")
    tmp = os.path.join(DATA, "restore_pending.db")
    with open(tmp, "wb") as f:
        f.write(raw)
    chk = sqlite3.connect(tmp)
    names = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    chk.close()
    if not {"bills", "medicines", "settings"} <= names:
        os.remove(tmp)
        raise ApiError(400, "Is backup mein Qadam MedStore ka data nahi hai")
    with open(os.path.join(DATA, "restore_keep_backup_dir.txt"), "w", encoding="utf-8") as f:
        f.write((settings().get("backup_dir") or "").strip())   # restore ke baad is PC ka backup folder wahi rahe
    keep_current_copy()
    audit(who, "data_restore", what)
    restart_soon()
    return {"ok": 1, "restarting": 1}


def bk_open(raw, pw):
    """Encrypted backup (.mbk) ko admin password se kholta hai. Plain .db ko jaise hai waise wapas deta hai."""
    if not bkcrypt.is_encrypted(raw):
        return raw
    if not str(pw or "").strip():
        raise ApiError(400, "Ye encrypted backup hai. Admin login ka password likhein")
    try:
        return bkcrypt.decrypt(raw, str(pw))
    except ValueError:
        raise ApiError(400, "Password galat hai, ya backup file badal gayi hai")


def data_restore(body, u):
    import base64
    try:
        raw = base64.b64decode(body.get("b64") or "")
    except Exception:
        raise ApiError(400, "Backup file padhi nahi ja saki")
    return restore_db_bytes(bk_open(raw, body.get("pw")), u["username"], "restore from file")


def bk_folder_restore(u, pw):
    """Backup folder mein sab se nayi .mbk file ko password se khol kar data wapas laata hai (naye PC par)."""
    bd = (settings().get("backup_dir") or "").strip()
    if not bd or not os.path.isdir(bd):
        raise ApiError(400, "Pehle Settings mein backup folder chunein (Browse button)")
    files = [os.path.join(bd, f) for f in os.listdir(bd)
             if f.lower().endswith(".mbk") and "before-restore" not in f.lower()]   # pehle wali "before restore" copies nahi
    mine = "-%s.mbk" % inst_id()
    others = [f for f in files if not os.path.basename(f).endswith(mine)]
    files = others or files          # pehle doosri (purani) PC ki files; apni hi files sirf tab jab koi aur na ho
    if not files:
        raise ApiError(400, "Is folder mein koi backup file (.mbk) nahi mili")
    newest = max(files, key=os.path.getmtime)
    with open(newest, "rb") as f:
        raw = f.read()
    return restore_db_bytes(bk_open(raw, pw), u["username"], "restore from folder " + os.path.basename(newest))


def update_local(body, u):
    """Internet ke bina: PC par rakhi update zip + update.json se install (signature check hoti hai)."""
    import base64
    if lic_status()["state"] == "expired":
        raise ApiError(402, "Update sirf license ya trial wali copy ko milti hai")
    try:
        if body.get("bundle_b64"):      # ek hi file: update-x.y.zip (andar update.json + medstore zip)
            import io, zipfile
            bz = zipfile.ZipFile(io.BytesIO(base64.b64decode(body["bundle_b64"])))
            m = json.loads(bz.read("update.json").decode("utf-8"))
            inner = [n for n in bz.namelist() if n.startswith("medstore-") and n.endswith(".zip")]
            zraw = bz.read(inner[0])
        else:
            m = json.loads(base64.b64decode(body.get("manifest_b64") or "").decode("utf-8"))
            zraw = base64.b64decode(body.get("zip_b64") or "")
    except Exception:
        raise ApiError(400, "Update ki files padhi nahi ja saki (update.json aur zip dono chunein)")
    pub = LIC.vendor_public()
    if not pub:
        raise ApiError(400, "vendor_public.key maujood nahi")
    canon = json.dumps({k: v for k, v in m.items() if k != "sig"}, sort_keys=True, separators=(",", ":")).encode()
    try:
        ok_sig = LIC.verify(pub, canon, bytes.fromhex(m.get("sig") or "00"))
    except ValueError:
        ok_sig = False
    if not ok_sig:
        raise ApiError(400, "Ye update Qadam Tech ki nahi hai (dastakhat sahi nahi)")
    if hashlib.sha256(zraw).hexdigest() != m.get("sha256"):
        raise ApiError(400, "Zip file is update.json se mail nahi khaati (galat file chuni)")
    if vtuple(m["version"]) <= vtuple(APP_VERSION):
        raise ApiError(400, "Aap ke paas pehle se yahi ya naya version hai")
    tmp = os.path.join(DATA, "update.zip")
    with open(tmp, "wb") as f:
        f.write(zraw)
    program_backup(APP_VERSION)
    extract_program(tmp)
    os.remove(tmp)
    audit(u["username"], "update_local", "%s -> %s" % (APP_VERSION, m["version"]))
    restart_soon()
    return {"ok": 1, "version": m["version"], "restarting": 1}


def update_apply(u, S):
    if lic_status()["state"] == "expired":
        raise ApiError(402, "Update sirf license ya trial wali copy ko milti hai")
    m = update_manifest(S)
    if vtuple(m["version"]) <= vtuple(APP_VERSION):
        raise ApiError(400, "Aap ke paas pehle se naya version hai")
    if m.get("files"):
        return update_apply_delta(u, m)
    data = fetch_url(m["url"])
    if hashlib.sha256(data).hexdigest() != m["sha256"]:
        raise ApiError(400, "Update file kharab hai (checksum nahi mila), install nahi hui")
    tmp = os.path.join(DATA, "update.zip")
    open(tmp, "wb").write(data)
    program_backup(APP_VERSION)
    extract_program(tmp)
    os.remove(tmp)
    audit(u["username"] if u else "auto-update", "update_applied", "%s -> %s" % (APP_VERSION, m["version"]))
    restart_soon()
    return {"ok": 1, "version": m["version"], "restarting": 1}


def update_apply_delta(u, m):
    """Download only the files whose hash differs from the owner's signed list (the manifest is signed, so each file is checked)."""
    if m.get("py") and m["py"] != "%d.%d" % sys.version_info[:2]:
        raise ApiError(400, "Is PC ka Python (%d.%d) naye update se mel nahi khata. Naya installer (MedStore-Setup) chalayein" % sys.version_info[:2])
    base = (m.get("base") or "").rstrip("/") + "/"
    if not (base.startswith("https://") or base.startswith("http://127.0.0.1")):
        raise ApiError(400, "Update ka link sahi nahi")
    todo = []
    for rel, h in m["files"].items():
        if rel.startswith("/") or ".." in rel.split("/") or ":" in rel or not (rel in ALLOWED_TOP or rel.startswith("static/")):
            raise ApiError(400, "Update list mein ghalat cheez hai: " + rel)
        loc = os.path.join(BASE, *rel.split("/"))
        if not os.path.exists(loc) or hashlib.sha256(open(loc, "rb").read()).hexdigest() != h:
            todo.append(rel)
    if not todo:
        return {"ok": 1, "version": m["version"], "changed": 0}
    tmp = os.path.join(DATA, "update.zip")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in todo:
            data = fetch_url(base + urllib.parse.quote(rel))
            if hashlib.sha256(data).hexdigest() != m["files"][rel]:
                raise ApiError(400, "Update ki file kharab hai (%s), install nahi hui" % rel)
            z.writestr(rel, data)
    program_backup(APP_VERSION)
    extract_program(tmp)
    os.remove(tmp)
    audit(u["username"] if u else "auto-update", "update_applied", "%s -> %s (%d files)" % (APP_VERSION, m["version"], len(todo)))
    restart_soon()
    return {"ok": 1, "version": m["version"], "changed": len(todo), "restarting": 1}


def update_rollback(u):
    d = os.path.join(DATA, "backup")
    zs = sorted(f for f in os.listdir(d) if f.startswith("program-")) if os.path.isdir(d) else []
    if not zs:
        raise ApiError(400, "Purana version ka backup nahi mila")
    extract_program(os.path.join(d, zs[-1]))
    audit(u["username"], "update_rollback", zs[-1])
    restart_soon()
    return {"ok": 1, "restored": zs[-1]}


# ---------------------------------------------------------------- remote registration (hospital name + machine id -> owner) and code delivery
def reg_url():
    try:
        vi_ = os.environ.get("MEDSTORE_VENDOR_INFO") or os.path.join(BASE, "vendor_info.json")  # test ke liye badla ja sakta hai
        u_ = (json.load(open(vi_, encoding="utf-8")).get("register_url") or "").strip()
    except (OSError, ValueError):
        return ""
    host = urlparse(u_).hostname or ""
    if u_.startswith("https://") or (u_.startswith("http://") and host in ("127.0.0.1", "localhost")):
        return u_
    return ""


def reg_call(params, limit=64 * 1024):
    url = reg_url()
    full = url + ("&" if "?" in url else "?") + urlencode(params)
    return json.loads(fetch_url(full, limit=limit).decode("utf-8"))


def contact_email():
    e = (_get_raw("g:email") or "").strip()
    if not e:
        row = q("SELECT email FROM users WHERE role='admin' AND COALESCE(email,'')!='' ORDER BY id LIMIT 1", one=True)
        e = (row or {}).get("email") or ""
    return e


def register_sync(who="auto"):
    """Send hospital name + machine id to the owner's register, and pick up an unlock code if the owner has put one there."""
    S = settings()
    st = lic_status()
    if not reg_url():
        return {"ok": 0, "why": "Software dene wale ne abhi registration link set nahi kiya"}
    name = (S.get("hospital_name") or "").strip()
    if not name or name == DEFAULT_SETTINGS["hospital_name"]:
        return {"ok": 0, "why": "Pehle Settings mein hospital ya store ka naam likh kar save karein"}
    params = {"action": "register", "machine": st["machine_id"], "hospital": name[:60], "version": APP_VERSION, "state": st["state"]}
    if S.get("share_contact") == "1":   # store ne ijazat di: sirf rabta ki 2 cheezein; bills, stock, marizon ka data kabhi nahi
        params["phone"] = (S.get("phone") or "")[:20]
        params["email"] = contact_email()[:80]
    r = reg_call(params)
    _put_raw("reg_sent", "%s|%s" % (now(), name))
    code = ((r or {}).get("code") or "").strip()
    applied = False
    if code and (st["state"] != "licensed" or (st.get("expires") and st.get("days_left", 999) <= 60)):
        try:
            apply_license_code(who, code)
            applied = True
        except ApiError as e:
            return {"ok": 1, "sent": 1, "applied": 0, "note": e.msg}
    return {"ok": 1, "sent": 1, "applied": int(applied)}


CAT_FILE = os.path.join(DATA, "catalog_cache.json")
_CAT = {"map": None, "mt": 0}


def catalog_pull():
    """Vendor ki manzoor-shuda dawaiyan (naam, formula, strip, box) download karke local cache mein rakhta hai. Store ka koi data nahi jata."""
    if not reg_url():
        return 0
    st = lic_status()   # Apps Script har request par machine ID maangti hai; iske bina ok:0 aata tha
    r = reg_call({"action": "catalog", "machine": st["machine_id"]}, limit=8 * 1024 * 1024)
    items = []
    for it in (r or {}).get("items") or []:
        if not isinstance(it, dict):
            continue
        nm = str(it.get("name") or "").strip()[:80]
        if len(nm) < 2:
            continue
        items.append({"name": nm, "generic": str(it.get("generic") or "")[:120],
                      "strip": int(num(it.get("strip"))), "box": int(num(it.get("box")))})
    items = items[:20000]
    tmp = CAT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"at": now(), "items": items}, f, ensure_ascii=False)
    os.replace(tmp, CAT_FILE)
    _CAT["map"] = None
    return len(items)


CAT_LOCAL_FILE = os.path.join(DATA, "catalog_local.json")   # store ki apni dawai list (CSV import se)
CAT_IMPORT_MAX = 2 * 1024 * 1024       # CSV 2 MB tak
CAT_LOCAL_MAX = 50000
CAT_COLS = {"name": ("name", "naam", "medicine", "item"),
            "generic": ("generic", "salt", "formula", "composition"),
            "strip": ("strip_tablets", "strip_size", "strip", "tablets_per_strip"),
            "box": ("box_tablets", "box_size", "box", "tablets_per_box"),
            "strength": ("strength", "dose"),
            "form": ("form", "dosage_form", "unit"),
            "manufacturer": ("manufacturer", "company"),
            "pack_text": ("pack_text", "pack"),
            "source": ("source",)}


def cat_key(name):
    """Naam ka muqarrar roop: chhote huroof, do space ek space. 'Panadol  500MG' = 'panadol 500mg'."""
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def _cat_load_json(path):
    try:
        data = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return [it for it in (data.get("items") or []) if isinstance(it, dict) and str(it.get("name") or "").strip()]


def _cat_map():
    """Vendor ki manzoor-shuda list (pehle), phir store ki apni import ki hui list (upar; wahi jeetti hai)."""
    stamp = tuple(os.path.getmtime(p) if os.path.exists(p) else 0 for p in (CAT_FILE, CAT_LOCAL_FILE))
    if _CAT["map"] is None or _CAT["mt"] != stamp:
        m = {}
        for it in _cat_load_json(CAT_FILE):
            m[cat_key(it["name"])] = it
        for it in _cat_load_json(CAT_LOCAL_FILE):
            m[cat_key(it["name"])] = it
        _CAT["map"], _CAT["mt"] = m, stamp
    return _CAT["map"]


CAT_SHARE_FIELDS = ("name", "generic", "form", "strip", "box")   # 5.16: only these master fields go to the Drive folder


def _cat_file():
    """The store's own catalog file: {"at": when it was imported here, "items": [...]}. Empty when there is none."""
    try:
        data = json.load(open(CAT_LOCAL_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {"at": "", "items": []}
    return data if isinstance(data, dict) else {"at": "", "items": []}


def _cat_clean(items):
    out = []
    for it in items or []:
        if isinstance(it, dict) and str(it.get("name") or "").strip():
            out.append({k: it.get(k, "") for k in CAT_SHARE_FIELDS})
    return out[:CAT_LOCAL_MAX]


def cat_folder_round(folder, store):
    """5.16: the store's catalog through the Drive folder, like the sales sync files. A catalog imported on this device
    is written to this device's own file once per import. The newest catalog of another device is taken when it is
    newer than this device's own (newest import wins). Only name, generic, form, strip and box are written."""
    own = medsync.drive_cat_name(store, SYNC.dev)
    mine = _cat_file()
    at = str(mine.get("at") or "")
    with LOCK:
        seen = SYNC._meta("cat_seen") or ""
    if at and at != seen:                       # imported here since the last round: publish it
        path = os.path.join(folder, own)
        tmp = path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"at": at, "items": _cat_clean(mine.get("items"))}, fh, ensure_ascii=False)
        os.replace(tmp, path)
        with LOCK:
            SYNC._set_meta("cat_seen", at)
            CONN.commit()
        return
    prefix = medsync.DRIVE_PREFIX + medsync.drive_safe(store) + "-catalog-"
    best = None
    for name in sorted(os.listdir(folder)):
        if not (name.startswith(prefix) and name.endswith(".json")) or name == own:
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and str(d.get("at") or "") and (best is None or str(d["at"]) > str(best["at"])):
            best = d
    if best is None or str(best["at"]) <= at:
        return
    tmp = CAT_LOCAL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"at": str(best["at"]), "items": _cat_clean(best.get("items"))}, fh, ensure_ascii=False)
    os.replace(tmp, CAT_LOCAL_FILE)
    with LOCK:
        SYNC._set_meta("cat_seen", str(best["at"]))
        CONN.commit()
    _CAT["map"] = None


SYNC.folder_hook = lambda folder, store: cat_folder_round(folder, store)


def catalog_find(name):
    key = cat_key(name)
    if not key:
        return None
    return _cat_map().get(key)


def catalog_import(text, dry=False):
    """Dawai ki list CSV se. Pehli line mein headers: name (zaroori), generic, strength, form, strip_tablets,
    box_tablets, manufacturer, pack_text, source. dry=True: sirf check, kuch save nahi.
    Is list mein qeemat, stock, bill ya dukan ka naam nahi jata."""
    import csv
    import io
    raw = str(text or "")
    if not raw.strip():
        raise ApiError(400, "CSV khali hai. File chunein.")
    if len(raw) > CAT_IMPORT_MAX:
        raise ApiError(400, "CSV bahut badi hai (2 MB tak ki ijazat hai)")
    rows = list(csv.reader(io.StringIO(raw.lstrip("﻿"))))
    if not rows:
        raise ApiError(400, "CSV mein koi line nahi")
    head = [re.sub(r"[^a-z0-9_]", "", str(h).strip().lower().replace(" ", "_")) for h in rows[0]]
    idx = {}
    for field, names in CAT_COLS.items():
        for i, h in enumerate(head):
            if h in names and field not in idx:
                idx[field] = i
    if "name" not in idx:
        raise ApiError(400, "Pehli line mein 'name' column hona zaroori hai (template dekhein)")
    existing = {cat_key(it["name"]): it for it in _cat_load_json(CAT_LOCAL_FILE)}
    items, errors = {}, []
    for ln, row in enumerate(rows[1:], start=2):
        if not any(str(c).strip() for c in row):
            continue

        def cell(field, row=row):
            i = idx.get(field)
            return str(row[i]).strip() if i is not None and i < len(row) else ""

        nm = re.sub(r"\s+", " ", cell("name"))[:80]
        if len(nm) < 2:
            errors.append({"line": ln, "reason": "naam nahi (kam se kam 2 huroof)"})
            continue
        try:
            strip = int(float(cell("strip"))) if cell("strip") else 0
            box = int(float(cell("box"))) if cell("box") else 0
        except ValueError:
            errors.append({"line": ln, "reason": "strip ya box mein number nahi: %s" % nm})
            continue
        if not (0 <= strip <= 10000 and 0 <= box <= 100000):
            errors.append({"line": ln, "reason": "strip ya box ki qeemat ghalat: %s" % nm})
            continue
        k = cat_key(nm)
        if k in items:
            errors.append({"line": ln, "reason": "ye naam pehle aa chuka hai (pehli line rakhi): %s" % nm})
            continue
        items[k] = {"name": nm, "generic": cell("generic")[:120], "strip": strip, "box": box,
                    "strength": cell("strength")[:40], "form": cell("form")[:30],
                    "manufacturer": cell("manufacturer")[:80], "pack_text": cell("pack_text")[:60],
                    "source": (cell("source") or "owner-import")[:80]}
        if len(items) >= CAT_LOCAL_MAX:
            errors.append({"line": ln, "reason": "list bahut lambi hai; baaqi chhod diye"})
            break
    added = sum(1 for k in items if k not in existing)
    updated = len(items) - added
    total = len(existing) + added
    saved = False
    if items and not dry:
        merged = dict(existing)
        merged.update(items)
        out = {"at": now(), "items": list(merged.values())[:CAT_LOCAL_MAX]}
        tmp = CAT_LOCAL_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, CAT_LOCAL_FILE)
        _CAT["map"] = None
        saved = True
    return {"ok": 1, "dry": bool(dry), "saved": saved, "added": added, "updated": updated,
            "skipped": len(errors), "errors": errors[:30], "total_local": total}


def catalog_suggest(q):
    """Naam likhte hue sujhao: pehle wo jo shuru hon, phir wo jin mein ho (zyada se zyada 12)."""
    key = cat_key(q)[:60]
    if not key:
        return []
    starts, inside = [], []
    for k, it in _cat_map().items():
        if k.startswith(key):
            starts.append(it)
        elif key in k:
            inside.append(it)
    pick = (sorted(starts, key=lambda i: i["name"])[:12] + sorted(inside, key=lambda i: i["name"])[:12])[:12]
    return [{"name": it["name"], "generic": it.get("generic", ""), "strip": it.get("strip", 0), "box": it.get("box", 0)}
            for it in pick]


def catalog_info():
    try:
        at = str(json.load(open(CAT_LOCAL_FILE, encoding="utf-8")).get("at") or "")
    except (OSError, ValueError, AttributeError):
        at = ""
    return {"total": len(_cat_map()), "local": len(_cat_load_json(CAT_LOCAL_FILE)),
            "vendor": len(_cat_load_json(CAT_FILE)), "last_import": at}


def contrib_send(name, generic, unit, strip, box):
    """Store ne ijazat di hai: sirf dawai ki master maloomat. Qeemat, stock, bill ya dukan ka naam kabhi nahi."""
    try:
        if reg_url():
            reg_call({"action": "contrib", "name": name[:80], "generic": (generic or "")[:120],
                      "form": (unit or "")[:20], "strip": int(num(strip)), "box": int(num(box))})
    except Exception:
        pass


def register_loop():
    time.sleep(90)
    while True:
        try:
            with LOCK:
                st = lic_status()
                if reg_url() and not (st["state"] == "licensed" and not st.get("expires")):
                    register_sync("auto")
                if reg_url() and (not os.path.exists(CAT_FILE) or time.time() - os.path.getmtime(CAT_FILE) > 86400):
                    catalog_pull()
        except Exception as e:
            print("Registration:", getattr(e, "msg", e))
        time.sleep(1800)


def public_ip_loop():
    """PC ka public IP khud dhoondh kar 'remote_auto' mein rakhta hai (Settings mein link khali ho to yahi default link banta hai)."""
    time.sleep(20)
    while True:
        try:
            net_guard("https://api.ipify.org")
            raw = urllib.request.urlopen("https://api.ipify.org", timeout=15).read().decode("ascii", "ignore").strip()
            if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", raw):
                with LOCK:
                    CONN.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('remote_auto',?)", (raw,))
                    CONN.commit()
        except Exception as e:
            print("Public IP:", e)
        time.sleep(3600)


def store_slug_value():
    """Store ka chhota naam (link ke liye): Settings ka 'store_slug', warna hospital ke naam se bana."""
    S_ = settings()
    v = (S_.get("store_slug") or "").strip() or (S_.get("hospital_name") or "")
    v = re.sub(r"[^a-z0-9]+", "-", v.lower()).strip("-")[:40].strip("-")
    return v if len(v) >= 3 else ""


def effective_remote_link():
    """Settings ka 'Bahar ka link' agar bhara ho to wahi, warna PC ka public IP:port."""
    return (settings().get("remote_link") or "").strip().rstrip("/")


def tunnel_print_loop():
    """Qadam MedStore.bat ka Cloudflare tunnel jo link likhta hai, use is window mein dikhata hai."""
    last = ""
    while True:
        try:
            txt = open(_tunnel_log_path(), encoding="utf-8", errors="replace").read()
            found = re.findall(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", txt)
            if found and found[-1] != last:
                last = found[-1]
                up = oracle_up()
                if up is True:
                    print(" >>> DOOSRON KO YE LINK DEIN (hamesha wahi rehta hai): https://qadammedstore.duckdns.org  - Gmail se login karein.")
                    print("     (Neeche wala Cloudflare address har restart par badalta hai, ye sirf andar ka rasta hai, kisi ko na bhejein): %s" % last)
                else:
                    print(" >>> Oracle abhi band hai: duckdns wala link abhi kaam nahi karega. Bahar ke logon ko ye Cloudflare link dein: %s" % last)
                    print("     (PC restart par ye badal jata hai. Pakka link ke liye Settings > Bahar ka link mein https address likhein.)")
                threading.Thread(target=_tunnel_selftest, args=(last, up is True), daemon=True).start()
            elif not found and "ERR" in txt.upper() and time.time() % 60 < 5:
                print(" Cloudflare tunnel nahi ban raha (internet / firewall check karein). tunnel_log.txt dekhein.")
        except OSError:
            pass
        time.sleep(5)


def _tunnel_selftest(url, oracle_ok=True):
    """Naye bahar ke link ko 2 minute tak aazmata hai aur window mein batata hai ke khula ya nahi."""
    if cut_off_for(url):
        print(" Internet band hai: bahar ka link test nahi hua.")
        return
    for i in range(12):
        time.sleep(10)
        try:
            r = urllib.request.urlopen(url + "/api/brand", timeout=15)
            if r.status == 200:
                if oracle_ok:
                    print(" Bahar ka rasta TEST: KAAM KAR RAHA HAI. Share karne ka link: https://qadammedstore.duckdns.org")
                else:
                    print(" Bahar ka rasta TEST: KAAM KAR RAHA HAI. Abhi ka link (Cloudflare): %s" % url)
                return
        except Exception:
            pass
    print(" Bahar ka link TEST: nahi khula. Is PC ka internet / antivirus / firewall check karein, ya window band karke Qadam MedStore dobara chalayein.")


def update_loop():
    time.sleep(60)
    while True:
        try:
            with LOCK:
                S = settings()
                if (S.get("update_url") or default_update_url()) and S.get("auto_update") == "1":
                    m = update_manifest(S)
                    if vtuple(m["version"]) > vtuple(APP_VERSION) and m.get("auto") and m.get("type") != "major":
                        update_apply(None, S)
        except Exception as e:
            print("Auto-update check:", getattr(e, "msg", e))
        time.sleep(900)



# ---------------------------------------------------------------- accounts: first-login setup, login lock, password recovery
FAILS = {}
RESET = {}
RESET_LOG = []


def lock_check(key):
    f = FAILS.get(key)
    if f and f["lock"] > time.time():
        raise ApiError(429, "Bohat ghalat koshishein hui hain. %d minute baad dobara try karein" % (int((f["lock"] - time.time()) / 60) + 1))


def lock_fail(key):
    if len(FAILS) > 2000:
        FAILS.clear()
    f = FAILS.setdefault(key, {"n": 0, "t": time.time(), "lock": 0})
    if time.time() - f["t"] > 600:
        f["n"], f["t"] = 0, time.time()
    f["n"] += 1
    if f["n"] >= 50:                       # 50 ghalat koshishon ke baad 15 minute ka lock
        f["lock"], f["n"] = time.time() + 900, 0
        audit(key, "login_locked", "5 ghalat koshishein, 5 minute ke liye band")


def check_new_password(pw):
    pw = pw or ""
    if len(pw) < 6:
        raise ApiError(400, "Password kam az kam 6 harf ka ho")
    if pw.lower() in ("admin123", "123456", "password", "12345678"):
        raise ApiError(400, "Ye password bohat aam hai, doosra chunein")


def check_email(e):
    e = (e or "").strip()
    if e and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e):
        raise ApiError(400, "Email sahi nahi likhi")
    return e


def set_password(uid, pw, must_change=0):
    salt = secrets.token_hex(8)
    x("UPDATE users SET salt=?, pw=?, must_change=? WHERE id=?", (salt, hash_pw(pw, salt), must_change, uid))
    r_ = q("SELECT role FROM users WHERE id=?", (uid,), one=True)
    if r_ and r_["role"] == "admin":   # 5.8: admin ka naya password = backup folder ka naya password
        bk_unlock(pw)


def drop_sessions(uid):
    with SESS_LOCK:
        gone = [k for k, v in SESS.items() if v.get("uid") == uid]
        for k in gone:
            del SESS[k]
        if gone:
            sess_save()


def setup_account(u, d):
    """First login: the factory admin/admin123 must be replaced by the owner's own username, password and email."""
    check_new_password(d.get("password"))
    email = check_email(d.get("email"))
    if u["role"] == "admin" and not email:
        raise ApiError(400, "Admin ke liye email zaroori hai (password bhoolne par isi se wapas aayega)")
    uname = (d.get("username") or u["username"]).strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,30}", uname):
        raise ApiError(400, "Username 3 se 30 harf ka ho (a-z, 0-9, . _ -)")
    if uname != u["username"] and q("SELECT 1 FROM users WHERE username=?", (uname,)):
        raise ApiError(400, "Ye username pehle se maujood hai")
    if email and q("SELECT 1 FROM users WHERE lower(email)=? AND id!=?", (email.lower(), u["id"])):
        raise ApiError(400, "Ye email kisi aur user ke paas hai")
    set_password(u["id"], d["password"], 0)
    x("UPDATE users SET username=?, email=? WHERE id=?", (uname, email, u["id"]))
    audit(uname, "account_setup", "pehli login par username/password/email set kiya")
    if uname != "demo":
        x("UPDATE users SET active=0 WHERE username='demo'")
        drop_sessions((q("SELECT id FROM users WHERE username='demo'", one=True) or {}).get("id"))
    # pehli setup par demo data khud lag jaye (user Settings se khud hata sakta hai)
    try:
        if u["role"] == "admin" and not q("SELECT 1 FROM medicines LIMIT 1") and not q("SELECT 1 FROM bills LIMIT 1") \
                and not q("SELECT 1 FROM settings WHERE k='demo_seen'"):
            x("INSERT OR REPLACE INTO settings(k,v) VALUES('demo_seen','1')")
            demo_install(dict(u, username=uname))
    except Exception as e:
        log("demo auto-load fail: %s" % e) if "log" in globals() else None
    return {"ok": 1, "username": uname}


def demo_available():
    """Demo sirf tab jab software naya hai (koi asli account nahi bana)."""
    return not q("SELECT 1 FROM users WHERE username NOT IN ('admin','demo') AND active=1 LIMIT 1") and \
        bool(q("SELECT 1 FROM users WHERE username IN ('admin','demo') LIMIT 1"))


def demo_login():
    if not demo_available():
        raise ApiError(403, "Demo sirf naye software par chalta hai. Apne username/password se login karein.")
    st = lic_status()
    if st.get("state") == "expired":
        raise ApiError(402, "Demo ke 7 din khatam ho gaye. Unlock code ke liye software dene wale se rabta karein.")
    r = q("SELECT * FROM users WHERE username='demo'", one=True)
    if not r:
        salt = secrets.token_hex(8)
        uid = x("INSERT INTO users(username,name,salt,pw,role,perms,must_change) VALUES(?,?,?,?,?,?,0)",
                ("demo", "Demo", salt, hash_pw(secrets.token_hex(12), salt), "admin", json.dumps(ALL_PERMS)))
        r = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
    elif not r["active"]:
        raise ApiError(403, "Demo band ho chuka hai")
    try:
        if not demo_status()["installed"] and not q("SELECT 1 FROM settings WHERE k='demo_seen'"):
            x("INSERT OR REPLACE INTO settings(k,v) VALUES('demo_seen','1')")
            demo_install(r)
    except Exception as e:
        print("demo data:", e)
    tok = secrets.token_hex(24)
    sess_add(tok, r["id"])
    audit("demo", "login")
    return {"token": tok, "user": public_user(r), "days_left": lic_status().get("days_left")}


def find_user(ident):
    ident = (ident or "").strip().lower()
    if not ident:
        return None
    return q("SELECT * FROM users WHERE active=1 AND (username=? OR lower(email)=?)", (ident, ident), one=True)


def send_email(S, to, subject, body):
    import smtplib, ssl
    from email.message import EmailMessage
    host = (S.get("smtp_host") or "smtp.gmail.com").strip()
    if not host or not (S.get("smtp_user") or "").strip() or not (S.get("smtp_pass") or ""):
        raise ApiError(400, "Email abhi set nahi hai. Settings > Email mein apna Gmail aur Gmail ka App Password likhein")
    port = int(num(S.get("smtp_port"), 587))
    msg = EmailMessage()
    msg["From"] = S.get("smtp_from") or S.get("smtp_user")
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    with unlocked():  # network call: don't freeze billing
        try:
            ctx = ssl.create_default_context()
            if port == 465:
                srv = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
            else:
                srv = smtplib.SMTP(host, port, timeout=20)
                srv.ehlo()
                if srv.has_extn("starttls"):
                    srv.starttls(context=ctx)
                    srv.ehlo()
                elif host not in ("localhost", "127.0.0.1"):
                    srv.close()
                    raise ApiError(502, "Ye email server mehfooz (TLS) connection nahi deta")
            try:
                if S.get("smtp_user"):
                    srv.login(S["smtp_user"], S.get("smtp_pass", ""))
                srv.send_message(msg)
            finally:
                srv.quit()
        except (smtplib.SMTPException, OSError) as e:
            raise ApiError(502, "Email nahi gayi: %s" % e)


def forgot(S, d):
    now_t = time.time()
    RESET_LOG[:] = [t for t in RESET_LOG if now_t - t < 3600]
    if len(RESET_LOG) >= 10:
        raise ApiError(429, "Bohat zyada requests. Ek ghante baad try karein")
    RESET_LOG.append(now_t)
    if not _get_raw("g:refresh") and (not (S.get("smtp_user") or "").strip() or not (S.get("smtp_pass") or "")):
        raise ApiError(400, "Store ka Google account abhi juda nahi. Admin Settings > Google se jorein (naya Gmail bana kar), phir reset code seedha us Gmail se aayega")
    msg = {"ok": 1, "msg": "Agar ye account maujood hai aur us par email darj hai, to 6 ank ka code bhej diya gaya hai (15 minute tak chalega)."}
    r = find_user(d.get("identifier"))
    if not r or not r.get("email"):
        audit("-", "reset_request_unknown", (d.get("identifier") or "")[:40])
        return msg
    code = "%06d" % secrets.randbelow(10 ** 6)
    RESET[r["id"]] = {"h": hashlib.sha256((code + str(r["id"])).encode()).hexdigest(), "exp": now_t + 900, "tries": 0}
    try:
        send_email(S, r["email"], "Password reset code - %s" % S.get("hospital_name", ""),
                   "Aap ka password reset code: %s\n\nYe 15 minute tak chalega. Agar aap ne request nahi ki to is email ko nazar andaz karein." % code)
        audit(r["username"], "reset_requested", "email par code bheja")
    except ApiError as e:
        audit(r["username"], "reset_email_failed", e.msg[:120])
    return msg


def reset_password(d):
    key = "reset:" + (d.get("identifier") or "").strip().lower()
    lock_check(key)
    r = find_user(d.get("identifier"))
    check_new_password(d.get("password"))
    ok = False
    if r:
        if d.get("owner_code"):
            used = "rsused:" + hashlib.sha256("".join(d["owner_code"].split()).upper().encode()).hexdigest()[:20]
            if not q("SELECT 1 FROM settings WHERE k=?", (used,)) and \
                    LIC.read_reset_code(d["owner_code"], LIC.machine_id(), r["username"], today()):
                ok = True
                x("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (used, now()))  # one-time use
        else:
            e = RESET.get(r["id"])
            if e and e["exp"] > time.time() and e["tries"] < 5:
                e["tries"] += 1
                ok = secrets.compare_digest(e["h"], hashlib.sha256(((d.get("code") or "").strip() + str(r["id"])).encode()).hexdigest())
                if ok:
                    RESET.pop(r["id"], None)
    if not ok:
        lock_fail(key)
        raise ApiError(400, "Code galat ya purana hai")
    set_password(r["id"], d["password"], 0)
    drop_sessions(r["id"])
    audit(r["username"], "password_reset", "owner code se" if d.get("owner_code") else "email code se")
    return {"ok": 1}



# ---------------- Hospital link (Qadam Hospital <-> MedStore). Default OFF; MedStore akela bhi poora chalta hai. ----------------
# Contract: TROLLEY_LEDGER_CONTRACT.md. Hospital apna alag software hai; yahan sirf MedStore ka hissa hai.
import math as _math
HL_COLLECTORS = ("reception", "medstore")


def fnum(v, default=0.0):
    r = num(v, default)
    return r if _math.isfinite(r) else default


def hl_get(k, default):
    r = q("SELECT v FROM hl_state WHERE k=?", (k,), one=True)
    try:
        return json.loads(r["v"]) if r else default
    except ValueError:
        return default


def hl_set(k, v):
    x("INSERT OR REPLACE INTO hl_state(k,v) VALUES(?,?)", (k, json.dumps(v)))


def hl_on(S=None):
    S = S or settings()
    return S.get("hospital_link_enabled") == "1" and bool((S.get("hospital_url") or "").strip()) and bool((S.get("hospital_key") or "").strip())


def hl_collectors():
    c = hl_get("collectors", ["reception"])
    return [v for v in c if v in HL_COLLECTORS] or ["reception"]


def hl_view():
    v = hl_get("view_patients", {})
    return {"admitted": bool(v.get("admitted")), "emergency": bool(v.get("emergency"))}


def hl_line_status(amount, cleared):
    if cleared >= amount - 0.005:
        return "cleared"
    return "partly_paid" if cleared > 0.005 else "open"


def hl_call(method, path, obj=None, timeout=15):
    """Hospital ko request (link key ke saath). (status, json) lautata hai; rabta na ho to ApiError(503)."""
    S = settings()
    url = (S.get("hospital_url") or "").strip().rstrip("/") + path
    net_guard(url)
    data = json.dumps(obj).encode() if obj is not None else None
    rq = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + (S.get("hospital_key") or "").strip()})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError, ValueError):
        raise ApiError(503, "Hospital se rabta nahi hua, thori der baad dobara koshish karein")


def hl_key_ok():
    want = (settings().get("hospital_key") or "").strip()
    got = (getattr(REQ, "bearer", "") or "").strip()
    return bool(want) and bool(got) and secrets.compare_digest(want, got)


def hl_inbound(method, path, body):
    """Hospital se aane wali requests: link key se (login nahi). Har ek idempotent."""
    if not hl_key_ok():
        raise ApiError(401, "Link key galat hai")
    if settings().get("hospital_link_enabled") != "1":
        raise ApiError(403, "not_enabled: MedStore mein Hospital link band hai")
    if path == "/api/hl/health" and method == "GET":
        return {"ok": 1, "system": "medstore", "version": APP_VERSION, "v": 1, "time": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}
    if method != "POST":
        raise ApiError(404, "Ye raasta maujood nahi")
    if path == "/api/hl/line_upsert":
        lines = body.get("lines")
        if not isinstance(lines, list) or not lines or len(lines) > 500:
            raise ApiError(400, "lines ki list chahiye (1 se 500)")
        plan = []
        for ln in lines:
            if not isinstance(ln, dict):
                raise ApiError(400, "Line sahi nahi")
            ref = str(ln.get("external_ref") or "").strip()[:80]
            mr = str(ln.get("mr") or "").strip()[:30]
            med = str(ln.get("medicine") or "").strip()[:120]
            if not ref or not mr or not med:
                raise ApiError(400, "external_ref, mr aur medicine lazmi hain")
            qty, price, amt, clr = fnum(ln.get("qty"), -1), fnum(ln.get("unit_price"), -1), fnum(ln.get("amount"), -1), fnum(ln.get("cleared"), 0)
            if qty <= 0:
                raise ApiError(400, "qty 0 se zyada honi chahiye (%s)" % ref)
            if price < 0 or amt < 0:
                raise ApiError(400, "Raqam negative nahi ho sakti (%s)" % ref)
            if clr < 0 or clr > amt + 0.005:
                raise ApiError(400, "cleared 0 aur amount ke darmiyan honi chahiye (%s)" % ref)
            plan.append((ref, mr, str(ln.get("patient") or "")[:80], str(ln.get("admission_id") or "")[:40], med,
                         str(ln.get("batch_no") or "")[:40], qty, price, amt, min(clr, amt),
                         str(ln.get("given_at") or now())[:30], str(ln.get("trolley_id") or "")[:40]))
        res = []
        cur = CONN.cursor()
        try:
            for ref, mr, pat, adm, med, bn, qty, price, amt, clr, gat, tr in plan:
                ex = cur.execute("SELECT amount, cleared FROM ml_lines WHERE external_ref=?", (ref,)).fetchone()
                if ex:
                    if clr > ex["cleared"] + 0.005:        # sirf aage badhne wali halat (cleared kam nahi hoti)
                        cur.execute("UPDATE ml_lines SET cleared=?, status=? WHERE external_ref=?", (clr, hl_line_status(ex["amount"], clr), ref))
                    res.append({"external_ref": ref, "duplicate": True})
                else:
                    cur.execute("INSERT INTO ml_lines(external_ref,mr,patient,admission_id,medicine,batch_no,qty,unit_price,amount,cleared,status,given_at,trolley_id) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (ref, mr, pat, adm, med, bn, qty, price, amt, clr, hl_line_status(amt, clr), gat, tr))
                    res.append({"external_ref": ref, "duplicate": False})
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        audit("hospital", "hl.line_upsert", "%d line(s), %d naye" % (len(res), sum(1 for r in res if not r["duplicate"])))
        return {"ok": True, "lines": res}
    if path == "/api/hl/clear":
        iid = str(body.get("instruction_id") or "").strip()[:80]
        mr = str(body.get("mr") or "").strip()[:30]
        allocs = body.get("allocations")
        if not iid or not isinstance(allocs, list) or not allocs or len(allocs) > 500:
            raise ApiError(400, "instruction_id aur allocations lazmi hain")
        if q("SELECT 1 FROM ml_instructions WHERE instruction_id=?", (iid,), one=True):
            return {"ok": True, "applied": False, "duplicate": True}
        plan = []
        seen = set()
        for a in allocs:
            ref = str((a or {}).get("external_ref") or "").strip()
            amt = fnum((a or {}).get("amount"), 0)
            if not ref or amt <= 0:
                raise ApiError(400, "Har allocation mein external_ref aur 0 se zyada amount chahiye")
            if ref in seen:
                raise ApiError(400, "Ek line do dafa nahi aa sakti (%s)" % ref)
            seen.add(ref)
            ln = q("SELECT * FROM ml_lines WHERE external_ref=?", (ref,), one=True)
            if not ln:
                raise ApiError(409, "unknown_line: %s pehle line_upsert se bhejein" % ref)
            if mr and ln["mr"] != mr:
                raise ApiError(409, "Line %s is MR ki nahi hai" % ref)
            target = round(min(ln["amount"], (ln["cleared"] or 0) + amt), 2)
            nc = (a or {}).get("new_cleared")
            if nc not in (None, "") and abs(fnum(nc, -1) - target) > 0.01:
                raise ApiError(409, "new_cleared match nahi karta (%s): sirf allocate hui raqam clear ho sakti hai" % ref)
            plan.append((ref, target, ln["amount"]))
        cur = CONN.cursor()
        try:
            for ref, target, amt in plan:
                cur.execute("UPDATE ml_lines SET cleared=?, status=? WHERE external_ref=?", (target, hl_line_status(amt, target), ref))
            cur.execute("INSERT INTO ml_instructions(instruction_id,mr,received_at,result) VALUES(?,?,?,?)", (iid, mr, now(), "applied"))
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        audit("hospital", "hl.clear", "%s mr %s %d line(s)" % (iid, mr, len(plan)))
        return {"ok": True, "applied": True, "duplicate": False}
    if path == "/api/hl/collectors":
        c = body.get("collectors")
        if not isinstance(c, list) or not c or any(v not in HL_COLLECTORS for v in c):
            raise ApiError(400, "collectors mein reception aur/ya medstore hi ho sakte hain, khali nahi")
        c = [v for v in HL_COLLECTORS if v in c]
        before = hl_collectors()
        hl_set("collectors", c)
        audit("hospital", "hl.collectors", "%s -> %s" % (",".join(before), ",".join(c)))
        return {"ok": True, "collectors": c}
    if path == "/api/hl/settings":
        v = body.get("medstore_view_patients")
        if not isinstance(v, dict):
            raise ApiError(400, "medstore_view_patients {admitted, emergency} chahiye")
        before = hl_view()
        new = {"admitted": bool(v.get("admitted")), "emergency": bool(v.get("emergency"))}
        hl_set("view_patients", new)
        audit("hospital", "hl.view_patients", "%s -> %s" % (json.dumps(before), json.dumps(new)))
        return {"ok": True, "medstore_view_patients": new}
    raise ApiError(404, "Ye raasta maujood nahi")


def hl_remaining(mr):
    r = q("SELECT COALESCE(SUM(amount-cleared),0) t FROM ml_lines WHERE mr=? AND amount-cleared>0.005", (mr,), one=True)
    return round(r["t"], 2)


def hl_ui(method, path, qs, body, u):
    """MedStore ke apne users ke liye (login zaroori)."""
    S = settings()
    if path == "/api/hl/newkey" and method == "POST":   # 5.12: hospital software ke liye naya link key (sirf admin); purani key khud band ho jati hai
        if not u or u.get("role") != "admin":
            raise ApiError(403, "Sirf admin naya link key bana sakta hai")
        key = secrets.token_urlsafe(24)
        x("INSERT OR REPLACE INTO settings(k,v) VALUES('hospital_key',?)", (key,))
        audit(u["username"], "hospital_key", "naya link key banaya gaya")
        return {"ok": True, "key": key}
    if path == "/api/hl/config" and method == "GET":
        pend = q("SELECT COUNT(DISTINCT mr) n, COALESCE(SUM(amount-cleared),0) t FROM ml_lines WHERE amount-cleared>0.005", one=True)
        ob = q("SELECT state, COUNT(*) n FROM hl_outbox GROUP BY state")
        return {"enabled": hl_on(S), "configured": S.get("hospital_link_enabled") == "1", "collectors": hl_collectors(), "can_collect": "medstore" in hl_collectors(),
                "view": hl_view(), "pending_patients": pend["n"], "pending_total": round(pend["t"], 2),
                "outbox": {r["state"]: r["n"] for r in ob}}
    if path == "/api/hl/test" and method == "POST":
        need(u, "settings")
        st, j = hl_call("GET", "/api/link/health")
        return {"ok": st == 200, "status": st, "hospital": j}
    if not hl_on(S):
        raise ApiError(403, "not_enabled: Hospital link band hai (Settings mein on karein)")
    if path == "/api/hl/pending" and method == "GET":
        need(u, "bill")
        if "medstore" not in hl_collectors():
            raise ApiError(403, "not_enabled: Hospital ne is ki wasooli sirf reception ko di hai")
        mr = (qs.get("mr", [""])[0]).strip()
        text = (qs.get("q", [""])[0]).strip().lower()
        rows = q("SELECT * FROM ml_lines WHERE amount-cleared>0.005 ORDER BY given_at, external_ref")
        groups = {}
        for r in rows:
            if mr and r["mr"] != mr:
                continue
            if text and text not in (r["mr"] or "").lower() and text not in (r["patient"] or "").lower() and text not in (r["medicine"] or "").lower():
                continue
            g = groups.setdefault(r["mr"], {"mr": r["mr"], "patient": r["patient"] or "", "remaining": 0.0, "lines": []})
            if r["patient"] and not g["patient"]:
                g["patient"] = r["patient"]
            r = dict(r)
            r["remaining"] = round(r["amount"] - r["cleared"], 2)
            g["remaining"] = round(g["remaining"] + r["remaining"], 2)
            g["lines"].append(r)
        return {"patients": list(groups.values())}
    if path == "/api/hl/collect" and method == "POST":
        need(u, "bill")
        guard()
        if "medstore" not in hl_collectors():
            raise ApiError(403, "not_enabled: Hospital ne is ki wasooli sirf reception ko di hai")
        mr = str(body.get("mr") or "").strip()[:30]
        rid = str(body.get("request_id") or "").strip()[:80]
        amt = round(fnum(body.get("amount"), 0), 2)
        if not mr or not rid:
            raise ApiError(400, "mr aur request_id lazmi hain")
        if amt <= 0:
            raise ApiError(400, "Raqam 0 se zyada honi chahiye")
        old = q("SELECT result FROM hl_req WHERE request_id=?", (rid,), one=True)
        if old:
            return dict(json.loads(old["result"]), duplicate=True)
        rem = hl_remaining(mr)
        if rem <= 0:
            raise ApiError(400, "Is MR ka koi baqaya nahi")
        if amt > rem + 0.005:
            raise ApiError(400, "Baqaya Rs %g hai, us se zyada nahi le sakte" % rem)
        st, j = hl_call("POST", "/api/ledger/%s/collect" % urllib.parse.quote(mr, safe=""),
                        {"amount": amt, "method": str(body.get("method") or "cash")[:20], "collected_by": u["username"], "request_id": rid, "source": "medstore"}, 20)
        if st != 200 or j.get("ok") is False:
            msg = j.get("message") or j.get("error") or "Hospital ne raqam qubool nahi ki"
            raise ApiError(409 if st in (409, 200) else 400 if st < 500 else 502, str(msg)[:200])
        allocs = j.get("allocations") or []
        cur = CONN.cursor()
        try:
            for a in allocs:
                ref = str(a.get("external_ref") or "")
                ln = cur.execute("SELECT amount, cleared FROM ml_lines WHERE external_ref=?", (ref,)).fetchone()
                if ln:
                    nc = round(min(ln["amount"], (ln["cleared"] or 0) + fnum(a.get("amount"), 0)), 2)
                    cur.execute("UPDATE ml_lines SET cleared=?, status=? WHERE external_ref=?", (nc, hl_line_status(ln["amount"], nc), ref))
            res = {"ok": True, "mr": mr, "collected": amt, "allocations": allocs, "remaining": hl_remaining(mr)}
            cur.execute("INSERT OR REPLACE INTO hl_req(request_id,result,at) VALUES(?,?,?)", (rid, json.dumps(res), now()))
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        audit(u["username"], "hl.collect", "mr %s Rs %g (%s)" % (mr, amt, rid))
        return res
    if path == "/api/hl/patients" and method == "GET":
        need(u, "bill")
        view = hl_view()
        kind = (qs.get("kind", [""])[0]).strip().lower()
        kinds = [k for k in ("admitted", "emergency") if view[k] and (not kind or kind == k)]
        if not kinds:
            raise ApiError(403, "not_enabled: Hospital ne Admitted/Emergency patients dekhne ki ijazat nahi di")
        out = []
        text = (qs.get("q", [""])[0]).strip()
        for k in kinds:
            st, j = hl_call("GET", "/api/patients/active?kind=%s&q=%s" % (k, urllib.parse.quote(text)))
            if st == 403:
                raise ApiError(403, "not_enabled: Hospital ne ijazat band kar di hai")
            if st != 200:
                raise ApiError(502, "Hospital ne patients ki list nahi di")
            for pt in (j.get("patients") or [])[:200]:
                out.append({f: pt.get(f, "") for f in ("mr", "name", "age", "gender", "admission_id", "ward", "bed", "kind", "doctor", "status")})
        audit(u["username"], "hl.patient_view", "q=%s kinds=%s n=%d" % (text[:30], ",".join(kinds), len(out)))
        return {"patients": out}
    if path == "/api/hl/outbox" and method == "GET":
        need(u, "settings")
        return {"rows": q("SELECT seq,kind,ref,state,tries,last_err,created_at,sent_at FROM hl_outbox ORDER BY seq DESC LIMIT 100")}
    if path == "/api/hl/outbox/retry" and method == "POST":
        need(u, "settings")
        x("UPDATE hl_outbox SET state='pending', tries=0, last_err=NULL WHERE state='failed'")
        audit(u["username"], "hl.outbox_retry", "")
        return {"ok": 1}
    raise ApiError(404, "Ye raasta maujood nahi")


def hl_enqueue_dispense(bid):
    """Hospital patient ki bill (admission_id wali) hospital ko bhejne ki queue mein; offline ho to baad mein, tarteeb se."""
    b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
    if not b or not (b["admission_id"] or "").strip():
        return
    items = q("SELECT name,batch_no,qty,price FROM bill_items WHERE bill_id=? AND COALESCE(refused,0)=0", (bid,))
    ref = "MS-%s" % (b["client_id"] or b["bill_no"])
    payload = {"external_ref": ref, "mr_number": b["mr_no"], "mr": b["mr_no"], "admission_id": b["admission_id"], "bill_no": b["bill_no"],
               "at": b["ts"], "patient": b["patient"], "total": b["total"], "paid": b["paid"], "status": b["status"],
               "items": [{"medicine": i["name"], "batch_no": i["batch_no"], "qty": i["qty"], "unit_price": i["price"],
                          "amount": round(i["qty"] * i["price"], 2)} for i in items]}
    x("INSERT OR IGNORE INTO hl_outbox(kind,ref,payload,created_at) VALUES('dispense',?,?,?)", (ref, json.dumps(payload), now()))


def hl_flush_once():
    """Outbox ko tarteeb se bhejna. Pehli na-gayi entry par ruk jata hai (tarteeb barqarar). 4xx par entry 'failed' ho kar aage barhta hai."""
    sent = 0
    while True:
        with LOCK:
            if not hl_on():
                return sent
            r = q("SELECT * FROM hl_outbox WHERE state='pending' ORDER BY seq LIMIT 1", one=True)
        if not r:
            return sent
        try:
            st, j = hl_call("POST", "/api/dispense" if r["kind"] == "dispense" else "/api/hl/event", json.loads(r["payload"]), 20)
        except ApiError as e:
            with LOCK:
                x("UPDATE hl_outbox SET tries=tries+1, last_err=? WHERE seq=?", (str(e.msg)[:200], r["seq"]))
            return sent
        with LOCK:
            if st == 200 and (j.get("ok", True) is not False):
                x("UPDATE hl_outbox SET state='sent', sent_at=?, last_err=NULL WHERE seq=?", (now(), r["seq"]))
                sent += 1
            elif 400 <= st < 500 and st not in (408, 409, 429):
                x("UPDATE hl_outbox SET state='failed', tries=tries+1, last_err=? WHERE seq=?", (str(j.get("message") or j.get("error") or st)[:200], r["seq"]))
            else:
                x("UPDATE hl_outbox SET tries=tries+1, last_err=? WHERE seq=?", ("HTTP %s" % st, r["seq"]))
                return sent


def hl_worker():
    while True:
        try:
            hl_flush_once()
        except Exception:
            pass
        time.sleep(5)


# ---------------------------------------------------------------- http
def _owner_ok():
    """Owner routes sirf gateway (owner dashboard) ki request par: PC ka link code lazmi."""
    want = (_link_code() or "").strip()
    got = (getattr(REQ, "owner_key", "") or "").strip()
    return bool(want) and secrets.compare_digest(want, got)


STAFF_ST = ("P", "A", "H", "L")     # P = haazir, A = gair haazir (tankhwah se kati), H = aadha din (aadhi kati), L = chhutti (kati nahi)
STAFF_PAY_KINDS = ("SALARY", "ADVANCE")
STAFF_PAY_METHODS = ("CASH", "BANK", "CHEQUE", "OTHER")
STAFF_PAY_LABEL = {"SALARY": "Tankhwah", "ADVANCE": "Advance", "CASH": "Naqad", "BANK": "Bank", "CHEQUE": "Cheque", "OTHER": "Dusra"}


def staff_acct_mask(a):
    """Account number ka masked roop: sirf aakhri 4 harf dikhte hain (chhota ho to sitare)."""
    a = str(a or "")
    return ("*" * (len(a) - 4) + a[-4:]) if len(a) > 4 else ("****" if a else "")


def staff_cnic_mask(c):
    """CNIC ke sirf aakhri 4 digit (FBR list ke liye). Poora CNIC kabhi nahi."""
    d_ = re.sub(r"\D", "", str(c or ""))
    return ("*****" + d_[-4:]) if len(d_) >= 4 else ("****" if str(c or "").strip() else "")


def staff_window(s_, month):
    """Mahine mein staff ka daira: join_date..leave_date (khali ho to mahine ki shuru/akhir).
    Wapas: (days_in_month, window_from, window_to, window_days). Daira bahar ho to window_days 0."""
    y_, m_ = int(month[:4]), int(month[5:7])
    nd_ = calendar.monthrange(y_, m_)[1]
    ms_, me_ = datetime.date(y_, m_, 1), datetime.date(y_, m_, nd_)

    def _d(v):
        try:
            return datetime.date.fromisoformat(str(v or "")[:10])
        except ValueError:
            return None
    js_, ls_ = _d(s_["join_date"]), _d(s_["leave_date"])
    ws_ = max(ms_, js_) if js_ else ms_
    we_ = min(me_, ls_) if ls_ else me_
    wd_ = (we_ - ws_).days + 1 if we_ >= ws_ else 0
    return nd_, ws_.isoformat(), we_.isoformat(), wd_


def staff_row(s_, month, day):
    """Ek staff ka mahine ka hisaab (contract: Salary).
    Monthly: per_day = tankhwah / din; daire ke andar absent aur aadhe din kate; unmarked din tankhwah mein.
    Daily: daily_wage x (haazir + 0.5 x aadha); unmarked din nahi milte.
    Adjustment (staff_adj): bonus jama; advance aur deduct kat. net_due = earned + bonus - advance - deduct - paid.
    paid = is mahine ke SALARY aur ADVANCE bhugtan."""
    sid = s_["id"]
    ndays, ws_, we_, wdays = staff_window(s_, month)
    cnt = {r_["status"]: r_["n"] for r_ in q("SELECT status, COUNT(*) n FROM staff_att WHERE staff_id=? AND substr(day,1,7)=? GROUP BY status", (sid, month))}
    av = {r_["kind"]: r_["v"] for r_ in q("SELECT kind, COALESCE(SUM(amount),0) v FROM staff_adj WHERE staff_id=? AND substr(day,1,7)=? GROUP BY kind", (sid, month))}
    paid = round(q("SELECT COALESCE(SUM(amount),0) v FROM staff_pay WHERE staff_id=? AND month=? AND COALESCE(kind,'SALARY') IN ('SALARY','ADVANCE')", (sid, month), one=True)["v"], 2)
    sal = round(s_["salary"] or 0.0, 2)
    mode = "daily" if str(s_["salary_mode"] or "").strip().lower() == "daily" else "monthly"
    wage = round(s_["daily_wage"] or 0.0, 2)
    present, absent, half, leave = cnt.get("P", 0), cnt.get("A", 0), cnt.get("H", 0), cnt.get("L", 0)
    adv_t, bonus_t, deduct_t = round(av.get("advance", 0.0), 2), round(av.get("bonus", 0.0), 2), round(av.get("deduct", 0.0), 2)
    if mode == "daily":
        per_day = wage
        absent_ded = 0.0
        earned = round(wage * (present + 0.5 * half), 2)
    else:
        per_day = sal / ndays if ndays else 0.0
        wcnt = {r_["status"]: r_["n"] for r_ in q("SELECT status, COUNT(*) n FROM staff_att WHERE staff_id=? AND day BETWEEN ? AND ? GROUP BY status", (sid, ws_, we_))}
        unpaid = wcnt.get("A", 0) + 0.5 * wcnt.get("H", 0)
        absent_ded = round(per_day * unpaid, 2)
        earned = round(per_day * (wdays - unpaid), 2) if wdays > 0 else 0.0
    payable = round(max(earned + bonus_t - adv_t - deduct_t, 0.0), 2)
    net_due = round(earned + bonus_t - adv_t - deduct_t - paid, 2)
    mark = q("SELECT status FROM staff_att WHERE staff_id=? AND day=?", (sid, day), one=True)
    return {"id": sid, "name": s_["name"], "phone": s_["phone"] or "", "job": s_["job"] or "", "salary": sal,
            "active": bool(s_["active"]), "today": mark["status"] if mark else "",
            "salary_mode": mode, "daily_wage": wage, "days_in_month": ndays, "window_days": wdays,
            "present": present, "absent": absent, "half": half, "leave": leave,
            "per_day": round(per_day, 2), "earned": earned,
            "absent_ded": absent_ded, "advance": adv_t, "bonus": bonus_t, "deduct": deduct_t,
            "payable": payable, "paid": paid, "net_due": net_due, "remaining": net_due}


def _valid_day(v):
    try:
        datetime.datetime.strptime(str(v)[:10], "%Y-%m-%d")
    except ValueError:
        raise ApiError(400, "Tareekh sahi likhein (YYYY-MM-DD)")
    return str(v)[:10]


def _valid_month(v):
    try:
        datetime.datetime.strptime(str(v)[:7] + "-01", "%Y-%m-%d")
    except ValueError:
        raise ApiError(400, "Mahina sahi chunein (YYYY-MM)")
    return str(v)[:7]


# ---------------------------------------------------------------- staff udhaar / dues (5.9)
def staff_dues_bills(sid):
    """Staff ke baqaya (DUE) bills, purani pehle (wasooli isi tarteeb se hoti hai)."""
    return q("SELECT * FROM bills WHERE staff_id=? AND status='DUE' AND " + DUE_SQL + ">0.009 ORDER BY ts, id", (sid,))


def staff_dues_alloc(bills, paid_amt, waive_amt):
    """Wasooli (paid) aur chhoot (waive) purani bills se shuru ho kar bantna.
    Wapas: ([(bill, paid, waived)], bachi_paid, bachi_waive). Bachi raqam 0 ho to sab bant gaya."""
    out, rp, rw = [], round(paid_amt, 2), round(waive_amt, 2)
    for b_ in bills:
        bal = bill_due(b_)
        if bal <= 0.005 or rp + rw <= 0.005:
            continue
        tp = round(min(bal, rp), 2)
        rp = round(rp - tp, 2)
        tw = round(min(round(bal - tp, 2), rw), 2)
        rw = round(rw - tw, 2)
        if tp + tw > 0.004:
            out.append((b_, tp, tw))
    return out, rp, rw


def staff_group_reverse(gid):
    """Ek wasooli (group) ka asar bills se wapas hata do: allocations hatao, bills ka paid/waived/status theek karo.
    Ye transaction ke andar chalta hai (caller commit/rollback karta hai)."""
    for a_ in q("SELECT a.bill_id, a.paid AS ap, a.waived AS aw, b.total, b.paid, b.waived, b.status "
                "FROM staff_pay_alloc a JOIN bills b ON b.id=a.bill_id WHERE a.group_id=?", (gid,)):
        np_ = round(max((a_["paid"] or 0) - (a_["ap"] or 0), 0.0), 2)
        nw_ = round(max((a_["waived"] or 0) - (a_["aw"] or 0), 0.0), 2)
        st_ = a_["status"] if a_["status"] == "CANCELLED" else ("PAID" if settled(a_["total"], np_, nw_) else "DUE")
        CONN.execute("UPDATE bills SET paid=?, waived=?, status=? WHERE id=?", (np_, nw_, st_, a_["bill_id"]))
    CONN.execute("DELETE FROM staff_pay_alloc WHERE group_id=?", (gid,))


def staff_group_apply(gid, bills_, paid_amt, waive_amt):
    """Wasooli/chhoot ko bills mein likhna: allocations + bills ke paid/waived/status. Wapas: bill ids jo chhue gaye."""
    alloc, _, _ = staff_dues_alloc(bills_, paid_amt, waive_amt)
    for b_, tp, tw in alloc:
        CONN.execute("INSERT INTO staff_pay_alloc(group_id,bill_id,paid,waived) VALUES(?,?,?,?)", (gid, b_["id"], tp, tw))
        np_ = round((b_["paid"] or 0) + tp, 2)
        nw_ = round((b_["waived"] or 0) + tw, 2)
        CONN.execute("UPDATE bills SET paid=?, waived=?, status=? WHERE id=?",
                     (np_, nw_, "PAID" if settled(b_["total"], np_, nw_) else "DUE", b_["id"]))
    return [b_["id"] for b_, _, _ in alloc]


def _staff_range(qs):
    """Tareekh ka daira (from, to): khali ho to is mahine ki 1 se aaj tak."""
    f_ = (qs.get("from", [""])[0] or "")[:10] or today()[:8] + "01"
    t_ = (qs.get("to", [""])[0] or "")[:10] or today()
    return _valid_day(f_), _valid_day(t_)


def staff_invoice_data(sid, f_, t_, admin=False):
    """Staff ka detailed invoice ka data: is daire ke bills (har bill ki dawaiyan), wasooli/chhoot ki entries, aur kul baqaya."""
    s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
    if not s_:
        raise ApiError(404, "Staff nahi mila")
    bills = q("SELECT id, bill_no, ts, COALESCE(patient,'') AS patient, total, discount_amt, tax, paid, "
              "COALESCE(waived,0) AS waived, status FROM bills WHERE staff_id=? AND status<>'CANCELLED' "
              "AND date(ts) BETWEEN ? AND ? ORDER BY ts, id", (sid, f_, t_))
    for b_ in bills:
        b_["items"] = q("SELECT name, batch_no, qty, price, COALESCE(unit_name,'') AS unit_name, COALESCE(refused,0) AS refused "
                        "FROM bill_items WHERE bill_id=? ORDER BY id", (b_["id"],))
        b_["balance"] = bill_due(b_)
    pays = q("SELECT id, ts, user, paid, COALESCE(waived,0) AS waived, note, COALESCE(active,1) AS active "
             "FROM staff_pay_groups WHERE staff_id=? AND date(ts) BETWEEN ? AND ? ORDER BY id", (sid, f_, t_))
    outstanding = round(sum(bill_due(r_) for r_ in q("SELECT total, paid, COALESCE(waived,0) AS waived, status "
                                                     "FROM bills WHERE staff_id=? AND status='DUE'", (sid,))), 2)
    live = [p_ for p_ in pays if p_["active"]]
    tot = {"sale": round(sum(b_["total"] or 0 for b_ in bills), 2),
           "paid": round(sum(b_["paid"] or 0 for b_ in bills), 2),
           "waived": round(sum(b_["waived"] or 0 for b_ in bills), 2),
           "payments": round(sum(p_["paid"] or 0 for p_ in live), 2),
           "discount": round(sum(p_["waived"] or 0 for p_ in live), 2),
           "outstanding": outstanding}
    sal_pays = q("SELECT id AS pay_id, COALESCE(inv_no,'') AS inv_no, day, month, COALESCE(kind,'SALARY') AS kind, "
                 "COALESCE(method,'') AS method, COALESCE(acct_no,'') AS acct_no, amount FROM staff_pay "
                 "WHERE staff_id=? AND day BETWEEN ? AND ? ORDER BY id", (sid, f_, t_))
    for p_ in sal_pays:
        full_ = p_.pop("acct_no") or ""
        p_["acct"] = full_ if admin else staff_acct_mask(full_)     # 5.9: poora account sirf admin ko
        p_["amount"] = round(p_["amount"] or 0, 2)
    att = {r_["status"]: r_["n"] for r_ in q("SELECT status, COUNT(*) n FROM staff_att WHERE staff_id=? AND day BETWEEN ? AND ? GROUP BY status", (sid, f_, t_))}
    st_out = {"id": s_["id"], "name": s_["name"], "job": s_["job"] or "", "phone": s_["phone"] or ""}
    if admin:
        st_out["cnic"] = s_["cnic"] or ""                            # 5.9: CNIC sirf admin ko (non-admin ke JSON mein key hi nahi)
    return {"staff": st_out, "from": f_, "to": t_, "bills": bills, "payments": pays, "totals": tot,
            "pays": sal_pays,
            "attendance": {"present": att.get("P", 0), "absent": att.get("A", 0), "half": att.get("H", 0), "leave": att.get("L", 0)}}


def staff_pay_html(pay_id, admin, S):
    """Ek tankhwah / advance ki adaigi ka evidence (A4): invoice no, staff, mahina, kind, tareeqa, raqam, account.
    Admin ko CNIC aur poora account; baaqi ko account masked aur CNIC nahi."""
    p_ = q("SELECT p.id AS pay_id, COALESCE(p.inv_no,'') AS inv_no, p.day, p.month, COALESCE(p.kind,'SALARY') AS kind, "
           "COALESCE(p.method,'') AS method, COALESCE(p.acct_no,'') AS acct_no, p.amount, COALESCE(s.name,'') AS staff_name, "
           "COALESCE(s.cnic,'') AS cnic FROM staff_pay p LEFT JOIN staff s ON s.id=p.staff_id WHERE p.id=?", (pay_id,), one=True)
    if not p_:
        raise ApiError(404, "Payment nahi mila")
    acct = (p_["acct_no"] or "") if admin else staff_acct_mask(p_["acct_no"])
    shop = escape(S.get("hospital_name") or "")
    addr = escape(S.get("address") or "")
    phone = escape(S.get("phone") or "")
    cnic_row = ("<tr><th>CNIC</th><td>%s</td></tr>" % escape(p_["cnic"] or "-")) if admin else ""
    css = ("@page{size:A4;margin:12mm}*{box-sizing:border-box}"
           "body{font-family:Arial,Helvetica,sans-serif;color:#111;font-size:13px;margin:0}"
           ".top{display:flex;justify-content:space-between;border-bottom:2px solid #222;padding-bottom:6px}"
           "h1{font-size:18px;margin:0}table.kv{width:100%;border-collapse:collapse;margin-top:16px}"
           "table.kv th,table.kv td{border-bottom:1px solid #ddd;padding:8px;text-align:left;vertical-align:top}"
           "table.kv th{width:30%;background:#f3f3f3}.noprint{margin:10px 0}@media print{.noprint{display:none}}")
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>Tankhwah evidence - %s</title><style>%s</style><body>"
            "<div class=noprint><button onclick='window.print()'>Print / PDF</button> "
            "<span>Print ke waqt 'Save as PDF' chunein.</span></div>"
            "<div class=top><div><h1>%s</h1><div>%s</div><div>%s</div></div>"
            "<div style='text-align:right'><b>Tankhwah ki adaigi</b></div></div>"
            "<table class=kv>"
            "<tr><th>Invoice no</th><td>%s</td></tr>"
            "<tr><th>Tareekh</th><td>%s</td></tr>"
            "<tr><th>Staff</th><td>%s</td></tr>"
            "%s"
            "<tr><th>Mahina</th><td>%s</td></tr>"
            "<tr><th>Kind</th><td>%s</td></tr>"
            "<tr><th>Tareeqa</th><td>%s</td></tr>"
            "<tr><th>Account</th><td>%s</td></tr>"
            "<tr><th>Raqam</th><td>Rs %s</td></tr>"
            "</table></body>") % (
        escape(p_["inv_no"] or str(p_["pay_id"])), css, shop or "&nbsp;", addr, phone,
        escape(p_["inv_no"] or "-"), escape(p_["day"] or ""), escape(p_["staff_name"]), cnic_row,
        escape(p_["month"] or ""), escape(STAFF_PAY_LABEL.get(p_["kind"], p_["kind"] or "-")),
        escape(STAFF_PAY_LABEL.get(p_["method"], p_["method"] or "-")), escape(acct or "-"), money(p_["amount"]))



def staff_invoice_html(d, S):
    """Staff ka detailed invoice (A4). Browser ke Print > Save as PDF se PDF banta hai."""
    st = d["staff"]
    shop = escape(S.get("hospital_name") or "")
    addr = escape(S.get("address") or "")
    phone = escape(S.get("phone") or "")
    rows = []
    for b_ in d["bills"]:
        stt = {"PAID": "Paid", "DUE": "Baqaya"}.get(b_["status"], b_["status"])
        rows.append("<tr class=bh><td>%s</td><td>%s</td><td>%s</td><td colspan=2>%s</td>"
                    "<td class=r>%s</td></tr>" % (escape(b_["bill_no"]), escape(str(b_["ts"])[:16]), escape(b_["patient"] or "-"),
                                                  escape(stt), money(b_["total"])))
        for it in b_["items"]:
            if it.get("refused"):
                continue
            rows.append("<tr><td></td><td colspan=2>%s%s</td><td class=r>%s %s</td><td class=r>%s</td>"
                        "<td class=r>%s</td></tr>" % (escape(it["name"]), (" <small>(%s)</small>" % escape(it["batch_no"])) if it["batch_no"] else "",
                                                      ("%g" % it["qty"]), escape(it["unit_name"]), money(it["price"]),
                                                      money((it["qty"] or 0) * (it["price"] or 0))))
        rows.append("<tr class=bs><td></td><td colspan=5>Wasooli Rs %s &nbsp; Chhoot Rs %s &nbsp; Baqaya Rs %s</td></tr>" % (
            money(b_["paid"]), money(b_["waived"]), money(b_["balance"])))
    if not rows:
        rows.append("<tr><td colspan=6>Is daur mein is staff ka koi udhaar nahi.</td></tr>")
    prow = []
    for p_ in d["payments"]:
        prow.append("<tr%s><td>%s</td><td>%s</td><td class=r>%s</td><td class=r>%s</td><td>%s</td></tr>" % (
            "" if p_["active"] else " class=off", escape(str(p_["ts"])[:16]), escape(p_["user"] or ""),
            money(p_["paid"]), money(p_["waived"]), escape((p_["note"] or "") + ("" if p_["active"] else " (wapas ho chuki)"))))
    if not prow:
        prow.append("<tr><td colspan=5>Is daur mein koi wasooli nahi hui.</td></tr>")
    srow = []
    for p_ in d.get("pays") or []:
        srow.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class=r>%s</td></tr>" % (
            escape(p_["inv_no"] or "-"), escape(p_["day"] or ""), escape(p_["month"] or ""),
            escape(STAFF_PAY_LABEL.get(p_["kind"], p_["kind"] or "-")), escape(STAFF_PAY_LABEL.get(p_["method"], p_["method"] or "-")),
            escape(p_["acct"] or "-"), money(p_["amount"])))
    if not srow:
        srow.append("<tr><td colspan=7>Is daur mein tankhwah ki koi adaigi nahi hui.</td></tr>")
    cnic_html = (" &nbsp; <b>CNIC:</b> %s" % escape(st["cnic"])) if st.get("cnic") else ""
    tot = d["totals"]
    css = ("@page{size:A4;margin:12mm}*{box-sizing:border-box}"
           "body{font-family:Arial,Helvetica,sans-serif;color:#111;font-size:12px;margin:0}"
           ".top{display:flex;justify-content:space-between;border-bottom:2px solid #222;padding-bottom:6px}"
           "h1{font-size:18px;margin:0}h2{font-size:14px;margin:14px 0 4px}"
           "table{width:100%;border-collapse:collapse}th,td{border-bottom:1px solid #ddd;padding:4px 5px;text-align:left;vertical-align:top}"
           "th{background:#f3f3f3}.r{text-align:right;white-space:nowrap}.bh td{background:#fafafa;font-weight:bold}"
           ".bs td{font-size:11px;color:#444;border-bottom:2px solid #bbb}.off td{color:#999;text-decoration:line-through}"
           ".sum{margin-top:12px;width:340px;margin-left:auto}.sum div{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid #eee}"
           ".big{font-size:15px;font-weight:bold}.noprint{margin:10px 0}@media print{.noprint{display:none}}")
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Staff invoice - %s</title>"
            "<style>%s</style><body>"
            "<div class=noprint><button onclick='window.print()'>Print / PDF</button> "
            "<span>Print ke waqt 'Save as PDF' chunein.</span></div>"
            "<div class=top><div><h1>%s</h1><div>%s</div><div>%s</div></div>"
            "<div style='text-align:right'><b>Staff udhaar invoice</b><div>Daur: %s se %s</div>"
            "<div>Taiyar: %s</div></div></div>"
            "<div style='margin-top:8px'><b>Staff:</b> %s &nbsp; <b>Kaam:</b> %s &nbsp; <b>Phone:</b> %s%s</div>"
            "<h2>Bills aur dawaiyan</h2>"
            "<table><thead><tr><th>Bill no</th><th>Tareekh</th><th>Mareez</th><th colspan=2>Dawai / status</th><th class=r>Raqam (Rs)</th></tr></thead>"
            "<tbody>%s</tbody></table>"
            "<h2>Tankhwah ki adaigi</h2>"
            "<table><thead><tr><th>Invoice no</th><th>Tareekh</th><th>Mahina</th><th>Kind</th><th>Tareeqa</th><th>Account</th><th class=r>Raqam (Rs)</th></tr></thead>"
            "<tbody>%s</tbody></table>"
            "<h2>Wasooli aur chhoot</h2>"
            "<table><thead><tr><th>Tareekh</th><th>Kisne darj kiya</th><th class=r>Wasooli (Rs)</th><th class=r>Chhoot (Rs)</th><th>Note</th></tr></thead>"
            "<tbody>%s</tbody></table>"
            "<div class=sum>"
            "<div><span>Is daur mein udhaar (bills)</span><b>Rs %s</b></div>"
            "<div><span>Wasooli</span><b>Rs %s</b></div>"
            "<div><span>Chhoot (discount)</span><b>Rs %s</b></div>"
            "<div class=big><span>Kul baqaya abhi</span><span>Rs %s</span></div></div>"
            "</body>") % (
        escape(st["name"]), css, shop or "&nbsp;", addr, phone,
        escape(d["from"]), escape(d["to"]), escape(now()[:16]),
        escape(st["name"]), escape(st["job"]), escape(st["phone"]), cnic_html,
        "".join(rows), "".join(srow), "".join(prow),
        money(tot["sale"]), money(tot["payments"]), money(tot["discount"]), money(tot["outstanding"]))


# ---------------------------------------------------------------- 5.9: staff record, identity docs (CNIC, dastavez: sirf admin)
STAFF_DOC_KINDS = ("cnic_front", "cnic_back", "other")
STAFF_DOC_MIMES = ("image/jpeg", "image/png", "application/pdf")
STAFF_DOC_MAX = 3 * 1024 * 1024          # 3 MB (decode ke baad ki size)


def cnic_clean(v):
    return re.sub(r"[^0-9-]", "", str(v or "").strip())[:20]


def acct_clean(v):
    return re.sub(r"[^0-9A-Za-z -]", "", str(v or "").strip())[:40]


def staff_public(s_, admin):
    """Staff ka base record (salary ka hisaab yahan nahi). Non-admin ko cnic, docs aur poora account number nahi milta."""
    acct = s_["acct_no"] or ""
    out = {"id": s_["id"], "name": s_["name"], "phone": s_["phone"] or "", "job": s_["job"] or "",
           "salary": round(s_["salary"] or 0.0, 2), "active": bool(s_["active"]),
           "salary_mode": s_["salary_mode"] or "monthly", "daily_wage": round(s_["daily_wage"] or 0.0, 2),
           "join_date": s_["join_date"] or "", "leave_date": s_["leave_date"] or "",
           "bank_name": s_["bank_name"] or "", "acct_title": s_["acct_title"] or "",
           "acct_masked": ("*" * (len(acct) - 4) + acct[-4:]) if len(acct) > 4 else ("****" if acct else ""),
           "status_kind": s_["status_kind"] or "", "status_date": s_["status_date"] or "",
           "status_note": s_["status_note"] or "", "cnic_set": bool(s_["cnic"])}
    if admin:
        out["acct_no"] = acct
        out["cnic"] = s_["cnic"] or ""
        out["docs"] = q("SELECT id, kind, name, ts FROM staff_docs WHERE staff_id=? ORDER BY id", (s_["id"],))
    return out


def staff_save(body, u):
    """Staff naya ya badlaav (id ho to). Jo field na bheja ho, purani qeemat rehti hai. CNIC sirf admin.
    Band karne par wajah (LEAVE/TEMP/QUIT) lazmi; QUIT par leave date khali ho to wahi date."""
    adm = u.get("role") == "admin"
    cur = None
    if body.get("id"):
        cur = q("SELECT * FROM staff WHERE id=?", (int(num(body.get("id"))),), one=True)
        if not cur:
            raise ApiError(404, "Staff nahi mila")

    def got(k):
        return k in body and body.get(k) is not None

    def old(k, d=""):
        return cur[k] if cur is not None and cur[k] is not None else d

    name = " ".join(str(body.get("name") if got("name") else old("name")).split())[:80]
    if not name:
        raise ApiError(400, "Staff ka naam likhein")
    sal = round(num(body.get("salary") if got("salary") else old("salary", 0)), 2)
    if sal < 0:
        raise ApiError(400, "Tankhwah manfi nahi ho sakti")
    phone = re.sub(r"[^0-9+ -]", "", str(body.get("phone") or ""))[:20] if got("phone") else old("phone")
    job = str(body.get("job") or "").strip()[:60] if got("job") else old("job")
    smode = str(body.get("salary_mode") or "monthly").strip().lower() if got("salary_mode") else (old("salary_mode") or "monthly")
    if smode not in ("monthly", "daily"):
        raise ApiError(400, "Tankhwah ka tareeqa monthly ya daily chunein")
    dwage = round(num(body.get("daily_wage") if got("daily_wage") else old("daily_wage", 0)), 2)
    if dwage < 0:
        raise ApiError(400, "Daily mazdoori manfi nahi ho sakti")
    dates = {}
    for k in ("join_date", "leave_date"):
        v = str(body.get(k) or "").strip()[:10] if got(k) else str(old(k) or "")
        dates[k] = _valid_day(v) if v else ""
    jd, ld = dates["join_date"], dates["leave_date"]
    if jd and ld and ld < jd:
        raise ApiError(400, "Leave date join date se pehle nahi ho sakti")
    bank = " ".join(str(body.get("bank_name") or "").split())[:60] if got("bank_name") else old("bank_name")
    atitle = " ".join(str(body.get("acct_title") or "").split())[:80] if got("acct_title") else old("acct_title")
    an = old("acct_no")
    if got("acct_no") and "*" not in str(body.get("acct_no")):    # masked copy (non-admin ka form) par purana account rahe
        an = acct_clean(body.get("acct_no"))
    cn = old("cnic")
    if got("cnic"):
        new_cn = cnic_clean(body.get("cnic"))
        if adm:
            cn = new_cn
        elif new_cn and new_cn != cn:           # non-admin khali CNIC bheje to koi tabdeeli nahi; alag CNIC par 403
            raise ApiError(403, "CNIC sirf admin badal sakta hai")
    want = flag_on(body.get("active")) if got("active") else (bool(cur["active"]) if cur is not None else True)
    st_kind, st_date, st_note = status_pick(body, want, cur)
    if st_kind == "QUIT" and not ld:
        ld = st_date                                  # job chhod di: leave date khali ho to wahi date
    vals = (name, phone, job, sal, 1 if want else 0, smode, dwage, jd, ld, bank, atitle, an, cn, st_kind, st_date, st_note)
    if cur is not None:
        x("UPDATE staff SET name=?, phone=?, job=?, salary=?, active=?, salary_mode=?, daily_wage=?, join_date=?, leave_date=?, "
          "bank_name=?, acct_title=?, acct_no=?, cnic=?, status_kind=?, status_date=?, status_note=? WHERE id=?", vals + (cur["id"],))
        sid, action = cur["id"], "staff_edit"
    else:
        sid = x("INSERT INTO staff(name,phone,job,salary,active,created,user,salary_mode,daily_wage,join_date,leave_date,"
                "bank_name,acct_title,acct_no,cnic,status_kind,status_date,status_note) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", vals[:5] + (now(), u["username"]) + vals[5:])
        action = "staff_add"
    parts = ["%s tankhwah %g" % (name, sal)]              # audit mein poora CNIC ya account nahi: sirf aakhri 4
    if an:
        parts.append("acct %s" % last4(an))
    if cn:
        parts.append("cnic %s" % last4(re.sub(r"\D", "", cn)))
    if not want:
        parts.append("band %s %s" % (st_kind, st_date))
    audit(u["username"], action, "; ".join(parts))
    return {"ok": 1, "id": sid}


def staff_doc_add(u, body):
    """Identity document (JPG, PNG ya PDF, max 3 MB) base64 data URL mein. Sirf admin (route par need_admin)."""
    sid = int(num(body.get("staff_id")))
    s_ = q("SELECT id, name FROM staff WHERE id=?", (sid,), one=True)
    if not s_:
        raise ApiError(404, "Staff nahi mila")
    kind = str(body.get("kind") or "").strip()
    if kind not in STAFF_DOC_KINDS:
        raise ApiError(400, "Document ki qism chunein (cnic_front, cnic_back ya other)")
    m_ = re.fullmatch(r"data:([^;,]+);base64,(.*)", str(body.get("data") or ""), re.S)
    if not m_:
        raise ApiError(400, "File sahi nahi hai")
    mime = m_.group(1).strip().lower()
    if mime not in STAFF_DOC_MIMES:
        raise ApiError(400, "Sirf JPG, PNG ya PDF file lagayein")
    payload = re.sub(r"\s+", "", m_.group(2))
    if len(payload) > STAFF_DOC_MAX * 4 // 3 + 8:
        raise ApiError(400, "File 3 MB se badi hai")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        raise ApiError(400, "File sahi nahi hai")
    if not raw:
        raise ApiError(400, "File khali hai")
    if len(raw) > STAFF_DOC_MAX:
        raise ApiError(400, "File 3 MB se badi hai")
    name = " ".join(str(body.get("name") or kind).split())[:120]
    did = x("INSERT INTO staff_docs(staff_id,kind,name,mime,data,ts,user) VALUES(?,?,?,?,?,?,?)",
            (sid, kind, name, mime, raw, now(), u["username"]))
    audit(u["username"], "staff_doc_add", "%s %s" % (s_["name"], kind))     # file ka naam audit mein nahi (ho sakta hai usmein CNIC ho)
    return {"id": did}


def staff_doc_get(qs):
    d_ = q("SELECT * FROM staff_docs WHERE id=?", (int(num((qs.get("id", ["0"])[0]))),), one=True)
    if not d_:
        raise ApiError(404, "Document nahi mila")
    return {"id": d_["id"], "staff_id": d_["staff_id"], "kind": d_["kind"], "name": d_["name"], "mime": d_["mime"],
            "data": "data:%s;base64,%s" % (d_["mime"], base64.b64encode(d_["data"] or b"").decode("ascii"))}


def staff_doc_del(u, body):
    d_ = q("SELECT d.id, d.kind, s.name AS sname FROM staff_docs d LEFT JOIN staff s ON s.id=d.staff_id WHERE d.id=?",
           (int(num(body.get("id"))),), one=True)
    if not d_:
        raise ApiError(404, "Document nahi mila")
    x("DELETE FROM staff_docs WHERE id=?", (d_["id"],))
    audit(u["username"], "staff_doc_del", "%s %s" % (d_["sname"] or "", d_["kind"]))
    return {"ok": 1}


def staff_me_attendance(method, u, S):
    """5.9: apni haazri (koi bhi login user jiska users.staff_id > 0). POST sirf WiFi/LAN par; aaj ki row ek hi baar banti hai,
    upar wali row kabhi overwrite nahi (already=true)."""
    if S.get("feature_staff") != "1":
        raise ApiError(403, "Staff ka feature band hai (Settings mein chalu karein)")
    if method == "POST" and not u.get("_lan"):
        raise ApiError(403, "Ye attendance sirf WiFi/LAN par lagegi (Cloudflare tunnel par nahi)")
    urow = q("SELECT COALESCE(staff_id,0) AS sid FROM users WHERE username=?", (u["username"],), one=True)
    sid = int(urow["sid"] or 0) if urow else 0
    if sid <= 0:
        raise ApiError(400, "Is user ka staff record se link nahi hai")
    s_ = q("SELECT id, name, COALESCE(active,1) AS active FROM staff WHERE id=?", (sid,), one=True)
    if not s_:
        raise ApiError(404, "Staff nahi mila")
    if not s_["active"]:
        raise ApiError(403, "Aap ki staff record band hai (chutti, band ya job chhodi)")
    day = today()
    if method == "GET":
        r_ = q("SELECT status, src, src_user FROM staff_att WHERE staff_id=? AND day=?", (sid, day), one=True) or {}
        return {"day": day, "status": r_.get("status", ""), "src": r_.get("src", ""), "src_user": r_.get("src_user", ""),
                "lan": bool(u.get("_lan")), "staff_id": sid}
    row = q("SELECT status, src FROM staff_att WHERE staff_id=? AND day=?", (sid, day), one=True)
    if row:
        return {"ok": 1, "day": day, "status": row["status"] or "", "src": row["src"] or "", "already": True}
    x("INSERT OR IGNORE INTO staff_att(staff_id,day,status,user,ts,src,src_user,changed_by,changed_ts) VALUES(?,?,?,?,?,?,?,?,?)",
      (sid, day, "P", u["username"], now(), "self", u["username"], "", ""))
    audit(u["username"], "staff_att_self", "%s %s P" % (s_["name"], day))
    return {"ok": 1, "day": day, "status": "P", "src": "self", "already": False}


def staff_api(method, path, qs, body, u):
    if path == "/api/staff" and method == "GET":
        month = _valid_month((qs.get("month", [""])[0] or today()[:7]))
        day = _valid_day((qs.get("day", [""])[0] or today()))
        adm = u.get("role") == "admin"
        rows = []
        for s_ in q("SELECT * FROM staff ORDER BY active DESC, name"):
            row_ = staff_row(s_, month, day)
            row_.update(staff_public(s_, adm))          # 5.9: base record; cnic, docs, poora account sirf admin ko
            rows.append(row_)
        return {"month": month, "day": day, "staff": rows}
    if path == "/api/staff" and method == "POST":        # naya, ya badlaav (id ke saath)
        return staff_save(body, u)
    if path == "/api/staff/attendance" and method == "GET":     # 5.9: din ki haazri; sab staff (status khali = nishaan nahi)
        day = _valid_day((qs.get("day", [""])[0] or today()))
        rows = q("SELECT s.id AS staff_id, s.name AS name, COALESCE(a.status,'') AS status, COALESCE(a.src,'') AS src, "
                 "COALESCE(a.src_user,'') AS src_user, COALESCE(a.changed_by,'') AS changed_by, COALESCE(a.ts,'') AS ts, "
                 "COALESCE(a.changed_ts,'') AS changed_ts FROM staff s LEFT JOIN staff_att a ON a.staff_id=s.id AND a.day=? "
                 "ORDER BY s.active DESC, s.name", (day,))
        return {"day": day, "rows": rows}
    if path == "/api/staff/attendance" and method == "POST":
        sid = int(num(body.get("staff_id")))
        day = _valid_day(body.get("day") or today())
        st_ = str(body.get("status") or "").upper()
        if st_ not in ("",) + STAFF_ST:
            raise ApiError(400, "Status P, A, H ya L mein se chunein")
        s_ = q("SELECT name FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        cur_ = q("SELECT src FROM staff_att WHERE staff_id=? AND day=?", (sid, day), one=True)
        if not st_:
            x("DELETE FROM staff_att WHERE staff_id=? AND day=?", (sid, day))
        elif cur_ and (cur_["src"] or "") == "self":     # 5.9: khud ki haazri wali row: src self rehti hai, sirf badlaav darj hota hai
            x("UPDATE staff_att SET status=?, changed_by=?, changed_ts=? WHERE staff_id=? AND day=?", (st_, u["username"], now(), sid, day))
        else:
            x("INSERT OR REPLACE INTO staff_att(staff_id,day,status,user,ts,src,src_user,changed_by,changed_ts) VALUES(?,?,?,?,?,?,?,?,?)",
              (sid, day, st_, u["username"], now(), "manual", "", "", ""))
        audit(u["username"], "staff_att", "%s %s %s" % (s_["name"], day, st_ or "clear"))
        return {"ok": 1}
    if path == "/api/staff/adj" and method == "POST":
        sid = int(num(body.get("staff_id")))
        kind = str(body.get("kind") or "")
        if kind not in ("advance", "bonus", "deduct"):
            raise ApiError(400, "Advance, bonus ya kat mein se chunein")
        amt = round(num(body.get("amount")), 2)
        if amt <= 0:
            raise ApiError(400, "Raqam zero se zyada honi chahiye")
        day = _valid_day(body.get("day") or today())
        s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        x("INSERT INTO staff_adj(staff_id,day,kind,amount,note,user,ts) VALUES(?,?,?,?,?,?,?)",
          (sid, day, kind, amt, str(body.get("note") or "").strip()[:120], u["username"], now()))
        audit(u["username"], "staff_" + kind, "%s Rs %g" % (s_["name"], amt))
        return {"ok": 1}
    if path == "/api/staff/pay" and method == "POST":
        sid = int(num(body.get("staff_id")))
        s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        month = _valid_month(body.get("month") or today()[:7])
        amt = round(num(body.get("amount")), 2)
        if amt <= 0:
            raise ApiError(400, "Raqam zero se zyada honi chahiye")
        kind = str(body.get("kind") or "SALARY").strip().upper()
        if kind not in STAFF_PAY_KINDS:
            raise ApiError(400, "Tankhwah ya Advance mein se chunein")
        method_ = str(body.get("method") or "CASH").strip().upper()
        if method_ not in STAFF_PAY_METHODS:
            raise ApiError(400, "Tareeqa CASH, BANK, CHEQUE ya OTHER mein se chunein")
        acct = acct_clean(body.get("acct_no")) if str(body.get("acct_no") or "").strip() else (s_["acct_no"] or "")
        row = staff_row(s_, month, today())
        if amt > max(row["net_due"], 0.0) + 0.005:
            raise ApiError(400, "Baqaya (Rs %g) se zyada nahi de sakte" % max(row["net_due"], 0.0))
        note = str(body.get("note") or "").strip()[:120]
        cur = CONN.cursor()
        try:
            cur.execute("INSERT INTO expenses(day,category,amount,vehicle,payee,ref_no,note,user,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                        (today(), "Tankhwah", amt, "", s_["name"], month, ("Tankhwah " + month + " " + note).strip(), u["username"], now()))
            eid = cur.lastrowid
            cur.execute("INSERT INTO staff_pay(staff_id,month,amount,day,expense_id,user,ts,note,kind,method,acct_no,inv_no) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, month, amt, today(), eid, u["username"], now(), note, kind, method_, acct, ""))
            pid = cur.lastrowid
            inv = "SP-%s-%06d" % (today()[:4], pid)
            cur.execute("UPDATE staff_pay SET inv_no=? WHERE id=?", (inv, pid))
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        audit(u["username"], "staff_pay", "%s %s %s %s Rs %g %s acct %s" % (
            inv, s_["name"], month, kind, amt, method_, ("..." + last4(acct)) if acct else "-"))
        return {"ok": 1, "pay_id": pid, "inv_no": inv, "remaining": round(row["net_due"] - amt, 2)}
    if path == "/api/staff/detail" and method == "GET":
        sid = int(num((qs.get("id", [""])[0] or qs.get("staff_id", ["0"])[0])))
        s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        month = _valid_month((qs.get("month", [""])[0] or today()[:7]))
        return {"salary": staff_row(s_, month, today()), "staff": staff_public(s_, u.get("role") == "admin"),     # 5.9: wahi visibility jo list mein hai
                "adj": q("SELECT id, day, kind, amount, note, user FROM staff_adj WHERE staff_id=? AND substr(day,1,7)=? ORDER BY id DESC", (sid, month)),
                "pay": q("SELECT id AS pay_id, id, month, amount, day, note, user, COALESCE(kind,'SALARY') AS kind, COALESCE(method,'') AS method, COALESCE(inv_no,'') AS inv_no FROM staff_pay WHERE staff_id=? AND month=? ORDER BY id DESC", (sid, month))}
    if path == "/api/staff/dues" and method == "GET":     # 5.9: staff ke udhaar bills, wasooli ki entries, kul baqaya
        sid = int(num((qs.get("staff_id", ["0"])[0])))
        s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        bills = q("SELECT id, bill_no, ts, COALESCE(patient,'') AS patient, total, paid, COALESCE(waived,0) AS waived, status "
                  "FROM bills WHERE staff_id=? AND status<>'CANCELLED' ORDER BY ts DESC, id DESC LIMIT 400", (sid,))
        for b_ in bills:
            b_["due"] = bill_due(b_)
        groups = q("SELECT id, ts, user, paid, COALESCE(waived,0) AS waived, note, COALESCE(active,1) AS active "
                   "FROM staff_pay_groups WHERE staff_id=? ORDER BY id DESC LIMIT 300", (sid,))
        for g_ in groups:
            g_["allocs"] = q("SELECT a.bill_id, b.bill_no, a.paid, a.waived FROM staff_pay_alloc a JOIN bills b ON b.id=a.bill_id "
                             "WHERE a.group_id=?", (g_["id"],))
        return {"staff": {"id": s_["id"], "name": s_["name"], "job": s_["job"] or "", "phone": s_["phone"] or ""},
                "bills": bills, "groups": groups,
                "outstanding": round(sum(b_["due"] for b_ in bills), 2)}
    if path == "/api/staff/dues/pay" and method == "POST":   # 5.9: wasooli (paid) + chhoot (waive); purani bills se shuru
        sid = int(num(body.get("staff_id")))
        s_ = q("SELECT * FROM staff WHERE id=?", (sid,), one=True)
        if not s_:
            raise ApiError(404, "Staff nahi mila")
        amt = round(max(num(body.get("amount")), 0.0), 2)
        waive = round(max(num(body.get("waive")), 0.0), 2)
        if amt + waive <= 0.004:
            raise ApiError(400, "Wasooli ya chhoot (discount) mein se kam az kam ek raqam likhein")
        bills_ = staff_dues_bills(sid)
        outst = round(sum(bill_due(b_) for b_ in bills_), 2)
        if amt + waive > outst + 0.005:
            raise ApiError(400, "%s ka baqaya Rs %g hai; wasooli + chhoot us se zyada nahi ho sakti" % (s_["name"], outst))
        note = str(body.get("note") or "").strip()[:120]
        try:
            gid = CONN.execute("INSERT INTO staff_pay_groups(staff_id,ts,user,paid,waived,note,active) VALUES(?,?,?,?,?,?,1)",
                               (sid, now(), u["username"], amt, waive, note)).lastrowid
            touched = staff_group_apply(gid, bills_, amt, waive)
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        for bid_ in touched:
            vmark(bid_)
        audit(u["username"], "staff_dues_pay", "%s wasooli Rs %g chhoot Rs %g%s" % (s_["name"], amt, waive, (" " + note) if note else ""))
        return {"ok": 1, "group_id": gid, "outstanding": round(outst - amt - waive, 2)}
    if path == "/api/staff/dues/edit" and method == "POST":  # 5.9: payment ki raqam / chhoot / note badalna (pehle wapas, phir naye sire se)
        gid = int(num(body.get("group_id")))
        g_ = q("SELECT * FROM staff_pay_groups WHERE id=? AND COALESCE(active,1)=1", (gid,), one=True)
        if not g_:
            raise ApiError(404, "Ye payment nahi mili ya wapas ho chuki hai")
        amt = round(max(num(body.get("amount")), 0.0), 2)
        waive = round(max(num(body.get("waive")), 0.0), 2)
        if amt + waive <= 0.004:
            raise ApiError(400, "Wasooli ya chhoot mein se kam az kam ek raqam likhein")
        note = str(body["note"] if "note" in body else (g_["note"] or "")).strip()[:120]
        old_ids = [r_["bill_id"] for r_ in q("SELECT bill_id FROM staff_pay_alloc WHERE group_id=?", (gid,))]
        try:
            staff_group_reverse(gid)
            bills_ = staff_dues_bills(g_["staff_id"])
            outst = round(sum(bill_due(b_) for b_ in bills_), 2)
            if amt + waive > outst + 0.005:
                raise ApiError(400, "Baqaya Rs %g hai; itni wasooli ya chhoot nahi ho sakti" % outst)
            CONN.execute("UPDATE staff_pay_groups SET paid=?, waived=?, note=?, user=? WHERE id=?", (amt, waive, note, u["username"], gid))
            touched = staff_group_apply(gid, bills_, amt, waive)
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        for bid_ in set(old_ids) | set(touched):
            vmark(bid_)
        audit(u["username"], "staff_dues_edit", "group %d wasooli Rs %g chhoot Rs %g" % (gid, amt, waive))
        return {"ok": 1, "outstanding": round(outst - amt - waive, 2)}
    if path == "/api/staff/dues/undo" and method == "POST":  # 5.9: ek payment poori tarah wapas (bills phir baqaya)
        gid = int(num(body.get("group_id")))
        g_ = q("SELECT * FROM staff_pay_groups WHERE id=? AND COALESCE(active,1)=1", (gid,), one=True)
        if not g_:
            raise ApiError(404, "Ye payment nahi mili ya pehle se wapas ho chuki hai")
        old_ids = [r_["bill_id"] for r_ in q("SELECT bill_id FROM staff_pay_alloc WHERE group_id=?", (gid,))]
        try:
            staff_group_reverse(gid)
            CONN.execute("UPDATE staff_pay_groups SET active=0 WHERE id=?", (gid,))
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        for bid_ in old_ids:
            vmark(bid_)
        audit(u["username"], "staff_dues_undo", "group %d wapas" % gid)
        return {"ok": 1}
    if path == "/api/staff/invoice" and method == "GET":     # 5.9: detailed invoice ka data (app mein dekhne ke liye)
        sid = int(num((qs.get("staff_id", ["0"])[0])))
        f_, t_ = _staff_range(qs)
        return staff_invoice_data(sid, f_, t_, admin=(u.get("role") == "admin"))
    if path == "/api/staff/doc" and method == "POST":     # 5.9: CNIC / dastavez: sirf admin
        need_admin(u)
        return staff_doc_add(u, body)
    if path == "/api/staff/doc" and method == "GET":
        need_admin(u)
        return staff_doc_get(qs)
    if path == "/api/staff/doc/delete" and method == "POST":
        need_admin(u)
        return staff_doc_del(u, body)
    raise ApiError(404, "Ye staff ka rasta nahi mila")


PACK_PROMPT = ("This is a photo of a medicine pack, strip or box (Pakistan). Return JSON only with these keys: "
               "name (brand name), generic (salt/composition), batch_no, expiry (MM/YYYY), mrp (number in Rs), "
               "barcode (EAN digits if visible, else empty). Use empty strings for anything you cannot read.")


def pack_fields_clean(res):
    """Gemini ke jawab ko saaf karna: naam, batch, expiry (YYYY-MM), MRP, barcode."""
    out = {"name": "", "batch_no": "", "expiry": "", "price": None, "barcode": ""}
    if not isinstance(res, dict):
        return out
    out["name"] = " ".join(str(res.get("name") or "").split())[:80]
    out["batch_no"] = re.sub(r"[^A-Za-z0-9\-/]", "", str(res.get("batch_no") or ""))[:30].upper()
    out["expiry"] = label_exp_norm(res.get("expiry") or "")
    try:
        p_ = float(str(res.get("mrp") or res.get("price") or "").replace(",", "").strip() or 0)
        out["price"] = round(p_, 2) if p_ > 0 else None
    except (TypeError, ValueError):
        out["price"] = None
    out["barcode"] = re.sub(r"\D", "", str(res.get("barcode") or ""))[:14]
    return out


def parse_pack_text(text):
    """OCR ka text -> naam, batch, expiry (YYYY-MM), MRP (Rs), barcode (EAN-13 / EAN-8). Jo na mile wo khali."""
    out = {"name": "", "batch_no": "", "expiry": "", "price": None, "barcode": ""}
    t = str(text or "")
    m_ = re.search(r"(?i)\b(?:batch|b\.?\s*no\.?|lot)\b\s*(?:no\.?)?\s*[:#.\-]?\s*([A-Z0-9][A-Z0-9\-/]{2,15})", t)
    if m_:
        out["batch_no"] = m_.group(1).upper()
    m_ = re.search(r"(?i)(?:exp\w*|use\s*before)\.?\s*(?:date)?\s*[:\-]?\s*(\d{1,2})\s*[/.\-]\s*(\d{2,4})", t)
    if m_ and 1 <= int(m_.group(1)) <= 12:
        yr = int(m_.group(2)) if len(m_.group(2)) == 4 else 2000 + int(m_.group(2))
        out["expiry"] = "%04d-%02d" % (yr, int(m_.group(1)))
    else:
        m_ = re.search(r"(?i)(?:exp\w*|use\s*before)\.?\s*[:\-]?\s*(\d{4})\s*[/.\-]\s*(\d{1,2})", t)
        if m_ and 1 <= int(m_.group(2)) <= 12:
            out["expiry"] = "%s-%02d" % (m_.group(1), int(m_.group(2)))
    m_ = re.search(r"(?i)(?:\bmrp\b|\bm\.\s*r\.\s*p\.?|\bprice\b|\brs\.?|\bpkr\b)\s*[:.]?\s*(\d{1,5}(?:[.,]\d{1,2})?)", t)
    if m_:
        try:
            out["price"] = float(m_.group(1).replace(",", "."))
        except ValueError:
            out["price"] = None
    m_ = re.search(r"(?<!\d)(\d{13}|\d{8})(?!\d)", t)
    if m_:
        out["barcode"] = m_.group(1)
    skip = re.compile(r"(?i)(mrp|batch|b\.?\s*no|exp|rs\.?|price|mfg|manufactur|lot|tablet|capsule|pack|keep|store|"
                      r"each|contains|composition|pkr|dose|www|tel|phone|no\.)")
    for ln in t.splitlines():
        s_ = " ".join(ln.split())
        if len(re.sub(r"[^A-Za-z]", "", s_)) >= 3 and len(s_) <= 40 and not re.search(r"\d", s_) and not skip.search(s_):
            out["name"] = s_[:80]
            break
    return out


def api(method, path, qs, body, u):
    if path.startswith("/api/pay/"):          # 5.9: payments (payhub.py)
        return payhub.api(method, path, qs, body, u)
    S = settings()
    if path.startswith("/api/hl/"):
        if path in ("/api/hl/health", "/api/hl/line_upsert", "/api/hl/clear", "/api/hl/collectors", "/api/hl/settings"):
            return hl_inbound(method, path, body)       # hospital se, link key ke saath
        if not u:
            raise ApiError(401, "Login karein")
        return hl_ui(method, path, qs, body, u)
    if path.startswith("/api/owner/") and not _owner_ok():
        raise ApiError(403, "Ijazat nahi")
    m = re.match(r"^/api/bills/(\d+)/return$", path)
    if m and method == "POST":
        return bill_return(u, int(m.group(1)), body.get("items") or [], (body.get("reason") or "").strip()[:120] or "wapsi", str(body.get("refund_method") or "cash"))
    if path == "/api/dayclose" and method == "GET":
        need(u, "reports")
        return day_summary((qs.get("day", [""])[0] or today())[:10])
    if path == "/api/dayclose" and method == "POST":
        return day_save(u, body)
    if path == "/api/owner/info" and method == "GET":   # owner dashboard (gateway ke zariye): sirf licence ki halat
        st = lic_status()
        return {"machine_id": st.get("machine_id"), "hospital": st.get("hospital"), "state": st.get("state"),
                "expires": st.get("expires"), "days_left": st.get("days_left"), "pcs": st.get("pcs"),
                "email": _get_raw("license_email") or "", "version": APP_VERSION, "slug": store_slug_value(),
                "phone": (settings().get("phone") or "") if settings().get("reg_contact") == "1" else ""}   # store ka mobile sirf opt-in par
    if path == "/api/owner/apply" and method == "POST":   # naya licence code; code owner ke signature se check hota hai
        apply_license_code("owner-remote", (body.get("code") or "").strip(), body.get("email") or "", allow_reduce=True)
        return lic_status()
    if path == "/api/brand":
        n, ph = vendor_brand()
        cid, sec = g_cfg()
        try:
            ou = (json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8")).get("oracle_url") or "").strip()
        except (OSError, ValueError):
            ou = ""
        return {"name": n, "phone": ph, "google_login": bool(cid and (sec or g_relay_ok())), "demo": demo_available(), "oracle_url": ou,
                "gis_client_id": g_gis_client_id(), "gis_origin": "http://localhost:%d" % PORT,
                "gis_origins": gis_origins()}   # 5.9.1: localhost par Google login; Settings ke https link par bhi
    if path == "/api/demo_start" and method == "POST":
        return demo_login()
    if path == "/api/forgot" and method == "POST":
        return forgot(S, body)
    if path == "/api/reset" and method == "POST":
        return reset_password(body)
    if path == "/api/login":
        uname = (body.get("username") or "").strip().lower()
        lock_check(uname)
        r = q("SELECT * FROM users WHERE username=? AND active=1", (uname,), one=True)
        if not r or hash_pw(body.get("password") or "", r["salt"]) != r["pw"]:
            lock_fail(uname)
            raise ApiError(401, "Username ya password galat hai")
        FAILS.pop(uname, None)
        check_device(r)
        tok = secrets.token_hex(24)
        sess_add(tok, r["id"])
        audit(r["username"], "login")
        sync_kick("login")         # 5.11: login par away sync (5 min mein ek dafa)
        if r["role"] == "admin":   # 5.8: admin password se backup folder ki key banti hai (sirf memory mein)
            bk_unlock(body.get("password") or "")
        return {"token": tok, "user": public_user(r)}
    if path == "/api/logout" and method == "POST":     # 5.15: browser se logout par server par bhi login khatam
        sess_drop(getattr(REQ, "tok", ""))
        return {"ok": True}
    if path == "/api/google/login_start" and method == "POST":
        return g_login_start()
    if path == "/api/google/login_finish" and method == "POST":
        return g_login_finish(body.get("ticket"))
    if path == "/api/google/login_gis" and method == "POST":   # 5.9.1: Google login on this PC (localhost): no secret, no Oracle link
        return g_login_gis(body.get("credential"))
    if not u:
        raise ApiError(401, "Login karein")
    if u.get("must_change") and path not in ("/api/me", "/api/me/prefs", "/api/setup_account"):
        raise ApiError(403, "Pehle apna username aur password badlein")
    if path == "/api/setup_account" and method == "POST":
        return setup_account(u, body)
    if path == "/api/me":
        adm = u.get("role") == "admin"
        me_ = q("SELECT staff_id FROM users WHERE id=?", (u["id"],), one=True) or {}
        return {"id": u["id"], "username": u["username"], "name": u.get("name") or "", "role": u["role"], "is_admin": adm,
                "perms": list(ALL_PERMS) if adm else list(u.get("perms") or []), "staff_id": int(me_.get("staff_id") or 0),
                "lan": bool(u.get("_lan")), "prefs": user_prefs(u["id"]),
                "user": public_user(u), "settings": dict(public_settings(S, u), data_dir=DATA), "license": lic_status()}
    if path == "/api/me/prefs" and method == "POST":     # 5.9: theme, hk_logout (har logged-in user)
        return prefs_save(u, body)
    if path == "/api/change_password" and method == "POST":
        if body.get("password"):
            check_new_password(body["password"])
            set_password(u["id"], body["password"], 0)
            audit(u["username"], "password_change")
        if "email" in body:
            em = check_email(body.get("email"))
            if em and q("SELECT 1 FROM users WHERE lower(email)=? AND id!=?", (em.lower(), u["id"])):
                raise ApiError(400, "Ye email kisi aur user ke paas hai")
            x("UPDATE users SET email=? WHERE id=?", (em, u["id"]))
            audit(u["username"], "email_change")
        return {"ok": 1}
    if path == "/api/medicines/delete" and method == "POST":
        need_admin(u)
        guard()
        mid = int(num(body.get("id")))
        med = q("SELECT name FROM medicines WHERE id=?", (mid,), one=True)
        if not med:
            raise ApiError(400, "Dawai nahi mili")
        # Asli delete nahi: bills aur reports mein naam rehta hai, bas list aur search se hat jati hai
        x("UPDATE medicines SET active=0 WHERE id=?", (mid,))
        audit(u["username"], "medicine_delete", med["name"])
        return {"ok": 1}
    if path == "/api/medicines/shelf" and method == "POST":   # stock screen se jaldi shelf / rack badalna
        need(u, "stock")
        guard()
        if "shelf" not in body:
            raise ApiError(400, "Shelf (jagah) likhein")
        mid = int(num(body.get("id")))
        if not mid:
            raise ApiError(400, "Dawai chuniye")
        return {"ok": 1, "shelf": set_shelf(u, mid, body.get("shelf"))}
    if path == "/api/labels/print" and method == "POST":
        need(u, "stock")
        S_ = settings()
        link_ = (S_.get("label_link") or "browser").strip()   # 5.9: com (COM port) | lan (IP) | browser (purana)
        com_ = (S_.get("label_printer_com") or "").strip()
        ip = (S_.get("label_printer_ip") or "").strip()
        if link_ == "com":
            if not com_:
                raise ApiError(400, "Label printer ka COM port Settings mein likhein")
        elif not ip:
            raise ApiError(400, "Label printer ka IP Settings mein likhein, ya label browser se chhapein")
        job_ = label_job_get(body.get("token")) if body.get("token") else None
        if job_:
            rows, o_, size_ = job_["rows"], job_["opts"], job_["size"]
        else:
            rows = label_build(u, body)
            o_ = label_opts_of(body.get("opts"), S_)
            label_opts_save(o_, body.get("opts"))
            size_ = label_size_of(S_)
        copies = min(max(int(num(body.get("copies"), 1)), 1), 50)
        try:
            data_ = tspl_labels(rows, copies, size_, o_)
            if link_ == "com":   # 5.9: serial / USB label printer par seedha COM port se
                hwlinks.send_com(com_, int(num(S_.get("label_printer_baud"), 9600) or 9600), data_)
            else:
                label_send(ip, data_)
        except OSError as e:
            if link_ == "com":
                raise ApiError(502, "Label printer (%s) par nahi chhap saka (%s). COM port aur baud rate check karein." % (com_, e))
            raise ApiError(502, "Label printer tak nahi pahunch saka (%s). IP, power aur network check karein." % e)
        n_ = sum(int(r_.get("copies") or copies) for r_ in rows)
        audit(u["username"], "labels_print", "%d dawai x %d" % (len(rows), n_))
        return {"ok": 1, "items": len(rows), "copies": n_}
    if path == "/api/labels/job" and method == "POST":    # 5.9: label list (naam, code, price, purana price, expiry, copies, event) -> print ka link
        need(u, "stock")
        S_ = settings()
        rows = label_build(u, body)
        o_ = label_opts_of(body.get("opts"), S_)
        label_opts_save(o_, body.get("opts"))
        tok = label_job_put({"rows": rows, "size": label_size_of(S_), "opts": o_})
        n_ = sum(r_["copies"] for r_ in rows)
        audit(u["username"], "labels_job", "%d dawai x %d" % (len(rows), n_))
        return {"ok": 1, "token": tok, "items": len(rows), "copies": n_, "url": "/print/labels?job=" + tok}
    if path == "/api/labels/events" and method == "GET":  # 5.9: active event codes ki list
        need(u, "stock")
        return q("SELECT lc.code, lc.name, lc.price, lc.old_price, lc.expiry, lc.event, lc.created, lc.user, "
                 "COALESCE(m.name,'') AS med_name, COALESCE(m.item_code,'') AS item_code FROM label_codes lc "
                 "LEFT JOIN medicines m ON m.id=lc.medicine_id WHERE COALESCE(lc.active,1)=1 "
                 "ORDER BY lc.created DESC, lc.code LIMIT 300")
    if path == "/api/labels/events/off" and method == "POST":   # 5.9: event code band (scan par ab naya price nahi milega)
        need(u, "stock")
        guard()
        code = str(body.get("code") or "").strip()[:40]
        if not code or not q("SELECT 1 FROM label_codes WHERE code=?", (code,), one=True):
            raise ApiError(404, "Ye event code nahi mila")
        x("UPDATE label_codes SET active=0 WHERE code=?", (code,))
        audit(u["username"], "label_event_off", code)
        return {"ok": 1}
    if path == "/api/pack/read" and method == "POST":     # 5.9: dawai ke pack ki photo -> naam, batch, expiry, MRP, barcode
        need(u, "stock")
        S_ = settings()
        data_ = str(body.get("data") or "")
        if data_.startswith("data:") and "," in data_:
            data_ = data_.split(",", 1)[1]
        try:
            raw_ = base64.b64decode(data_, validate=False)
        except (ValueError, TypeError):
            raise ApiError(400, "Photo samajh nahi aayi. Dobara lein")
        if not raw_ or len(raw_) > 8 * 1024 * 1024:
            raise ApiError(400, "Photo khali hai ya bahut bari hai (8 MB tak)")
        mime_, ext_ = sniff(raw_)
        if not mime_ or not mime_.startswith("image/"):
            raise ApiError(400, "Sirf JPG ya PNG photo chalegi")
        tmp_dir = os.path.join(DATA, "packtmp")
        os.makedirs(tmp_dir, exist_ok=True)
        src_ = os.path.join(tmp_dir, "pack-%s%s" % (secrets.token_hex(6), ext_))
        text_, source_, fields_ = "", "", {}
        try:
            with open(src_, "wb") as f_:
                f_.write(raw_)
            if intel.ocr_available():
                with unlocked():
                    text_ = intel.ocr_image_text(src_) or ""
                if text_.strip():
                    source_ = "local"
                    fields_ = parse_pack_text(text_)
            if not source_ and (S_.get("gemini_key") or "").strip():
                try:
                    with unlocked():
                        res_ = gemini_extract(S_, src_, mime_, PACK_PROMPT, job="pack_read")
                    fields_ = pack_fields_clean(res_)
                    source_ = "gemini"
                except Exception as e_:
                    print("Pack AI:", e_)
        finally:
            try:
                os.remove(src_)
            except OSError:
                pass
        if not source_ or not any(fields_.get(k_) for k_ in ("name", "batch_no", "expiry", "price", "barcode")):
            return {"ok": 0, "source": source_, "text": text_[:1500], "fields": {},
                    "message": "Photo se kuch nahi padha gaya. Saaf photo lein, ya fields khud likh dein. "
                               "(Windows PC par local OCR chalta hai; Settings mein Gemini key ho to AI bhi parhta hai.)"}
        return {"ok": 1, "source": source_, "text": text_[:1500], "fields": fields_}
    if path == "/api/medicines":
        if method == "GET":
            return search_medicines(u, qs)
        need(u, "stock")
        guard()
        name = (body.get("name") or "").strip()
        if not name:
            raise ApiError(400, "Medicine ka naam likhein")
        tv_ = body.get("tax_pct")   # 5.9: tax % (khali = store ka default; 0 = tax nahi). Pehle hi check: aadha save na ho
        tax_v = None
        if tv_ not in (None, ""):
            try:
                tax_v = round(float(tv_), 4)
            except (TypeError, ValueError):
                raise ApiError(400, "Tax % sahi likhein (0 se 100 tak)")
            if not 0 <= tax_v <= 100:
                raise ApiError(400, "Tax % 0 se 100 ke beech hona chahiye")
        mid = body.get("id")
        is_new = not mid
        cat = catalog_find(name) if is_new else None
        if cat:   # naya medicine: jo store ne khud nahi bhara wo catalog se bhar do
            if not (body.get("generic") or "").strip():
                body["generic"] = cat.get("generic", "")
            if not num(body.get("strip_size")) and cat.get("strip"):
                body["strip_size"] = cat["strip"]
            if not num(body.get("box_size")) and cat.get("box"):
                body["box_size"] = cat["box"]
        vals = (name, body.get("generic", ""), (body.get("barcode") or "").strip() or None, body.get("unit", ""),
                num(body.get("min_stock")), body.get("supplier_id") or None, 1 if body.get("controlled") else 0,
                1 if body.get("rx_only") else 0)
        ext = (int(num(body.get("strip_size"))), int(num(body.get("box_size"))), 1 if body.get("is_service") else 0)
        ic0 = str(body.get("item_code") or "").strip()[:40]
        if ic0 and q("SELECT 1 FROM medicines WHERE item_code=? AND id<>? AND COALESCE(active,1)=1", (ic0, mid or 0), one=True):
            raise ApiError(400, "Ye item code kisi aur dawai ka hai")
        if mid:
            x("UPDATE medicines SET name=?,generic=?,barcode=?,unit=?,min_stock=?,supplier_id=?,controlled=?,rx_only=? WHERE id=?", vals + (mid,))
        else:
            mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,supplier_id,controlled,rx_only) VALUES(?,?,?,?,?,?,?,?)", vals)
        x("UPDATE medicines SET strip_size=?, box_size=?, is_service=? WHERE id=?", ext + (mid,))
        if "shelf" in body:   # shelf (jagah) sirf tab badlegi jab form ne ye field bheja ho
            set_shelf(u, mid, body.get("shelf"))
        if "category" in body:   # category (optional): sirf tab badle jab form ne ye field bheja ho
            x("UPDATE medicines SET category=? WHERE id=?", ((str(body.get("category") or "").strip())[:60], mid))
        if "tax_pct" in body:    # 5.9: dawai ka apna tax % (None = store ka default; 0 = tax nahi)
            x("UPDATE medicines SET tax_pct=? WHERE id=?", (tax_v, mid))
        if is_new and settings().get("share_medicine") == "1" and not body.get("is_service") and (
                (body.get("generic") or "").strip() or ext[0] or ext[1]):
            threading.Thread(target=contrib_send, args=(name, body.get("generic", ""), body.get("unit", ""), ext[0], ext[1]), daemon=True).start()
        ic_new = str(body.get("item_code") or "").strip()[:40]
        if ic_new:   # khaali chhorne par purana code qaim rehta hai, chhapa hua label bekaar nahi hota
            x("UPDATE medicines SET item_code=? WHERE id=?", (ic_new, mid))
        elif not str((q("SELECT item_code FROM medicines WHERE id=?", (mid,), one=True) or {}).get("item_code") or "").strip():
            # khaali code par sync wala trigger khud ITM code deta hai (PC prefix ke saath, PCs ke beech unique)
            x("UPDATE medicines SET item_code=item_code WHERE id=? AND (item_code IS NULL OR TRIM(item_code)='')", (mid,))
        kind = (body.get("svc_kind") or "") if ext[2] else ""
        kind = kind if kind in ("fee", "saman") else ("fee" if ext[2] else "")
        x("UPDATE medicines SET svc_kind=? WHERE id=?", (kind, mid))
        # Dawai ki qism (tablet, syrup, drops, injection, saman...). Unit khali ho to qism ke mutabiq default.
        form = str(body.get("form") or "").strip()[:30]
        if form:
            x("UPDATE medicines SET form=? WHERE id=?", (form, mid))
            if not str(body.get("unit") or "").strip():
                x("UPDATE medicines SET unit=? WHERE id=? AND (unit IS NULL OR unit='')", (FORM_UNIT.get(form, "pc"), mid))
        if ext[2]:
            service_batch(mid, num(body.get("service_price")))
        audit(u["username"], "medicine_save", name)
        # 5.9: ye route sirf dawai ki master entry likhta hai (batch nahi). Stock ka cut POST /api/purchase mein hota hai.
        return {"id": mid, "unstock_cut_done": 0, "unstock_pending_left": unstock_pending(mid)}
    if path == "/api/purchase" and method == "POST":
        return purchase(u, body)
    if path == "/api/unstock/pending" and method == "GET":   # 5.9: dawai ka baaqi overflow (bill ya stock wale dekh sakte hain)
        if not (has(u, "bill") or has(u, "stock")):
            raise ApiError(403, "Aapko is kaam ki ijazat nahi hai")
        return {"pending": unstock_pending(int(num(qs.get("medicine_id", [0])[0], 0)))}
    if path == "/api/unstock" and method == "GET":           # 5.9: stock se zyada bikri ki list (reports ki ijazat)
        need(u, "reports")
        return unstock_list(qs)
    if path == "/api/adjust" and method == "POST":
        adjust(u, body)
        return {"ok": 1}
    if path == "/api/med_photo" and method == "POST":
        return med_photo_upload(u, body)
    if path == "/api/med_photo/auto" and method == "POST":
        return med_photo_auto(u, body)
    mm_ = re.match(r"^/api/med_photo/(\d+)$", path)
    if mm_ and method == "GET":
        return med_photo_get(u, int(mm_.group(1)))
    if path == "/api/rx/scan" and method == "POST":          # 5.9: nuskha (photo ya likha hua text) -> stock se mili dawaiyan
        return rx_scan(u, body)
    if path == "/api/rx/alternatives" and method == "POST":  # 5.9: same salt ki dawaiyan (cart ka ★ popup)
        return rx_alternatives(u, body)
    if path == "/api/scan/classify" and method == "POST":    # 5.9: text ki pehchan (rx / pack / invoice / other)
        return scan_classify(u, body)
    if path == "/api/rx/extract" and method == "POST":
        return rx_extract(u, body)
    mm_ = re.match(r"^/api/rx/photo/(\d+)$", path)
    if mm_ and method == "GET":
        return rx_photo_get(u, int(mm_.group(1)))
    if path == "/api/stock/recover" and method == "POST":
        return stock_recover(u, body)
    if path == "/api/stock/recoveries":
        return stock_recoveries_list(u)
    if path == "/api/batches/delete" and method == "POST":
        need(u, "stock")
        guard()
        b = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?", (body.get("id"),), one=True)
        if not b:
            raise ApiError(404, "Batch nahi mila")
        if (b["qty"] or 0) > 0:
            raise ApiError(400, "Is batch mein stock baqi hai (%g). Pehle stock zero karein (theek karein), phir hatayein" % b["qty"])
        x("UPDATE batches SET hidden=1 WHERE id=?", (b["id"],))
        audit(u["username"], "batch_delete", "%s batch %s" % (b["name"], b["batch_no"]))
        return {"ok": 1}
    if path == "/api/batches":
        need(u, "stock")
        return [shape_batch(b, u) for b in q("SELECT * FROM batches WHERE medicine_id=? ORDER BY expiry", (qs.get("medicine_id", [0])[0],))]
    if path == "/api/doctors/fav" and method == "POST":
        need(u, "bill")
        x("UPDATE doctors SET fav=? WHERE id=?", (1 if body.get("fav") else 0, int(body.get("id") or 0)))
        return {"ok": 1}
    if path == "/api/quick/doctor" and method == "POST":
        need(u, "bill")
        guard()
        nm = (body.get("name") or "").strip()
        if not nm:
            raise ApiError(400, "Doctor ka naam likhein")
        ex = q("SELECT id FROM doctors WHERE name=? AND active=1", (nm,), one=True)
        if ex:
            return {"id": ex["id"]}
        did = x("INSERT INTO doctors(name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,shortcut) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (nm, "", (body.get("mobile") or "").strip(), "", "", "", 0, 0, "sale", ""))
        audit(u["username"], "doctor_quick", nm)
        return {"id": did}
    if path == "/api/quick/medicine" and method == "POST":
        need(u, "bill")
        guard()
        nm = (body.get("name") or "").strip()
        if not nm:
            raise ApiError(400, "Medicine ka naam likhein")
        bc = (body.get("barcode") or "").strip() or None
        mid = (q("SELECT id FROM medicines WHERE name=? AND active=1", (nm,), one=True) or {}).get("id")
        if not mid:
            mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,supplier_id) VALUES(?,?,?,?,?,?)",
                    (nm, (body.get("generic") or "").strip(), bc, "", 0, None))
            x("UPDATE medicines SET strip_size=?, box_size=?, is_service=? WHERE id=?",
              (int(num(body.get("strip_size"))), int(num(body.get("box_size"))), 1 if body.get("service") else 0, mid))
        if body.get("service"):
            return {"id": mid, "batch_id": service_batch(mid, num(body.get("price")))}
        audit(u["username"], "medicine_quick", nm)
        out = {"id": mid}
        if num(body.get("qty")) > 0:
            out.update(purchase_core(u, {"medicine_id": mid, "qty": body.get("qty"), "cost": body.get("cost"),
                                         "price": body.get("price"), "batch_no": body.get("batch_no") or "NEW", "factor": body.get("factor"),
                                         "expiry": body.get("expiry") or "2099-12", "invoice_no": "quick", "unstock_cut": body.get("unstock_cut")}))
        return out
    if path == "/api/doctors":
        if method == "GET":
            return q("SELECT * FROM doctors WHERE active=1 ORDER BY id")
        need(u, "doctors")
        guard()
        if not (body.get("name") or "").strip():
            raise ApiError(400, "Doctor ka naam likhein")
        vals = (body["name"].strip(), body.get("reg_no", ""), body.get("mobile", ""), body.get("email", ""),
                body.get("hospital", ""), body.get("timing", ""), num(body.get("discount_pct")), num(body.get("share_pct")),
                "profit" if body.get("share_on") == "profit" else "sale", body.get("shortcut", ""))
        _fsp = body.get("fee_share_pct")
        _fsp = None if _fsp in (None, "") else num(_fsp)
        if body.get("id"):
            x("UPDATE doctors SET name=?,reg_no=?,mobile=?,email=?,hospital=?,timing=?,discount_pct=?,share_pct=?,share_on=?,shortcut=? WHERE id=?", vals + (body["id"],))
            did = body["id"]
        else:
            did = x("INSERT INTO doctors(name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,shortcut) VALUES(?,?,?,?,?,?,?,?,?,?)", vals)
        x("UPDATE doctors SET fee_share_pct=? WHERE id=?", (_fsp, did))
        audit(u["username"], "doctor_save", body["name"])
        return {"id": did}
    if path == "/api/doctors/delete" and method == "POST":
        need(u, "doctors")
        if body.get("id") == 1:
            raise ApiError(400, "Default doctor hataya nahi ja sakta")
        x("UPDATE doctors SET active=0 WHERE id=?", (body.get("id"),))
        audit(u["username"], "doctor_delete", str(body.get("id")))
        return {"ok": 1}
    if path == "/api/quick/supplier" and method == "POST":
        need(u, "stock")
        guard()
        nm = (body.get("name") or "").strip()
        if not nm:
            raise ApiError(400, "Supplier ka naam likhein")
        ex = q("SELECT id FROM suppliers WHERE lower(name)=lower(?) AND active=1", (nm,), one=True)
        if ex:
            return {"id": ex["id"]}
        sid = x("INSERT INTO suppliers(name,phone,address,hospital) VALUES(?,?,?,?)", (nm, (body.get("phone") or "").strip(), "", ""))
        audit(u["username"], "supplier_quick", nm)
        return {"id": sid}
    if path == "/api/suppliers":
        if method == "GET":
            need(u, "suppliers")
            return q("SELECT * FROM suppliers WHERE active=1 ORDER BY name")
        need(u, "suppliers")
        guard()
        if not (body.get("name") or "").strip():
            raise ApiError(400, "Supplier ka naam likhein")
        vals = (body["name"].strip(), body.get("phone", ""), body.get("address", ""), body.get("hospital", ""))
        if body.get("id"):
            x("UPDATE suppliers SET name=?,phone=?,address=?,hospital=? WHERE id=?", vals + (body["id"],))
            return {"id": body["id"]}
        return {"id": x("INSERT INTO suppliers(name,phone,address,hospital) VALUES(?,?,?,?)", vals)}
    if path == "/api/dues" and method == "GET":
        need(u, "bill")
        return {"dues": patient_dues(qs.get("mr", [""])[0], qs.get("name", [""])[0], qs.get("mobile", [""])[0])}
    if path == "/api/bills":
        if method == "POST":
            payhub.before_sale(u, body)     # 5.9: khuli wallet request band; late approval CONFLICT banegi
            payhub.check_ref(u, body)       # 5.9: card/bank/online reference: flag, duplicate, supervisor PIN
            return create_bill(u, body)
        f = qs.get("from", [today()])[0]
        t = qs.get("to", [today()])[0]
        sql, args = "SELECT * FROM bills WHERE date(ts) BETWEEN ? AND ?", [f, t]
        text = (qs.get("q", [""])[0]).strip()
        if text:   # searching by patient / MR / bill no / mobile looks through all dates
            dig = re.sub(r"[^0-9]", "", text)
            mob_ok = len(dig) >= 9     # mobile se dhoondhne ke liye kam az kam 9 digits (ghalat matches se bachne ke liye)
            sql, args = ("SELECT * FROM bills WHERE (patient LIKE ? OR mr_no LIKE ? OR bill_no LIKE ? OR id IN (SELECT bill_id FROM pos_log WHERE pos_no LIKE ?) OR id IN (SELECT bill_id FROM fbr_log WHERE invoice_no LIKE ?) OR doctor_name LIKE ?"
                         + (" OR REPLACE(REPLACE(COALESCE(mobile,''),'-',''),' ','') LIKE ?" if mob_ok else "") + ")",
                         ["%" + text + "%"] * 6 + (["%" + dig + "%"] if mob_ok else []))
        if qs.get("due", ["0"])[0] == "1":
            sql += " AND status='DUE'"
        if not has(u, "view_all_bills"):
            sql += " AND user_id=?"
            args.append(u["id"])
        return [shape_bill(b, u) for b in q(sql + " ORDER BY id DESC LIMIT 500", args)]
    m = re.match(r"^/api/bills/(\d+)$", path)
    if m:
        return get_bill(u, int(m.group(1)))
    m = re.match(r"^/api/bills/(\d+)/(pay|edit|paid_fix)$", path)
    if m and method == "POST":
        need(u, "bill")
        guard()
        bid = int(m.group(1))
        b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not b or (not has(u, "view_all_bills") and b["user_id"] != u["id"]):
            raise ApiError(404, "Bill nahi mila")
        if b["status"] == "CANCELLED":
            raise ApiError(400, "Cancel hui bill mein tabdili nahi ho sakti")
        if m.group(2) == "paid_fix":
            # Wasooli ki raqam sudharna (galti se zyada/kam darj hui). Total aur items NAHI badalte (sale record wahi rehta hai).
            need(u, "edit_payment")
            reason = str(body.get("reason") or "").strip()
            if len(reason) < 3:
                raise ApiError(400, "Wajah likhein (kam se kam 3 harf), jaise: patient ne 5000 diye the")
            raw = body.get("paid")
            if raw in (None, ""):
                raise ApiError(400, "Asal wasool hui raqam likhein")
            newp = round(num(raw, -1), 2)
            if newp < 0:
                raise ApiError(400, "Wasooli raqam negative nahi ho sakti")
            maxp_ = round((b["total"] or 0) - (b["waived"] or 0), 2)
            if newp > maxp_ + 0.005:
                raise ApiError(400, "Wasooli bill ke total (Rs %g) se zyada nahi ho sakti" % maxp_)
            oldp = round(b["paid"] or 0, 2)
            if abs(newp - oldp) < 0.005:
                raise ApiError(400, "Raqam wahi hai, kuch tabdeel nahi hui")
            nst = "PAID" if settled(b["total"], newp, b["waived"]) else "DUE"
            x("UPDATE bills SET paid=?, status=? WHERE id=?", (newp, nst, bid))
            x("INSERT INTO bill_corrections(bill_id,bill_no,at,user,old_paid,new_paid,total,old_status,new_status,reason) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (bid, b["bill_no"], now(), u["username"], oldp, newp, b["total"], b["status"], nst, reason[:300]))
            audit(u["username"], "bill_paid_fix", "%s wasooli %g -> %g (total %g, status %s -> %s) wajah: %s" % (
                b["bill_no"], oldp, newp, b["total"], b["status"], nst, reason[:200]))
            vmark(bid)
            return {"ok": 1, "paid": newp, "status": nst, "total": b["total"], "old_paid": oldp}
        if m.group(2) == "pay":
            amt = num(body.get("amount"))
            due = bill_due(b)
            if amt <= 0 or amt > due + 0.005:
                raise ApiError(400, "Raqam 0 se zyada aur baqaya (Rs %g) se kam ya barabar honi chahiye" % due)
            paid = round((b["paid"] or 0) + amt, 2)
            st_ = "PAID" if settled(b["total"], paid, b["waived"]) else "DUE"
            x("UPDATE bills SET paid=?, status=? WHERE id=?", (paid, st_, bid))
            audit(u["username"], "bill_payment", "%s +%g (paid %g of %g)" % (b["bill_no"], amt, paid, b["total"]))
            vmark(bid)
            return {"ok": 1, "paid": paid, "status": st_}
        if "note" in body:
            if b["user_id"] != u["id"]:
                raise ApiError(403, "Note sirf wohi badal sakta hai jis ne bill banayi")
            x("UPDATE bills SET note=? WHERE id=?", (str(body.get("note") or "")[:500], bid))
            audit(u["username"], "bill_note", b["bill_no"])
            if "patient" not in body and "mr_no" not in body:
                return {"ok": 1}
        x("UPDATE bills SET patient=?, mr_no=? WHERE id=?", (str(body.get("patient", b["patient"]))[:80], str(body.get("mr_no", b["mr_no"]))[:30], bid))
        audit(u["username"], "bill_edit", "%s patient/MR" % b["bill_no"])
        return {"ok": 1}
    m = re.match(r"^/api/bills/(\d+)/staff$", path)
    if m and method == "POST":     # 5.9: baqaya (DUE) bill kisi staff ke udhaar mein (sirf 0 = hata do)
        need(u, "bill")
        guard()
        if S.get("feature_staff") != "1":
            raise ApiError(403, "Staff ka feature band hai (Settings mein chalu karein)")
        bid = int(m.group(1))
        b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not b or (not has(u, "view_all_bills") and b["user_id"] != u["id"]):
            raise ApiError(404, "Bill nahi mila")
        if b["status"] != "DUE":
            raise ApiError(400, "Sirf baqaya (DUE) bill kisi staff ke udhaar mein ja sakti hai")
        sid = int(num(body.get("staff_id"), 0) or 0)
        if sid and not q("SELECT 1 FROM staff WHERE id=? AND COALESCE(active,1)=1", (sid,), one=True):
            raise ApiError(400, "Staff nahi mila ya band ho chuka hai")
        if q("SELECT 1 FROM staff_pay_alloc WHERE bill_id=?", (bid,), one=True):
            raise ApiError(400, "Is bill par staff ki wasooli ho chuki hai; pehle wo wapas karein")
        x("UPDATE bills SET staff_id=? WHERE id=?", (sid, bid))
        audit(u["username"], "bill_staff", "%s staff_id=%s" % (b["bill_no"], sid))
        vmark(bid)
        return {"ok": 1, "staff_id": sid}
    m = re.match(r"^/api/bills/(\d+)/a4ov$", path)
    if m:                            # A4 form (patient/MR/doctor/note...) bill ke saath save: print aur WhatsApp dono mein wahi
        need(u, "bill")
        bid = int(m.group(1))
        if method == "POST":
            ov = {k: str(v)[:120] for k, v in (body.get("ov") or {}).items() if k in ("pat", "pmob", "mr", "dn", "dtime", "hphone", "note") and str(v).strip()}
            x("INSERT OR REPLACE INTO bill_a4(bill_id, js) VALUES(?,?)", (bid, json.dumps(ov)))
        r = q("SELECT js FROM bill_a4 WHERE bill_id=?", (bid,), one=True)
        try:
            return {"ov": json.loads(r["js"]) if r else {}}
        except ValueError:
            return {"ov": {}}
    m = re.match(r"^/api/bills/(\d+)/cancel$", path)
    if m and method == "POST":
        cancel_bill(u, int(m.group(1)), (body.get("reason") or "").strip() or "no reason")
        return {"ok": 1}
    m = re.match(r"^/api/bills/(\d+)/refuse$", path)
    if m and method == "POST":
        need(u, "bill")
        bid = int(m.group(1))
        b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not b:
            raise ApiError(404, "Bill nahi mili")
        item_id = body.get("item_id")
        refused = 1 if body.get("refused") else 0
        reason = (body.get("reason") or "").strip()[:120]
        # update single item
        it = q("SELECT * FROM bill_items WHERE id=? AND bill_id=?", (item_id, bid), one=True)
        if not it:
            raise ApiError(404, "Item nahi mila")
        if b["status"] == "CANCELLED":
            raise ApiError(400, "Cancelled bill mein item badalne se pehle usay wapas kholein")
        guard()
        old_refused = it["refused"] if "refused" in dict(it) else 0
        if old_refused and not refused:
            bt = q("SELECT qty FROM batches WHERE id=?", (it["batch_id"],), one=True)
            if not bt or bt["qty"] + 1e-9 < it["qty"]:
                raise ApiError(400, "Is batch ka stock kam hai, item wapas shamil nahi ho sakta")
        # restore/deduct stock based on change
        if refused and not old_refused:
            CONN.execute("UPDATE batches SET qty=qty+? WHERE id=?", (it["qty"], it["batch_id"]))
        elif not refused and old_refused:
            CONN.execute("UPDATE batches SET qty=qty-? WHERE id=?", (it["qty"], it["batch_id"]))
        CONN.execute("UPDATE bill_items SET refused=?, refused_reason=? WHERE id=?", (refused, reason, item_id))
        # recalculate bill totals excluding refused items
        active = q("SELECT * FROM bill_items WHERE bill_id=? AND COALESCE(refused,0)=0", (bid,))
        new_total = sum(i["qty"] * i["price"] for i in active)
        disc_pct = b["discount_pct"] or 0
        old_sub = b["subtotal"] or 0
        disc_amt = round(min(new_total, new_total * disc_pct / 100 + max(0.0, (b["discount_amt"] or 0) - old_sub * disc_pct / 100)), 2)
        net_amt = round(new_total - disc_amt, 2)
        rate_use = b["tax_rate"] if b["tax_rate"] is not None else bill_tax_pct(settings())   # 5.9: bill ki apni (weighted) rate
        new_tax = pct_paisa(net_amt, rate_use) if (b["tax"] or 0) else 0.0
        final_total = round(net_amt + new_tax, 2)
        new_status = "PAID" if settled(final_total, b["paid"], b["waived"]) else "DUE"
        CONN.execute("UPDATE bills SET subtotal=?, discount_amt=?, tax=?, status=? WHERE id=?", (round(new_total, 2), disc_amt, new_tax, new_status, bid))
        CONN.execute("UPDATE bills SET total=? WHERE id=?", (final_total, bid))
        CONN.commit()
        audit(u["username"], "bill_refuse_item", "bill %s item %s refused=%s reason=%s" % (b["bill_no"], item_id, refused, reason))
        return {"ok": 1, "refused": refused, "new_total": final_total}
    m = re.match(r"^/api/bills/(\d+)/reopen$", path)
    if m and method == "POST":
        need(u, "cancel_bill")
        bid = int(m.group(1))
        b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not b:
            raise ApiError(404, "Bill nahi mili")
        if b["status"] != "CANCELLED":
            raise ApiError(400, "Sirf cancelled bill wapas khul sakti hai")
        # restore stock (reverse cancel)
        guard()
        for it in q("SELECT * FROM bill_items WHERE bill_id=? AND COALESCE(refused,0)=0", (bid,)):
            CONN.execute("UPDATE batches SET qty=qty-? WHERE id=?", (it["qty"], it["batch_id"]))
        paid = num(body.get("paid", max((b.get("total") or 0) - (b.get("waived") or 0), 0)))
        status = "PAID" if settled(b["total"], paid, b.get("waived")) else "DUE"
        CONN.execute("UPDATE bills SET status=?, paid=?, note=COALESCE(note,'')||? WHERE id=?",
                     (status, paid, " [REOPENED by %s]" % u["username"], bid))
        CONN.commit()
        audit(u["username"], "bill_reopen", "bill %s total %g paid %g" % (b["bill_no"], b["total"], paid))
        vmark(bid)
        return {"ok": 1, "status": status}
    m = re.match(r"^/api/print/(\d+)$", path)
    if m and method == "POST":
        b = get_bill(u, int(m.group(1)))
        if not S.get("printer_ip"):
            return {"mode": "browser"}
        doc = q("SELECT * FROM doctors WHERE id=?", (b["doctor_id"],), one=True)
        try:
            raw_print(S["printer_ip"], receipt_text(b, b["items"], S, doc))
        except Exception as e:  # printer band/offline: browser print page khul jaye
            return {"mode": "browser", "warning": "Printer se rabta nahi hua (%s)" % e}
        return {"mode": "server"}
    if path == "/api/printers/scan":
        need(u, "settings")
        return scan_printers()
    if path == "/api/alerts":
        return alerts()
    if path == "/api/reports/operators":
        need(u, "reports")
        return operator_report(qs)
    if path == "/api/reports/summary":
        need(u, "reports")
        r = report_summary(qs)
        if not has(u, "see_profit"):
            for k in ("cost", "doctor_share", "profit", "net_profit"):
                r["totals"].pop(k, None)
            for d in r["days"]:
                d.pop("net_profit", None)
        return r
    m = re.match(r"^/api/export/month\.(xlsx|pdf)$", path)
    if m:
        need(u, "reports")
        f, t, secs = month_report_sections(u, qs)
        return export_file(m.group(1), "report_%s_%s" % (f, t), "Sales report %s to %s - %s" % (f, t, settings().get("hospital_name", "")), secs)
    if path == "/api/batches/quarantine" and method == "POST":
        need(u, "stock")
        guard()
        b_ = q("SELECT b.*, m.name FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.id=?", (body.get("batch_id"),), one=True)
        if not b_:
            raise ApiError(404, "Batch nahi mila")
        on = 1 if body.get("on") else 0
        x("UPDATE batches SET quarantine=?, qreason=? WHERE id=?", (on, (body.get("reason") or "").strip()[:80] if on else "", b_["id"]))
        audit(u["username"], "quarantine_on" if on else "quarantine_off", "%s batch %s qty %g %s" % (b_["name"], b_["batch_no"], b_["qty"], body.get("reason") or ""))
        if on and body.get("order") and b_["qty"] > 0:
            x("INSERT INTO orders(ts,medicine_id,name,qty,supplier_id,status,note,user) VALUES(?,?,?,?,?,'pending',?,?)",
              (now(), b_["medicine_id"], b_["name"], b_["qty"], b_["supplier_id"], "Kharab/quarantine batch %s - badal kar bhejein" % b_["batch_no"], u["username"]))
        return {"ok": 1}
    if path == "/api/quarantine" and method == "GET":
        need(u, "stock")
        return q("SELECT b.id batch_id, b.batch_no, b.expiry, b.qty, b.qreason, m.name, COALESCE(s.name,'') supplier FROM batches b JOIN medicines m ON m.id=b.medicine_id "
                 "LEFT JOIN suppliers s ON s.id=b.supplier_id WHERE COALESCE(b.quarantine,0)=1 ORDER BY m.name")
    if path == "/api/orders" and method == "GET":
        need(u, "stock")
        return q("SELECT o.*, COALESCE(s.name,'') supplier, COALESCE(s.phone,'') phone FROM orders o LEFT JOIN suppliers s ON s.id=o.supplier_id ORDER BY (o.status='pending') DESC, o.id DESC LIMIT 500")
    if path == "/api/orders/add" and method == "POST":
        need(u, "stock")
        n = 0
        for it in body.get("items") or []:
            qty = num(it.get("qty"))
            if qty <= 0:
                continue
            ex = q("SELECT id FROM orders WHERE medicine_id=? AND status='pending' AND COALESCE(note,'')=?", (it.get("medicine_id"), it.get("note") or ""), one=True)
            if ex:
                x("UPDATE orders SET qty=? WHERE id=?", (qty, ex["id"]))
            else:
                x("INSERT INTO orders(ts,medicine_id,name,qty,supplier_id,status,note,user) VALUES(?,?,?,?,?,'pending',?,?)",
                  (now(), it.get("medicine_id"), str(it.get("name") or "")[:80], qty, it.get("supplier_id"), it.get("note") or "", u["username"]))
            n += 1
        return {"added": n}
    m = re.match(r"^/api/orders/(\d+)/(update|delete)$", path)
    if m and method == "POST":
        need(u, "stock")
        if m.group(2) == "delete":
            x("DELETE FROM orders WHERE id=?", (int(m.group(1)),))
        else:
            st_ = body.get("status") if body.get("status") in ("pending", "ordered", "received") else None
            o_ = q("SELECT * FROM orders WHERE id=?", (int(m.group(1)),), one=True)
            if not o_:
                raise ApiError(404, "Order nahi mila")
            x("UPDATE orders SET qty=?, status=?, note=? WHERE id=?", (num(body.get("qty"), o_["qty"]), st_ or o_["status"], str(body.get("note", o_["note"]) or "")[:120], o_["id"]))
        return {"ok": 1}
    m = re.match(r"^/api/export/orders\.(xlsx|pdf)$", path)
    if m:
        need(u, "stock")
        rows = q("SELECT o.ts, o.name, o.qty, COALESCE(s.name,'') supplier, o.status, COALESCE(o.note,'') note FROM orders o LEFT JOIN suppliers s ON s.id=o.supplier_id "
                 "WHERE o.status!='received' ORDER BY supplier, o.name")
        return export_file(m.group(1), "order_list_" + today(), "Order list - " + settings().get("hospital_name", ""),
                           [("Order list", ["Supplier", "Medicine", "Qty", "Status", "Note"], [[r["supplier"], r["name"], r["qty"], r["status"], r["note"]] for r in rows])])
    if path == "/api/devices" and method == "GET":
        need_admin(u)
        return {"limit": device_limit() if device_limit() < 10 ** 5 else 0, "extra": int(num(settings().get("extra_devices"))),
                "devices": q("SELECT id, name, ip, first, last FROM devices ORDER BY last DESC")}
    if path == "/api/devices/remove" and method == "POST":
        need_admin(u)
        x("DELETE FROM devices WHERE id=?", (str(body.get("id") or ""),))
        return {"ok": 1}
    if path == "/api/ai/export" and method == "POST":
        need(u, "see_profit")
        txt = str(body.get("text") or "")[:20000]
        lines = [l for l in txt.replace("\r", "").split("\n")]
        res = export_file("pdf" if body.get("fmt") == "pdf" else "xlsx", "ai_answer_" + today(),
                          "AI answer - " + str(body.get("title") or "")[:80], [("Answer", None, lines)])
        return {"name": res[1], "b64": base64.b64encode(res[2]).decode(), "type": res[3]}
    if path == "/api/import/preview" and method == "POST":
        return import_via_gemini(u, body.get("text", ""), body.get("target_type", ""))
    if path == "/api/import/apply" and method == "POST":
        return import_apply(u, body.get("target_type", ""), body.get("rows") or [])
    if path == "/api/reports/exceptions":
        need(u, "reports")
        return exceptions_report(qs)
    if path == "/api/reports/patient_medicines":
        need(u, "reports")
        return patient_medicines_report(qs)
    if path == "/api/reports/doctors":
        need(u, "reports")
        return report_doctors(qs)
    if path == "/api/reports/supplier":
        need(u, "reports")
        return q("SELECT COALESCE(s.name,'-') supplier, SUM(p.qty*p.cost) amount, COUNT(*) entries FROM purchases p "
                 "LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE date(p.ts) BETWEEN ? AND ? GROUP BY p.supplier_id",
                 (qs.get("from", [today()])[0], qs.get("to", [today()])[0]))
    if path == "/api/reports/stockvalue":
        need(u, "reports")
        need(u, "see_cost")
        return q("SELECT COALESCE(SUM(qty*cost),0) cost_value, COALESCE(SUM(qty*price),0) sale_value FROM batches WHERE qty>0 AND qty<100000000", one=True)
    if path == "/api/installments" and method == "GET":
        need(u, "bill")
        if settings().get("feature_installment") != "1":
            raise ApiError(403, "Qist ka feature band hai (Settings mein chalu karein)")
        tday = datetime.date.today().isoformat()
        out = []
        for p_ in q("SELECT p.*, b.bill_no, b.patient, b.total, b.paid, b.status FROM inst_plans p JOIN bills b ON b.id=p.bill_id WHERE b.status<>'CANCELLED' ORDER BY p.id DESC LIMIT 300"):
            rows = q("SELECT * FROM inst_rows WHERE plan_id=? ORDER BY seq", (p_["id"],))
            nxt = next((r_ for r_ in rows if r_["status"] != "paid"), None)
            out.append({"id": p_["id"], "bill_id": p_["bill_id"], "bill_no": p_["bill_no"], "patient": p_["patient"] or "",
                        "total": p_["total"], "paid": p_["paid"], "remaining": round((p_["total"] or 0) - (p_["paid"] or 0), 2),
                        "status": p_["status"], "cnt": p_["cnt"], "markup": p_.get("markup") or 0, "pct": p_.get("pct") or 0,
                        "custom": bool(p_.get("custom")), "rows": rows,
                        "next": ({"seq": nxt["seq"], "due_date": nxt["due_date"], "amount": nxt["amount"], "paid": nxt["paid"] or 0,
                                  "overdue": nxt["due_date"] < tday} if nxt else None)})
        return out
    if path == "/api/installments/candidates" and method == "GET":
        need(u, "bill")
        if settings().get("feature_installment") != "1":
            raise ApiError(403, "Qist ka feature band hai (Settings mein chalu karein)")
        return q("SELECT b.id, b.bill_no, b.patient, b.mobile, b.ts, b.total, b.paid, ROUND(b.total-b.paid,2) remaining "
                 "FROM bills b WHERE b.status='DUE' AND b.id NOT IN (SELECT bill_id FROM inst_plans) ORDER BY b.id DESC LIMIT 200")
    m_ = re.match(r"^/api/bills/(\d+)/plan$", path)
    if m_ and method == "POST":
        need(u, "bill")
        if settings().get("feature_installment") != "1":
            raise ApiError(403, "Qist ka feature band hai (Settings mein chalu karein)")
        bid = int(m_.group(1))
        b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
        if not b:
            raise ApiError(404, "Bill nahi mila")
        if b["status"] == "CANCELLED":
            raise ApiError(400, "Cancel bill par qist nahi banti")
        if q("SELECT 1 FROM inst_plans WHERE bill_id=?", (bid,), one=True):
            raise ApiError(400, "Is bill ki qist pehle se bani hai")
        remaining = round((b["total"] or 0) - (b["paid"] or 0), 2)
        if remaining <= 0.005:
            raise ApiError(400, "Is bill par baqaya nahi")
        rows_, custom_, interval_ = qist_rows(body, remaining)     # bill pehle se bana hai: markup nahi lagta
        cur_ = CONN.cursor()
        try:
            pid = insert_plan(cur_, bid, u["username"], rows_, custom_, interval_, 0.0, 0.0)
            CONN.commit()
        except Exception:
            CONN.rollback()
            raise
        audit(u["username"], "qist_plan", "bill %s %d qist (%s)" % (b["bill_no"], len(rows_), "apni tareekh" if custom_ else "har %d din" % interval_))
        return {"ok": 1, "plan_id": pid}
    if path == "/api/installments/collect" and method == "POST":
        need(u, "bill")
        if settings().get("feature_installment") != "1":
            raise ApiError(403, "Qist ka feature band hai (Settings mein chalu karein)")
        pid = int(num(body.get("plan_id")))
        amt = round(num(body.get("amount")), 2)
        if amt <= 0:
            raise ApiError(400, "Raqam sahi likhein")
        p_ = q("SELECT p.*, b.bill_no, b.total, b.paid, b.status AS bst FROM inst_plans p JOIN bills b ON b.id=p.bill_id WHERE p.id=?", (pid,), one=True)
        if not p_:
            raise ApiError(404, "Qist plan nahi mila")
        if p_["bst"] == "CANCELLED":
            raise ApiError(400, "Ye bill cancel ho chuka hai")
        remaining = round((p_["total"] or 0) - (p_["paid"] or 0), 2)
        if amt > remaining + 0.005:
            raise ApiError(400, "Raqam baqaya (%g) se zyada hai" % remaining)
        left, applied = amt, 0.0
        for r_ in q("SELECT * FROM inst_rows WHERE plan_id=? AND status<>'paid' ORDER BY seq", (pid,)):
            if left <= 0.005:
                break
            take = round(min(round(r_["amount"] - (r_["paid"] or 0), 2), left), 2)
            newp = round((r_["paid"] or 0) + take, 2)
            x("UPDATE inst_rows SET paid=?, status=? WHERE id=?", (newp, "paid" if newp >= r_["amount"] - 0.005 else "partial", r_["id"]))
            left = round(left - take, 2)
            applied = round(applied + take, 2)
        newbill = round((p_["paid"] or 0) + applied, 2)
        bst = "PAID" if newbill >= (p_["total"] or 0) - 0.005 else "DUE"
        x("UPDATE bills SET paid=?, status=? WHERE id=?", (newbill, bst, p_["bill_id"]))
        audit(u["username"], "qist_collect", "bill %s +%g" % (p_["bill_no"], applied))
        return {"ok": 1, "applied": applied, "paid": newbill, "status": bst}
    if path == "/api/advances" and method == "GET":
        need(u, "bill")
        if S.get("feature_advance") != "1":
            raise ApiError(403, "Advance ka feature band hai (Settings mein chalu karein)")
        key = (qs.get("key", [""])[0] or "").strip()
        if not key and (qs.get("mobile") or qs.get("patient")):
            key = cust_key((qs.get("mobile") or [""])[0], (qs.get("patient") or [""])[0])
        if key:
            hist = q("SELECT a.id, a.kind, a.amount, a.ts, a.user, a.note, a.bill_id, b.bill_no FROM advances a "
                     "LEFT JOIN bills b ON b.id=a.bill_id WHERE a.cust=? ORDER BY a.id DESC LIMIT 200", (key,))
            nm = q("SELECT cust_name, mobile FROM advances WHERE cust=? AND cust_name<>'' ORDER BY id DESC LIMIT 1", (key,), one=True) or {}
            return {"key": key, "balance": adv_balance(key), "name": nm.get("cust_name", ""), "mobile": nm.get("mobile", ""), "rows": hist}
        return q("SELECT cust, MAX(cust_name) AS name, MAX(mobile) AS mobile, ROUND(SUM(CASE WHEN kind='deposit' THEN amount ELSE -amount END),2) AS balance, "
                 "MAX(ts) AS last FROM advances GROUP BY cust HAVING balance > 0.005 ORDER BY balance DESC LIMIT 500")
    if path == "/api/advances" and method == "POST":
        need(u, "bill")
        if S.get("feature_advance") != "1":
            raise ApiError(403, "Advance ka feature band hai (Settings mein chalu karein)")
        amt = round(num(body.get("amount")), 2)
        if amt <= 0:
            raise ApiError(400, "Advance ki raqam sahi likhein")
        key = cust_key(body.get("mobile"), body.get("patient"))
        if not key:
            raise ApiError(400, "Mobile number ya mareez ka naam likhein (advance inhi se pehchana jata hai)")
        pm = str(body.get("pay_method") or "cash")
        pm = pm if pm in PAY_METHODS else "cash"
        x("INSERT INTO advances(cust,cust_name,mobile,kind,amount,bill_id,ts,user,note,pm) VALUES(?,?,?,?,?,NULL,?,?,?,?)",
          (key, str(body.get("patient") or "").strip()[:80], _norm_mob(body.get("mobile")), "deposit", amt, now(), u["username"],
           str(body.get("note") or "").strip()[:120], pm))
        audit(u["username"], "advance_deposit", "%s Rs %g" % (key, amt))
        return {"ok": 1, "balance": adv_balance(key)}
    if path == "/api/advances/refund" and method == "POST":
        need_admin(u)
        if S.get("feature_advance") != "1":
            raise ApiError(403, "Advance ka feature band hai (Settings mein chalu karein)")
        key = str(body.get("key") or "").strip()
        amt = round(num(body.get("amount")), 2)
        bal = adv_balance(key)
        if amt <= 0 or amt > bal + 0.005:
            raise ApiError(400, "Wapsi ki raqam balance (Rs %g) se zyada nahi ho sakti" % bal)
        why = str(body.get("note") or "").strip()[:120]
        if not why:
            raise ApiError(400, "Wapsi ki wajah likhein")
        x("INSERT INTO advances(cust,cust_name,mobile,kind,amount,bill_id,ts,user,note,pm) VALUES(?,?,?,?,?,NULL,?,?,?,?)",
          (key, "", "", "refund", amt, now(), u["username"], why, "cash"))
        audit(u["username"], "advance_refund", "%s Rs %g: %s" % (key, amt, why))
        return {"ok": 1, "balance": adv_balance(key)}
    if path == "/api/staff/names" and method == "GET":     # 5.9: sell screen ka staff chunne ka list (sirf naam)
        need(u, "bill")
        if S.get("feature_staff") != "1":
            return []
        return q("SELECT id, name FROM staff WHERE COALESCE(active,1)=1 ORDER BY name")
    if path == "/api/staff/me/attendance" and method in ("GET", "POST"):     # 5.9: apni haazri (koi bhi login user, staff se linked)
        return staff_me_attendance(method, u, S)
    if path.startswith("/api/staff"):
        need(u, "staff")
        if S.get("feature_staff") != "1":
            raise ApiError(403, "Staff ka feature band hai (Settings mein chalu karein)")
        return staff_api(method, path, qs, body, u)
    if path == "/api/users":        # 5.9: GET sab (admin ko poori list, baaqi ko naam); POST sirf admin; apna naam/password khud
        if method == "GET":
            return users_list(u)
        return users_save(body, u)
    if path.startswith("/api/s3/"):
        return s3_api_route(method, path, qs, body, u)
    if path.startswith("/api/google/"):
        return g_api_route(method, path, qs, body, u)
    if path == "/api/franchise/report":
        need_admin(u)
        return franchise_report(qs)
    if path.startswith("/api/franchise"):
        return franchise_api(method, path, qs, body, u)
    if path == "/api/fbr/status":
        return fbr_status(u)
    if path == "/api/fbr/staff" and method == "GET":     # 5.9: staff adaigiyan (FBR evidence), permission reports
        return fbr_staff(u, qs)
    if path == "/api/fbr/test" and method == "POST":
        return fbr_test(u)
    if path == "/api/fbr/sync" and method == "POST":   # send every waiting bill now (when internet is back)
        need(u, "reports")
        x("UPDATE fbr_log SET status='pending' WHERE status='failed'") if body.get("include_failed") else None

        def _all():
            with LOCK:
                ids = [r["bill_id"] for r in q("SELECT bill_id FROM fbr_log WHERE status='pending' ORDER BY bill_id LIMIT 200")]
                dids = [r["bill_id"] for r in q("SELECT bill_id FROM fbr_debit WHERE status='pending' LIMIT 200")]
            for i in ids:
                fbr_submit(i)
            for i in dids:
                fbr_debit_submit(i)
        threading.Thread(target=_all, daemon=True).start()
        return {"ok": 1}
    if path == "/api/fbr/retry" and method == "POST":
        need(u, "reports")
        x("UPDATE fbr_log SET status='pending' WHERE status='failed' AND bill_id=?", (body.get("bill_id"),))
        threading.Thread(target=fbr_submit, args=(body.get("bill_id"),), daemon=True).start()
        return {"ok": 1}
    if path == "/api/fbr/resolve" and method == "POST":     # 5.9: owner ne FBR portal par check karke asli invoice number likha
        need(u, "reports")
        bid_ = int(num(body.get("bill_id")))
        inv_ = " ".join(str(body.get("invoice_no") or "").split())[:60]
        if not inv_:
            raise ApiError(400, "FBR portal par jo invoice number hai wo likhein")
        cur_ = CONN.execute("UPDATE fbr_log SET status='done', invoice_no=?, error='', last=? WHERE bill_id=? AND status='check'", (inv_, now(), bid_))
        CONN.commit()
        if cur_.rowcount != 1:
            raise ApiError(404, "Ye bill 'check' status mein nahi hai")
        audit(u["username"], "fbr_resolve", "bill %d FBR %s" % (bid_, inv_))
        return {"ok": 1}
    if path == "/api/fbr/resend" and method == "POST":      # 5.9: sirf 'check' bill, aur sirf owner ke confirm par
        need(u, "reports")
        bid_ = int(num(body.get("bill_id")))
        if body.get("confirm") is not True:
            raise ApiError(400, "Pehle FBR portal par dekh lein ke invoice nahi bani. Phir 'Dobara bhejein' ka confirm karein")
        cur_ = CONN.execute("UPDATE fbr_log SET status='pending', error='', last=? WHERE bill_id=? AND status='check'", (now(), bid_))
        CONN.commit()
        if cur_.rowcount != 1:
            raise ApiError(404, "Ye bill 'check' status mein nahi hai")
        audit(u["username"], "fbr_resend", "bill %d" % bid_)
        threading.Thread(target=fbr_submit, args=(bid_,), daemon=True).start()
        return {"ok": 1}
    if path.startswith("/api/crash"):
        return crash_api(method, path, qs, body, u)
    if path == "/api/pending_prices":
        need(u, "stock")
        return pending_prices()
    if path == "/api/set_price" and method == "POST":
        return set_price(u, body)
    if path == "/api/price_from_photo" and method == "POST":
        return price_from_photo(u, body)
    if path == "/api/stock_plan":
        need(u, "stock")
        return stock_plan(int(num(qs.get("days", [21])[0], 21)))
    if path == "/api/stock_plan/ai" and method == "POST":
        return stock_plan_ai(u)
    if path == "/api/scan" and method == "POST":
        need(u, "bill")
        return scan_push(u, body.get("code"))
    if path == "/api/scan/photo" and method == "POST":   # 5.8: phone camera se invoice ki photo PC ki invoice queue mein
        need(u, "invoices")
        guard()
        return scan_photo(u, body)
    if path == "/api/scan/info":
        need(u, "bill")
        ip = lan_ip()
        https = "https://%s:%d/scan.html" % (ip, HTTPS_ACTIVE[0]) if HTTPS_ACTIVE[0] else ""
        plain = "http://%s:%d/scan.html" % (ip, PORT)
        return {"https": https, "http": plain, "qr": qr_svg(https or plain, 4)}
    if path == "/api/scan/poll":
        need(u, "bill")
        return scan_poll(u, num(qs.get("since", [0])[0]))
    if path == "/api/scan/inbox" and method == "GET":       # 5.9: scanner (TCP / COM) ke barcode; after=<id> ke baad ke naye
        return scan_inbox_get(qs)
    if path == "/api/scan/push" and method == "POST":       # 5.9: test ke liye: bina scanner ke barcode (sirf admin)
        need_admin(u)
        if hw_inbox_add("test", body.get("code")) is None:
            raise ApiError(400, "Barcode khali hai")
        return {"ok": 1}
    if path == "/api/hw/status" and method == "GET":        # 5.9: scanner / label links ka haal
        need(u, "stock")
        return dict(LINKS.status(), label_link=(S.get("label_link") or "browser"))
    if path == "/api/hw/ports" and method == "GET":         # 5.9: PC ke COM ports (sirf admin)
        need_admin(u)
        return {"ports": hwlinks.list_com_ports()}
    if path == "/api/demo" and method == "GET":
        need_admin(u)
        return demo_status()
    if path == "/api/demo/install" and method == "POST":
        return demo_install(u)
    if path == "/api/demo/remove" and method == "POST":
        return demo_remove(u)
    if path.startswith("/api/sync/"):      # live sync (5.8): Settings > Live sync (sirf admin)
        return sync_api(method, path, body if isinstance(body, dict) else {}, u)
    if path == "/api/settings":
        if method == "GET":
            need(u, "settings")
            out = dict(S)
            for hidden in [k for k in out if k in ("t0", "seen", "license_code") or k.startswith("rsused:") or k.startswith("g:") or k.startswith("sync_")]:
                out.pop(hidden, None)
            if out.get("smtp_pass"):
                out["smtp_pass"] = "\u2022\u2022\u2022\u2022"
            if out.get("gemini_key"):
                out["gemini_key"] = "\u2022\u2022\u2022\u2022" + out["gemini_key"][-4:]
            if out.get("google_client_secret"):
                out["google_client_secret"] = "\u2022\u2022\u2022\u2022" + out["google_client_secret"][-4:]
            if out.get("fbr_token"):
                out["fbr_token"] = "\u2022\u2022\u2022\u2022" + out["fbr_token"][-4:]
            if out.get("hospital_key"):
                out["hospital_key"] = "\u2022\u2022\u2022\u2022" + out["hospital_key"][-4:]
            if out.get("s3_secret_key"):
                out["s3_secret_key"] = "\u2022\u2022\u2022\u2022" + out["s3_secret_key"][-4:]
            out["bk_note"] = BK_NOTE["msg"]   # backup folder ka haal (Settings mein dikhta hai; ye settings mein save nahi hota)
            return out
        need(u, "settings")
        if str(body.get("backup_dir") or "").strip():   # backup folder: pehle check ke likh sakte hain ya nahi
            bdv = str(body["backup_dir"]).strip()
            try:
                os.makedirs(bdv, exist_ok=True)
                probe = os.path.join(bdv, ".medstore_probe")
                with open(probe, "w") as f_:
                    f_.write("ok")
                os.remove(probe)
            except Exception as e:
                raise ApiError(400, "Ye backup folder nahi khul raha (%s). Dusra folder chunein." % e)
        for k, v in body.items():
            if k in ("gemini_key", "smtp_pass", "fbr_token", "google_client_secret", "hospital_key") and str(v).startswith("\u2022"):
                continue
            if k in DEFAULT_SETTINGS:
                x("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, v if isinstance(v, str) else json.dumps(v)))
        if str(body.get("backup_dir") or "").strip():
            backup(True)   # naya folder chunte hi pehli (encrypted) copy wahan chali jaye
        if any(str(k_).startswith("scanner_") for k_ in body):   # 5.9: scanner ka port / COM / baud badla: links dobara
            links_restart()
        audit(u["username"], "settings_change", ",".join(body.keys()))
        if "hospital_name" in body and reg_url():
            def _bg():
                try:
                    with LOCK:
                        register_sync("auto")
                except Exception:
                    pass
            threading.Thread(target=_bg, daemon=True).start()
        return {"ok": 1}
    if path == "/api/email/test" and method == "POST":
        need(u, "settings")
        _to = str(body.get("to") or "").strip() if os.environ.get("MEDSTORE_DEMO") == "1" else ""
        if _to and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", _to):
            raise ApiError(400, "Email sahi nahi likhi")
        _to = _to or u.get("email")
        if not _to:
            raise ApiError(400, "Pehle apni email (upar Password button se) daalein")
        send_email(S, _to, "Test email - %s" % S.get("hospital_name", ""), "Email theek chal rahi hai. Password recovery ke liye tayyar.")
        return {"ok": 1}
    if path == "/api/audit":
        need(u, "audit")
        return q("SELECT * FROM audit ORDER BY id DESC LIMIT 300")
    if path == "/api/data/restore" and method == "POST":
        need_admin(u)
        return data_restore(body or {}, u)
    if path == "/api/backup/folder_restore" and method == "POST":
        need_admin(u)
        return bk_folder_restore(u, (body or {}).get("pw"))
    if path == "/api/pick_folder" and method == "POST":
        need_admin(u)
        p_ = intel.win_pick_folder()
        if p_:
            return {"ok": 1, "path": p_}
        return {"ok": 0, "path": "", "message": "Folder ka box is system par nahi khulta. Folder ka poora path neeche likh dein (jaise D:\\Backup\\Qadam)."}
    if path == "/api/update/local" and method == "POST":
        need(u, "settings")
        return update_local(body or {}, u)
    if path == "/api/backup" and method == "POST":
        need(u, "settings")
        backup(True)
        return {"ok": 1}
    if path == "/api/gemini/models":
        need(u, "settings")
        return {"models": gemini_models(settings()), "current": settings().get("gemini_model")}
    if path == "/api/doctors/payout" and method == "POST":
        need(u, "doctors")
        amt = num(body.get("amount"))
        if amt <= 0 or not int(num(body.get("doctor_id"))):
            raise ApiError(400, "Doctor aur rakam sahi likhein")
        x("INSERT INTO doctor_payouts(doctor_id,amount,ts,note,user) VALUES(?,?,?,?,?)",
          (int(num(body["doctor_id"])), amt, now(), str(body.get("note") or "")[:80], u["username"]))
        audit(u["username"], "doctor_payout", "doctor %s amount %g" % (body["doctor_id"], amt))
        return {"ok": 1}
    if path == "/api/online/status" and method == "GET":
        need(u, "settings")
        out = {"linked": bool(_link_code()), "email": settings().get("online_email", ""), "url": _oracle_url(),
               "local": "http://%s:%d" % (lan_ip(), PORT), "localhost": "http://localhost:%d" % PORT}
        out.update(outside_info())     # Oracle chal raha hai ya nahi, aur bahar ke logon ke liye kaunsa link bhejna hai
        return out
    if path == "/api/online/setup" and method == "POST":
        need(u, "settings")
        em = (body.get("email") or "").strip().lower()
        r = _oracle_call("/gw/agent/register", {"email": em, "password": body.get("password") or "", "token": _link_code()})
        open(_link_file(), "w", encoding="utf-8").write(r["code"])
        x("INSERT OR REPLACE INTO settings(k,v) VALUES('online_email',?)", (em,))
        audit(u["username"], "online_link_setup", em)
        return {"ok": 1, "email": em}
    if path == "/api/online/setpw" and method == "POST":
        need(u, "settings")
        _oracle_call("/gw/agent/setpw", {"token": _link_code(), "password": body.get("password") or ""})
        audit(u["username"], "online_link_setpw", "")
        return {"ok": 1}
    if path == "/api/online/remove" and method == "POST":
        need(u, "settings")
        if _link_code():
            _oracle_call("/gw/agent/unregister", {"token": _link_code()})
        try:
            os.remove(_link_file())
        except OSError:
            pass
        x("DELETE FROM settings WHERE k='online_email'")
        audit(u["username"], "online_link_remove", "")
        return {"ok": 1}
    if path == "/api/medicine/catalog" and method == "GET":
        need(u, "stock")
        it = catalog_find((qs.get("name", [""])[0] or "").strip()[:80])
        if not it:
            return {"found": 0}
        ss, bs = it.get("strip") or 0, it.get("box") or 0
        return {"found": 1, "generic": it.get("generic", ""), "strip_size": ss,
                "box_strips": (bs // ss) if (ss and bs and bs % ss == 0) else 0}
    if path == "/api/medicine/catalog/info" and method == "GET":
        need(u, "stock")
        return catalog_info()
    if path == "/api/medicine/catalog/suggest" and method == "GET":
        need(u, "stock")
        return {"items": catalog_suggest((qs.get("q", [""])[0] or "")[:60])}
    if path == "/api/medicine/catalog/import" and method == "POST":
        need(u, "settings")
        guard()
        return catalog_import(body.get("csv"), dry=bool(body.get("dry")))
    if path == "/api/catalog/refresh" and method == "POST":
        need(u, "settings")
        return {"ok": 1, "items": catalog_pull()}
    if path == "/api/medicine/salt" and method == "GET":
        need(u, "stock")
        nm = (qs.get("name", [""])[0] or "").strip()[:80]
        if len(nm) < 2:
            raise ApiError(400, "Naam likhein")
        generic, src = "", ""
        r0 = q("SELECT generic FROM medicines WHERE lower(name)=lower(?) AND COALESCE(generic,'')<>'' LIMIT 1", (nm,), one=True)
        if r0:
            generic, src = r0["generic"], "stock"
        if not generic:
            r1 = q("SELECT generic FROM medicines WHERE name LIKE ? AND COALESCE(generic,'')<>'' ORDER BY name LIMIT 1", ("%" + nm + "%",), one=True)
            if r1:
                generic, src = r1["generic"], "stock"
        if not generic:
            try:
                raw = gemini_text(settings(), "You are a pharmacy assistant in Pakistan. Reply ONLY with one JSON object, no markdown: "
                                  '{"generic":"active salt(s) with strength"}', nm)
                mm = re.search(r"\{.*\}", raw, re.S)
                generic = str((json.loads(mm.group(0)) if mm else {}).get("generic") or "")[:120]
                src = "gemini" if generic else ""
            except ApiError:
                raise
            except Exception:
                generic = ""
        alts = []
        if generic:
            key = generic.split("(")[0].split(" ")[0][:20]
            alts = [dict(r) for r in q("SELECT id, name, generic, unit, COALESCE((SELECT SUM(qty) FROM batches WHERE medicine_id=medicines.id AND COALESCE(quarantine,0)=0),0) AS total_qty FROM medicines WHERE generic LIKE ? AND COALESCE(is_service,0)=0 ORDER BY name LIMIT 20", ("%" + key + "%",))]
        return {"generic": generic, "source": src, "alternatives": alts}
    if path == "/api/ai/medinfo" and method == "POST":
        nm = (body.get("name") or "").strip()[:80]
        if len(nm) < 2:
            raise ApiError(400, "Pehle dawai ka naam likhein")
        raw = gemini_text(settings(), "You are a pharmacy assistant in Pakistan. Reply ONLY with one JSON object, no markdown: "
                          '{"generic":"active salt(s) with strength","unit":"tablet|capsule|syrup|injection|drops|cream|other",'
                          '"strip_size":tablets per strip typical in Pakistan or 0,"strips_per_box":strips per box typical or 0}', nm)
        mm = re.search(r"\{.*\}", raw, re.S)
        try:
            j = json.loads(mm.group(0)) if mm else {}
        except ValueError:
            j = {}
        return {"generic": str(j.get("generic") or "")[:120], "unit": str(j.get("unit") or "")[:20],
                "strip_size": int(num(j.get("strip_size"))), "strips_per_box": int(num(j.get("strips_per_box")))}
    if path == "/api/ai" and method == "POST":
        return ai_ask(u, body.get("question"), history=body.get("history"))
    if path == "/api/register" and method == "POST":
        need(u, "settings")
        try:
            return register_sync(u["username"])
        except ApiError:
            raise
        except Exception as e:
            raise ApiError(502, "Owner tak nahi pahunch saka (internet check karein): %s" % getattr(e, "reason", e))
    if path == "/api/license":
        if method == "GET":
            return lic_status()
        need(u, "settings")
        apply_license_code(u["username"], (body.get("code") or "").strip(), body.get("email") or "")
        return lic_status()
    if path == "/api/purchases" and method == "GET":
        need(u, "stock")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t_ = qs.get("to", [today()])[0]
        text = "%" + (qs.get("q", [""])[0] or "").strip() + "%"
        rows = q("SELECT p.id, p.ts, p.invoice_no, p.qty, p.cost, p.user, m.name, b.batch_no, b.expiry, b.price, b.qty cur_qty, COALESCE(s.name,'') supplier "
                 "FROM purchases p JOIN medicines m ON m.id=p.medicine_id LEFT JOIN batches b ON b.id=p.batch_id LEFT JOIN suppliers s ON s.id=p.supplier_id "
                 "WHERE date(p.ts) BETWEEN ? AND ? AND (m.name LIKE ? OR p.invoice_no LIKE ? OR s.name LIKE ?) ORDER BY p.id DESC LIMIT 300", (f, t_, text, text, text))
        if not has(u, "see_cost"):
            for r in rows:
                r.pop("cost", None)
        return rows
    m = re.match(r"^/api/purchases/(\d+)/(delete|edit)$", path)
    if m and method == "POST":
        need(u, "stock")
        guard()
        pid = int(m.group(1))
        p_ = q("SELECT * FROM purchases WHERE id=?", (pid,), one=True)
        if not p_:
            raise ApiError(404, "Khareed record nahi mila")
        b_ = q("SELECT * FROM batches WHERE id=?", (p_["batch_id"],), one=True)
        med = q("SELECT name FROM medicines WHERE id=?", (p_["medicine_id"],), one=True)
        if m.group(2) == "delete":
            if b_ and b_["qty"] + 1e-9 < p_["qty"]:
                raise ApiError(400, "Is khareed ka kuch maal bik chuka hai (batch mein %g bacha, khareed %g thi). Pehle Stock mein adjust karein" % (b_["qty"], p_["qty"]))
            if b_:
                x("UPDATE batches SET qty=qty-? WHERE id=?", (p_["qty"], b_["id"]))
            x("DELETE FROM purchases WHERE id=?", (pid,))
            audit(u["username"], "purchase_delete", "%s qty %g cost %g inv %s" % (med["name"] if med else "?", p_["qty"], p_["cost"], p_["invoice_no"]))
            return {"ok": 1}
        nq = num(body.get("qty"), p_["qty"])
        if nq <= 0:
            raise ApiError(400, "Quantity 0 se zyada likhein (hatana ho to Delete karein)")
        if b_ and b_["qty"] + (nq - p_["qty"]) < -1e-9:
            raise ApiError(400, "Itni kam quantity nahi ho sakti, kuch maal bik chuka hai")
        cost = num(body.get("cost"), p_["cost"])
        if b_:
            x("UPDATE batches SET qty=qty+?, cost=?, price=?, batch_no=?, expiry=? WHERE id=?",
              (nq - p_["qty"], cost, num(body.get("price"), b_["price"]), (body.get("batch_no") or b_["batch_no"]).strip(),
               norm_expiry(body.get("expiry")) if body.get("expiry") else b_["expiry"], b_["id"]))
        x("UPDATE purchases SET qty=?, cost=?, invoice_no=? WHERE id=?", (nq, cost, str(body.get("invoice_no", p_["invoice_no"]))[:60], pid))
        audit(u["username"], "purchase_edit", "%s qty %g->%g cost %g->%g" % (med["name"] if med else "?", p_["qty"], nq, p_["cost"], cost))
        return {"ok": 1}
    if path == "/api/invoices":
        need(u, "invoices")
        if method == "GET":
            return q("SELECT id,ts,user,filename,mime,supplier_id,status,invoice_no FROM invoice_images ORDER BY id DESC LIMIT 300")
        guard()
        return invoice_upload(u, body)
    m = re.match(r"^/api/invoices/(\d+)(?:/(image|extract|post|replace|delete|auto))?$", path)
    if m:
        need(u, "invoices")
        iid, act = int(m.group(1)), m.group(2)
        if act == "image":
            r = invoice_row(iid)
            return ("file", r["mime"], open(r["path"], "rb").read())
        if act == "extract" and method == "POST":
            guard()
            return inv_busy_call(iid, invoice_extract, u, iid)
        if act == "auto" and method == "POST":   # photo: AI parhe, pakki lines khud stock mein
            return inv_busy_call(iid, invoice_auto, u, iid)
        if act == "post" and method == "POST":
            return invoice_post(u, iid, body)
        if act == "replace" and method == "POST":
            guard()
            body["replace_id"] = iid
            return invoice_upload(u, body)
        if act == "delete" and method == "POST":
            invoice_delete(u, iid)
            return {"ok": 1}
        r = invoice_row(iid)
        r["extracted"] = json.loads(r["extracted"]) if r["extracted"] else None
        r.pop("path", None)
        return r
    m = re.match(r"^/api/data/(export|template)/(medicines|suppliers|doctors)$", path)
    if m and method == "GET":
        need_licensed()
        return io_export(u, m.group(2), qs) if m.group(1) == "export" else io_template(m.group(2))
    if path == "/api/data/auto" and method == "POST":   # 5.8: purane software ki file, koi bhi format, khud import
        if lic_status()["state"] not in ("licensed", "trial"):
            need_licensed()
        return auto_import_body(u, body)
    if path == "/api/data/import" and method == "POST":
        if lic_status()["state"] not in ("licensed", "trial"):      # shuru ki list trial mein bhi daal sakein
            need_licensed()
        return io_import(u, body.get("kind"), body)
    if path == "/api/data/backup" and method == "GET":
        need_licensed()
        need_admin(u)
        audit(u["username"], "data_export", "full_backup")
        return ("download", "medstore-backup-%s.db" % today(), io_full_backup(), "application/octet-stream")
    if path == "/api/data/status" and method == "GET":
        st = lic_status()
        return {"allowed": st["state"] == "licensed", "import_allowed": st["state"] in ("licensed", "trial"), "state": st["state"]}
    m = re.match(r"^/api/export/(bills|items|purchases)$", path)
    if m:
        need(u, "reports")
        return export_csv(m.group(1), qs)
    if path == "/api/expenses" and method == "GET":
        need(u, "reports")
        return expense_report(qs)
    if path == "/api/expenses" and method == "POST":
        need(u, "reports")
        guard()
        amt = num(body.get("amount"))
        cat = (body.get("category") or "").strip()[:60]
        if amt <= 0 or not cat:
            raise ApiError(400, "Qism aur raqam (amount) likhein")
        day = (body.get("day") or today())[:10]
        vals = (day, cat, amt, (body.get("vehicle") or "")[:30], (body.get("payee") or "")[:80], (body.get("ref_no") or "")[:60], (body.get("note") or "")[:200])
        photo = body.get("photo")
        if photo is not None and (not isinstance(photo, str) or len(photo) > 900000 or (photo and not photo.startswith("data:image/"))):
            raise ApiError(400, "Photo bohot bari hai ya sahi nahi")
        if body.get("id"):
            x("UPDATE expenses SET day=?,category=?,amount=?,vehicle=?,payee=?,ref_no=?,note=? WHERE id=?", vals + (body["id"],))
            if photo is not None:      # photo sirf tab badalti hai jab bheji jaye ("" = hata do)
                x("UPDATE expenses SET photo=? WHERE id=?", (photo, body["id"]))
        else:
            x("INSERT INTO expenses(day,category,amount,vehicle,payee,ref_no,note,user,ts,photo) VALUES(?,?,?,?,?,?,?,?,?,?)", vals + (u["username"], now(), photo or ""))
        audit(u["username"], "expense_save", "%s %g" % (cat, amt))
        return {"ok": 1}
    if path == "/api/expenses/photo" and method == "GET":
        need(u, "reports")
        r = q("SELECT photo FROM expenses WHERE id=?", (int(qs.get("id", ["0"])[0]),), one=True)
        return {"photo": (r or {}).get("photo") or ""}
    if path == "/api/expenses/delete" and method == "POST":
        need(u, "reports")
        guard()
        x("DELETE FROM expenses WHERE id=?", (body.get("id"),))
        audit(u["username"], "expense_delete", str(body.get("id")))
        return {"ok": 1}
    if path == "/api/tax/paid" and method == "POST":
        need(u, "reports")
        if settings().get("feature_tax_paid") != "1":
            raise ApiError(403, "Tax paid ka feature band hai (Settings mein chalu karein)")
        guard()
        amt = round(num(body.get("amount")), 2)
        if amt <= 0:
            raise ApiError(400, "Tax ki raqam (amount) likhein")
        day = str(body.get("day") or today())[:10]
        try:
            datetime.datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            raise ApiError(400, "Tareekh sahi nahi (YYYY-MM-DD)")
        x("INSERT INTO tax_payments(day,amount,challan,note,user,ts) VALUES(?,?,?,?,?,?)",
          (day, amt, str(body.get("challan") or "").strip()[:60], str(body.get("note") or "").strip()[:200], u["username"], now()))
        audit(u["username"], "tax_paid", "Rs %g" % amt)
        return {"ok": 1}
    if path == "/api/tax/paid/delete" and method == "POST":
        need(u, "reports")
        if settings().get("feature_tax_paid") != "1":
            raise ApiError(403, "Tax paid ka feature band hai (Settings mein chalu karein)")
        guard()
        x("DELETE FROM tax_payments WHERE id=?", (body.get("id"),))
        audit(u["username"], "tax_paid_delete", str(body.get("id")))
        return {"ok": 1}
    if path == "/api/expenses/cat" and method == "POST":
        need(u, "reports")
        nm = (body.get("name") or "").strip()[:60]
        if not nm:
            raise ApiError(400, "Nayi qism ka naam likhein")
        x("INSERT OR IGNORE INTO expense_cats(name) VALUES(?)", (nm,))
        return {"cats": exp_cats()}
    m = re.match(r"^/api/export/expenses\.(xlsx|pdf)$", path)
    if m:
        need(u, "reports")
        r = expense_report(qs)
        secs = [("Kharch", ["Date", "Qism", "Raqam (Rs)", "Gaari", "Kis ko", "Ref/Receipt", "Note"],
                 [[e["day"], e["category"], e["amount"], e["vehicle"], e["payee"], e["ref_no"], e["note"]] for e in r["rows"]]),
                ("Qism ke hisaab se", ["Qism", "Entries", "Total (Rs)"], [[b["category"], b["n"], round(b["total"] or 0, 2)] for b in r["by"]] + [["JAMA", "", round(r["total"], 2)]])]
        return export_file(m.group(1), "expenses_%s_%s" % (r["from"], r["to"]), "Expenses %s to %s" % (r["from"], r["to"]), secs)
    if path == "/api/doctors/payouts" and method == "GET":
        need(u, "doctors")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        return q("SELECT p.id, substr(p.ts,1,10) day, substr(p.ts,12,5) tm, COALESCE(d.name,'(doctor hata diya)') doctor, p.amount, p.note, p.user "
                 "FROM doctor_payouts p LEFT JOIN doctors d ON d.id=p.doctor_id WHERE date(p.ts) BETWEEN ? AND ? ORDER BY p.ts DESC, p.id DESC", (f, t))
    if path == "/api/export/doctor_payouts.xlsx":
        need(u, "doctors")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        rows = q("SELECT substr(p.ts,1,10) day, substr(p.ts,12,5) tm, COALESCE(d.name,'(doctor hata diya)') doctor, p.amount, p.note, p.user "
                 "FROM doctor_payouts p LEFT JOIN doctors d ON d.id=p.doctor_id WHERE date(p.ts) BETWEEN ? AND ? ORDER BY p.ts, p.id", (f, t))
        rr = lambda v: round(v or 0, 2)
        detail = [[r["day"], r["tm"], r["doctor"], rr(r["amount"]), r["note"] or "", r["user"] or ""] for r in rows]
        per = {}
        for r in rows:
            per.setdefault(r["doctor"], [0, set()])
            per[r["doctor"]][0] += r["amount"] or 0
            per[r["doctor"]][1].add(r["day"])
        summ = [[dn, rr(v[0]), len(v[1])] for dn, v in sorted(per.items(), key=lambda kv: kv[0].lower())]
        summ.append(["JAMA", rr(sum(x[1] for x in summ)), ""])
        return export_file("xlsx", "doctor_payouts_%s_%s" % (f, t), "Doctor share", [
            ("Share ada kiye (din wise)", ["Tareekh", "Waqt", "Doctor", "Rakam (Rs)", "Note", "User"], detail),
            ("Doctor wise total", ["Doctor", "Kul ada (Rs)", "Din"], summ)])
    if path == "/api/export/controlled.xlsx":      # Drug inspector ke liye: controlled dawaiyon ka register
        need(u, "reports")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        rr = lambda v: round(v or 0, 2)
        st_ = settings()
        stock = q("SELECT m.name, COALESCE(m.generic,'') generic, b.batch_no, b.expiry, b.qty FROM medicines m LEFT JOIN batches b ON b.medicine_id=m.id AND b.qty>0 WHERE m.controlled=1 AND COALESCE(m.active,1)=1 ORDER BY m.name, b.expiry")
        recv = q("SELECT substr(p.ts,1,10) d, COALESCE(s.name,'') supplier, p.invoice_no, m.name, COALESCE(b.batch_no,'') batch_no, COALESCE(b.expiry,'') expiry, p.qty FROM purchases p JOIN medicines m ON m.id=p.medicine_id LEFT JOIN suppliers s ON s.id=p.supplier_id LEFT JOIN batches b ON b.id=p.batch_id WHERE m.controlled=1 AND date(p.ts) BETWEEN ? AND ? ORDER BY p.ts", (f, t))
        sold = q("SELECT substr(b.ts,1,10) d, substr(b.ts,12,5) tm, b.bill_no, COALESCE(b.patient,'') patient, COALESCE(b.mr_no,'') mr_no, COALESCE(b.doctor_name,'') doctor, i.name, i.batch_no, i.qty, b.user_name FROM bill_items i JOIN bills b ON b.id=i.bill_id JOIN medicines m ON m.id=i.medicine_id WHERE m.controlled=1 AND COALESCE(i.refused,0)=0 AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts) BETWEEN ? AND ? ORDER BY b.id, i.id", (f, t))
        summ = {}
        for r in q("SELECT m.name, COALESCE(SUM(b.qty),0) qty FROM medicines m LEFT JOIN batches b ON b.medicine_id=m.id WHERE m.controlled=1 AND COALESCE(m.active,1)=1 GROUP BY m.id"):
            summ[r["name"]] = [0, 0, r["qty"]]
        for r in recv:
            summ.setdefault(r["name"], [0, 0, 0])[0] += r["qty"] or 0
        for r in sold:
            summ.setdefault(r["name"], [0, 0, 0])[1] += r["qty"] or 0
        cover = ["Controlled / nashe wali dawaiyon ka register", "%s | Reg: %s | Phone: %s" % (st_.get("hospital_name", ""), st_.get("hospital_reg_no", ""), st_.get("phone", "")),
                 "Muddat: %s se %s" % (f, t), "Ye file software ke record se bani hai (kharidari, bikri aur maujooda stock)."]
        return export_file("xlsx", "controlled_drugs_%s_%s" % (f, t), "Controlled drugs", [
            ("0 Cover", None, cover),
            ("1 Hisaab (summary)", ["Dawai", "Is muddat mein aayi", "Is muddat mein bikri", "Maujooda stock"], [[k, rr(v[0]), rr(v[1]), rr(v[2])] for k, v in sorted(summ.items())]),
            ("2 Maujooda stock", ["Dawai", "Generic", "Batch", "Expiry", "Qty"], [[r["name"], r["generic"], r["batch_no"] or "", r["expiry"] or "", rr(r["qty"])] for r in stock]),
            ("3 Kharidari (received)", ["Tareekh", "Supplier", "Invoice", "Dawai", "Batch", "Expiry", "Qty"], [[r["d"], r["supplier"], r["invoice_no"], r["name"], r["batch_no"], r["expiry"], rr(r["qty"])] for r in recv]),
            ("4 Bikri (dispensed)", ["Tareekh", "Waqt", "Bill", "Mareez", "MR", "Doctor", "Dawai", "Batch", "Qty", "User"], [[r["d"], r["tm"], r["bill_no"], r["patient"], r["mr_no"], r["doctor"], r["name"], r["batch_no"], rr(r["qty"]), r["user_name"]] for r in sold]),
        ])
    if path == "/api/export/tax_filler.xlsx":      # sales tax return bharne ke liye (2 sheets)
        need(u, "reports")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        return export_file("xlsx", "tax_filler_%s_%s" % (f, t), "Sales tax return filler", tax_filler_secs(f, t))
    if path == "/api/export/doctor_share.xlsx":
        need(u, "reports")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        return export_file("xlsx", "doctor_share_%s_%s" % (f, t), "Doctor share", doctor_share_secs(f, t))
    m = re.match(r"^/api/export/fbr_pack\.(xlsx|pdf)$", path)
    if m:
        need(u, "reports")
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        rr = lambda v: round(v or 0, 2)
        sales = q("SELECT bill_no, substr(ts,1,16) ts, patient, subtotal, discount_amt, total, tax, pay_method, status FROM bills WHERE status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ? ORDER BY id", (f, t))
        daily = q("SELECT date(ts) d, COUNT(*) n, SUM(subtotal) sub, SUM(discount_amt) disc, SUM(total) tot, SUM(tax) tax FROM bills WHERE status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ? GROUP BY date(ts) ORDER BY d", (f, t))
        pm = q("SELECT pay_method, COUNT(*) n, SUM(total) tot FROM bills WHERE status NOT IN ('CANCELLED','TEST') AND date(ts) BETWEEN ? AND ? GROUP BY pay_method", (f, t))
        pur = q("SELECT substr(p.ts,1,10) d, p.invoice_no, COALESCE(s.name,'') supplier, m.name, b.batch_no, p.qty, p.cost, p.qty*p.cost amt FROM purchases p LEFT JOIN suppliers s ON s.id=p.supplier_id JOIN medicines m ON m.id=p.medicine_id LEFT JOIN batches b ON b.id=p.batch_id WHERE date(p.ts) BETWEEN ? AND ? ORDER BY p.id", (f, t))
        exps = q("SELECT day, category, amount, payee, ref_no, note FROM expenses WHERE day BETWEEN ? AND ? ORDER BY day", (f, t))
        stock = q("SELECT m.name, b.batch_no, b.expiry, b.qty, b.cost, b.price, b.qty*b.cost val FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.qty>0 AND COALESCE(m.is_service,0)=0 ORDER BY m.name")
        ctrl = q("SELECT substr(b.ts,1,16) ts, b.bill_no, b.patient, i.name, i.batch_no, i.qty FROM bill_items i JOIN bills b ON b.id=i.bill_id JOIN medicines m ON m.id=i.medicine_id WHERE m.controlled=1 AND COALESCE(i.refused,0)=0 AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts) BETWEEN ? AND ? ORDER BY b.id", (f, t))
        expd = q("SELECT m.name, b.batch_no, b.expiry, b.qty FROM batches b JOIN medicines m ON m.id=b.medicine_id WHERE b.qty>0 AND b.expiry<? ORDER BY b.expiry", (today(),))
        sm = report_summary({"from": [f], "to": [t]})["totals"]
        tot_exp = sum(e["amount"] or 0 for e in exps)
        st_ = settings()
        secs = [
            ("0 Cover", None, ["%s | NTN: %s | Reg: %s" % (st_.get("hospital_name", ""), st_.get("ntn", ""), st_.get("hospital_reg_no", "")), "Period: %s to %s" % (f, t),
                               "Is file mein: Sales register, Daily sales/tax, Payment modes, Purchase register, Expenses, Stock valuation, Controlled drugs, Expired stock, Profit & Loss.",
                               "Ye report software ke record se bani hai; FBR/accountant ko dene se pehle check kar lein."]),
            ("1 Sales register", ["Bill", "Time", "Patient", "Subtotal", "Discount", "Total", "Tax", "Payment", "Status"], [[r["bill_no"], r["ts"], r["patient"], rr(r["subtotal"]), rr(r["discount_amt"]), rr(r["total"]), rr(r["tax"]), r["pay_method"], r["status"]] for r in sales]),
            ("2 Daily sales and tax", ["Date", "Bills", "Subtotal", "Discount", "Total", "Tax"], [[r["d"], r["n"], rr(r["sub"]), rr(r["disc"]), rr(r["tot"]), rr(r["tax"])] for r in daily] + [["JAMA", sum(r["n"] for r in daily), "", "", rr(sum(r["tot"] or 0 for r in daily)), rr(sum(r["tax"] or 0 for r in daily))]]),
            ("3 Payment modes", ["Mode", "Bills", "Total"], [[r["pay_method"], r["n"], rr(r["tot"])] for r in pm]),
            ("4 Purchase register", ["Date", "Invoice", "Supplier", "Dawai", "Batch", "Qty", "Rate", "Amount"], [[r["d"], r["invoice_no"], r["supplier"], r["name"], r["batch_no"], r["qty"], rr(r["cost"]), rr(r["amt"])] for r in pur] + [["JAMA", "", "", "", "", "", "", rr(sum(r["amt"] or 0 for r in pur))]]),
            ("5 Expenses", ["Date", "Qism", "Raqam", "Kis ko", "Receipt", "Note"], [[r["day"], r["category"], rr(r["amount"]), r["payee"], r["ref_no"], r["note"]] for r in exps] + [["JAMA", "", rr(tot_exp), "", "", ""]]),
            ("6 Stock valuation", ["Dawai", "Batch", "Expiry", "Qty", "Khareed", "Sale", "Value"], [[r["name"], r["batch_no"], r["expiry"], r["qty"], rr(r["cost"]), rr(r["price"]), rr(r["val"])] for r in stock] + [["JAMA", "", "", "", "", "", rr(sum(r["val"] or 0 for r in stock))]]),
            ("7 Controlled drugs sale", ["Time", "Bill", "Patient", "Dawai", "Batch", "Qty"], [[r["ts"], r["bill_no"], r["patient"], r["name"], r["batch_no"], r["qty"]] for r in ctrl]),
            ("8 Expired stock", ["Dawai", "Batch", "Expiry", "Qty"], [[r["name"], r["batch_no"], r["expiry"], r["qty"]] for r in expd]),
            ("9 Profit and Loss", None, ["Sale: %s" % rr(sm["sales"]), "Discount: %s" % rr(sm["discount"]), "Khareed lagat: %s" % rr(sm["cost"]), "Munafa (discount ke baad): %s" % rr(sm["profit"]),
                                        "Doctor share: %s" % rr(sm["doctor_share"]), "Net munafa: %s" % rr(sm["net_profit"]), "Kul kharch: %s" % rr(tot_exp), "Kharch ke baad munafa: %s" % rr((sm["net_profit"] or 0) - tot_exp)]),
        ] + doctor_share_secs(f, t)[1:]
        return export_file(m.group(1), "FBR_pack_%s_%s" % (f, t), "FBR report pack %s to %s" % (f, t), secs)
    if path == "/api/export/fbr_all.zip":
        need(u, "reports")
        import zipfile as _zf
        f = qs.get("from", [today()[:8] + "01"])[0]
        t = qs.get("to", [today()])[0]
        parts = [api("GET", "/api/export/fbr_pack.xlsx", qs, {}, u)[1:], api("GET", "/api/export/doctor_share.xlsx", qs, {}, u)[1:],
                 api("GET", "/api/export/expense_cert.xlsx", qs, {}, u)[1:]]
        buf = io.BytesIO()
        with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as z:
            for fname, data, _mime in parts:
                z.writestr(fname, data)
        return ("download", "FBR_sab_%s_%s.zip" % (f, t), buf.getvalue(), "application/zip")
    m = re.match(r"^/api/export/expense_cert\.(pdf|xlsx)$", path)
    if m:
        need(u, "reports")
        r = expense_report(qs)
        st_ = settings()
        if m.group(1) == "xlsx":
            sm_ = report_summary({"from": [r["from"]], "to": [r["to"]]})["totals"]
            summ_rows = [["Sale", round(sm_["sales"] or 0, 2)], ["Discount", round(sm_["discount"] or 0, 2)],
                         ["Munafa (discount ke baad)", round(sm_["profit"] or 0, 2)], ["Doctor share", round(sm_["doctor_share"] or 0, 2)],
                         ["Net munafa", round(sm_["net_profit"] or 0, 2)], ["Kul kharch (expenses)", round(r["total"] or 0, 2)],
                         ["Kharch ke baad munafa", round(sm_["after_expenses"] or 0, 2)]]
            secs = [("Summary", ["Item", "Amount (Rs)"], summ_rows),
                    ("Qism ke hisaab se", ["Qism", "Entries", "Total (Rs)"], [[b["category"], b["n"], round(b["total"] or 0, 2)] for b in r["by"]] + [["JAMA", "", round(r["total"] or 0, 2)]]),
                    ("Detail", ["Date", "Qism", "Raqam", "Kis ko", "Receipt", "Note"], [[e["day"], e["category"], e["amount"], e["payee"], e["ref_no"], e["note"]] for e in r["rows"]])]
            return export_file("xlsx", "expenses_%s_%s" % (r["from"], r["to"]), "Expenses report", secs)
        lines = ["%s" % st_.get("hospital_name", ""), "NTN: %s   Address: %s" % (st_.get("ntn", ""), st_.get("address", "")), "",
                 "EXPENSE CERTIFICATE", "Period: %s to %s" % (r["from"], r["to"]), "",
                 "Certified that the expenses listed in the attached statement were incurred for the business.",
                 "Total expenses: Rs %s   (entries: %d)" % (round(r["total"] or 0, 2), len(r["rows"])), "",
                 "Prepared by: ______________   Owner signature: ______________   Date: ____________"]
        secs = [("Certificate", None, lines),
                ("Qism ke hisaab se", ["Qism", "Entries", "Total (Rs)"], [[b["category"], b["n"], round(b["total"] or 0, 2)] for b in r["by"]] + [["JAMA", "", round(r["total"] or 0, 2)]]),
                ("Detail", ["Date", "Qism", "Raqam", "Kis ko", "Receipt", "Note"], [[e["day"], e["category"], e["amount"], e["payee"], e["ref_no"], e["note"]] for e in r["rows"]])]
        return export_file(m.group(1), "expense_certificate_%s_%s" % (r["from"], r["to"]), "Expense certificate", secs)
    if path == "/api/reports/fbr_audit":
        need(u, "reports")
        return fbr_audit(qs)
    if path == "/api/update/check":
        need(u, "settings")
        return update_check(S)
    if path == "/api/update/apply" and method == "POST":
        need(u, "settings")
        return update_apply(u, S)
    if path == "/api/update/rollback" and method == "POST":
        need(u, "settings")
        return update_rollback(u)
    raise ApiError(404, "Ye raasta maujood nahi")


# ---------------- data import / export (sirf active paid license par) ----------------
def need_licensed():
    st = lic_status()
    if st["state"] != "licensed":
        if st["state"] == "trial":
            raise ApiError(402, "Import/Export sirf paid license par chalta hai. Trial mein ye band hai. "
                                "Unlock code daalein (Settings > License).")
        raise ApiError(402, "Import/Export ke liye license active hona zaroori hai. License renew karein (Settings > License).")


IO_COLS = {
    "medicines": ["Name", "Generic", "Barcode", "Unit", "Min Stock", "Controlled", "Rx Only", "Category", "Supplier",
                  "Batch No", "Expiry", "Cost", "Price", "Qty"],
    "suppliers": ["Name", "Phone", "Address", "Hospital"],
    "doctors": ["Name", "Reg No", "Mobile", "Email", "Hospital", "Timing", "Discount %", "Share %", "Share On", "Shortcut"],
}
IO_ALIAS = {  # header (lowercase, no spaces/symbols) -> field
    "name": "name", "medicine": "name", "medicinename": "name", "dawai": "name", "item": "name", "doctor": "name", "supplier": "supplier",
    "suppliername": "supplier", "generic": "generic", "genericname": "generic", "salt": "generic", "barcode": "barcode",
    "unit": "unit", "minstock": "min_stock", "minqty": "min_stock", "reorder": "min_stock", "controlled": "controlled",
    "rxonly": "rx_only", "rx": "rx_only", "batchno": "batch_no", "batch": "batch_no", "batchnumber": "batch_no",
    "expiry": "expiry", "expirydate": "expiry", "exp": "expiry", "cost": "cost", "costprice": "cost", "purchaseprice": "cost",
    "price": "price", "saleprice": "price", "sellingprice": "price", "mrp": "price", "qty": "qty", "quantity": "qty", "stock": "qty",
    "phone": "phone", "address": "address", "hospital": "hospital", "regno": "reg_no", "registration": "reg_no",
    "mobile": "mobile", "email": "email", "timing": "timing", "discount": "discount_pct", "discountpct": "discount_pct",
    "share": "share_pct", "sharepct": "share_pct", "shareon": "share_on", "shortcut": "shortcut",
}


IO_ALIAS.update({   # purane software ki export ke aam column naam (lowercase, bina space aur symbol ke)
    "itemname": "name", "productname": "name", "product": "name", "drugname": "name", "brandname": "name",
    "particulars": "name", "description": "name", "itemdescription": "name", "medicineitem": "name", "naam": "name",
    "packing": "unit", "pack": "unit", "packsize": "unit", "packingsize": "unit",
    "batchnumber": "batch_no", "lotno": "batch_no", "lot": "batch_no", "batchcode": "batch_no",
    "expdate": "expiry", "expdt": "expiry", "expirydt": "expiry", "expiryon": "expiry", "validtill": "expiry", "validupto": "expiry",
    "purrate": "cost", "purchaserate": "cost", "tprate": "cost", "costrate": "cost", "purprice": "cost", "buyrate": "cost",
    "purchasecost": "cost", "tradeprice": "cost",
    "salerate": "price", "salesrate": "price", "srate": "price", "sellrate": "price", "sellingrate": "price", "rsp": "price",
    "retailprice": "price", "unitprice": "price",
    "closingqty": "qty", "closingstock": "qty", "closing": "qty", "stockqty": "qty", "onhand": "qty", "avlqty": "qty",
    "available": "qty", "qtyonhand": "qty", "balanceqty": "qty",
    "distributor": "supplier", "vendor": "supplier", "party": "supplier", "partyname": "supplier", "purchasedfrom": "supplier",
    "gtin": "barcode", "composition": "generic", "formula": "generic",
    "category": "category", "catagory": "category", "catagery": "category", "categoryname": "category", "itemcategory": "category",
    "medicinecategory": "category", "drugclass": "category", "therapeuticclass": "category", "group": "category",
    "reorderlevel": "min_stock", "minimum": "min_stock", "minimumstock": "min_stock",
    "contact": "phone", "cell": "phone", "phoneno": "phone", "mobileno": "mobile", "cellno": "mobile",
})


def io_xlsx_rows(raw):
    import zipfile
    import xml.etree.ElementTree as ET
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ApiError(400, "Ye Excel (.xlsx) file sahi nahi hai. Excel mein 'Save As > CSV' ya .xlsx karke dobara try karein")
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    strs = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            strs.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    sheet = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
    if not sheet:
        raise ApiError(400, "Excel file mein sheet nahi mili")
    rows = []
    for r in ET.fromstring(z.read(sheet[0])).iter("{%s}row" % ns["m"]):
        cur = {}
        for c in r.findall("m:c", ns):
            ref = re.match(r"([A-Z]+)", c.get("r", "A"))
            col = 0
            for ch in ref.group(1):
                col = col * 26 + ord(ch) - 64
            t = c.get("t")
            v = c.find("m:v", ns)
            if t == "s" and v is not None:
                val = strs[int(v.text)]
            elif t == "inlineStr":
                val = "".join(e.text or "" for e in c.iter("{%s}t" % ns["m"]))
            else:
                val = v.text if v is not None and v.text is not None else ""
                if t is None and re.match(r"^-?\d+\.0+$", val):
                    val = val.split(".")[0]
            cur[col - 1] = val
        if cur:
            rows.append([cur.get(i, "") for i in range(max(cur) + 1)])
    return rows


def io_rows(d):
    import base64
    if d.get("b64"):
        try:
            raw = base64.b64decode(d["b64"])
        except Exception:
            raise ApiError(400, "File padhi nahi ja saki")
        if len(raw) > 20 * 1024 * 1024:
            raise ApiError(400, "File 20MB se bari hai")
        if raw[:2] == b"PK":
            return io_xlsx_rows(raw)
        text = io_decode(raw)
    else:
        text = (d.get("text") or "").lstrip("﻿")
    if not text.strip():
        raise ApiError(400, "File khali hai")
    return io_csv_rows(text)


def io_csv_rows(text):
    """CSV/TXT ki lines. Delimiter (; , tab |) wo chuna jata hai jis se header line mein sab se zyada column pehchane jayen.
    csv.Sniffer upar ki title line se dhoka khata hai (purani reports mein upar title hota hai), isliye ye tareeka."""
    head = "\n".join(text.splitlines()[:15])
    best = None
    for dl in (";", ",", "\t", "|"):
        hdr = io_header(list(csv.reader(io.StringIO(head), delimiter=dl)))
        if hdr is None:
            continue
        score = len(set(k for k in hdr[1] if k))
        if best is None or score > best[1]:
            best = (dl, score)
    if best is None:
        try:
            dl = csv.Sniffer().sniff(head, delimiters=",;\t|").delimiter
        except csv.Error:
            dl = ","
    else:
        dl = best[0]
    return list(csv.reader(io.StringIO(text), delimiter=dl))


def io_flag(v):
    return 1 if str(v or "").strip().lower() in ("1", "y", "yes", "true", "haan", "han", "x") else 0


def io_header(rows):
    """Header line dhoondhta hai (pehli 12 lines mein): wo line jis mein Name ho, aur jis mein sab se zyada columns pehchane jayen."""
    best = None
    for i, r in enumerate(rows[:12]):
        keys = [IO_ALIAS.get(re.sub(r"[^a-z]", "", str(c).lower())) for c in r]
        if "name" not in keys:
            continue
        score = len(set(k for k in keys if k))
        if best is None or score > best[0]:
            best = (score, i, keys)
    return None if best is None else (best[1], best[2])


def io_kind_of(fields):
    """Header ke columns dekh kar batata hai ye file dawai ki hai, supplier ki ya doctor ki."""
    f = set(fields)
    if f & {"batch_no", "expiry", "qty", "price", "cost", "min_stock", "barcode", "generic", "unit"}:
        return "medicines"
    if f & {"reg_no", "mobile", "share_pct", "share_on", "shortcut", "timing"}:
        return "doctors"
    if f & {"phone", "address", "hospital"}:
        return "suppliers"
    return "medicines"


def io_decode(raw):
    """Purane software ki file: UTF-8, Windows (cp1252) ya UTF-16 (Unicode), jo bhi ho."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def io_table_bytes(raw):
    """CSV / TXT / XLSX ki bytes -> lines (list of lists)."""
    if raw[:2] == b"PK":
        return io_xlsx_rows(raw)
    text = io_decode(raw).lstrip("﻿")
    return io_csv_rows(text)


def io_parse(kind, d, rows=None, lenient=False):
    """-> (records, errors, warnings). lenient (purane software ki file): jo lines add ho sakti hain wo add hoti hain;
    jo nahi hoti unki wajah warnings mein jati hai (dawai phir bhi add hoti hai, sirf us line ka stock chhoda jata hai)."""
    if kind not in IO_COLS:
        raise ApiError(404, "Aisi cheez import nahi hoti")
    if rows is None:
        rows = io_rows(d)
    hdr = io_header(rows)
    if hdr is None:
        raise ApiError(400, "Pehli line mein 'Name' ka column nahi mila. Template download karke usi mein data bharein")
    hi, fields = hdr
    recs, errs, warns = [], [], []
    for n, r in enumerate(rows[hi + 1:], start=hi + 2):
        if not any(str(c).strip() for c in r):
            continue
        rec = {}
        for f, c in zip(fields, r):
            if f and str(c).strip() != "":
                rec.setdefault(f, str(c).strip())
        nm = rec.get("name", "")
        if not nm:
            (warns if lenient else errs).append("Line %d: naam nahi hai" % n)
            continue
        if re.match(r"^(grand\s*|sub\s*)?total\b|^page\b|^(opening|closing) balance", nm, re.I):
            continue   # total ya footer ki line: ye dawai nahi
        rec["_row"] = n
        if kind == "medicines" and (rec.get("batch_no") or rec.get("qty") or rec.get("expiry")):
            try:
                if not rec.get("batch_no"):
                    raise ApiError(400, "Batch No nahi likha")
                rec["expiry"] = norm_expiry(rec.get("expiry"))
                if num(rec.get("qty"), -1) < 0:
                    raise ApiError(400, "Quantity sahi nahi hai")
                if num(rec.get("price")) <= 0:
                    if not lenient:
                        raise ApiError(400, "Qty aur Price (bechne ki) sahi likhein")
                    warns.append("Line %d (%s): bechne ki rate nahi mili, 0 par chadhi (Stock mein rate lagayein)" % (n, nm))
            except ApiError as e:
                msg = "Line %d (%s): %s" % (n, nm, e.msg)
                if not lenient:
                    errs.append(msg)
                    continue
                warns.append(msg + ". Dawai add ho gayi, is line ka stock chhoda gaya")
                for k in ("batch_no", "expiry", "qty", "cost", "price"):
                    rec.pop(k, None)
        recs.append(rec)
    return recs, errs, warns


def io_import(u, kind, d, rows=None, lenient=False):
    need(u, {"medicines": "stock", "suppliers": "suppliers", "doctors": "doctors"}.get(kind, "settings"))
    recs, errs, warns = io_parse(kind, d, rows, lenient)
    commit = bool(d.get("commit"))
    new = upd = 0
    if commit:
        guard()
    for rec in recs:
        nm = rec["name"]
        if kind == "suppliers":
            ex = q("SELECT id FROM suppliers WHERE lower(name)=lower(?) AND active=1", (nm,), one=True)
            new, upd = (new, upd + 1) if ex else (new + 1, upd)
            if commit:
                if ex:
                    x("UPDATE suppliers SET phone=COALESCE(?,phone),address=COALESCE(?,address),hospital=COALESCE(?,hospital) WHERE id=?",
                      (rec.get("phone"), rec.get("address"), rec.get("hospital"), ex["id"]))
                else:
                    x("INSERT INTO suppliers(name,phone,address,hospital) VALUES(?,?,?,?)",
                      (nm, rec.get("phone", ""), rec.get("address", ""), rec.get("hospital", "")))
        elif kind == "doctors":
            ex = q("SELECT id FROM doctors WHERE lower(name)=lower(?) AND active=1", (nm,), one=True)
            new, upd = (new, upd + 1) if ex else (new + 1, upd)
            if commit:
                sh = "profit" if rec.get("share_on", "").lower() == "profit" else "sale"
                vals = (rec.get("reg_no", ""), rec.get("mobile", ""), rec.get("email", ""), rec.get("hospital", ""),
                        rec.get("timing", ""), num(rec.get("discount_pct")), num(rec.get("share_pct")), sh, rec.get("shortcut", ""))
                if ex:
                    x("UPDATE doctors SET reg_no=?,mobile=?,email=?,hospital=?,timing=?,discount_pct=?,share_pct=?,share_on=?,shortcut=? WHERE id=?",
                      vals + (ex["id"],))
                else:
                    x("INSERT INTO doctors(name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,shortcut) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (nm,) + vals)
        else:
            med = None
            if rec.get("barcode"):
                med = q("SELECT id FROM medicines WHERE barcode=? AND active=1", (rec["barcode"],), one=True)
            if not med:
                med = q("SELECT id FROM medicines WHERE lower(name)=lower(?) AND active=1", (nm,), one=True)
            new, upd = (new, upd + 1) if med else (new + 1, upd)
            if not commit:
                continue
            sid = None
            if rec.get("supplier"):
                s = q("SELECT id FROM suppliers WHERE lower(name)=lower(?) AND active=1", (rec["supplier"],), one=True)
                sid = s["id"] if s else x("INSERT INTO suppliers(name,phone,address,hospital) VALUES(?,?,?,?)", (rec["supplier"], "", "", ""))
            if med:
                mid = med["id"]
                x("UPDATE medicines SET generic=COALESCE(?,generic),barcode=COALESCE(?,barcode),unit=COALESCE(?,unit),"
                  "min_stock=COALESCE(?,min_stock),supplier_id=COALESCE(?,supplier_id) WHERE id=?",
                  (rec.get("generic"), rec.get("barcode"), rec.get("unit"),
                   num(rec["min_stock"]) if "min_stock" in rec else None, sid, mid))
            else:
                mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,supplier_id,controlled,rx_only) VALUES(?,?,?,?,?,?,?,?)",
                        (nm, rec.get("generic", ""), rec.get("barcode", ""), rec.get("unit", "pcs"), num(rec.get("min_stock")),
                         sid, io_flag(rec.get("controlled")), io_flag(rec.get("rx_only"))))
            if rec.get("category"):   # category (optional): naya ho ya purana, jo file mein likha ho wahi jaye
                x("UPDATE medicines SET category=? WHERE id=?", (rec["category"][:60], mid))
            if rec.get("batch_no"):
                qty, cost, price = num(rec.get("qty")), num(rec.get("cost")), num(rec.get("price"))
                b = q("SELECT id FROM batches WHERE medicine_id=? AND batch_no=? ORDER BY hidden, id", (mid, rec["batch_no"]), one=True)
                if b:  # same batch again: set the quantity (so re-importing the same file never doubles stock)
                    x("UPDATE batches SET qty=?,cost=?,price=?,hidden=0 WHERE id=?", (qty, cost, price, b["id"]))
                else:
                    bid = x("INSERT INTO batches(medicine_id,batch_no,expiry,cost,price,qty,supplier_id,created) VALUES(?,?,?,?,?,?,?,?)",
                            (mid, rec["batch_no"], rec["expiry"], cost, price, qty, sid, now()))
                    x("INSERT INTO purchases(ts,supplier_id,invoice_no,medicine_id,batch_id,qty,cost,user) VALUES(?,?,?,?,?,?,?,?)",
                      (now(), sid, "IMPORT", mid, bid, qty, cost, u["username"]))
    if commit:
        audit(u["username"], "data_import", "%s: %d naye, %d update, %d galat" % (kind, new, upd, len(errs)))
    return {"committed": commit, "total": len(recs) + len(errs), "ok": len(recs), "new": new, "updated": upd,
            "errors": errs[:50], "error_count": len(errs), "warnings": warns[:80], "warning_count": len(warns),
            "sample": [{k: v for k, v in r.items() if k != "_row"} for r in recs[:5]]}


def io_report(res, filename, kind, note=""):
    """Import ki report (text): kitni lines aayin, kitni nayi, kitni update, kya chhoda aur kyon."""
    kinds = {"medicines": "Dawai aur stock", "suppliers": "Supplier", "doctors": "Doctor"}
    out = ["%s | %s | %s" % (filename or "file", kinds.get(kind, kind), today())]
    out.append("Lines: %d | Nayi: %d | Pehle se thi (update): %d | Chhodi: %d | Warning: %d" % (
        res["ok"], res["new"], res["updated"], res["error_count"], res["warning_count"]))
    out.append("Save ho gaya." if res.get("committed") else "Ye sirf jaanch thi, abhi save nahi hua.")
    if note:
        out.append(note)
    out += ["Warning: " + w for w in res.get("warnings", [])]
    out += ["Chhodi: " + e for e in res.get("errors", [])]
    return "\n".join(out)


def auto_import_bytes(u, raw, filename="", commit=True):
    """Purana software ki export (CSV, TXT ya XLSX; column ke naam kuch bhi hon): khud pehchan kar import karta hai.
    Dawai (batch, expiry, qty, rate), supplier aur doctor ki list chalti hai. Jo line na chale wo report mein likh di jati hai."""
    if not raw:
        raise ApiError(400, "File khali hai")
    if len(raw) > 20 * 1024 * 1024:
        raise ApiError(400, "File 20MB se bari hai")
    rows = [r for r in io_table_bytes(raw) if any(str(c).strip() for c in r)]
    if not rows:
        raise ApiError(400, "File khali hai")
    if io_header(rows) is None and (settings().get("gemini_key") or "").strip():
        try:   # naam wala column nahi mila: AI file parh kar lines bana de
            ai = import_ai_rows("\n".join(",".join(str(c) for c in r) for r in rows)[:8000], "medicines")["rows"]
            keys = []
            for rec in ai:
                keys += [k for k in rec if k not in keys]
            if keys:
                rows = [keys] + [[rec.get(k, "") for k in keys] for rec in ai]
        except ApiError:
            pass
    hdr = io_header(rows)
    if hdr is None:
        res = {"committed": False, "total": 0, "ok": 0, "new": 0, "updated": 0, "errors": [], "error_count": 0,
               "warnings": [], "warning_count": 0, "sample": []}
        res.update({"kind": "medicines", "file": filename, "report": io_report(
            res, filename, "medicines",
            "File mein dawai, supplier ya doctor ka naam wala column nahi mila. Template se bharein, ya Settings mein Gemini key daalein.")})
        return res
    kind = io_kind_of(hdr[1])
    res = io_import(u, kind, {"commit": commit}, rows=rows, lenient=True)
    res.update({"kind": kind, "file": filename, "report": io_report(res, filename, kind)})
    return res


def auto_import_body(u, d):
    try:
        raw = base64.b64decode(str(d.get("b64") or "").split(",")[-1])
    except Exception:
        raise ApiError(400, "File sahi nahi aayi, dobara chunein")
    return auto_import_bytes(u, raw, str(d.get("filename") or "")[:120], bool(d.get("commit", True)))


def io_export(u, kind, qs):
    s = io.StringIO()
    w = csv.writer(s)
    if kind == "medicines":
        need(u, "stock")
        w.writerow(IO_COLS[kind])
        for r in q("SELECT m.name,m.generic,m.barcode,m.unit,m.min_stock,m.controlled,m.rx_only,COALESCE(m.category,'') category,COALESCE(s.name,'') sup,"
                   "b.batch_no,b.expiry,b.cost,b.price,b.qty FROM medicines m LEFT JOIN suppliers s ON s.id=m.supplier_id "
                   "LEFT JOIN batches b ON b.medicine_id=m.id AND b.qty>0 WHERE m.active=1 ORDER BY m.name, b.expiry"):
            v = list(r.values())
            v[5], v[6] = "Yes" if v[5] else "", "Yes" if v[6] else ""
            w.writerow(["" if c is None else c for c in v])
    elif kind == "suppliers":
        need(u, "suppliers")
        w.writerow(IO_COLS[kind])
        for r in q("SELECT name,phone,address,hospital FROM suppliers WHERE active=1 ORDER BY name"):
            w.writerow(list(r.values()))
    elif kind == "doctors":
        need(u, "doctors")
        w.writerow(IO_COLS[kind])
        for r in q("SELECT name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,shortcut FROM doctors WHERE active=1 ORDER BY id"):
            w.writerow(list(r.values()))
    else:
        raise ApiError(404, "Aisi cheez export nahi hoti")
    audit(u["username"], "data_export", kind)
    return ("csv", "%s_%s.csv" % (kind, today()), ("﻿" + s.getvalue()).encode("utf-8"))


def io_template(kind):
    ex = {"medicines": [["Panadol 500mg", "Paracetamol", "", "strip", "20", "", "", "Painkiller", "ABC Traders", "B123", "12/2027", "18", "25", "100"]],
          "suppliers": [["ABC Traders", "0300-1234567", "Lahore", ""]],
          "doctors": [["Dr. Ali", "PMDC-123", "0300-0000000", "", "", "9am-1pm", "5", "10", "sale", "ali"]]}
    if kind not in ex:
        raise ApiError(404, "Template nahi hai")
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(IO_COLS[kind])
    w.writerows(ex[kind])
    return ("csv", "template_%s.csv" % kind, ("﻿" + s.getvalue()).encode("utf-8"))


def io_full_backup():
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dst = sqlite3.connect(tmp)
        CONN.backup(dst)
        dst.close()
        return open(tmp, "rb").read()
    finally:
        os.remove(tmp)



# ---------------- pending prices, stock plan (season + sales speed), phone scanner relay ----------------
PRICE_PROMPT = ('Read this medicine pack photo. Return JSON {"name": string|null, "mrp": number|null, "barcode": string|null}. '
                'mrp = the printed retail price (Rs) of the pack if clearly visible, else null. Never guess.')


def pending_prices():
    mg = num(settings().get("default_margin_pct"))
    rows = q("SELECT b.id batch_id, b.batch_no, b.expiry, b.cost, b.qty, m.id medicine_id, m.name, m.barcode FROM batches b "
             "JOIN medicines m ON m.id=b.medicine_id WHERE b.price<=0 AND b.qty>0 ORDER BY m.name")
    for r in rows:
        r["suggest"] = round(r["cost"] * (1 + mg / 100.0), 2) if mg > 0 and r["cost"] > 0 else None
    return rows


def set_price(u, d):
    need(u, "stock")
    guard()
    price = num(d.get("price"))
    if price <= 0:
        raise ApiError(400, "Bechne ki price likhein")
    b = q("SELECT * FROM batches WHERE id=?", (d.get("batch_id"),), one=True)
    if not b:
        raise ApiError(404, "Batch nahi mila")
    x("UPDATE batches SET price=? WHERE id=? OR (medicine_id=? AND price<=0)", (price, b["id"], b["medicine_id"]))
    bc = (d.get("barcode") or "").strip()
    if bc:
        o = q("SELECT id FROM medicines WHERE barcode=? AND id!=?", (bc, b["medicine_id"]), one=True)
        if o:
            raise ApiError(400, "Ye barcode kisi aur medicine par laga hua hai")
        x("UPDATE medicines SET barcode=? WHERE id=?", (bc, b["medicine_id"]))
    audit(u["username"], "price_set", "batch %s -> %g" % (b["id"], price))
    return {"ok": 1}


def price_from_photo(u, d):
    need(u, "stock")
    try:
        raw = base64.b64decode(d.get("data") or "")
    except ValueError:
        raise ApiError(400, "Photo sahi nahi")
    mime, ext = sniff(raw)
    if mime not in ("image/jpeg", "image/png"):
        raise ApiError(400, "Sirf JPG ya PNG photo")
    tmp = os.path.join(DATA, "pricephoto" + ext)
    open(tmp, "wb").write(raw)
    try:
        global GEMINI_PROMPT
        old, GEMINI_PROMPT = GEMINI_PROMPT, PRICE_PROMPT
        try:
            r = gemini_extract(settings(), tmp, mime)
        finally:
            GEMINI_PROMPT = old
    finally:
        os.remove(tmp)
    return {"name": r.get("name"), "mrp": r.get("mrp"), "barcode": r.get("barcode")}


SEASONS = [  # (months, label, keywords, multiplier)
    ((5, 6, 7, 8, 9), "Garmi/loo/barsaat", ("ors", "electro", "drip", "diarr", "loperamide", "metronidazole", "flagyl", "cetirizine",
                                           "loratadine", "antacid", "omeprazole", "paracetamol", "panadol", "ciprofloxacin", "cefixime", "azithro"), 1.3),
    ((11, 12, 1, 2), "Sardi/flu", ("cough", "syrup", "flu", "cold", "paracetamol", "panadol", "amoxi", "augmentin", "azithro", "cefixime",
                                  "brufen", "ibuprofen", "vitamin c", "salbutamol", "antibiotic"), 1.3),
]


def stock_plan(cover_days=21):
    mon = datetime.date.today().month
    season = next(((lbl, kws, mult) for ms, lbl, kws, mult in SEASONS if mon in ms), None)
    d30 = (datetime.date.today() - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    d7 = (datetime.date.today() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    rows = q("SELECT m.id, m.name, m.min_stock, m.supplier_id, COALESCE(s.name,'') supplier, COALESCE(s.phone,'') phone, "
             "COALESCE((SELECT SUM(qty) FROM batches WHERE medicine_id=m.id AND COALESCE(quarantine,0)=0),0) stock, "
             "COALESCE((SELECT SUM(i.qty) FROM bill_items i JOIN bills b ON b.id=i.bill_id WHERE i.medicine_id=m.id "
             "AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts)>=?),0) sold30, "
             "COALESCE((SELECT SUM(i.qty) FROM bill_items i JOIN bills b ON b.id=i.bill_id WHERE i.medicine_id=m.id "
             "AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts)>=?),0) sold7 "
             "FROM medicines m LEFT JOIN suppliers s ON s.id=m.supplier_id WHERE m.active=1 AND COALESCE(m.is_service,0)=0", (d30, d7))
    out = []
    for r in rows:
        rate = max(r["sold30"] / 30.0, r["sold7"] / 7.0 * 0.7 + r["sold30"] / 30.0 * 0.3)  # recent week counts more (trend)
        mult, why = 1.0, ""
        if season and any(k in r["name"].lower() for k in season[1]):
            mult, why = season[2], season[0]
        target = rate * mult * cover_days
        order = max(0, int(-(-(max(target, r["min_stock"]) - r["stock"]) // 1)))
        if order <= 0 and r["stock"] > 0:
            continue
        if rate <= 0 and r["stock"] > 0:
            continue
        out.append({"medicine_id": r["id"], "name": r["name"], "stock": r["stock"], "sold30": r["sold30"], "per_day": round(rate, 2),
                    "days_left": round(r["stock"] / rate, 1) if rate > 0 else None, "season": why, "order": order,
                    "supplier_id": r["supplier_id"], "supplier": r["supplier"], "phone": r["phone"]})
    out.sort(key=lambda r: (r["days_left"] is None, r["days_left"] or 0))
    return {"month": mon, "season": season[0] if season else "", "cover_days": cover_days, "rows": out[:150]}


def stock_plan_ai(u):
    need(u, "see_profit")
    plan = stock_plan()
    sysmsg = ("You advise a Pakistani hospital pharmacy on seasonal stocking. You get a JSON plan (sales speed, stock, "
              "suggested order) and the month. Briefly (max 8 lines, Roman Urdu) say which medicine groups usually rise in this "
              "season in Pakistan (heat/loo/monsoon infections, diarrhoea, flu etc.) and which suggested orders look too high or "
              "too low. Use only the numbers given; do not invent figures. This is decision support, not medical advice.")
    text = gemini_text(settings(), sysmsg, json.dumps({"month": plan["month"], "plan": plan["rows"][:60]}, separators=(",", ":")))
    audit(u["username"], "ai_stock_plan", "")
    return {"answer": text}


SCANS = {}  # username -> list of (ts, code); a phone logged in as the same user feeds that user's billing screen


def scan_push(u, code):
    code = (code or "").strip()[:64]
    if not code:
        raise ApiError(400, "Barcode khali hai")
    lst = SCANS.setdefault(u["username"], [])
    lst.append((time.time(), code))
    del lst[:-50]
    return {"ok": 1}


def scan_poll(u, since):
    lst = [(t, c) for t, c in SCANS.get(u["username"], []) if t > since and time.time() - t < 120]
    return {"now": time.time(), "codes": [c for t, c in lst]}


# ---- 5.9 hardware: barcode scanner (TCP / COM) ka inbox. Phone wala SCANS (scan_push / scan_poll) alag hai.
HW_INBOX = []        # [{id, ts, source, code}]: sirf akhri 200
HW_SEQ = [0]
HW_LOCK = threading.Lock()


def hw_inbox_add(source, code):
    """Scanner ka barcode inbox mein daalta hai. Naya id deta hai; khaali ya galat code par None."""
    code_ = hwlinks.clean_line(str(code or ""))
    if not code_:
        return None
    with HW_LOCK:
        HW_SEQ[0] += 1
        HW_INBOX.append({"id": HW_SEQ[0], "ts": now(), "source": str(source or "")[:10], "code": code_})
        del HW_INBOX[:-200]
        return HW_SEQ[0]


def scan_inbox_get(qs):
    after_ = int(num(qs.get("after", ["0"])[0], 0))
    with HW_LOCK:
        items_ = [dict(i_) for i_ in HW_INBOX if i_["id"] > after_][:100]
    return {"items": items_, "last": items_[-1]["id"] if items_ else after_}


LINKS = hwlinks.ScanLinks(push=hw_inbox_add)


def links_restart():
    """Settings ke scanner_* (TCP port, COM, baud) ke mutabiq scanner links chalu / dobara chalu. Server kabhi is se nahi rukta."""
    try:
        s_ = settings()
        LINKS.start(tcp_port=int(num(s_.get("scanner_tcp_port"), 0) or 0),
                    com_name=(s_.get("scanner_com") or "").strip(),
                    baud=int(num(s_.get("scanner_baud"), 9600) or 9600))
    except Exception:
        pass



# ---------------- crash cart: stock kept in emergency carts, with its own accounting ----------------
def crash_log(u, cart_id, med, change, kind, note=""):
    x("INSERT INTO crash_log(ts,user,cart_id,medicine,change,kind,note) VALUES(?,?,?,?,?,?,?)",
      (now(), u["username"], cart_id, med, change, kind, note))
    audit(u["username"], "crash_" + kind, "cart %s: %s %+g %s" % (cart_id, med, change, note))


def crash_overview():
    soon = (datetime.date.today() + datetime.timedelta(days=90)).strftime("%Y-%m-%d")
    out = []
    for c in q("SELECT * FROM crash_carts WHERE active=1 ORDER BY name"):
        items = q("SELECT i.*, m.name FROM crash_items i JOIN medicines m ON m.id=i.medicine_id "
                  "WHERE i.cart_id=? AND i.qty>0 ORDER BY m.name, i.expiry", (c["id"],))
        for i in items:
            i["expired"] = i["expiry"] < today()
            i["soon"] = (not i["expired"]) and i["expiry"] <= soon
        pars = q("SELECT p.medicine_id, p.par, m.name FROM crash_par p JOIN medicines m ON m.id=p.medicine_id WHERE p.cart_id=? ORDER BY m.name", (c["id"],))
        have = {}
        for i in items:
            if not i["expired"]:
                have[i["medicine_id"]] = have.get(i["medicine_id"], 0) + i["qty"]
        short = [{"medicine_id": p["medicine_id"], "name": p["name"], "par": p["par"], "have": have.get(p["medicine_id"], 0),
                  "missing": max(0, p["par"] - have.get(p["medicine_id"], 0))} for p in pars]
        c["items"] = items
        c["pars"] = short
        c["value"] = round(sum(i["qty"] * i["cost"] for i in items), 2)
        c["problems"] = sum(1 for p in short if p["missing"] > 0) + sum(1 for i in items if i["expired"] or i["soon"])
        out.append(c)
    return out


def crash_cart_save(u, d):
    name = (d.get("name") or "").strip()
    if not name:
        raise ApiError(400, "Crash cart ka naam likhein (jaise ICU, Emergency)")
    if d.get("id"):
        x("UPDATE crash_carts SET name=?,location=?,seal_no=? WHERE id=?", (name, d.get("location", ""), d.get("seal_no", ""), d["id"]))
        return {"id": d["id"]}
    return {"id": x("INSERT INTO crash_carts(name,location,seal_no) VALUES(?,?,?)", (name, d.get("location", ""), d.get("seal_no", "")))}


def crash_issue_result(cid, mid, moved, rid=""):
    have = q("SELECT COALESCE(SUM(qty),0) t FROM crash_items WHERE cart_id=? AND medicine_id=? AND expiry>=?", (cid, mid, today()), one=True)["t"]
    pr = q("SELECT par FROM crash_par WHERE cart_id=? AND medicine_id=?", (cid, mid), one=True)
    main = q("SELECT COALESCE(SUM(qty),0) t FROM batches WHERE medicine_id=? AND qty>0 AND expiry>=? AND COALESCE(quarantine,0)=0", (mid, today()), one=True)["t"]
    res = {"ok": True, "moved": moved, "cart_stock": have, "par": pr["par"] if pr else None,
           "below_par": bool(pr and have + 1e-9 < pr["par"]), "main_stock": main}
    if rid:
        x("INSERT OR REPLACE INTO hl_req(request_id,result,at) VALUES(?,?,?)", ("issue:" + rid, json.dumps(res), now()))
    return res


def crash_issue(u, d):
    """Move stock from the main store into a cart (earliest expiry first). Optionally set the cart's required quantity (par)."""
    cid, mid, qty = d.get("cart_id"), d.get("medicine_id"), num(d.get("qty"))
    rid = str(d.get("request_id") or "").strip()[:80]
    if rid:
        old = q("SELECT result FROM hl_req WHERE request_id=?", ("issue:" + rid,), one=True)
        if old:
            return dict(json.loads(old["result"]), duplicate=True)
    if d.get("qty") not in (None, "") and not _math.isfinite(qty):
        raise ApiError(400, "Quantity galat hai")
    if qty < 0:
        raise ApiError(400, "Quantity negative nahi ho sakti")
    if not q("SELECT id FROM crash_carts WHERE id=? AND active=1", (cid,), one=True):
        raise ApiError(404, "Crash cart nahi mila")
    med = q("SELECT * FROM medicines WHERE id=?", (mid,), one=True)
    if not med:
        raise ApiError(400, "Medicine chunein")
    if d.get("par") not in (None, ""):
        x("INSERT OR REPLACE INTO crash_par(cart_id,medicine_id,par) VALUES(?,?,?)", (cid, mid, num(d.get("par"))))
    if qty <= 0:
        return crash_issue_result(cid, mid, 0, rid)
    bs = q("SELECT * FROM batches WHERE medicine_id=? AND qty>0 AND expiry>=? AND COALESCE(quarantine,0)=0 ORDER BY expiry", (mid, today()))
    if sum(b["qty"] for b in bs) + 1e-9 < qty:
        raise ApiError(400, "%s ka main stock kam hai (maujood %g)" % (med["name"], sum(b["qty"] for b in bs)))
    left = qty
    for b in bs:
        if left <= 1e-9:
            break
        t = min(left, b["qty"])
        x("UPDATE batches SET qty=qty-? WHERE id=?", (t, b["id"]))
        ex = q("SELECT id FROM crash_items WHERE cart_id=? AND batch_id=?", (cid, b["id"]), one=True)
        if ex:
            x("UPDATE crash_items SET qty=qty+? WHERE id=?", (t, ex["id"]))
        else:
            x("INSERT INTO crash_items(cart_id,medicine_id,batch_id,batch_no,expiry,qty,cost) VALUES(?,?,?,?,?,?,?)",
              (cid, mid, b["id"], b["batch_no"], b["expiry"], t, b["cost"]))
        left -= t
    crash_log(u, cid, med["name"], qty, "issue", "main store se")
    return crash_issue_result(cid, mid, qty, rid)


def crash_item_op(u, d, kind):
    it = q("SELECT i.*, m.name FROM crash_items i JOIN medicines m ON m.id=i.medicine_id WHERE i.id=?", (d.get("item_id"),), one=True)
    if not it:
        raise ApiError(404, "Item nahi mila")
    qty = it["qty"] if kind == "writeoff" else num(d.get("qty"))
    if qty <= 0 or qty > it["qty"] + 1e-9:
        raise ApiError(400, "Quantity galat hai (cart mein %g hai)" % it["qty"])
    note = (d.get("note") or "").strip()
    x("UPDATE crash_items SET qty=qty-? WHERE id=?", (qty, it["id"]))
    if kind == "return":
        x("UPDATE batches SET qty=qty+? WHERE id=?", (qty, it["batch_id"]))
    crash_log(u, it["cart_id"], it["name"], -qty, kind, note)
    return {"ok": 1}


def crash_api(method, path, qs, body, u):
    need(u, "stock")
    if path == "/api/crash" and method == "GET":
        return crash_overview()
    if path == "/api/crash/log":
        return q("SELECT l.*, c.name cart FROM crash_log l LEFT JOIN crash_carts c ON c.id=l.cart_id ORDER BY l.id DESC LIMIT 200")
    guard()
    if path == "/api/crash/cart":
        return crash_cart_save(u, body)
    if path == "/api/crash/cart/delete":
        if q("SELECT 1 FROM crash_items WHERE cart_id=? AND qty>0", (body.get("id"),), one=True):
            raise ApiError(400, "Pehle cart ka saman wapas karein ya use/write-off karein")
        x("UPDATE crash_carts SET active=0 WHERE id=?", (body.get("id"),))
        return {"ok": 1}
    if path == "/api/crash/issue":
        return crash_issue(u, body)
    if path == "/api/crash/use":
        return crash_item_op(u, body, "use")
    if path == "/api/crash/return":
        return crash_item_op(u, body, "return")
    if path == "/api/crash/writeoff":
        return crash_item_op(u, body, "writeoff")
    raise ApiError(404, "Ye raasta maujood nahi")



# ---------------- FBR Digital Invoicing (POS) - the shop enters its own token/credentials in Settings ----------------
FBR_BASE = "https://gw.fbr.gov.pk/di_data/v1/di/"


def fbr_enabled(S=None):
    S = S or settings()
    return S.get("fbr_verify") == "1" and bool((S.get("fbr_token") or "").strip())


def fbr_payload(S, bid, only=None):
    """only = {bill_item_id: qty} -> sirf wapas hone wali dawaiyan (Debit Note ke liye)"""
    b = q("SELECT * FROM bills WHERE id=?", (bid,), one=True)
    items = q("SELECT * FROM bill_items WHERE bill_id=?", (bid,))
    if only is not None:
        items = [dict(i, qty=only[i["id"]]) for i in items if i["id"] in only]
    ntn = re.sub(r"\D", "", S.get("ntn") or "")
    rate_txt = (S.get("fbr_rate") or "Exempt").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*%$", rate_txt)
    pct = float(m.group(1)) if m else 0.0
    gross = sum(i["qty"] * i["price"] for i in items) or 1.0
    disc_total = b["discount_amt"] or 0.0
    out_items = []
    for i in items:
        line = i["qty"] * i["price"]
        disc = round(disc_total * line / gross, 2)
        net = round(line - disc, 2)
        ip_ = i.get("tax_pct")      # 5.9: dawai ka apna tax % (None = Settings ka FBR rate); 0 = Exempt
        p_, r_txt = (pct, rate_txt) if ip_ is None else (float(ip_), ("Exempt" if float(ip_) == 0 else "%g%%" % float(ip_)))
        tax = round(net * p_ / 100.0, 2)
        out_items.append({
            "hsCode": S.get("fbr_hs_code") or "3004.9099", "productDescription": i["name"], "rate": r_txt,
            "uoM": S.get("fbr_uom") or "Numbers, pieces, units", "quantity": round(i["qty"], 4),
            "totalValues": round(net + tax, 2), "valueSalesExcludingST": net, "fixedNotifiedValueOrRetailPrice": 0.0,
            "salesTaxApplicable": tax, "salesTaxWithheldAtSource": 0.0, "extraTax": 0.0, "furtherTax": 0.0,
            "sroScheduleNo": "", "fedPayable": 0.0, "discount": disc, "saleType": S.get("fbr_sale_type") or "Goods at standard rate (default)",
            "sroItemSerialNo": ""})
    prov = S.get("fbr_province") or "Punjab"
    body = {"invoiceType": "Sale Invoice", "invoiceDate": b["ts"][:10], "sellerNTNCNIC": ntn,
            "sellerBusinessName": S.get("hospital_name") or "", "sellerProvince": prov, "sellerAddress": S.get("address") or "-",
            "buyerNTNCNIC": "", "buyerBusinessName": (b["patient"] or S.get("fbr_buyer_name") or "Walk-in Customer"),
            "buyerProvince": prov, "buyerAddress": S.get("address") or "-", "buyerRegistrationType": "Unregistered",
            "invoiceRefNo": "", "items": out_items}
    if (S.get("fbr_env") or "sandbox") == "sandbox":
        body["scenarioId"] = S.get("fbr_scenario") or "SN006"
    return body


def fbr_call(S, payload, validate=False):
    """POST to FBR. Returns (ok, invoice_no, dated, error_text). ok: True = accepted; False = rejected (retry only by owner);
    None = request FBR tak nahi gayi (dobara bhejna mehfooz); "check" = shayad FBR le chuka ho (khud dobara NAHI bhejte). Never raises."""
    sb = (S.get("fbr_env") or "sandbox") == "sandbox"
    base = os.environ.get("MEDSTORE_FBR_BASE") or FBR_BASE
    url = base + ("validateinvoicedata" if validate else "postinvoicedata") + ("_sb" if sb and not os.environ.get("MEDSTORE_FBR_BASE") else "")
    if cut_off_for(url):
        return None, "", "", "Internet band hai: FBR ko abhi nahi bheja ja sakta (bill pending rahega)"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + (S.get("fbr_token") or "").strip()})
    try:
        with unlocked():
            with urllib.request.urlopen(req, timeout=30) as r:
                resp = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "", "", "FBR ne token qabool nahi kiya (401). Token ya sandbox/production check karein"
        if e.code in (502, 503):      # gateway / server band: invoice FBR tak nahi pahunchi, dobara bhejna mehfooz hai
            return None, "", "", "FBR server abhi busy/down hai (%s). Bill pending rahega, baad mein khud bhejega" % e.code
        if e.code in (500, 504):      # shayad FBR ne invoice le li ho: khud dobara nahi bhejte
            return "check", "", "", "FBR ka jawab nahi aaya (%s). FBR portal par check karein" % e.code
        detail = ""
        try:   # FBR 400 jawab mein wajah likhta hai: wo dikhayein
            j = json.loads(e.read().decode() or "{}")
            vr0 = j.get("validationResponse") or {}
            detail = "; ".join(x for x in [vr0.get("errorCode"), vr0.get("error") or j.get("message")] if x)
        except Exception:
            pass
        return False, "", "", ("FBR ne invoice reject ki (%s): %s" % (e.code, detail)) if detail else "FBR server error %s" % e.code
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", None)
        if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):   # request FBR tak pahunchi hi nahi
            return None, "", "", "Internet ya FBR tak rabta nahi hua"
        return "check", "", "", "FBR ko bheja gaya par jawab nahi aaya (%s). FBR portal par check karein" % (reason or "timeout")
    except OSError:
        return "check", "", "", "FBR ko bheja gaya par jawab nahi aaya. FBR portal par check karein"
    except ValueError:
        return "check", "", "", "FBR ka jawab samajh nahi aaya (invoice shayad ban chuki ho). FBR portal par check karein"
    vr = resp.get("validationResponse") or {}
    if vr.get("statusCode") == "00":
        return True, resp.get("invoiceNumber", ""), resp.get("dated", ""), ""
    msg = "; ".join(x for x in [vr.get("errorCode"), vr.get("error")] if x)
    for st in (vr.get("invoiceStatuses") or []):
        if st.get("error"):
            msg += " | item %s: %s %s" % (st.get("itemSNo"), st.get("errorCode", ""), st.get("error"))
    return False, "", "", msg or "FBR ne invoice reject kar di"


def pos_assign(bid):
    """Invoice number on every bill, given at billing time (works fully offline): INV-YYYYMMDD-0001, restarts every day. Not an FBR number."""
    if q("SELECT 1 FROM pos_log WHERE bill_id=?", (bid,), one=True):
        return
    b = q("SELECT ts FROM bills WHERE id=?", (bid,), one=True)
    d = (b["ts"][:10] if b and b["ts"] else today()).replace("-", "")
    n = q("SELECT COUNT(*) c FROM pos_log WHERE dated=?", (d,), one=True)["c"] + 1
    x("INSERT INTO pos_log(bill_id,pos_no,dated) VALUES(?,?,?)", (bid, "INV-%s-%04d" % (d, n), d))


def fbr_enqueue(bid):
    pos_assign(bid)
    S = settings()
    if not fbr_enabled(S):
        return
    x("INSERT OR IGNORE INTO fbr_log(bill_id,status,tries) VALUES(?, 'pending', 0)", (bid,))
    threading.Thread(target=fbr_submit, args=(bid,), daemon=True).start()


def fbr_submit(bid):
    """Ek bill ek hi baar bheja jata hai. Row pehle 'sending' hoti hai, is liye loop, sync aur retry aik saath nahi bhej sakte.
    Jawab ambiguous ho (timeout, kat jana, ajeeb jawab) to status 'check': khud dobara nahi bhejte, kyun ke FBR shayad invoice le chuka ho.
    Offline ho to 'pending' rehta hai aur baad mein khud bheja jata hai; billing kabhi FBR ka intezar nahi karti."""
    try:
        with LOCK:
            S = settings()
            if not fbr_enabled(S):
                return
            cur = CONN.execute("UPDATE fbr_log SET status='sending', last=? WHERE bill_id=? AND status IN ('pending','failed')", (now(), bid))
            CONN.commit()
            if cur.rowcount != 1:
                return                  # kisi aur thread ne claim kar liya, ya ye bill pehle bhej diya / check mein hai
            try:
                payload = fbr_payload(S, bid)
            except Exception as e:
                x("UPDATE fbr_log SET status='failed', error=?, last=? WHERE bill_id=?", (str(e)[:200], now(), bid))
                return
        ok, inv, dated, err = fbr_call(S, payload)
        with LOCK:
            if ok is True:
                x("UPDATE fbr_log SET status='done',invoice_no=?,dated=?,error='',tries=tries+1,last=? WHERE bill_id=?", (inv, dated, now(), bid))
            elif ok is None:
                x("UPDATE fbr_log SET status='pending',error=?,tries=tries+1,last=? WHERE bill_id=?", (err, now(), bid))
            elif ok == "check":
                x("UPDATE fbr_log SET status='check',error=?,tries=tries+1,last=? WHERE bill_id=?", (err, now(), bid))
            else:
                x("UPDATE fbr_log SET status='failed',error=?,tries=tries+1,last=? WHERE bill_id=?", (err, now(), bid))
    except Exception as e:
        print("FBR submit:", e)
        with LOCK:
            x("UPDATE fbr_log SET status='check', error=? WHERE bill_id=? AND status='sending'", ("Masla: " + str(e)[:150], bid))


def franchise_tag(u, bid):
    f = q("SELECT franchise_id FROM user_franchise WHERE user_id=?", (u["id"],), one=True)
    if f and settings().get("franchise_enabled") == "1":
        x("INSERT OR REPLACE INTO bill_franchise(bill_id,franchise_id) VALUES(?,?)", (bid, f["franchise_id"]))


def franchise_api(method, path, qs, body, u):
    """Franchise management - hidden/blocked unless the admin has switched franchise features on in Settings."""
    need_admin(u)
    if settings().get("franchise_enabled") != "1":
        raise ApiError(403, "Franchise features band hain. Settings mein admin on karein")
    if path == "/api/franchise" and method == "GET":
        return {"franchises": q("SELECT * FROM franchises WHERE active=1 ORDER BY name"),
                "users": q("SELECT u.id, u.username, u.name, uf.franchise_id FROM users u LEFT JOIN user_franchise uf ON uf.user_id=u.id WHERE u.active=1 ORDER BY u.username")}
    guard()
    if path == "/api/franchise" and method == "POST":
        name = (body.get("name") or "").strip()
        if not name:
            raise ApiError(400, "Franchise ka naam likhein")
        vals = (name, (body.get("code") or "").strip(), body.get("owner", ""), body.get("phone", ""), max(0.0, min(100.0, num(body.get("royalty_pct")))))
        if body.get("id"):
            x("UPDATE franchises SET name=?,code=?,owner=?,phone=?,royalty_pct=? WHERE id=?", vals + (body["id"],))
            return {"id": body["id"]}
        return {"id": x("INSERT INTO franchises(name,code,owner,phone,royalty_pct) VALUES(?,?,?,?,?)", vals)}
    if path == "/api/franchise/delete":
        x("UPDATE franchises SET active=0 WHERE id=?", (body.get("id"),))
        x("DELETE FROM user_franchise WHERE franchise_id=?", (body.get("id"),))
        return {"ok": 1}
    if path == "/api/franchise/assign":
        if body.get("franchise_id"):
            x("INSERT OR REPLACE INTO user_franchise(user_id,franchise_id) VALUES(?,?)", (body.get("user_id"), body.get("franchise_id")))
        else:
            x("DELETE FROM user_franchise WHERE user_id=?", (body.get("user_id"),))
        return {"ok": 1}
    raise ApiError(404, "Ye raasta maujood nahi")


def franchise_report(qs):
    f = qs.get("from", [today()])[0]
    t = qs.get("to", [today()])[0]
    return q("SELECT fr.id, fr.name, fr.code, fr.royalty_pct, COUNT(b.id) bills, COALESCE(SUM(b.total),0) sales, "
             "ROUND(COALESCE(SUM(b.total),0)*fr.royalty_pct/100.0,2) royalty FROM franchises fr "
             "LEFT JOIN bill_franchise bf ON bf.franchise_id=fr.id LEFT JOIN bills b ON b.id=bf.bill_id "
             "AND b.status NOT IN ('CANCELLED','TEST') AND date(b.ts) BETWEEN ? AND ? WHERE fr.active=1 GROUP BY fr.id ORDER BY sales DESC", (f, t))


def fbr_debit_enqueue(bid):
    """A cancelled bill that FBR already accepted needs a Debit Note referring to the original invoice number."""
    S = settings()
    f = q("SELECT * FROM fbr_log WHERE bill_id=? AND status='done'", (bid,), one=True)
    if not f or not fbr_enabled(S):
        return
    x("INSERT OR IGNORE INTO fbr_debit(bill_id,status,tries) VALUES(?, 'pending', 0)", (bid,))
    threading.Thread(target=fbr_debit_submit, args=(bid,), daemon=True).start()


def fbr_ret_submit(rid):
    """Wapas hone wali dawaiyon ka Debit Note (asli FBR invoice number ke saath). Claim aur 'check' wahi jo fbr_submit mein hai."""
    try:
        with LOCK:
            S = settings()
            if not fbr_enabled(S):
                return
            row = q("SELECT * FROM fbr_ret WHERE id=?", (rid,), one=True)
            if not row or row["status"] == "done":
                return
            orig = q("SELECT invoice_no FROM fbr_log WHERE bill_id=? AND status='done'", (row["bill_id"],), one=True)
            if not orig:
                return
            cur = CONN.execute("UPDATE fbr_ret SET status='sending', last=? WHERE id=? AND status IN ('pending','failed')", (now(), rid))
            CONN.commit()
            if cur.rowcount != 1:
                return
            try:
                only = {int(k): float(v) for k, v in json.loads(row["items"]).items()}
                payload = fbr_payload(S, row["bill_id"], only)
            except Exception as e:
                x("UPDATE fbr_ret SET status='failed', error=?, last=? WHERE id=?", (str(e)[:200], now(), rid))
                return
            payload["invoiceType"] = "Debit Note"
            payload["invoiceRefNo"] = orig["invoice_no"]
        ok, inv, _, err = fbr_call(S, payload)
        with LOCK:
            if ok is True:
                x("UPDATE fbr_ret SET status='done',invoice_no=?,error='',tries=tries+1,last=? WHERE id=?", (inv, now(), rid))
            else:
                st_ = "pending" if ok is None else ("check" if ok == "check" else "failed")
                x("UPDATE fbr_ret SET status=?,error=?,tries=tries+1,last=? WHERE id=?", (st_, err, now(), rid))
    except Exception as e:
        print("FBR return:", e)
        with LOCK:
            x("UPDATE fbr_ret SET status='check', error=? WHERE id=? AND status='sending'", ("Masla: " + str(e)[:150], rid))


def fbr_debit_submit(bid):
    """Cancelled bill ka Debit Note. Wahi asool jo fbr_submit mein hai: pehle claim, ambiguous jawab par 'check'."""
    try:
        with LOCK:
            S = settings()
            if not fbr_enabled(S):
                return
            row = q("SELECT * FROM fbr_debit WHERE bill_id=?", (bid,), one=True)
            orig = q("SELECT invoice_no FROM fbr_log WHERE bill_id=?", (bid,), one=True)
            if not row or row["status"] == "done" or not orig:
                return
            cur = CONN.execute("UPDATE fbr_debit SET status='sending', last=? WHERE bill_id=? AND status IN ('pending','failed')", (now(), bid))
            CONN.commit()
            if cur.rowcount != 1:
                return
            try:
                payload = fbr_payload(S, bid)
            except Exception as e:
                x("UPDATE fbr_debit SET status='failed', error=?, last=? WHERE bill_id=?", (str(e)[:200], now(), bid))
                return
            payload["invoiceType"] = "Debit Note"
            payload["invoiceRefNo"] = orig["invoice_no"]
        ok, inv, _, err = fbr_call(S, payload)
        with LOCK:
            if ok is True:
                x("UPDATE fbr_debit SET status='done',invoice_no=?,error='',tries=tries+1,last=? WHERE bill_id=?", (inv, now(), bid))
            else:
                st_ = "pending" if ok is None else ("check" if ok == "check" else "failed")
                x("UPDATE fbr_debit SET status=?,error=?,tries=tries+1,last=? WHERE bill_id=?", (st_, err, now(), bid))
    except Exception as e:
        print("FBR debit:", e)
        with LOCK:
            x("UPDATE fbr_debit SET status='check', error=? WHERE bill_id=? AND status='sending'", ("Masla: " + str(e)[:150], bid))


def fbr_recover_start():
    """Server band hone se pehle jo bill 'sending' thi: FBR ka jawab pata nahi, is liye 'check' karein (khud dobara nahi bhejte)."""
    for tb in ("fbr_log", "fbr_debit", "fbr_ret"):
        x("UPDATE %s SET status='check', error='Pichli baar bhejte waqt band hua. FBR portal par check karein' WHERE status='sending'" % tb)


def fbr_loop():
    time.sleep(90)
    while True:
        try:
            with LOCK:
                ids = [r["bill_id"] for r in q("SELECT bill_id FROM fbr_log WHERE status='pending' ORDER BY bill_id LIMIT 30")]
            for i in ids:
                fbr_submit(i)
            with LOCK:
                dids = [r["bill_id"] for r in q("SELECT bill_id FROM fbr_debit WHERE status='pending' LIMIT 30")]
            for i in dids:
                fbr_debit_submit(i)
            with LOCK:
                rids = [r["id"] for r in q("SELECT id FROM fbr_ret WHERE status='pending' LIMIT 30")]
            for i in rids:
                fbr_ret_submit(i)
        except Exception as e:
            print("FBR loop:", e)
        time.sleep(120)


def fbr_staff(u, qs):
    """5.9: staff ki tankhwah / advance adaigiyan FBR evidence ke liye (permission: reports, jo FBR status par hai).
    CNIC sirf aakhri 4 digit; poora CNIC aur poora account is list mein kabhi nahi."""
    need(u, "reports")
    f_, t_ = _staff_range(qs)
    rows = []
    for p_ in q("SELECT p.id AS pay_id, COALESCE(p.inv_no,'') AS inv_no, p.day, p.month, COALESCE(p.kind,'SALARY') AS kind, "
                "COALESCE(p.method,'') AS method, COALESCE(p.acct_no,'') AS acct_no, p.amount, p.staff_id, "
                "COALESCE(s.name,'') AS staff_name, COALESCE(s.cnic,'') AS cnic FROM staff_pay p "
                "LEFT JOIN staff s ON s.id=p.staff_id WHERE p.day BETWEEN ? AND ? ORDER BY p.day, p.id", (f_, t_)):
        rows.append({"inv_no": p_["inv_no"], "day": p_["day"], "staff_id": p_["staff_id"], "staff_name": p_["staff_name"],
                     "kind": p_["kind"], "month": p_["month"], "amount": round(p_["amount"] or 0, 2), "method": p_["method"],
                     "acct_masked": staff_acct_mask(p_["acct_no"]), "cnic_masked": staff_cnic_mask(p_["cnic"]),
                     "evidence_url": "/print/staff_invoice?pay=%d" % p_["pay_id"]})
    return {"from": f_, "to": t_, "rows": rows, "total": round(sum(r_["amount"] for r_ in rows), 2)}


def fbr_status(u):
    need(u, "reports")
    S = settings()
    c = q("SELECT status, COUNT(*) n FROM fbr_log GROUP BY status")
    recent = q("SELECT l.bill_id, b.bill_no, b.total, l.status, l.invoice_no, l.error, l.tries, l.last FROM fbr_log l "
               "JOIN bills b ON b.id=l.bill_id WHERE l.status!='done' ORDER BY l.bill_id DESC LIMIT 50")
    return {"enabled": fbr_enabled(S), "env": S.get("fbr_env"), "pending": sum(1 for _ in q("SELECT 1 FROM fbr_log WHERE status='pending'")), "counts": {r["status"]: r["n"] for r in c}, "open": recent}


def fbr_test(u):
    need(u, "settings")
    S = settings()
    if not (S.get("fbr_token") or "").strip():
        raise ApiError(400, "Pehle FBR token Settings mein daalein")
    if not re.sub(r"\D", "", S.get("ntn") or ""):
        raise ApiError(400, "Pehle apna NTN Settings mein daalein")
    it = {"hsCode": S.get("fbr_hs_code"), "productDescription": "Test item", "rate": S.get("fbr_rate"), "uoM": S.get("fbr_uom"),
          "quantity": 1, "totalValues": 100.0, "valueSalesExcludingST": 100.0, "fixedNotifiedValueOrRetailPrice": 0.0,
          "salesTaxApplicable": 0.0, "salesTaxWithheldAtSource": 0.0, "extraTax": 0.0, "furtherTax": 0.0, "sroScheduleNo": "",
          "fedPayable": 0.0, "discount": 0.0, "saleType": S.get("fbr_sale_type"), "sroItemSerialNo": ""}
    prov = S.get("fbr_province") or "Punjab"
    pl = {"invoiceType": "Sale Invoice", "invoiceDate": today(), "sellerNTNCNIC": re.sub(r"\D", "", S.get("ntn")),
          "sellerBusinessName": S.get("hospital_name"), "sellerProvince": prov, "sellerAddress": S.get("address") or "-",
          "buyerNTNCNIC": "", "buyerBusinessName": "Test", "buyerProvince": prov, "buyerAddress": S.get("address") or "-",
          "buyerRegistrationType": "Unregistered", "invoiceRefNo": "", "items": [it]}
    if (S.get("fbr_env") or "sandbox") == "sandbox":
        pl["scenarioId"] = S.get("fbr_scenario") or "SN006"
    ok, _, _, err = fbr_call(S, pl, validate=True)
    return {"ok": bool(ok), "message": "FBR se rabta theek hai, token chal gaya" if ok else (err or "Test fail")}



# ---------------- Google sign-in (Drive auto backup). The owner puts a Desktop OAuth client in vendor_info.json ----------------
G_SCOPE = "openid email https://www.googleapis.com/auth/drive.file"   # gmail.send hata diya: sensitive scope par Google ki verification mangti hai (email ab SMTP se)
G_PENDING = {}   # state -> (code_verifier, created, kind)
G_LOGIN = {}     # one-time ticket -> (user_id, created)
G_TOKEN = {"at": "", "exp": 0}


def g_cfg():
    ea, eb = (os.environ.get("MEDSTORE_GOOGLE_ID") or "").strip(), (os.environ.get("MEDSTORE_GOOGLE_SECRET") or "").strip()
    if ea and eb:
        return ea, eb
    try:
        st = settings()
        a, b = (st.get("google_client_id") or "").strip(), (st.get("google_client_secret") or "").strip()
        if a and b:
            return a, b
    except Exception:
        pass
    try:
        v = json.load(open(os.path.join(BASE, "vendor_info.json"), encoding="utf-8"))
    except (OSError, ValueError):
        v = {}
    return (v.get("google_client_id") or "").strip(), (v.get("google_client_secret") or "").strip()


def g_url(kind):
    t = os.environ.get("MEDSTORE_GOOGLE_TEST")   # tests only: base of a local fake Google
    if t and t.startswith("http://127.0.0.1"):
        return {"auth": t + "/auth", "token": t + "/token", "api": t, "revoke": t + "/revoke"}[kind]
    return {"auth": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
            "api": "https://www.googleapis.com", "revoke": "https://oauth2.googleapis.com/revoke"}[kind]


def g_post_form(url, data):
    net_guard(url)
    req = urllib.request.Request(url, data=urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with unlocked():
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")


def g_relay_ok():
    """Secret is PC par nahi: Oracle gateway ke zariye token call hogi (pc_link.txt + Oracle link zaroori)."""
    return bool(_link_code()) and bool(_oracle_url())


def g_token_form(form):
    """Google token call. Agar is PC par secret hai to seedha; warna Oracle gateway ke zariye (secret wahan hai)."""
    cid, sec = g_cfg()
    if sec:
        return g_post_form(g_url("token"), dict(form, client_id=cid, client_secret=sec))
    base, tok = _oracle_url(), _link_code()
    if not (base and tok):
        raise ApiError(400, "Google ke liye Oracle se PC link karein (Settings > Online link), ya Settings mein apna Client Secret bharein")
    net_guard(base)
    body = json.dumps({"token": tok, "form": form}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/gw/oauth/token", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with unlocked():
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError:
        raise                       # Oracle / Google ka jawab (invalid_grant wagaira): caller khud samajhta hai
    except (urllib.error.URLError, OSError):
        raise ApiError(502, ORACLE_DOWN_MSG)     # Oracle tak pahunch nahi: saaf wajah


def g_redirect():
    """Google ko wapas kahan bhejna hai. Browser is PC par hota hai, is liye 127.0.0.1 (secret PC par ho ya Oracle relay se).
    Sirf software kisi https domain par chal raha ho (Cloudflare tunnel / apna server) to MEDSTORE_PUBLIC_URL wahi likhein."""
    try:
        cfg_pub = settings().get("public_url") or ""
    except Exception:
        cfg_pub = ""
    pub = (os.environ.get("MEDSTORE_PUBLIC_URL") or cfg_pub or "").strip().rstrip("/")
    if pub.startswith("https://"):
        return pub + "/oauth/google"
    return "http://127.0.0.1:%d/oauth/google" % PORT


def g_start(u):
    need_admin(u)
    cid, sec = g_cfg()
    if not cid:
        raise ApiError(400, "Software dene wale ne abhi Google ka setup nahi kiya (vendor_info.json mein google_client_id)")
    if not (sec or g_relay_ok()):
        raise ApiError(400, "Google se jorne ke liye Settings mein Google 'Client Secret' ek dafa paste karein (software dene wale se milta hai). Ya Online link karein. Phir dobara 'Google se jorein' dabayein.")
    if not sec and oracle_up() is False:
        raise ApiError(502, ORACLE_DOWN_MSG)    # Oracle band: Google par bhejne se pehle hi bata dein
    ver = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(16)
    now_ = time.time()
    for k in [k for k, v in G_PENDING.items() if now_ - v[1] > 900]:
        G_PENDING.pop(k, None)
    G_PENDING[state] = (ver, now_, "backup")
    chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).decode().rstrip("=")
    return {"url": g_url("auth") + "?" + urlencode({
        "client_id": cid, "redirect_uri": g_redirect(), "response_type": "code", "scope": G_SCOPE, "state": state,
        "code_challenge": chal, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"})}


def g_login_start():
    """Public: 'Sign in with Google' for users whose account email matches their Google email."""
    cid, sec = g_cfg()
    if not cid or not (sec or g_relay_ok()):
        raise ApiError(400, "Google login abhi set nahi hai (software dene wale se rabta karein)")
    if not sec and oracle_up() is False:
        raise ApiError(502, LOGIN_ORACLE_DOWN_MSG)
    ver = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(16)
    now_ = time.time()
    for k in [k for k, v in G_PENDING.items() if now_ - v[1] > 900]:
        G_PENDING.pop(k, None)
    G_PENDING[state] = (ver, now_, "login")
    chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).decode().rstrip("=")
    return {"url": g_url("auth") + "?" + urlencode({
        "client_id": cid, "redirect_uri": g_redirect(), "response_type": "code", "scope": "openid email", "state": state,
        "code_challenge": chal, "code_challenge_method": "S256", "prompt": "select_account"})}


def g_login_callback(code, pend):
    cid, sec = g_cfg()
    try:
        tok = g_token_form({"code": code, "redirect_uri": g_redirect(), "grant_type": "authorization_code", "code_verifier": pend[0]})
        idt = tok.get("id_token", "").split(".")[1]
        info = json.loads(base64.urlsafe_b64decode(idt + "=" * (-len(idt) % 4)).decode())
    except Exception:
        return "Google login nakam raha. Dobara koshish karein."
    email = (info.get("email") or "").strip().lower()
    if not email or info.get("email_verified") not in (True, "true"):
        return "Is Google account ki email verify nahi hai."
    r = q("SELECT * FROM users WHERE lower(email)=? AND active=1", (email,), one=True)
    if not r:
        return "Is Google email (%s) ka koi user software mein nahi. Pehle software ke account mein ye email likhwayein (Users ya Password badlein mein)." % email
    t = secrets.token_urlsafe(24)
    G_LOGIN[t] = (r["id"], time.time())
    audit(r["username"], "google_login_ok", email)
    return "REDIR:/?gl=" + t


def g_login_finish(ticket):
    now_ = time.time()
    for k in [k for k, v in G_LOGIN.items() if now_ - v[1] > 120]:
        G_LOGIN.pop(k, None)
    ent = G_LOGIN.pop(str(ticket or ""), None)
    if not ent:
        raise ApiError(401, "Google login ka link purana ho gaya, dobara koshish karein")
    r = q("SELECT * FROM users WHERE id=? AND active=1", (ent[0],), one=True)
    if not r:
        raise ApiError(401, "User maujood nahi")
    check_device(r)
    tok = secrets.token_hex(24)
    sess_add(tok, r["id"])
    audit(r["username"], "login", "google")
    return {"token": tok, "user": public_user(r)}


GOOGLE_TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"   # Google khud ID token ki jaanch karta hai (signature, muddat, client ID)


def g_gis_client_id():
    """5.9.1: localhost par Google login ka Web client ID. Settings > Google account mein (khali = software ka default)."""
    try:
        v = (settings().get("google_gis_client_id") or "").strip()
    except Exception:
        v = ""
    return v or g_cfg()[0]


def gis_origins():
    """Google login button in origins par dikhta hai: is PC ka localhost, aur Settings ka https link (Bahar ka link / public domain).
    Google sirf https ya localhost qabool karta hai, is liye http wale IP link shamil nahi."""
    out = ["http://localhost:%d" % PORT]
    try:
        vals = [settings().get("remote_link") or "", settings().get("public_url") or ""]
    except Exception:
        vals = []
    vals.append(os.environ.get("MEDSTORE_PUBLIC_URL") or "")
    for v in vals:
        v = v.strip()
        if v.startswith("https://") and urlparse(v).netloc:
            o = "https://" + urlparse(v).netloc
            if o not in out:
                out.append(o)
    return out


def g_login_gis(credential):
    """5.9.1: Google login is PC ke apne browser (http://localhost:PORT) par. Client secret ya Oracle link nahi chahiye:
    Google Identity Services page ko ID token deta hai; server Google se uski jaanch karwata hai, phir email user se milati hai."""
    cid = g_gis_client_id()
    if not cid:
        raise ApiError(400, "Google login abhi set nahi hai (software dene wale se rabta karein)")
    cred = str(credential or "").strip()
    if not cred or len(cred) > 8000 or cred.count(".") != 2:
        raise ApiError(400, "Google ka token nahi mila. Dobara 'Google se login' dabayein.")
    net_guard(GOOGLE_TOKENINFO)    # internet cutoff ON ho to yahin ruk jata hai
    url = (os.environ.get("MEDSTORE_TOKENINFO_BASE") or GOOGLE_TOKENINFO) + "?" + urlencode({"id_token": cred})
    try:
        with unlocked():
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=20) as r:
                info = json.loads(r.read().decode() or "{}")
    except Exception:
        raise ApiError(401, "Google ne ye login qabool nahi kiya. Internet dekhein, phir dobara koshish karein.")
    if not isinstance(info, dict) or info.get("aud") != cid or info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ApiError(401, "Ye Google login is software ke liye nahi hai (Client ID mismatch)")
    try:
        exp = int(info.get("exp") or 0)
    except (TypeError, ValueError):
        exp = 0
    if exp < time.time():
        raise ApiError(401, "Google login ka token purana ho gaya, dobara 'Google se login' dabayein")
    email = str(info.get("email") or "").strip().lower()
    if not email or str(info.get("email_verified")).lower() != "true":
        raise ApiError(401, "Is Google account ki email verify nahi hai")
    r = q("SELECT * FROM users WHERE lower(email)=? AND active=1", (email,), one=True)
    if not r:
        raise ApiError(403, "Is Google email (%s) ka koi user software mein nahi. Pehle software ke account mein ye email likhwayein (Users ya Password badlein mein)." % email)
    check_device(r)
    tok = secrets.token_hex(24)
    sess_add(tok, r["id"])
    audit(r["username"], "login", "google_local")
    return {"token": tok, "user": public_user(r)}


def g_callback(qs):
    """Browser lands here after the Google consent screen (only works in a browser on the main PC)."""
    state = (qs.get("state") or [""])[0]
    code = (qs.get("code") or [""])[0]
    pend = G_PENDING.pop(state, None)
    if not pend or not code:
        return "Google se jurna nakam raha (link purana ya galat). Software mein dobara 'Google se jorein' dabayein."
    if len(pend) > 2 and pend[2] == "login":
        return g_login_callback(code, pend)
    if len(pend) > 2 and pend[2] == "sync":
        return g_sync_callback(code, pend)
    cid, sec = g_cfg()
    try:
        tok = g_token_form({"code": code, "redirect_uri": g_redirect(), "grant_type": "authorization_code", "code_verifier": pend[0]})
    except ApiError as e:
        return e.msg                # Oracle band / link nahi: asli wajah dikhayein
    except Exception:
        return "Google ne code qabool nahi kiya. Dobara koshish karein."
    rt = tok.get("refresh_token")
    if not rt:
        return "Google ne refresh token nahi diya. Google account ki 'Third-party access' mein se is app ko hata kar dobara koshish karein."
    email = ""
    try:
        idt = tok.get("id_token", "").split(".")[1]
        email = json.loads(base64.urlsafe_b64decode(idt + "=" * (-len(idt) % 4)).decode()).get("email", "")
    except Exception:
        pass
    with LOCK:
        _put_raw("g:refresh", rt)
        _put_raw("g:email", email)
        _put_raw("g:folder", "")
        G_TOKEN.update(at=tok.get("access_token", ""), exp=time.time() + int(tok.get("expires_in", 0)) - 60)
        audit("google", "google_connect", email)
        try:
            drive_folder()  # login ke foran baad folder ban jaye (pehle sirf backup chalne par banta tha)
        except Exception as e:
            _log_live_error("drive folder: " + str(e)[:300])
    threading.Thread(target=drive_backup, daemon=True).start()
    return "Google account (%s) jur gaya. Backup Drive par jaana shuru ho gaya. Ye tab band kar dein." % (email or "")


def _google_err(e):
    """Google ka error code (invalid_grant, invalid_client...) jawab ke body se; nahi mila to ''."""
    try:
        return str((json.loads(e.read().decode() or "{}") or {}).get("error") or "")
    except Exception:
        return ""


def _drive_forget():
    """Google ki ijazat wapas li gayi: token hata do, taake UI mein 'Google se jorein' dikhe aur auto backup ruk jaye."""
    with LOCK:
        for k in ("g:refresh", "g:folder", "g:last_day"):
            x("DELETE FROM settings WHERE k=?", (k,))
        _put_raw("g:err", "Google ne ijazat wapas le li hai. Settings mein dobara 'Google se jorein' dabayein")
    G_TOKEN.update(at="", exp=0)


def g_access():
    rt = _get_raw("g:refresh")
    if not rt:
        raise ApiError(400, "Pehle Settings mein Google se jorein")
    if G_TOKEN["at"] and time.time() < G_TOKEN["exp"]:
        return G_TOKEN["at"]
    cid, sec = g_cfg()
    try:
        tok = g_token_form({"refresh_token": rt, "grant_type": "refresh_token"})
    except urllib.error.HTTPError as e:
        why = _google_err(e)
        if why == "invalid_grant":          # ijazat wapas li gayi (ya Google ki 7 din wali limit): dobara jorna parega
            _drive_forget()
            raise ApiError(400, "Google ne ijazat wapas le li hai. Settings mein dobara 'Google se jorein' dabayein")
        if why == "invalid_client":         # app ki setting galat: store ka token nahi hatana
            raise ApiError(502, "Google app ki setting mein masla hai (software dene wale se rabta karein)")
        raise ApiError(502, "Google se rabta nahi hua")
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Internet nahi hai")
    G_TOKEN.update(at=tok["access_token"], exp=time.time() + int(tok.get("expires_in", 3000)) - 60)
    return G_TOKEN["at"]


def g_api(method, path, data=None, raw=None, ctype=None, token=None):
    url = g_url("api") + path
    net_guard(url)
    hdr = {"Authorization": "Bearer " + (token or g_access())}
    body = raw
    if data is not None:
        body = json.dumps(data).encode()
        hdr["Content-Type"] = "application/json"
    if ctype:
        hdr["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, method=method, headers=hdr)
    with unlocked():
        with urllib.request.urlopen(req, timeout=120) as r:
            b = r.read()
    return b


def drive_folder():
    fid = _get_raw("g:folder")
    if fid:
        return fid
    name = "medstore backup"  # sab ko ek hi naam se milega; Drive mein seedha dhoondh sakte hain
    r = json.loads(g_api("GET", "/drive/v3/files?" + urlencode({"q": "name='%s' and mimeType='application/vnd.google-apps.folder' and trashed=false" % name.replace("'", ""),
                                                                "fields": "files(id)"})))
    if r.get("files"):
        fid = r["files"][0]["id"]
    else:
        fid = json.loads(g_api("POST", "/drive/v3/files", data={"name": name, "mimeType": "application/vnd.google-apps.folder"}))["id"]
    _put_raw("g:folder", fid)
    return fid


def drive_backup(force=False):
    """Upload today's database copy (gzip) to the signed-in Google Drive, keep the newest 30."""
    try:
        with LOCK:
            if not _get_raw("g:refresh"):
                return
            if not force and (settings().get("drive_backup") == "0" or _get_raw("g:last_day") == today()):
                return
            tmp = os.path.join(DATA, "_drive_tmp_%s.db" % secrets.token_hex(4))   # har upload ki alag file (do upload ek sath ho to takrao na ho)
            dst = sqlite3.connect(tmp)
            CONN.backup(dst)
            dst.close()
        try:   # kitne bill hain: khali (b0) copy ko naye PC ke restore mein chhora jata hai
            _cn = sqlite3.connect(tmp)
            tag = "b%d" % int(_cn.execute("SELECT COUNT(*) FROM bills").fetchone()[0])
            _cn.close()
        except Exception:
            tag = "bu"
        raw = gzip.compress(open(tmp, "rb").read())
        os.remove(tmp)
        with LOCK:
            fid = drive_folder()
            try:  # folder Drive se delete/trash ho gaya ho to naya bana lo
                chk = json.loads(g_api("GET", "/drive/v3/files/%s?fields=id,trashed" % fid))
                if chk.get("trashed"):
                    _put_raw("g:folder", "")
                    fid = drive_folder()
            except urllib.error.HTTPError as he:
                if he.code == 404:
                    _put_raw("g:folder", "")
                    fid = drive_folder()
        name = "pharmacy-%s-%s.db.gz" % (now().replace(":", "-").replace(" ", "_")[:16], tag)
        bd = "mscrash"
        meta = json.dumps({"name": name, "parents": [fid]})
        body = ("--%s\r\nContent-Type: application/json\r\n\r\n%s\r\n--%s\r\nContent-Type: application/gzip\r\n\r\n" % (bd, meta, bd)).encode() + raw + ("\r\n--%s--" % bd).encode()
        g_api("POST", "/upload/drive/v3/files?uploadType=multipart", raw=body, ctype="multipart/related; boundary=" + bd)
        lst = json.loads(g_api("GET", "/drive/v3/files?" + urlencode({"q": "'%s' in parents and trashed=false" % fid, "orderBy": "createdTime desc",
                                                                      "pageSize": 100, "fields": "files(id)"}))).get("files", [])
        for f in lst[30:]:
            try:
                g_api("DELETE", "/drive/v3/files/" + f["id"])
            except Exception:
                pass
        with LOCK:
            _put_raw("g:last_day", today())
            _put_raw("g:last", now())
            _put_raw("g:err", "")
    except ApiError as e:
        with LOCK:
            _put_raw("g:err", e.msg)
    except urllib.error.HTTPError as e:
        try:
            gmsg = json.loads(e.read().decode() or "{}").get("error", {}).get("message", "")
        except Exception:
            gmsg = ""
        hint = {401: "Google ijazat khatam. Settings mein dobara 'Google se jorein'",
                403: "Google Drive ki ijazat nahi (Google Cloud mein Drive API ON karein, ya dobara jorein)",
                404: "Drive folder nahi mila. Dobara backup chalayein"}.get(e.code, "Google ne mana kiya")
        with LOCK:
            _put_raw("g:err", "Drive backup (%s): %s. %s" % (e.code, hint, re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "***", gmsg)[:200]))
    except Exception as e:
        with LOCK:
            _put_raw("g:err", ("Google ne ijazat wapas le li hai (Testing mode mein 7 din baad aisa hota hai). Settings mein dobara 'Google se jorein' dabayein" if "invalid_grant" in str(e) else "Drive backup nahi gaya: %s" % e))


def drive_restore_latest(u):
    """Naye PC par: Drive ka sab se naya backup (jis mein bill hon) wapas lao. Software dobara chalta hai."""
    if not _get_raw("g:refresh"):
        raise ApiError(400, "Pehle Google se jorein")
    fid = drive_folder()
    lst = json.loads(g_api("GET", "/drive/v3/files?" + urlencode({"q": "'%s' in parents and trashed=false" % fid, "orderBy": "createdTime desc",
                                                                  "pageSize": 100, "fields": "files(id,name,createdTime)"}))).get("files", [])
    pick = next((f for f in lst if not (f.get("name") or "").endswith("-b0.db.gz")), None)   # khali (0 bill) copy chhor di jati hai
    if not pick:
        raise ApiError(400, "Drive par koi purana backup nahi mila. Pehle purane PC se backup hona zaroori hai")
    raw = g_api("GET", "/drive/v3/files/%s?alt=media" % pick["id"])
    try:
        raw = gzip.decompress(raw)
    except Exception:
        raise ApiError(502, "Drive ka ye backup kharab hai. Purane backup se dusri file chunein")
    return restore_db_bytes(raw, u["username"], "drive restore " + (pick.get("name") or ""))


def g_api_route(method, path, qs, body, u):
    need_admin(u)
    if path == "/api/google/status":
        cid, sec = g_cfg()
        return {"configured": bool(cid and (sec or g_relay_ok())), "email": _get_raw("g:email") or "", "connected": bool(_get_raw("g:refresh")),
                "last": _get_raw("g:last") or "", "error": _get_raw("g:err") or ""}
    if path == "/api/google/start" and method == "POST":
        return g_start(u)
    if path == "/api/google/backup" and method == "POST":
        if not _get_raw("g:refresh"):
            raise ApiError(400, "Pehle Google se jorein")
        drive_backup(force=True)
        err = _get_raw("g:err")
        if err:
            raise ApiError(502, err)
        return {"ok": 1}
    if path == "/api/google/disconnect" and method == "POST":
        for k in ("g:refresh", "g:email", "g:folder", "g:last", "g:last_day", "g:err"):
            x("DELETE FROM settings WHERE k=?", (k,))
        G_TOKEN.update(at="", exp=0)
        audit(u["username"], "google_disconnect", "")
        return {"ok": 1}
    if path == "/api/google/restore_latest" and method == "POST":
        return drive_restore_latest(u)
    if path == "/api/google/backups":
        fid = drive_folder()
        return json.loads(g_api("GET", "/drive/v3/files?" + urlencode({"q": "'%s' in parents and trashed=false" % fid, "orderBy": "createdTime desc",
                                                                       "pageSize": 30, "fields": "files(id,name,createdTime,size)"}))).get("files", [])
    m = re.match(r"^/api/google/backups/([\w-]+)$", path)
    if m:   # download one Drive backup (decompressed) so it can replace pharmacy.db on a new PC
        raw = g_api("GET", "/drive/v3/files/%s?alt=media" % m.group(1))
        return ("download", "pharmacy-from-drive.db", gzip.decompress(raw), "application/octet-stream")
    raise ApiError(404, "Ye raasta maujood nahi")



# ---------------- second cloud backup (S3-compatible: Backblaze B2, Cloudflare R2, Wasabi) ----------------
import s3bk   # s3bk.py, same folder: SigV4 client, standard library only
S3_KEYS = ("s3_provider", "s3_endpoint", "s3_region", "s3_bucket", "s3_access_key", "s3_secret_key", "s3_prefix", "s3_keep", "s3_on")


def s3_cfg(S=None):
    S = S or settings()
    return s3bk.make_cfg(S.get("s3_endpoint") or "", S.get("s3_region") or "", S.get("s3_bucket") or "",
                         S.get("s3_access_key") or "", S.get("s3_secret_key") or "", S.get("s3_prefix") or "medstore/")


def s3_cfg_or_400(S=None):
    try:
        return s3_cfg(S)
    except ValueError as e:
        raise ApiError(400, str(e))


def s3_status():
    S = settings()
    return {"configured": bool(S.get("s3_bucket") and S.get("s3_access_key") and S.get("s3_secret_key")),
            "on": S.get("s3_on") == "1", "provider": S.get("s3_provider") or "b2", "endpoint": S.get("s3_endpoint") or "",
            "region": S.get("s3_region") or "", "bucket": S.get("s3_bucket") or "", "prefix": S.get("s3_prefix") or "medstore/",
            "keep": int(num(S.get("s3_keep"), 30)), "access_key": S.get("s3_access_key") or "",
            "has_secret": bool(S.get("s3_secret_key")), "last": _get_raw("s3:last") or "", "error": _get_raw("s3:err") or ""}


def s3_backup_now():
    """Database ka gzip copy S3 par, naam mein bill count (pharmacy-<waqt>-b<bills>.db.gz). Phir purane hatata hai."""
    S = settings()
    cfg = s3_cfg(S)
    with LOCK:
        tmp = os.path.join(DATA, "_s3_tmp_%s.db" % secrets.token_hex(4))
        dst = sqlite3.connect(tmp)
        CONN.backup(dst)
        dst.close()
    try:
        cn = sqlite3.connect(tmp)
        nb = int(cn.execute("SELECT COUNT(*) FROM bills").fetchone()[0])
        cn.close()
        with open(tmp, "rb") as f:
            raw = gzip.compress(f.read())
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    name = "pharmacy-%s-b%d.db.gz" % (now().replace(":", "-").replace(" ", "_")[:16], nb)
    with unlocked():
        s3bk.put_object(cfg, cfg["prefix"] + name, raw)
        s3bk.prune(cfg, cfg["prefix"], max(1, min(365, int(num(S.get("s3_keep"), 30)))), suffix=".db.gz")
    with LOCK:
        _put_raw("s3:last", now())
        _put_raw("s3:err", "")
    return name


def s3_backup_safe(force=False):
    """Auto backup: error ho to 's3:err' mein likhta hai (billing kabhi nahi rukti). True = backup ho gaya."""
    if not force and settings().get("s3_on") != "1":
        return False
    try:
        s3_backup_now()
        return True
    except s3bk.S3Error as e:
        msg = s3bk.explain(e.code)
    except ValueError as e:
        msg = str(e)
    except OSError as e:
        msg = "Backup file nahi bani: %s" % e
    with LOCK:
        _put_raw("s3:err", msg[:300])
    return False


def s3_api_route(method, path, qs, body, u):
    need_admin(u)
    S = settings()
    if path == "/api/s3/status":
        return s3_status()
    if path == "/api/s3/save" and method == "POST":
        provider = str(body.get("provider") or "b2").strip().lower()
        region = str(body.get("region") or "").strip()
        try:
            if provider == "custom":
                endpoint, region = str(body.get("endpoint") or "").strip(), (region or "auto")
            else:
                endpoint, region = s3bk.preset_endpoint(provider, region)
            secret = str(body.get("secret_key") or "").strip()
            if not secret or secret.startswith("•"):      # khali ya masked: purana secret rakhein
                secret = S.get("s3_secret_key") or ""
            cfg = s3bk.make_cfg(endpoint, region, str(body.get("bucket") or ""), str(body.get("access_key") or ""),
                                secret, str(body.get("prefix") or "medstore/"))
        except ValueError as e:
            raise ApiError(400, str(e))
        keep = max(1, min(365, int(num(body.get("keep"), 30))))
        vals = {"s3_provider": provider, "s3_endpoint": cfg["endpoint"], "s3_region": cfg["region"], "s3_bucket": cfg["bucket"],
                "s3_access_key": cfg["access_key"], "s3_secret_key": cfg["secret_key"], "s3_prefix": cfg["prefix"],
                "s3_keep": str(keep), "s3_on": "1" if body.get("on") else "0"}
        with LOCK:
            for k, v in vals.items():
                _put_raw(k, v)
        audit(u["username"], "s3_save", cfg["bucket"])
        return s3_status()
    if path == "/api/s3/test" and method == "POST":
        cfg = s3_cfg_or_400(S)
        with unlocked():
            res = s3bk.check_connection(cfg)
        with LOCK:
            _put_raw("s3:err", "" if res["ok"] else res["message"])
        return res
    if path == "/api/s3/backup" and method == "POST":
        try:
            name = s3_backup_now()
        except ValueError as e:
            raise ApiError(400, str(e))
        except s3bk.S3Error as e:
            with LOCK:
                _put_raw("s3:err", s3bk.explain(e.code))
            raise ApiError(502, s3bk.explain(e.code))
        audit(u["username"], "s3_backup", name)
        return {"ok": 1, "name": name}
    if path == "/api/s3/backups":
        cfg = s3_cfg_or_400(S)
        try:
            with unlocked():
                items = s3bk.list_objects(cfg, cfg["prefix"])
        except s3bk.S3Error as e:
            raise ApiError(502, s3bk.explain(e.code))
        items = [i for i in items if i["key"].endswith(".db.gz")]
        items.sort(key=lambda i: (i.get("last_modified") or "", i["key"]), reverse=True)
        return items[:60]
    if path == "/api/s3/restore" and method == "POST":
        cfg = s3_cfg_or_400(S)
        key = str(body.get("key") or "")
        if not key.startswith(cfg["prefix"]) or not key.endswith(".db.gz"):
            raise ApiError(400, "Ye backup is store ka nahi lagta")
        try:
            with unlocked():
                raw = s3bk.get_object(cfg, key)
        except s3bk.S3Error as e:
            raise ApiError(502, s3bk.explain(e.code))
        try:
            raw = gzip.decompress(raw)
        except Exception:
            raise ApiError(502, "Ye backup kharab hai, dusri file chunein")
        return restore_db_bytes(raw, u["username"], "s3 restore " + key)
    if path == "/api/s3/disable" and method == "POST":
        with LOCK:
            _put_raw("s3_on", "0")
        audit(u["username"], "s3_disable", "")
        return s3_status()
    if path == "/api/s3/clear" and method == "POST":
        with LOCK:
            for k in S3_KEYS + ("s3:last", "s3:err"):
                x("DELETE FROM settings WHERE k=?", (k,))
        audit(u["username"], "s3_clear", "")
        return s3_status()
    raise ApiError(404, "Ye raasta maujood nahi")


# ---------------- demo data (install / remove from Settings) ----------------
DEMO_TABLES = ["suppliers", "doctors", "medicines", "batches", "purchases", "bills", "bill_items"]


def demo_status():
    n = {t: q("SELECT COUNT(*) c FROM demo_rows WHERE tbl=?", (t,), one=True)["c"] for t in DEMO_TABLES}
    return {"installed": n["medicines"] > 0 or n["bills"] > 0, "counts": n}


def demo_install(u):
    need_admin(u)
    guard()
    if demo_status()["installed"]:
        raise ApiError(400, "Demo data pehle se maujood hai. Pehle hata dein.")
    import random
    rnd = random.Random(7)
    before = {t: q("SELECT COALESCE(MAX(id),0) m FROM %s" % t, one=True)["m"] for t in DEMO_TABLES}
    old_sync = CONN.execute("PRAGMA synchronous").fetchone()[0]
    CONN.execute("PRAGMA synchronous=OFF")
    try:
        _demo_fill(u, rnd)
    finally:
        CONN.execute("PRAGMA synchronous=%d" % old_sync)
        for t in DEMO_TABLES:
            CONN.execute("INSERT INTO demo_rows(tbl,rid) SELECT ?, id FROM %s WHERE id>?" % t, (t, before[t]))
        CONN.commit()
    audit(u["username"], "demo_install", "")
    return demo_status()


def _demo_fill(admin, rnd):
    today_d = datetime.date.today()
    sup_ids = []
    for n, ph in [("Al-Shifa Distributors", "923001110001"), ("Medico Traders", "923001110002"),
                  ("Pharma Plus", "923001110003"), ("City Pharma Wholesale", "923001110004")]:
        sup_ids.append(x("INSERT INTO suppliers(name,phone,address,hospital) VALUES(?,?,?,?)", ("[Demo] " + n, ph, "Lahore", "")))
    doctors = [("Dr. Ahmed Khan", "PMDC-31245-P", "03001230001", 5, 10, "sale", "Mon-Sat 9am-2pm"),
               ("Dr. Sara Malik", "PMDC-42210-P", "03001230002", 0, 15, "sale", "Mon-Fri 4pm-9pm"),
               ("Dr. Imran Qureshi", "PMDC-18877-P", "03001230003", 10, 20, "profit", "Daily 10am-1pm"),
               ("Dr. Hina Sheikh", "PMDC-55601-P", "03001230004", 5, 10, "sale", "Mon-Sat 5pm-10pm"),
               ("Dr. Tariq Mehmood", "PMDC-27134-P", "03001230005", 0, 0, "sale", "Emergency"),
               ("Dr. Noor Fatima", "PMDC-60018-P", "03001230006", 8, 12, "profit", "Tue-Sun 11am-4pm")]
    doc_ids = []
    for n, reg, mob, d, sh, on, tm in doctors:
        doc_ids.append(x("INSERT INTO doctors(name,reg_no,mobile,email,hospital,timing,discount_pct,share_pct,share_on,shortcut) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         ("[Demo] " + n, reg, mob, "", "Demo", tm, d, sh, on, "")))
    meds = [("Panadol 500mg", "Paracetamol", "strip", 40, 18), ("Brufen 400mg", "Ibuprofen", "strip", 30, 35), ("Augmentin 625mg", "Amoxicillin+Clavulanate", "strip", 25, 380),
            ("Amoxil 500mg Cap", "Amoxicillin", "strip", 30, 120), ("Flagyl 400mg", "Metronidazole", "strip", 30, 42), ("Zithromax 500mg", "Azithromycin", "strip", 20, 290),
            ("Ciproxin 500mg", "Ciprofloxacin", "strip", 25, 160), ("Risek 20mg", "Omeprazole", "strip", 40, 110), ("Nexum 40mg", "Esomeprazole", "strip", 30, 190),
            ("Motilium 10mg", "Domperidone", "strip", 25, 75), ("Gravinate 50mg", "Dimenhydrinate", "strip", 15, 45), ("Calpol Syrup", "Paracetamol", "bottle", 30, 85),
            ("Ventolin Inhaler", "Salbutamol", "inhaler", 12, 420), ("Brozedex Syrup", "Cough syrup", "bottle", 25, 95), ("Actifed Syrup", "Triprolidine", "bottle", 20, 110),
            ("Arinac Forte", "Ibuprofen+Pseudoephedrine", "strip", 30, 70), ("Disprin", "Aspirin", "strip", 40, 12), ("Voltral 50mg", "Diclofenac", "strip", 30, 55),
            ("Surbex Z", "Multivitamin", "bottle", 20, 260), ("Calcium-D Tabs", "Calcium+Vit D", "bottle", 20, 180), ("Glucophage 500mg", "Metformin", "strip", 40, 60),
            ("Amaryl 2mg", "Glimepiride", "strip", 25, 210), ("Norvasc 5mg", "Amlodipine", "strip", 30, 140), ("Concor 5mg", "Bisoprolol", "strip", 25, 230),
            ("Lipitor 20mg", "Atorvastatin", "strip", 25, 340), ("Plavix 75mg", "Clopidogrel", "strip", 20, 520), ("Lasix 40mg", "Furosemide", "strip", 20, 40),
            ("Cetrizine 10mg", "Cetirizine", "strip", 40, 28), ("Avil 25mg", "Pheniramine", "strip", 25, 30), ("Loratyne 10mg", "Loratadine", "strip", 20, 65),
            ("ORS Sachet", "Oral rehydration", "sachet", 100, 14), ("Dextrose 5% Drip", "IV fluid", "bottle", 40, 110), ("Normal Saline Drip", "IV fluid", "bottle", 60, 105),
            ("Ringer Lactate Drip", "IV fluid", "bottle", 30, 120), ("Syringe 5cc", "Disposable", "piece", 150, 9), ("Cannula 22G", "Disposable", "piece", 80, 38),
            ("Betadine Solution", "Povidone iodine", "bottle", 15, 130), ("Dettol Antiseptic", "Antiseptic", "bottle", 15, 150), ("Cotton Roll 100g", "Dressing", "piece", 20, 70),
            ("Crepe Bandage 4in", "Dressing", "piece", 20, 80)]
    med_ids = []
    for i, (n, g, un, mn, cost) in enumerate(meds):
        mid = x("INSERT INTO medicines(name,generic,barcode,unit,min_stock,supplier_id) VALUES(?,?,?,?,?,?)",
                ("[Demo] " + n, g, "9901%04d" % (i + 1), un, mn, rnd.choice(sup_ids)))
        med_ids.append(mid)
        mk = rnd.uniform(1.12, 1.3)
        for b in range(rnd.choice([2, 2, 3])):
            c = round(cost * rnd.uniform(0.94, 1.06), 2)
            months = rnd.choice([14, 18, 22, 26, 30]) if b else rnd.choice([5, 9, 12])
            if i in (3, 16, 28) and b == 0:
                months = 1
            if i in (7, 19) and b == 0:
                months = -2
            e = today_d + datetime.timedelta(days=int(months * 30))
            qty = rnd.randint(60, 220) * (2 if un in ("piece", "sachet") else 1)
            if i in (12, 24, 30) and b == 0:
                qty = rnd.randint(5, 9)
            purchase_core(admin, {"medicine_id": mid, "batch_no": "D%s%d%02d" % (n[:2].upper(), e.year % 100, b + 1),
                                  "expiry": e.strftime("%m/%Y"), "cost": c, "price": round(c * mk), "qty": qty,
                                  "supplier_id": rnd.choice(sup_ids), "invoice_no": "DEMO-%04d" % rnd.randint(1000, 9999)})
    pats = ["Ali Raza", "Ayesha Khan", "Usman Tariq", "Fatima Noor", "Hamza Iqbal", "Zainab Bibi", "Bilal Ahmed", "Mariam Sheikh", "Kashif Mehmood", "Sadia Perveen"]
    common = [0, 1, 4, 7, 11, 16, 27, 31, 32, 28, 3, 9]
    default_doc = q("SELECT * FROM doctors WHERE id=1", one=True)
    mr = 9000
    bill_ids = []
    for back in range(29, -1, -1):
        day = today_d - datetime.timedelta(days=back)
        base = 14 if day.weekday() < 4 else (9 if day.weekday() == 4 else 18)
        n = base + rnd.randint(-3, 5) + (22 if back == 11 else 0)
        for _ in range(max(n, 4)):
            di = rnd.choice([0, 0, 1, 1, 2, 3, 4, 5, None, None])
            if di is None and not default_doc:
                di = 0
            did = doc_ids[di] if di is not None else 1
            d = q("SELECT * FROM doctors WHERE id=?", (did,), one=True)
            pool = common if rnd.random() < 0.7 else list(range(len(med_ids)))
            if back == 11 and rnd.random() < 0.8:
                pool = [0, 4, 31, 32, 11]
            items = []
            for mid in rnd.sample([med_ids[i] for i in pool], k=rnd.randint(1, 4)):
                b = q("SELECT * FROM batches WHERE medicine_id=? AND qty>0 AND expiry>=? ORDER BY expiry LIMIT 1",
                      (mid, today_d.strftime("%Y-%m-%d")), one=True)
                if b:
                    items.append({"batch_id": b["id"], "qty": min(rnd.randint(1, 4), int(b["qty"])), "price": b["price"]})
            if not items:
                continue
            mr_no, pat = "", ""
            if did != 1 and rnd.random() < 0.7:
                mr += 1
                mr_no, pat = "DMR-%d" % mr, rnd.choice(pats)
            try:
                r = create_bill(admin, {"doctor_id": did, "mr_no": mr_no, "patient": pat, "discount_pct": d["discount_pct"], "items": items,
                                        "ts": "%s %02d:%02d:00" % (day, rnd.randint(9, 21), rnd.randint(0, 59))}, trusted_ts=True)
                bill_ids.append(r["id"])
            except ApiError:
                pass
    for bid in rnd.sample(bill_ids, min(3, len(bill_ids))):
        cancel_bill(admin, bid, rnd.choice(["Galat dawai", "Customer ne wapas kiya", "Entry ghalat thi"]))


def demo_remove(u):
    need_admin(u)
    guard()
    st = demo_status()
    if not st["installed"] and not any(st["counts"].values()):
        raise ApiError(400, "Demo data maujood nahi hai")
    ids = {t: set(r["rid"] for r in q("SELECT rid FROM demo_rows WHERE tbl=?", (t,))) for t in DEMO_TABLES}

    def real(tbl, sql, args=()):
        return q(sql, args)
    dbills = ids["bills"]
    # asli (non-demo) bills jo demo cheezein use kar chuke hain
    keep_b, keep_m, keep_d, keep_s = set(), set(), set(), set()
    for r in q("SELECT bill_id, batch_id, medicine_id FROM bill_items"):
        if r["bill_id"] not in dbills:
            keep_b.add(r["batch_id"]); keep_m.add(r["medicine_id"])
    for r in q("SELECT id, doctor_id FROM bills"):
        if r["id"] not in dbills:
            keep_d.add(r["doctor_id"])
    for r in q("SELECT id, batch_id, medicine_id, supplier_id FROM purchases"):
        if r["id"] not in ids["purchases"]:
            keep_b.add(r["batch_id"]); keep_m.add(r["medicine_id"]); keep_s.add(r["supplier_id"])
    for r in q("SELECT id, medicine_id, supplier_id FROM batches"):
        if r["id"] not in ids["batches"]:
            keep_m.add(r["medicine_id"]); keep_s.add(r["supplier_id"])
    for r in q("SELECT id, supplier_id FROM medicines"):
        if r["id"] not in ids["medicines"]:
            keep_s.add(r["supplier_id"])
    for r in q("SELECT supplier_id FROM invoice_images"):
        keep_s.add(r["supplier_id"])
    for r in q("SELECT id, medicine_id, supplier_id FROM batches"):
        if r["id"] in keep_b:
            keep_m.add(r["medicine_id"]); keep_s.add(r["supplier_id"])
    for r in q("SELECT id, supplier_id FROM medicines"):
        if r["id"] in keep_m:
            keep_s.add(r["supplier_id"])
    del_b = ids["batches"] - keep_b
    del_m = ids["medicines"] - keep_m
    del_d = ids["doctors"] - keep_d
    del_s = ids["suppliers"] - keep_s

    def delete(tbl, idset):
        idl = list(idset)
        for i in range(0, len(idl), 400):
            part = idl[i:i + 400]
            CONN.execute("DELETE FROM %s WHERE id IN (%s)" % (tbl, ",".join("?" * len(part))), part)
    delete("bill_items", ids["bill_items"])
    delete("bills", dbills)
    delete("purchases", {p for p in ids["purchases"]
                         if (q("SELECT batch_id FROM purchases WHERE id=?", (p,), one=True) or {}).get("batch_id") in del_b})
    delete("batches", del_b)
    delete("medicines", del_m)
    # Jo demo dawaiyan asli bills mein use ho chuki hain, wo history ki wajah se rahengi, lekin search aur stock se chhup jayengi
    hide = list(ids["medicines"] - del_m)
    for i in range(0, len(hide), 400):
        part = hide[i:i + 400]
        CONN.execute("UPDATE medicines SET active=0 WHERE id IN (%s)" % ",".join("?" * len(part)), part)
    delete("doctors", del_d)
    delete("suppliers", del_s)
    CONN.execute("DELETE FROM demo_rows")
    CONN.commit()
    kept = {"medicines": len(ids["medicines"] - del_m), "batches": len(ids["batches"] - del_b),
            "doctors": len(ids["doctors"] - del_d), "suppliers": len(ids["suppliers"] - del_s)}
    audit(u["username"], "demo_remove", json.dumps(kept))
    return {"installed": False, "kept": kept}


def need_admin(u):
    if not u or u.get("role") != "admin":
        raise ApiError(403, "Ye kaam sirf admin kar sakta hai")


def public_user(r):
    return {"id": r["id"], "username": r["username"], "name": r["name"], "role": r["role"],
            "perms": json.loads(r["perms"] or "[]") if isinstance(r["perms"], str) else r["perms"], "active": r["active"],
            "email": r.get("email") or "", "must_change": int(r.get("must_change") or 0)}


def public_settings(S, u):
    keys = ["hospital_name", "thermal_fields", "max_discount_seller", "printer_ip", "footer", "invoice_edit_by_operator", "franchise_enabled", "public_url", "pay_modes", "tabs_hidden", "hospital_link_enabled", "stock_view",
            "feature_installment", "feature_advance", "feature_staff", "feature_tax_paid", "qist_markup", "mic_input", "fbr_verify", "shop_type", "label_printer", "label_size", "label_opts"]
    out = {k: S[k] for k in keys}
    out["gemini_set"] = "1" if (S.get("gemini_key") or "").strip() else "0"   # key khud browser ko nahi bheji jati
    out["internet_cutoff"] = S.get("internet_cutoff", "0")
    out["tax_pct"] = "%g" % bill_tax_pct(S)     # bill par lagne wala tax % (FBR rate, ya non-FBR sales_tax_pct jab switch on ho), secret nahi
    return out


# ---------------------------------------------------------------- 5.9: users, active band, preferences
ACTIVE_WHY = ("LEAVE", "TEMP", "QUIT")          # chutti par, temporary band, job chhod di
THEMES = ("joy", "normal", "cheer", "night", "hc", "pop", "sun", "ocean")
PREF_DEFAULTS = {"theme": "joy", "hk_logout": "Ctrl+Shift+Q"}


def flag_on(v):
    """Flag ki qeemat: false, 0, "0", "false", "off", "no" band hain; baaqi sab on."""
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "off", "no")
    return bool(v)


def last4(v):
    """Account / CNIC ke aakhri 4 harf (chhota ho to poora nahi dikhta: sitare)."""
    v = str(v or "")
    return v[-4:] if len(v) > 4 else "****"


def status_pick(body, want_active, cur):
    """Active band ho to wajah (LEAVE/TEMP/QUIT) lazmi; active par teeno khali. cur: purana row (update) ya None (naya)."""
    if want_active:
        return "", "", ""
    kind = str(body.get("status_kind") or "").strip().upper()
    off_now = body.get("active") is not None and not flag_on(body.get("active"))
    if cur is not None and not kind and not off_now:     # pehle se band hai, is baar wajah nahi bheji: purani rakhein
        return cur["status_kind"] or "", cur["status_date"] or "", cur["status_note"] or ""
    if kind not in ACTIVE_WHY:
        raise ApiError(400, "Active band karne ki wajah chunein")
    sdate = str(body.get("status_date") or "").strip()[:10] or today()
    _valid_day(sdate)
    return kind, sdate, " ".join(str(body.get("status_note") or "").split())[:120]


def prefs_stored(raw):
    try:
        d_ = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return d_ if isinstance(d_, dict) else {}


def user_prefs(uid):
    """Users.prefs ke saath defaults: theme joy, hk_logout Ctrl+Shift+Q (jo save na ho)."""
    r_ = q("SELECT prefs FROM users WHERE id=?", (uid,), one=True)
    out = dict(PREF_DEFAULTS)
    out.update(prefs_stored(r_["prefs"] if r_ else ""))
    if out.get("theme") not in THEMES:
        out["theme"] = PREF_DEFAULTS["theme"]
    return out


def prefs_save(u, body):
    """Apni pasand (theme, hk_logout) save: sirf wahi keys badalti hain jo bheji gayi hon."""
    cur = prefs_stored((q("SELECT prefs FROM users WHERE id=?", (u["id"],), one=True) or {}).get("prefs"))
    changed = {}
    if "theme" in body:
        th = str(body.get("theme") or "").strip()
        if th not in THEMES:
            raise ApiError(400, "Ye theme sahi nahi hai")
        changed["theme"] = cur["theme"] = th
    if "hk_logout" in body:
        hk = " ".join(str(body.get("hk_logout") or "").split())[:40] or PREF_DEFAULTS["hk_logout"]
        if not re.fullmatch(r"[A-Za-z0-9+ ._-]{1,40}", hk):
            raise ApiError(400, "Shortcut sahi nahi likha (jaise Ctrl+Shift+Q)")
        changed["hk_logout"] = cur["hk_logout"] = hk
    if changed:
        x("UPDATE users SET prefs=? WHERE id=?", (json.dumps(cur), u["id"]))
        audit(u["username"], "prefs", json.dumps(changed))
    return {"prefs": user_prefs(u["id"])}


def perms_list(raw):
    try:
        v = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return v if isinstance(v, list) else []


def users_list(u):
    """Admin ko poori list. Baaqi logon ko sirf naam (na username, na role, na ijazat)."""
    rows = q("SELECT * FROM users ORDER BY id")
    if u.get("role") != "admin":
        return [{"id": r_["id"], "name": r_["name"] or ""} for r_ in rows]
    return [{"id": r_["id"], "username": r_["username"], "name": r_["name"] or "", "role": r_["role"],
             "active": bool(r_["active"]), "status_kind": r_["status_kind"] or "", "status_date": r_["status_date"] or "",
             "status_note": r_["status_note"] or "", "staff_id": int(r_["staff_id"] or 0),
             "email": r_["email"] or "", "perms": perms_list(r_["perms"])} for r_ in rows]


def users_save(body, u):
    """Naya user, ya badlaav (id ho to). Admin sab kar sakta hai. Baaqi sirf apna naam aur password (self-service)."""
    admin = u.get("role") == "admin"
    cur = None
    if body.get("id"):
        cur = q("SELECT * FROM users WHERE id=?", (int(num(body.get("id"))),), one=True)
        if not cur:
            raise ApiError(404, "User nahi mila")
    if not admin and (cur is None or cur["id"] != u["id"]):
        raise ApiError(403, "Ye kaam sirf admin kar sakta hai")
    self_edit = cur is not None and cur["id"] == u["id"]
    uname = str(body.get("username") or (cur["username"] if cur else "")).strip().lower()
    changing_uname = cur is None or uname != cur["username"]
    if changing_uname and not re.fullmatch(r"[a-z0-9._-]{3,30}", uname):
        raise ApiError(400, "Username 3 se 30 harf ka ho (a-z, 0-9, . _ -)")
    raw_name = body.get("name") if "name" in body else (cur["name"] if cur else uname)
    name = " ".join(str(raw_name or "").split())[:80] or uname
    role = str(body.get("role") or "").strip()[:20] or (cur["role"] if cur else "seller")
    if body.get("active") is not None:
        want = flag_on(body.get("active"))
    else:
        want = bool(cur["active"]) if cur else True
    given = body.get("perms") if isinstance(body.get("perms"), list) else []
    if given:
        perms = [p for p in given if p in ALL_PERMS]
    elif cur is None or role != cur["role"]:
        perms = list(ROLE_PERMS.get(role, []))
    else:
        perms = perms_list(cur["perms"])
    staff_id = int(num(body.get("staff_id"))) if body.get("staff_id") is not None else (int(cur["staff_id"] or 0) if cur else 0)
    em = check_email(body.get("email")) if "email" in body else ((cur["email"] or "") if cur else "")
    pw = str(body.get("password") or "")
    if not admin and cur is not None:     # self-service: naam aur password ke siwa kuch badla to 403 (sabse pehle)
        if (uname != cur["username"] or role != cur["role"] or want != bool(cur["active"]) or perms != perms_list(cur["perms"])
                or staff_id != int(cur["staff_id"] or 0) or (em and em != (cur["email"] or ""))
                or any(str(body.get(k) or "").strip() not in ("", str(cur[k] or "")) for k in ("status_kind", "status_date", "status_note") if k in body)):
            raise ApiError(403, "Ye tabdeeli sirf admin kar sakta hai")
        em = cur["email"] or ""               # khali email bheji to purani rahe (email badalne ke liye change_password)
    st_kind, st_date, st_note = status_pick(body, want, cur)
    if cur is not None and cur["role"] == "admin" and cur["active"] and (role != "admin" or not want):
        if not q("SELECT 1 FROM users WHERE role='admin' AND active=1 AND id!=?", (cur["id"],), one=True):
            raise ApiError(400, "Kam az kam ek active admin hona zaroori hai")
    if changing_uname and q("SELECT 1 FROM users WHERE username=? AND id!=?", (uname, cur["id"] if cur else 0), one=True):
        raise ApiError(400, "Ye username pehle se maujood hai")
    if cur is None:
        check_new_password(pw)
        salt = secrets.token_hex(8)
        uid = x("INSERT INTO users(username,name,salt,pw,role,perms,email,must_change,active,status_kind,status_date,status_note,staff_id) "
                "VALUES(?,?,?,?,?,?,?,1,?,?,?,?,?)",
                (uname, name, salt, hash_pw(pw, salt), role, json.dumps(perms), em, 1 if want else 0, st_kind, st_date, st_note, staff_id))
        audit(u["username"], "user_create", uname + ("" if want else " band %s" % st_kind))
        return {"id": uid}
    if pw:
        check_new_password(pw)
    x("UPDATE users SET username=?, name=?, role=?, perms=?, active=?, status_kind=?, status_date=?, status_note=?, staff_id=?, email=? WHERE id=?",
      (uname, name, role, json.dumps(perms), 1 if want else 0, st_kind, st_date, st_note, staff_id, em, cur["id"]))
    if pw:
        set_password(cur["id"], pw, 0 if self_edit else 1)
    if not self_edit or not want:
        drop_sessions(cur["id"])          # doosre user ke badlaav ya band karne par purane login khatam (apna password badlne par nahi)
    audit(u["username"], "user_self_edit" if self_edit and not admin else "user_edit",
          uname + ("" if want else " band %s %s" % (st_kind, st_date)))
    if pw:
        audit(u["username"], "user_password", uname)
    return {"id": cur["id"]}


MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css",
        ".json": "application/json", ".png": "image/png", ".svg": "image/svg+xml"}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype="application/json", extra=None):
        if not isinstance(data, bytes):
            data = data.encode("utf-8") if isinstance(data, str) else json.dumps(data, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _user(self):
        tok = self.headers.get("Authorization", "").replace("Bearer ", "").strip()
        if not tok:
            for part in self.headers.get("Cookie", "").split(";"):
                if part.strip().startswith("tok="):
                    tok = part.strip()[4:]
        REQ.tok = tok   # 5.15: /api/logout is token ko khatam karega
        uid = sess_uid(tok)
        if not uid:
            return None
        r = q("SELECT * FROM users WHERE id=? AND active=1", (uid,), one=True)
        if not r:
            return None
        u = public_user(r)
        u["_lan"] = request_is_lan(self.client_address[0], self.headers)   # 5.9: is request ke liye; save nahi hota
        return u

    def _lan(self, method, raw):
        """5.11: device-to-device requests. Only over TLS (the HTTPS port); the app login is not used here."""
        import ssl as _ssl
        if not isinstance(self.connection, _ssl.SSLSocket):
            return self._send(403, {"error": "LAN sync sirf HTTPS par chalta hai"})
        url = urlparse(self.path)
        try:
            status, data = lan_route(method, url.path, parse_qs(url.query), raw, self.headers, self.client_address[0], self.path)
        except medsync.PairRefused as e:
            status, data = e.status, {"error": str(e)}
        except medsync.SyncError as e:
            status, data = 502, {"error": str(e)}
        return self._send(status, data)

    def _handle(self, method):
        REQ.dev = self.headers.get("X-Device", "")
        REQ.owner_key = self.headers.get("X-Owner-Key", "")
        _ah = self.headers.get("Authorization", "")
        REQ.bearer = _ah[7:].strip() if _ah.lower().startswith("bearer ") else ""
        REQ.ip = self.client_address[0]
        REQ.ua = self.headers.get("User-Agent", "")
        REQ.remote = request_is_remote(REQ.ip, self.headers)
        try:
            url = urlparse(self.path)
            path, qs = url.path, parse_qs(url.query)
            if path.startswith("/api/sync/lan/"):      # 5.11: PC-se-PC / phone-se-PC (same Wi-Fi), login ke bina
                raw = b""
                if method == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(n) if n else b""
                return self._lan(method, raw)
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    raise ApiError(400, "Data sahi nahi hai")
            if REQ.remote and cutoff_on():
                msg = "Internet band hai: is software tak bahar (internet/tunnel) se rasai band hai. PC par seedha kholein."
                if path.startswith("/api/"):
                    return self._send(503, {"error": msg})
                return self._send(503, "<!doctype html><meta charset=utf-8><body style='font:18px sans-serif;padding:30px'>%s</body>" % escape(msg), "text/html; charset=utf-8")
            if path.startswith("/api/"):
                with LOCK:
                    u = self._user()
                    res = api(method, path, qs, body, u)
                if isinstance(res, tuple) and res[0] == "download":
                    return self._send(200, res[2], res[3], {"Content-Disposition": 'attachment; filename="%s"' % res[1]})
                if isinstance(res, tuple) and res[0] == "csv":
                    return self._send(200, res[2], "text/csv; charset=utf-8",
                                      {"Content-Disposition": 'attachment; filename="%s"' % res[1]})
                if isinstance(res, tuple) and res[0] == "file":
                    return self._send(200, res[2], res[1])
                extra = None
                if path in ("/api/login", "/api/demo_start"):
                    extra = {"Set-Cookie": "tok=%s; Path=/; SameSite=Lax" % res["token"]}
                return self._send(200, res, extra=extra)
            if path == "/oauth/google":
                msg = g_callback(qs)
                if msg.startswith("REDIR:"):
                    return self._send(200, "<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=\"0;url=%s\"><body>Login ho raha hai...</body>" % escape(msg[6:]), "text/html; charset=utf-8")
                return self._send(200, "<!doctype html><meta charset=utf-8><body style='font:18px sans-serif;padding:30px'>%s</body>" % escape(msg), "text/html; charset=utf-8")
            if path == "/verify":
                # Bill QR scan: login nahi. Sirf status, invoice, total, paid, due.
                code = (qs.get("c", [""])[0]).strip().upper()
                no = (qs.get("no", [""])[0]).strip()
                msg = ""
                if code and no:
                    with LOCK:
                        b = q("SELECT * FROM bills WHERE bill_no=?", (no.zfill(6),), one=True)
                        ok = bool(b) and verify_code(b) == code
                    if ok:
                        due = 0 if b["status"] == "CANCELLED" else max(b["total"] - b["paid"], 0)
                        stat = {"PAID": "PAID", "DUE": "UNPAID", "CANCELLED": "CANCELLED"}.get(b["status"], b["status"])
                        msg = ("<p>Status: <b>%s</b></p><p>Invoice: %s</p><p>Total: Rs %s<br>Paid: Rs %s<br>Due: Rs %s</p>" % (
                            escape(stat), escape(b.get("pos_no") or b["bill_no"]), money(b["total"]), money(b["paid"]), money(due)))
                    else:
                        msg = "<p>Bill nahi mila ya code ghalat hai.</p>"
                return self._send(200, "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><body style='font:16px Arial,sans-serif;color:#000;background:#fff;padding:16px;max-width:420px;margin:auto'>%s</body>" % msg, "text/html; charset=utf-8")
            if path == "/print/operator":
                with LOCK:
                    u = self._user()
                    if not u:
                        return self._send(401, "Login karein", "text/plain; charset=utf-8")
                    need(u, "reports")
                    html = operator_print_html((qs.get("user", [""])[0] or "").strip(), qs, settings())
                return self._send(200, html, "text/html; charset=utf-8")
            if path == "/print/labels":
                with LOCK:
                    u = self._user()
                    if not u:
                        return self._send(401, "Login karein", "text/plain; charset=utf-8")
                    need(u, "stock")
                    S = settings()
                    job_ = label_job_get(qs.get("job", [""])[0])
                    if job_ is not None:          # 5.9: label list (naam, code, price, purana price, expiry, event) ka job
                        html = label_sheet_html(job_["rows"], 1, job_["size"], job_["opts"])
                    elif qs.get("job"):
                        html = "<p>Ye print ka link khatam ho chuka hai. Labels screen se dobara kholein.</p>"
                    else:
                        rows = label_rows(re.findall(r"\d+", qs.get("ids", [""])[0]))
                        copies = min(max(int(num(qs.get("copies", ["1"])[0], 1)), 1), 50)
                        o_ = label_opts_of(qs.get("opts", [""])[0], S)
                        label_opts_save(o_, qs.get("opts", [""])[0])
                        html = label_sheet_html(rows, copies, label_size_of(S), o_) if rows else "<p>Koi dawai nahi chuni.</p>"
                return self._send(200, html, "text/html; charset=utf-8")
            if path == "/print/staff_invoice":            # 5.9: staff ka detailed invoice (browser: Print > Save as PDF)
                with LOCK:
                    u = self._user()
                    if not u:
                        return self._send(401, "Login karein", "text/plain; charset=utf-8")
                    need(u, "staff")
                    S = settings()
                    if S.get("feature_staff") != "1":
                        return self._send(403, "Staff ka feature band hai (Settings mein chalu karein)", "text/plain; charset=utf-8")
                    adm_ = u.get("role") == "admin"
                    if (qs.get("pay", [""])[0] or "").strip():     # 5.9: ek tankhwah ka evidence
                        html = staff_pay_html(int(num(qs.get("pay")[0])), adm_, S)
                    else:
                        f_, t_ = _staff_range(qs)
                        d_ = staff_invoice_data(int(num((qs.get("staff_id", ["0"])[0]))), f_, t_, admin=adm_)
                        html = staff_invoice_html(d_, S)
                return self._send(200, html, "text/html; charset=utf-8")
            m = re.match(r"^/print/(thermal|a4)/(\d+)$", path)
            if m:
                with LOCK:
                    u = self._user()
                    if not u:
                        return self._send(401, "Login karein", "text/plain; charset=utf-8")
                    b = get_bill(u, int(m.group(2)))
                    S = settings()
                    doc = q("SELECT * FROM doctors WHERE id=?", (b["doctor_id"],), one=True)
                    if "cost" in b:
                        pass
                    ov = {}
                    try:
                        ov = json.loads((qs.get("ov", ["{}"])[0]) or "{}")
                        if not isinstance(ov, dict):
                            ov = {}
                    except ValueError:
                        ov = {}
                    if not ov:
                        _r = q("SELECT js FROM bill_a4 WHERE bill_id=?", (b["id"],), one=True)
                        try:
                            ov = json.loads(_r["js"]) if _r else {}
                        except ValueError:
                            ov = {}
                    if m.group(1) == "thermal":
                        html = page_thermal(b, b["items"], S, doc, {k: str(v)[:120] for k, v in ov.items()})
                    else:
                        html = page_a4(b, b["items"], S, doc, {k: str(v)[:120] for k, v in ov.items()})
                return self._send(200, html, "text/html; charset=utf-8")
            if path == "/":
                path = "/index.html"
            fp = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
            if not fp.startswith(STATIC) or not os.path.isfile(fp):
                return self._send(404, "Not found", "text/plain")
            with open(fp, "rb") as fh:
                self._send(200, fh.read(), MIME.get(os.path.splitext(fp)[1], "application/octet-stream"))
        except ApiError as e:
            self._send(e.code, {"error": e.msg})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._send(500, {"error": "Server mein masla: %s" % e})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


# ---------------------------------------------------------------- self-signed HTTPS cert (pure python, no openssl needed)
def _der(tag, body):
    n = len(body)
    if n < 128:
        l = bytes([n])
    else:
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        l = bytes([0x80 | len(b)]) + b
    return bytes([tag]) + l + body


def _dint(v):
    b = v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big")
    return _der(2, b)


def _is_prime(n):
    if n < 2:
        return False
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(24):
        a = secrets.randbelow(n - 3) + 2
        x_ = pow(a, d, n)
        if x_ in (1, n - 1):
            continue
        for _ in range(r - 1):
            x_ = pow(x_, 2, n)
            if x_ == n - 1:
                break
        else:
            return False
    return True


def _gen_prime(bits):
    while True:
        c = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if _is_prime(c):
            return c


def make_self_signed(ips):
    e = 65537
    while True:
        p, q_ = _gen_prime(1024), _gen_prime(1024)
        phi = (p - 1) * (q_ - 1)
        if p != q_ and math.gcd(e, phi) == 1:
            break
    n, d = p * q_, pow(e, -1, phi)
    key = _der(0x30, b"".join(_dint(v) for v in (0, n, e, d, p, q_, d % (p - 1), d % (q_ - 1), pow(q_, -1, p))))
    oid_rsa = _der(6, bytes.fromhex("2a864886f70d010101"))
    sigalg = _der(0x30, _der(6, bytes.fromhex("2a864886f70d01010b")) + _der(5, b""))
    name = _der(0x30, _der(0x31, _der(0x30, _der(6, bytes.fromhex("550403")) + _der(0x0c, b"Qadam MedStore"))))
    t0 = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=1)
    t1 = t0 + datetime.timedelta(days=3650)
    val = _der(0x30, _der(0x17, t0.strftime("%y%m%d%H%M%SZ").encode()) + _der(0x18, t1.strftime("%Y%m%d%H%M%SZ").encode()))
    spki = _der(0x30, _der(0x30, oid_rsa + _der(5, b"")) + _der(3, b"\x00" + _der(0x30, _dint(n) + _dint(e))))
    sans = _der(0x82, b"localhost")
    for ip in ips:
        try:
            sans += _der(0x87, bytes(int(o) for o in ip.split(".")))
        except ValueError:
            pass
    ext = _der(0xa3, _der(0x30,
                          _der(0x30, _der(6, bytes.fromhex("551d11")) + _der(4, _der(0x30, sans))) +
                          _der(0x30, _der(6, bytes.fromhex("551d13")) + _der(1, b"\xff") + _der(4, _der(0x30, b"")))))
    tbs = _der(0x30, _der(0xa0, _dint(2)) + _dint(secrets.randbits(63) + 1) + sigalg + name + val + name + spki + ext)
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(tbs).digest()
    k = (n.bit_length() + 7) // 8
    em = b"\x00\x01" + b"\xff" * (k - len(digest) - 3) + b"\x00" + digest
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    cert = _der(0x30, tbs + sigalg + _der(3, b"\x00" + sig))
    pem = lambda lab, b: "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (lab, "\n".join(base64.encodebytes(b).decode().replace("\n", "")[i:i + 64] for i in range(0, len(base64.b64encode(b)), 64)), lab)
    return pem("CERTIFICATE", cert), pem("RSA PRIVATE KEY", key)


def https_context():
    import ssl
    cf, kf, ipf = os.path.join(DATA, "https_cert.pem"), os.path.join(DATA, "https_key.pem"), os.path.join(DATA, "https_cert.ip")
    ip = lan_ip()
    try:
        same = os.path.exists(cf) and os.path.exists(kf)     # 5.11: IP badalne par cert nahi badalta (peers pin karte hain)
    except OSError:
        same = False
    if not same:
        cpem, kpem = make_self_signed([ip, "127.0.0.1"])
        open(cf, "w").write(cpem)
        open(kf, "w").write(kpem)
        open(ipf, "w").write(ip)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cf, kf)
    return ctx


HTTPS_ACTIVE = [0]


def start_https():
    if os.environ.get("MEDSTORE_NO_HTTPS"):
        return
    try:
        hp = int(os.environ.get("HTTPS_PORT") or (PORT + 363))
        hs = ThreadingHTTPServer(("0.0.0.0", hp), H)
        hs.socket = https_context().wrap_socket(hs.socket, server_side=True)
        threading.Thread(target=hs.serve_forever, daemon=True).start()
        HTTPS_ACTIVE[0] = hp
        return hp
    except Exception as e:
        print("HTTPS shuru nahi hua:", e)
        return 0


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"



def demo_boot():
    """Sirf Oracle ka EK demo (MEDSTORE_DEMO=1): keys sirf environment se aati hain (kabhi file/zip mein nahi) aur demo data hamesha aaj ke hisaab se taza lagta hai."""
    if os.environ.get("MEDSTORE_DEMO") != "1":
        return
    for env_k, k in (("DEMO_GEMINI_KEY", "gemini_key"), ("DEMO_SMTP_USER", "smtp_user"), ("DEMO_SMTP_PASS", "smtp_pass")):
        v = (os.environ.get(env_k) or "").strip()
        if v:
            _put_raw(k, v)
    if (os.environ.get("DEMO_SMTP_USER") or "").strip():
        _put_raw("smtp_host", "smtp.gmail.com")
        _put_raw("smtp_port", "587")
        frm = (os.environ.get("DEMO_SMTP_FROM") or "Qadam Tech Solutions").strip()
        _put_raw("smtp_from", "%s <%s>" % (frm, os.environ["DEMO_SMTP_USER"].strip()) if "<" not in frm else frm)
    try:
      with LOCK:
        if not demo_status()["installed"]:
            a = q("SELECT * FROM users WHERE role='admin' ORDER BY id LIMIT 1", one=True)
            if a:
                demo_install(dict(a))
    except Exception as e:
        print("demo data nahi lagi:", e)


# ---------------------------------------------------------------- live sync (5.8): PC ke beech two-way sync (medsync.py)
# Sirf admin. Firebase (Firestore + Auth) par ops; internet band ho to kaam local outbox mein jama hota hai.
def sync_fs_base():
    return os.environ.get("MEDSTORE_FIRESTORE_BASE") or "https://firestore.googleapis.com/v1"


def sync_identity_base():
    return os.environ.get("MEDSTORE_IDENTITY_BASE") or "https://identitytoolkit.googleapis.com/v1"


# 5.11 schedule: app khulne par, login par (5 min mein ek dafa) aur phir har 20 minute. Real-time sirf same Wi-Fi par (LAN).
SYNC_PERIOD = max(5, int(os.environ.get("MEDSTORE_SYNC_EVERY") or 1200))       # away sync, seconds (test mein chhota)
SYNC_LOGIN_GAP = max(0, int(os.environ.get("MEDSTORE_SYNC_LOGIN_GAP") or 300))  # login par dobara sync ke beech gap
SYNC_STATE = {"due": 0.0, "last": 0.0, "active": True, "reason": ""}
SYNC_WAKE = threading.Event()


def sync_kick(reason):
    """App khulne par ("open") ya login par ("login", SYNC_LOGIN_GAP se pehle nahi) away sync jaldi chalta hai."""
    now_ = time.time()
    if reason == "login" and now_ - SYNC_STATE["last"] < SYNC_LOGIN_GAP:
        return False
    SYNC_STATE["due"], SYNC_STATE["reason"] = now_, reason
    SYNC_WAKE.set()
    return True


def set_sync_active(on):
    """Phone: app background mein jaye to sync ruk jata hai; foreground par chalu. PC par hamesha on."""
    SYNC_STATE["active"] = bool(on)
    if on:
        sync_kick("open")


def sync_loop():
    """Away sync: app khulte hi (20 second baad), phir har SYNC_PERIOD second. Login aur 'Abhi sync' ise jaldi chalate hain.
    Internet band ho to ruk jata hai; local kaam (billing) par koi asar nahi."""
    SYNC_STATE["due"] = time.time() + min(20, SYNC_PERIOD)     # app khula: pehla round 20 second baad
    while True:
        SYNC_WAKE.wait(5)
        SYNC_WAKE.clear()
        now_ = time.time()
        if not SYNC_STATE["active"] or now_ < SYNC_STATE["due"]:
            continue
        try:
            if cut_off_for(sync_fs_base()):
                SYNC_STATE["due"] = now_ + 5
                continue
            with LOCK:
                on = SYNC._on()
            if not on:                  # sync band: timer nahi chalta; on hote hi (sync_kick "on") round chalega
                SYNC_STATE["due"] = now_ + 5
                continue
            SYNC_STATE["due"] = now_ + SYNC_PERIOD
            SYNC_STATE["last"] = now_
            SYNC.cycle_if_on()
        except Exception as e:  # noqa: BLE001 - network ya DB ki koi galti loop ko na roke
            SYNC.note_error(e)


def sync_status_payload():
    with LOCK:
        S = SYNC._settings()
    st = SYNC.status(S)
    st["internet_cutoff"] = cutoff_on()
    st["lan_addr"] = ("https://%s:%d" % (lan_ip(), HTTPS_ACTIVE[0])) if HTTPS_ACTIVE[0] else ""
    st["schedule"] = {"period_s": SYNC_PERIOD, "login_gap_s": SYNC_LOGIN_GAP, "active": SYNC_STATE["active"],
                      "reason": SYNC_STATE["reason"],
                      "next_in_s": max(0, int(SYNC_STATE["due"] - time.time())) if SYNC_STATE["due"] else 0}
    return st


def _sync_folder_only():
    """5.16: sync runs on the Google Drive folder alone: no Firebase project or API key saved, and a folder is set."""
    S_ = SYNC._settings()
    return not (S_.get("sync_project") or S_.get("sync_api_key")) and bool((S_.get("sync_drive_dir") or "").strip())


def sync_on_folder():
    """5.16: sync on with the Drive folder only. Caller holds LOCK and commits. If another device's sync file for this
    store is already in the folder, this device's own rows are the baseline (not sent), the same as joining a Firebase
    store that already has data (join_baseline)."""
    S2 = SYNC._settings()
    folder = (S2.get("sync_drive_dir") or "").strip()
    store = (S2.get("sync_store") or "").strip()
    if not SYNC.prefix:
        raise ApiError(400, "Pehle is PC ka naam likhein (PC1, PC2...), phir sync on karein")
    if not medsync.valid_store(store):
        raise ApiError(400, "Store ka naam 2 se 64 tak: harf, number, - ya _ (sab devices par ek hi)")
    if not os.path.isdir(folder):
        raise ApiError(400, "Google Drive folder nahi mila. Pehle folder chunein.")
    msg = SYNC.enable_check(store)
    if msg:
        raise ApiError(400, msg)
    if not SYNC._meta("store_bound") and SYNC.folder_has_store(folder, store):
        SYNC.join_baseline()
    SYNC.bind_store(store)
    x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_on','1')")
    SYNC.resume()
    SYNC.flush_local()


def sync_config(body, u):
    """Settings > Live sync: Firebase project, Web API key, store, PC ka naam, on/off. Google sign-in g_sync_start se."""
    changed = []
    with LOCK:
        if "prefix" in body:
            p = str(body.get("prefix") or "").strip().upper()
            if p and not medsync.valid_prefix(p):
                raise ApiError(400, "PC ka naam sirf harf aur numbers, 8 tak (jaise PC1)")
            if p != SYNC.prefix:
                if SYNC._meta("store_bound"):
                    raise ApiError(400, "Store chal raha hai, is PC ka naam ab nahi badal sakte")
                SYNC.set_device(p)
                medsync.update_device(SYNC_DEVICE_PATH, device_id=SYNC.dev, prefix=p)
                CONN.commit()
                changed.append("prefix")
        if "project" in body:
            v = str(body.get("project") or "").strip()
            if v and not re.fullmatch(r"[a-z][a-z0-9-]{4,38}", v):
                raise ApiError(400, "Firebase project ID galat hai (chhote harf, number aur -, jaise medstore-pc-123)")
            x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_project',?)", (v,))
            changed.append("project")
        if "store" in body:
            v = str(body.get("store") or "").strip()
            if v and not medsync.valid_store(v):
                raise ApiError(400, "Store ka naam 2 se 64 tak: harf, number, - ya _")
            x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_store',?)", (v,))
            changed.append("store")
        if "api_key" in body:
            v = str(body.get("api_key") or "").strip()
            if not v.startswith("•"):          # masked value (••••abcd) dobara nahi likhte
                if v and not re.fullmatch(r"[A-Za-z0-9_-]{10,100}", v):
                    raise ApiError(400, "Firebase Web API key galat lagti hai")
                x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_api_key',?)", (v,))
                changed.append("api_key")
        if "drive_dir" in body and not globals().get("PHONE_APP"):   # 5.16: a phone's folder is chosen on the phone only
            # 5.11: Google Drive folder (PC par path). Khali = folder band. Likhne ki ijazat ek chhoti file se dekhte hain.
            v = str(body.get("drive_dir") or "").strip().strip('"')
            if v:
                if not os.path.isdir(v):
                    raise ApiError(400, "Ye folder nahi mila. Google Drive wala folder ka poora path likhein (PC par).")
                probe = os.path.join(v, ".medstore-probe-%s" % secrets.token_hex(4))
                try:
                    with open(probe, "w", encoding="utf-8") as fh:
                        fh.write("ok")
                    os.remove(probe)
                except OSError:
                    raise ApiError(400, "Is folder mein likhne ki ijazat nahi mili. Folder ka access dekhein.")
            x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_drive_dir',?)", (v,))
            changed.append("drive_dir")
        if "on" in body:
            want = body.get("on") in (True, 1, "1", "true")
            if want and _sync_folder_only():
                sync_on_folder()                # 5.16: Google Drive folder only (no Firebase)
                changed.append("on")
                sync_kick("on")
            elif want:
                S2 = SYNC._settings()
                if not SYNC.prefix:
                    raise ApiError(400, "Pehle is PC ka naam likhein (PC1, PC2...), phir sync on karein")
                if not (S2.get("sync_project") and S2.get("sync_api_key") and S2.get("sync_store")):
                    raise ApiError(400, "Pehle Firebase project, Web API key aur store ka naam save karein")
                if not S2.get("sync_refresh") or not S2.get("sync_uid"):
                    raise ApiError(400, "Pehle 'Google se jorein' dabayein")
                tr = SYNC.ensure_transport(S2)
                if tr is None:
                    raise ApiError(400, "Sync ki settings adhoori hain")
                msg = SYNC.enable_check(S2["sync_store"])
                if msg:
                    raise ApiError(400, msg)
                try:
                    fresh = not SYNC._meta("store_bound")
                    with unlocked_all():     # Firebase ka jawab aane tak app ka lock khula rahe (offline PC par bhi)
                        tr.ensure_store(S2["sync_uid"])
                        has_data = fresh and next(tr.iter_ops(medsync._ts_string(0), page=1), None) is not None
                    # store mein pehle se data hai: is PC ke default settings/rows store ko overwrite na karein
                    if has_data:
                        SYNC.join_baseline()
                except medsync.SyncError as e:
                    raise ApiError(502, "Firebase store tak nahi pahunch saka (%s). Project, store ka naam aur Google sign-in dekhein." % e)
                SYNC.bind_store(S2["sync_store"])
                x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_on','1')")
                SYNC.resume()
                SYNC.flush_local()      # is PC ka sara data outbox mein (shadow se farq dekh kar); phir cycle chalta hai
                changed.append("on")
                sync_kick("on")         # sync abhi on hua: pehla round jaldi (5 second ke andar)
            else:
                x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_on','0')")
                changed.append("off")
        audit(u["username"], "sync_config", ",".join(changed) or "no change")
    return sync_status_payload()


def g_sync_start(u):
    """Sync ke liye Google sign-in. Firebase ko Google ka ID token chahiye (Drive wale refresh token se alag)."""
    need_admin(u)
    cid, sec = g_cfg()
    if not cid:
        raise ApiError(400, "Google ka setup nahi hai (vendor_info.json mein google_client_id)")
    if not (sec or g_relay_ok()):
        raise ApiError(400, "Pehle is PC ko Oracle se link karein (Settings > Online link), phir 'Google se jorein' dabayein")
    if not sec and oracle_up() is False:
        raise ApiError(502, ORACLE_DOWN_MSG)
    ver = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(16)
    now_ = time.time()
    for k in [k for k, v in G_PENDING.items() if now_ - v[1] > 900]:
        G_PENDING.pop(k, None)
    G_PENDING[state] = (ver, now_, "sync")
    chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).decode().rstrip("=")
    return {"url": g_url("auth") + "?" + urlencode({
        "client_id": cid, "redirect_uri": g_redirect(), "response_type": "code", "scope": "openid email", "state": state,
        "code_challenge": chal, "code_challenge_method": "S256", "prompt": "select_account"})}


def g_sync_callback(code, pend):
    """Google ne code diya: ID token leke Firebase session banate hain (refresh token + uid settings mein)."""
    if cut_off_for(sync_identity_base()):
        return "Internet band hai (Settings > Internet cutoff). Band karke dobara 'Google se jorein' dabayein."
    try:
        tok = g_token_form({"code": code, "redirect_uri": g_redirect(), "grant_type": "authorization_code", "code_verifier": pend[0]})
        idt = str(tok.get("id_token") or "")
        part = idt.split(".")[1]
        info = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode())
    except Exception:
        return "Google ne code qabool nahi kiya. Dobara koshish karein."
    with LOCK:
        key = str(SYNC._settings().get("sync_api_key") or "")
    if not key:
        return "Pehle Settings > Live sync mein Firebase Web API key save karein, phir 'Google se jorein' dabayein."
    try:
        sess = medsync.sign_in_google(key, idt, base=sync_identity_base())
    except medsync.SyncError:
        return ("Firebase ne Google sign-in qabool nahi kiya. Firebase project mein Google sign-in on ho aur "
                "is software ka Google client ID us mein add ho.")
    email = str(info.get("email") or "")
    with LOCK:
        x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_refresh',?)", (sess["refresh_token"],))
        x("INSERT OR REPLACE INTO settings(k,v) VALUES('sync_uid',?)", (sess["uid"],))
        audit("google", "sync_signin", email)
    return "Google jur gaya (%s). Ab Settings > Live sync mein sync on karein. Ye tab band kar dein." % email


LAN_FP = [None]


def lan_own_fp():
    """sha256 of this PC's HTTPS certificate (DER). Paired devices pin it. The certificate does not change with the IP."""
    if LAN_FP[0] is None:
        try:
            import ssl as _ssl
            with open(os.path.join(DATA, "https_cert.pem"), encoding="utf-8") as fh:
                LAN_FP[0] = hashlib.sha256(_ssl.PEM_cert_to_DER_cert(fh.read())).hexdigest()
        except (OSError, ValueError):
            return ""
    return LAN_FP[0]


def lan_route(method, path, qs, raw, headers, remote_ip, target):
    """5.11: device-to-device. Pairing needs the 6-digit code (no login). Pull and push need the link signature,
    which covers the exact request target and the body bytes. Returns (HTTP status, reply)."""
    if method == "POST" and path == "/api/sync/lan/pair":
        try:
            j = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return 400, {"error": "Pairing ka message galat hai"}
        if not isinstance(j, dict):
            return 400, {"error": "Pairing ka message galat hai"}
        step = str(j.get("step"))
        if step == "1":
            return 200, SYNC.pair_hello(j, lan_own_fp(), HTTPS_ACTIVE[0] or 0)
        if step == "2":
            return 200, SYNC.pair_finish(j, lan_own_fp(), remote_ip)
        return 400, {"error": "Pairing ka step galat hai"}
    if path in ("/api/sync/lan/pull", "/api/sync/lan/push"):
        peer = SYNC.lan_check(method, target, headers.get("X-MS-Dev", ""), headers.get("X-MS-Ts", ""),
                              headers.get("X-MS-Sig", ""), raw)
        if peer is None:
            return 403, {"error": "Ye device is PC se paired nahi hai (ya signature galat hai)"}
        if path == "/api/sync/lan/pull":
            try:
                after = int((qs.get("after") or ["0"])[0] or 0)
            except ValueError:
                after = 0
            return 200, SYNC.lan_pull(peer["dev"], after)
        try:
            j = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return 400, {"error": "galat data"}
        ops = j.get("ops") if isinstance(j, dict) else None
        if not isinstance(ops, list):
            return 400, {"error": "galat data"}
        return 200, {"ok": True, "new": SYNC.lan_apply([o for o in ops if isinstance(o, str)], peer["dev"])}
    return 404, {"error": "Ye rasta nahi mila"}


LAN_DISC_PORT = int(os.environ.get("MEDSTORE_LAN_DISC_PORT") or (PORT + 365))       # "kaun hai" ka UDP port
LAN_DISC_PORTS = [int(x) for x in (os.environ.get("MEDSTORE_LAN_DISC_PORTS") or str(LAN_DISC_PORT)).split(",")
                  if x.strip().isdigit()]
LAN_DISC_TARGETS = [x.strip() for x in (os.environ.get("MEDSTORE_LAN_DISC_TARGETS") or "255.255.255.255").split(",")
                    if x.strip()]


def lan_loop():
    """5.11: same-Wi-Fi link. Har LAN_TICK second: jo paired device jawab de usse round; na de to LAN_BACKOFF baad.
    Do dafa na mile to Wi-Fi par dhoondhta hai (address badal gaya ho). Internet cutoff ka LAN par asar nahi.
    Phone par app background mein ho to ruk jata hai."""
    while True:
        time.sleep(medsync.LAN_TICK)
        if not SYNC_STATE["active"]:
            continue
        try:
            SYNC.lan_tick(disc_ports=LAN_DISC_PORTS, disc_targets=LAN_DISC_TARGETS)
        except Exception as e:  # noqa: BLE001 - LAN ki koi galti loop ko na roke
            SYNC.note_error(e)


def lan_disc_loop():
    """5.11: answers 'who is there' on this Wi-Fi, only while sync is on. The reply has name, device id and HTTPS
    port, no secret. A device that moved is found this way; the certificate pin still decides what is trusted."""
    try:
        us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        us.bind(("0.0.0.0", LAN_DISC_PORT))
    except OSError as e:
        print("LAN search shuru nahi hui (port %d): %s" % (LAN_DISC_PORT, e))
        return
    while True:
        try:
            data, addr = us.recvfrom(256)
        except OSError:
            time.sleep(1)
            continue
        if data != medsync.LAN_DISC_MSG:
            continue
        with LOCK:      # database ko sirf LOCK ke andar chhuein (baqi server ki tarah)
            on = SYNC._on()
            store = SYNC._meta("store_bound") or ""
            name = SYNC._my_name()
        if not on:
            continue
        reply = json.dumps({"dev": SYNC.dev, "name": name, "port": HTTPS_ACTIVE[0] or 0,
                            "store": store}).encode("utf-8")
        try:
            us.sendto(reply, addr)
        except OSError:
            pass


def sync_api(method, path, body, u):
    need_admin(u)
    if path == "/api/sync/status" and method == "GET":
        return sync_status_payload()
    if path == "/api/sync/config" and method == "POST":
        return sync_config(body, u)
    if path == "/api/sync/signin" and method == "POST":
        return g_sync_start(u)
    if path == "/api/sync/now" and method == "POST":
        net_guard(sync_fs_base())
        SYNC_STATE["last"] = time.time()             # ye round ho gaya: agla 20 minute baad (login gap bhi isi se)
        SYNC_STATE["due"] = time.time() + SYNC_PERIOD
        with unlocked():            # ek round internet par chalta hai: baqi app (billing) is dauran nahi ruki rehti
            try:
                SYNC.cycle_if_on()
            except Exception as e:  # noqa: BLE001 - net band ho to error status mein dikhta hai, 500 nahi
                SYNC.note_error(e)
        return sync_status_payload()
    if path == "/api/sync/pair/open" and method == "POST":
        try:
            secs = SYNC.pair_open(str(body.get("code") or "").strip())
        except medsync.PairRefused as e:
            raise ApiError(e.status, str(e))
        audit(u["username"], "sync_pair_open", "")
        st = sync_status_payload()
        st["open_s"] = secs
        return st
    if path == "/api/sync/pair/join" and method == "POST":
        addr = str(body.get("addr") or "").strip()
        try:
            port = int(body.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if not re.fullmatch(r"[A-Za-z0-9.-]{3,255}", addr) or not (1 <= port <= 65535):
            raise ApiError(400, "Host ka address aur port likhein (jaise 192.168.1.10 aur 8443)")
        try:
            with unlocked():     # network par host ka jawab aane tak app khuli rahe
                res = SYNC.pair_join(addr, port, str(body.get("code") or "").strip(), lan_own_fp(), HTTPS_ACTIVE[0] or 0)
        except medsync.PairRefused as e:
            raise ApiError(e.status, str(e))
        except medsync.SyncError as e:
            raise ApiError(502, "Host tak nahi pahunch saka (%s). Address, port aur same Wi-Fi dekhein." % e)
        audit(u["username"], "sync_pair_join", res.get("name", ""))
        return sync_status_payload()
    if path == "/api/sync/pair/remove" and method == "POST":
        dev = str(body.get("dev") or "")
        SYNC.unpair(dev)
        audit(u["username"], "sync_pair_remove", dev[:8])
        return sync_status_payload()
    raise ApiError(404, "Ye sync ka rasta nahi mila")


# 5.9: payments ko har entry point par bind karte hain (server ya phone build), phir poller chalta hai
payhub.bind(CONN=CONN, LOCK=LOCK, q=q, now=now, num=num, settings=settings, audit=audit, need=need,
            need_admin=need_admin, bill_due=bill_due, settled=settled, vmark=vmark, create_bill=create_bill,
            cancel_bill=cancel_bill, ApiError=ApiError, PAY_METHODS=PAY_METHODS, guard=guard)
payhub.start()


if __name__ == "__main__":
    lock_folders()
    threading.Thread(target=demo_boot, daemon=True).start()   # server pehle chalu, demo data peeche lagta hai (slow VM par bhi demo foran khule)
    threading.Thread(target=hl_worker, daemon=True).start()   # hospital link ki outbox (link band ho to kuch nahi karta)
    threading.Thread(target=live_backup_loop, daemon=True).start()
    threading.Thread(target=backup_loop, daemon=True).start()
    threading.Thread(target=scan_loop, daemon=True).start()
    threading.Thread(target=invoice_worker_loop, daemon=True).start()   # 5.8: invoice queue (AI/internet na ho to baad mein khud parhi jati hai)
    threading.Thread(target=update_loop, daemon=True).start()
    threading.Thread(target=tunnel_print_loop, daemon=True).start()
    threading.Thread(target=register_loop, daemon=True).start()
    fbr_recover_start()
    threading.Thread(target=fbr_loop, daemon=True).start()
    threading.Thread(target=vpush_loop, daemon=True).start()
    threading.Thread(target=sync_loop, daemon=True).start()    # 5.11: app khulne par, login par, phir har 20 minute (MEDSTORE_SYNC_EVERY)
    threading.Thread(target=lan_loop, daemon=True).start()     # 5.11: same Wi-Fi par har 5 second (paired device jawab de)
    links_restart()   # 5.9: scanner TCP / COM settings se (server kholne se pehle)
    srv = ThreadingHTTPServer((os.environ.get("MEDSTORE_BIND", "0.0.0.0"), PORT), H)
    HPORT = start_https()
    if HPORT:
        threading.Thread(target=lan_disc_loop, daemon=True).start()   # 5.11: Wi-Fi par dhoondhne ka jawab
    print("=" * 56)
    print(" Medical Store Software chal raha hai")
    print(" Is PC par:        http://localhost:%d" % PORT)
    print(" Data folder: %s" % DATA)
    print(" Dusre device par: http://%s:%d" % (lan_ip(), PORT))
    print(" Bahar ke logon ka link: https://qadammedstore.duckdns.org (Oracle chal raha ho tab). Band ho to neeche wala Cloudflare link dein.")
    if HPORT:
        print(" Phone ka camera scanner: https://%s:%d/scan.html  (pehli dafa 'Advanced > Continue' dabayein)" % (lan_ip(), HPORT))
    print(" Version %s | Pehla login: admin / admin123 (foran password badlein)" % APP_VERSION)
    print(" Scanner folder: %s" % (settings().get("scan_inbox") or os.path.join(DATA, "scan_inbox")))
    print(" Band karne ke liye is window mein Ctrl+C dabayein")
    print("=" * 56)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
