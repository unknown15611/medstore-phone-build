"""MedStore 5.9: payments.

Ye module ye karta hai:
- JazzCash / EasyPaisa payment request: cashier customer ka number daalta hai, software gateway ko request bhejta
  hai, customer phone par PIN daalta hai, aur software status check karke payment khud detect karta hai
  (approve hote hi bill save ho jata hai).
- Card machine / bank / online: reference (RRN / slip) bill par darj hota hai; duplicate reference rok diya jata hai.
- Hisaab: hand (cash), har account (card, JazzCash, EasyPaisa, bank, online), security locker, owner.
  Locker aur owner ke transfers record hote hain; owner unhe confirm karta hai.
- Reverse: payment wapas (bill cancel, ya paid kam), aur CONFLICT wali payment ka refund confirm.

Tap ka koi bhi tareeqa (phone ya card par tap) is module mein nahi hai.
Card number kabhi store nahi hota. Mobile sirf masked store hota hai. Merchant secrets pay_secret table mein
rehte hain: admin likhta hai, UI ko kabhi wapas nahi jate.

Mode 'sim' (default): koi network call nahi; test ke liye simulator buttons.
Mode 'live': merchant credentials Settings > Payments mein. Gateway ke field names aur response codes public
integration examples se liye gaye hain. Live use se pehle merchant ke official sandbox docs se verify karna zaroori hai.
"""
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

WALLET = ("jazzcash", "easypaisa")
NONCASH = ("card", "jazzcash", "easypaisa", "bank", "online")
BUCKETS = {"hand": "Hand (cash)", "locker": "Security locker", "owner": "Owner ke paas",
           "acct_card": "Card machine", "acct_jazzcash": "JazzCash", "acct_easypaisa": "EasyPaisa",
           "acct_bank": "Bank transfer", "acct_online": "Online", "acct_other": "Doosra"}
ACCOUNTS = [k for k in BUCKETS if k.startswith("acct_")]
METHOD_BUCKET = {"cash": "hand", "card": "acct_card", "jazzcash": "acct_jazzcash", "easypaisa": "acct_easypaisa",
                 "bank": "acct_bank", "online": "acct_online"}
MOVE_FROM = ["hand", "locker"] + ACCOUNTS
MOVE_TO = ["locker", "owner"]
FLAG_DEFAULTS = {"feat_wallet_request": "1", "feat_manual_ref": "1", "feat_payment_ledger": "1",
                 "feat_locker": "1", "ep_sync_approve": "0"}
URL_KEYS = ("jc_url", "jc_inquire_url", "ep_request_url", "ep_inquire_url")
SECRET_KEYS = ("jc_password", "jc_salt", "ep_credentials")
JC_URL = {"sandbox": "https://sandbox.jazzcash.com.pk/ApplicationAPI/API/2.0/Payment/DoTransaction",
          "live": "https://payments.jazzcash.com.pk/ApplicationAPI/API/2.0/Payment/DoTransaction"}
JC_INQ_URL = {"sandbox": "https://sandbox.jazzcash.com.pk/ApplicationAPI/API/PaymentInquiry/Inquire",
              "live": "https://payments.jazzcash.com.pk/ApplicationAPI/API/PaymentInquiry/Inquire"}
LATE_MIN = 30      # timeout / cancel ke baad itne minute tak late approval dekhi jati hai (live)
POLL_SEC = 3       # background poller ka waqfa
INQ_GAP = 5        # ek request ke liye gateway inquiry ke beech kam az kam itne second
MAX_PIN_FAILS = 5
LOCK_SEC = 300

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS pay_txn(
        id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, mode TEXT NOT NULL,
        amount REAL NOT NULL, mobile_mask TEXT DEFAULT '', gateway_ref TEXT DEFAULT '',
        provider_txn TEXT DEFAULT '', client_id TEXT DEFAULT '', bill_id INTEGER, bill_no TEXT DEFAULT '',
        status TEXT NOT NULL, cart_json TEXT DEFAULT '', user TEXT DEFAULT '', created TEXT NOT NULL,
        updated TEXT NOT NULL, expires TEXT DEFAULT '', superseded INTEGER DEFAULT 0, note TEXT DEFAULT '')""",
    "CREATE INDEX IF NOT EXISTS pay_txn_status ON pay_txn(status, updated)",
    "CREATE INDEX IF NOT EXISTS pay_txn_client ON pay_txn(client_id)",
    "CREATE INDEX IF NOT EXISTS pay_txn_created ON pay_txn(created)",
    "CREATE UNIQUE INDEX IF NOT EXISTS pay_txn_once ON pay_txn(provider, provider_txn) "
    "WHERE status IN ('APPROVED','REVERSED') AND provider_txn<>''",
    """CREATE TABLE IF NOT EXISTS pay_move(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT NOT NULL, from_b TEXT NOT NULL, to_b TEXT NOT NULL,
        amount REAL NOT NULL, note TEXT DEFAULT '', user TEXT DEFAULT '', confirmed INTEGER DEFAULT 0,
        confirmed_by TEXT DEFAULT '', confirmed_at TEXT DEFAULT '')""",
    "CREATE INDEX IF NOT EXISTS pay_move_created ON pay_move(created)",
    "CREATE TABLE IF NOT EXISTS pay_secret(k TEXT PRIMARY KEY, v TEXT)",
]

_D = {}                 # server.py se bind() ke zariye helpers
_READY = [False]
_STARTED = [False]
_UCACHE = {}            # pay_txn id -> cashier ka user dict (approval ke waqt bill isi ke naam se banta hai)
_INQ_AT = {}            # pay_txn id -> aakhri gateway inquiry ka waqt (time.time)
_PIN = {"fails": 0, "since": 0.0}


def bind(**kw):
    _D.update(kw)
    _READY[0] = False


def _err(code, msg):
    return _D["ApiError"](code, msg)


def _ensure():
    """LOCK ke andar. Tables pehli dafa banate hain."""
    if _READY[0]:
        return
    for sql in SCHEMA:
        _D["CONN"].execute(sql)
    _D["CONN"].commit()
    _READY[0] = True


def _now():
    return _D["now"]()


def _shift(s, sec):
    try:
        base = time.mktime(time.strptime(str(s), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        base = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base + sec))


def _plus(sec):
    return _shift(_now(), sec)


def _money(v):
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _txt(v, n):
    return " ".join(str(v if v is not None else "").split())[:n]


def _digits(v):
    return re.sub(r"\D", "", str(v or ""))


def _id(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        raise _err(400, "ID galat hai")


def _first(qs, key):
    v = (qs or {}).get(key)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    return "" if v is None else str(v)


# ---------- settings / secrets (DB se seedha; server ki settings() par depend nahi) ----------

def _cfg(k, d=""):
    r = _D["q"]("SELECT v FROM settings WHERE k=?", (k,), one=True)
    v = (r or {}).get("v")
    return d if v is None else str(v)


def _flag(k):
    return _cfg(k, FLAG_DEFAULTS.get(k, "0")) == "1"


def _need_flag(name, msg):
    if not _flag(name):
        raise _err(403, msg)


def _set_setting(k, v):
    _D["CONN"].execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, str(v)))


def _secret(k):
    r = _D["q"]("SELECT v FROM pay_secret WHERE k=?", (k,), one=True)
    return (r or {}).get("v") or ""


def _set_secret(k, v):
    if v:
        _D["CONN"].execute("INSERT OR REPLACE INTO pay_secret(k,v) VALUES(?,?)", (k, v))
    else:
        _D["CONN"].execute("DELETE FROM pay_secret WHERE k=?", (k,))


def _mode():
    return "live" if _cfg("pay_mode", "sim") == "live" else "sim"


def _timeout_sec():
    try:
        v = int(float(_cfg("pay_timeout_sec", "180")))
    except ValueError:
        v = 180
    return min(900, max(60, v))


def _gw_cfg(provider):
    if provider == "jazzcash":
        env = _cfg("jc_env", "sandbox")
        return {"merchant_id": _cfg("jc_merchant_id"), "password": _secret("jc_password"),
                "salt": _secret("jc_salt"), "url": _cfg("jc_url") or JC_URL.get(env, JC_URL["sandbox"]),
                "inq": _cfg("jc_inquire_url") or JC_INQ_URL.get(env, JC_INQ_URL["sandbox"])}
    return {"store_id": _cfg("ep_store_id"), "credentials": _secret("ep_credentials"),
            "request_url": _cfg("ep_request_url"), "inquire_url": _cfg("ep_inquire_url"),
            "sync": _flag("ep_sync_approve")}


def _ready(provider):
    c = _gw_cfg(provider)
    if provider == "jazzcash":
        return bool(c["merchant_id"] and c["password"] and c["salt"] and c["url"])
    return bool(c["store_id"] and c["request_url"])


# ---------- gateway adapters (network LOCK se BAHAR chalta hai) ----------

def jc_hash(fields, salt):
    """pp_SecureHash: HMAC-SHA256 (key = salt) over salt + '&' + values (keys ke alphabetical order mein), uppercase hex."""
    items = sorted((str(k), str(v)) for k, v in fields.items() if k != "pp_SecureHash" and v not in (None, ""))
    msg = salt + "".join("&" + v for _, v in items)
    return hmac.new(salt.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest().upper()


def _http_post(url, payload, headers=None, timeout=60):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, str(v))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
    try:
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except ValueError:
        return dict(urllib.parse.parse_qsl(raw))


def _ts(s):
    return re.sub(r"\D", "", str(s or ""))[:14]


class _SimGateway:
    """Test mode: koi network call nahi. Approval simulator buttons se hoti hai."""

    def send(self, row, mobile, cnic6):
        return {"status": "REQUESTED", "provider_txn": "",
                "message": "Test mode: request simulate hui (asal request nahi gayi)"}

    def inquire(self, row):
        return {"status": "PENDING"}


class _JazzCashGateway:
    """Mobile account (MWALLET). Field names pp_*. Sandbox par verify karein. Approval sirf inquiry se maani jati hai."""

    def __init__(self, c):
        self.c = c

    def _common(self, row):
        return {"pp_Version": "1.1", "pp_MerchantID": self.c["merchant_id"], "pp_Password": self.c["password"],
                "pp_TxnRefNo": row["gateway_ref"]}

    def _post(self, url, f):
        f = dict(f)
        f["pp_SecureHash"] = jc_hash(f, self.c["salt"])
        return _http_post(url, f, timeout=60)

    def send(self, row, mobile, cnic6):
        f = self._common(row)
        f.update({"pp_Language": "EN", "pp_TxnType": "MWALLET", "pp_TxnCurrency": "PKR",
                  "pp_Amount": str(int(round(float(row["amount"]) * 100))),
                  "pp_TxnDateTime": _ts(row["created"]), "pp_TxnExpiryDateTime": _ts(row["expires"]),
                  "pp_BillReference": "MS%06d" % int(row["id"]), "pp_Description": "Medicine bill",
                  "pp_MobileNumber": mobile})
        if cnic6:
            f["pp_CNIC"] = cnic6
        resp = self._post(self.c["url"], f)
        code = str(resp.get("pp_ResponseCode") or "")
        if code == "000":
            return {"status": "REQUESTED", "provider_txn": str(resp.get("pp_RetrievalReferenceNo") or ""),
                    "message": "Request customer ke phone par gayi; PIN ka intezar"}
        return {"status": "FAILED", "provider_txn": "",
                "message": str(resp.get("pp_ResponseMessage") or ("Gateway code " + code))}

    def inquire(self, row):
        resp = self._post(self.c["inq"], self._common(row))
        code = str(resp.get("pp_ResponseCode") or "")
        st = str(resp.get("pp_TxnStatus") or "").strip().lower()
        if code == "000" and st in ("completed", "complete", "success", "approved"):
            return {"status": "APPROVED",
                    "provider_txn": str(resp.get("pp_RetrievalReferenceNo") or row["gateway_ref"])}
        return {"status": "PENDING", "message": str(resp.get("pp_ResponseMessage") or "")}


class _EasyPaisaGateway:
    """Mobile account (MA). Community integration ke mutabiq responseCode '0000' = kamyab.
    Default: request jawab par REQUESTED (approval inquiry ya cashier confirm se). ep_sync_approve=1 ho to jawab hi approve."""

    def __init__(self, c):
        self.c = c

    def _hdr(self):
        return {"credentials": self.c["credentials"]} if self.c.get("credentials") else {}

    def send(self, row, mobile, cnic6):
        body = {"orderId": row["gateway_ref"], "storeId": self.c["store_id"],
                "transactionAmount": "%.2f" % float(row["amount"]), "transactionType": "MA",
                "mobileAccountNo": mobile, "emailAddress": ""}
        resp = _http_post(self.c["request_url"], body, headers=self._hdr(), timeout=65)
        code = str(resp.get("responseCode") or "")
        if code == "0000":
            tid = str(resp.get("transactionId") or "")
            if self.c.get("sync"):
                return {"status": "APPROVED", "provider_txn": tid or row["gateway_ref"], "message": "Gateway: approve"}
            return {"status": "REQUESTED", "provider_txn": tid,
                    "message": "Request customer ke phone par gayi; PIN ka intezar"}
        return {"status": "FAILED", "provider_txn": "", "message": str(resp.get("responseDesc") or ("Code " + code))}

    def inquire(self, row):
        if not self.c.get("inquire_url"):
            return {"status": "PENDING", "message": "Inquiry URL set nahi; transaction ID se confirm karein"}
        body = {"orderId": row["gateway_ref"], "storeId": self.c["store_id"]}
        resp = _http_post(self.c["inquire_url"], body, headers=self._hdr(), timeout=30)
        if str(resp.get("responseCode") or "") == "0000":
            return {"status": "APPROVED", "provider_txn": str(resp.get("transactionId") or row["gateway_ref"])}
        return {"status": "PENDING", "message": str(resp.get("responseDesc") or "")}


def _gateway(provider):
    """LOCK ke andar banayein (DB padhta hai). Network calls LOCK se bahar hoti hain."""
    if _mode() != "live":
        return _SimGateway()
    c = _gw_cfg(provider)
    return _JazzCashGateway(c) if provider == "jazzcash" else _EasyPaisaGateway(c)


# ---------- rows ----------

def _row(tid):
    return _D["q"]("SELECT * FROM pay_txn WHERE id=?", (tid,), one=True)


def _public(r):
    if not r:
        return None
    out = {k: v for k, v in r.items() if k != "cart_json"}
    try:
        cart = json.loads(r.get("cart_json") or "{}")
    except ValueError:
        cart = {}
    if not isinstance(cart, dict):
        cart = {}
    out["items"] = len(cart.get("items") or [])
    out["patient"] = cart.get("patient") or ""
    out["now"] = _now()
    return out


def _set(tid, **f):
    allowed = {"status", "note", "provider_txn", "bill_id", "bill_no", "superseded", "expires"}
    if any(k not in allowed for k in f):
        raise ValueError("pay_txn column allowed nahi")
    f["updated"] = _now()
    cols = list(f)
    _D["CONN"].execute("UPDATE pay_txn SET " + ", ".join("%s=?" % c for c in cols) + " WHERE id=?",
                       [f[c] for c in cols] + [tid])


def _new_ref(provider):
    pre = "T" if provider == "jazzcash" else "MS"
    for _ in range(10):
        ref = pre + time.strftime("%Y%m%d%H%M%S") + "%03d" % secrets.randbelow(1000)
        if not _D["q"]("SELECT id FROM pay_txn WHERE gateway_ref=? LIMIT 1", (ref,), one=True):
            return ref
    return pre + secrets.token_hex(8).upper()


def _mobile(v):
    d = _digits(v)
    if len(d) == 12 and d.startswith("92"):
        d = "0" + d[2:]
    elif len(d) == 10 and d.startswith("3"):
        d = "0" + d
    if len(d) != 11 or not d.startswith("03"):
        raise _err(400, "Mobile number galat hai (03XX XXXXXXX likhein)")
    return d


def _mask(d):
    return "*" * 7 + d[-4:]


def _bill_by_client(cid):
    if not cid:
        return None
    return _D["q"]("SELECT id, bill_no, total, paid, waived, status FROM bills WHERE client_id=?", (cid,), one=True)


def _actor(tid, row):
    """Approval ke waqt bill kis cashier ke naam se bane. Server restart ke baad users table se."""
    u = _UCACHE.get(tid)
    if u:
        return u
    r = _D["q"]("SELECT id, username, name, role, perms, active FROM users WHERE username=?",
                (row["user"],), one=True)
    if not r or not r.get("active"):
        return None
    try:
        r["perms"] = json.loads(r.get("perms") or "[]")
    except ValueError:
        r["perms"] = []
    return r


# ---------- approval / conflict ----------

def _conflict(t, provider_txn, reason):
    """LOCK ke andar. CONFLICT record karke 409 uthata hai: payment mili, bill nahi bana; cashier refund kare."""
    _set(t["id"], status="CONFLICT", provider_txn=provider_txn or "", note=("CONFLICT: " + reason)[:300])
    _D["CONN"].commit()
    _D["audit"]("system", "pay_conflict", "#%d %s" % (t["id"], reason[:120]))
    raise _err(409, "Payment record ho gayi (ref %s) lekin bill nahi bana: %s. Ledger mein refund karein."
               % (provider_txn or "-", reason))


def _bill_for(t, provider_txn, user):
    """Bill banata hai (client_id se idempotent). Cart snapshot ke paid / adv_use waise hi rehte hain."""
    cart = json.loads(t["cart_json"] or "{}")
    cart.pop("pay_pin", None)
    cart.pop("given", None)                     # change ka hisaab cash ka hai, wallet ka nahi
    cart.update({"client_id": t["client_id"], "pay_method": t["provider"], "pay_ref": provider_txn})
    if not _bill_by_client(t["client_id"]):
        _D["create_bill"](user, cart)
    return _bill_by_client(t["client_id"])


def _approve(t, provider_txn, user, auth_note="Approved"):
    """LOCK ke andar. Payment APPROVED karke bill banata hai. Masla ho to CONFLICT (409)."""
    tid = t["id"]
    amt = _money(t["amount"])
    provider_txn = _txt(provider_txn or t["gateway_ref"], 60)
    if t["superseded"] or t["status"] not in ("REQUESTED", "TIMEOUT"):
        _conflict(t, provider_txn, "is bill ki request pehle hi cancel ya badal chuki thi; customer ka paisa aa gaya")
    if _D["q"]("SELECT id FROM pay_txn WHERE provider=? AND provider_txn=? AND status IN ('APPROVED','REVERSED') "
               "AND id<>? LIMIT 1", (t["provider"], provider_txn, tid), one=True):
        _conflict(t, provider_txn, "ye transaction pehle se darj hai")
    if _bill_by_client(t["client_id"]) or _D["q"]("SELECT id FROM pay_txn WHERE client_id=? AND status='APPROVED' "
                                                   "AND id<>? LIMIT 1", (t["client_id"], tid), one=True):
        _conflict(t, provider_txn, "is bill ki payment pehle se save ho chuki hai")
    if _D["q"]("SELECT id FROM bills WHERE pay_ref=? AND pay_method=? AND status NOT IN ('CANCELLED','TEST') LIMIT 1",
               (provider_txn, t["provider"]), one=True):
        _conflict(t, provider_txn, "ye reference pehle se kisi bill par darj hai")
    if user is None:
        _conflict(t, provider_txn, "cashier ka account active nahi hai")
    try:
        b = _bill_for(t, provider_txn, user)
        if not b:
            raise ValueError("bill save nahi hua")
    except Exception as e:
        _D["CONN"].rollback()
        msg = getattr(e, "msg", None) or str(e) or e.__class__.__name__
        _conflict(t, provider_txn, "bill nahi bana (%s)" % msg)
    _set(tid, status="APPROVED", provider_txn=provider_txn, bill_id=b["id"], bill_no=b["bill_no"],
         note=_txt(auth_note, 300))
    _D["CONN"].commit()
    _D["vmark"](b["id"])
    _D["audit"](user.get("username", "system"), "pay_approved",
                "#%d %s Rs %.2f %s" % (tid, b["bill_no"], amt, t["provider"]))
    _UCACHE.pop(tid, None)
    _INQ_AT.pop(tid, None)
    return _row(tid)


def _send_async(tid, mobile, cnic6):
    """Background thread: gateway ko request bhejta hai (network LOCK se bahar)."""
    with _D["LOCK"]:
        _ensure()
        row = _row(tid)
        if not row or row["status"] != "REQUESTED":
            return
        gw = _gateway(row["provider"])
        row = dict(row)
    try:
        res = gw.send(row, mobile, cnic6)
    except Exception as e:
        res = {"status": "UNKNOWN", "provider_txn": "",
               "message": "Gateway se jawab nahi aaya (%s); status check hota rahega" % e.__class__.__name__}
    with _D["LOCK"]:
        _ensure()
        cur = _row(tid)
        if not cur:
            return
        st = res.get("status")
        try:
            if st == "APPROVED":
                _approve(cur, res.get("provider_txn") or cur["gateway_ref"], _actor(tid, cur), "Approved (gateway)")
            elif cur["status"] != "REQUESTED":
                # cashier ne is dauran cancel / supersede kar diya: ref save karein, taake late approval CONFLICT bane
                if res.get("provider_txn"):
                    _set(tid, provider_txn=res["provider_txn"],
                         note="Gateway ref save; agar customer ne pay kiya to CONFLICT banega")
                    _D["CONN"].commit()
            elif st == "FAILED":
                _set(tid, status="FAILED", note=("Gateway: " + str(res.get("message", "")))[:300])
                _D["CONN"].commit()
            else:
                _set(tid, provider_txn=res.get("provider_txn") or "",
                     note=_txt(res.get("message") or "Request bheji gayi; PIN ka intezar", 300))
                _D["CONN"].commit()
        except Exception:
            _D["CONN"].rollback()        # _approve ne CONFLICT pehle hi record kar diya hoga


# ---------- request / status / cancel / confirm / simulator ----------

def request(u, body):
    _need_flag("feat_wallet_request", "JazzCash / EasyPaisa payment request band hai (Settings > Payments)")
    _D["need"](u, "bill")
    _D["guard"]()
    provider = _txt(body.get("provider"), 20).lower()
    if provider not in WALLET:
        raise _err(400, "Provider JazzCash ya EasyPaisa hona chahiye")
    mobile = _mobile(body.get("mobile"))
    cnic6 = _digits(body.get("cnic6"))
    if cnic6 and len(cnic6) != 6:
        raise _err(400, "CNIC ke aakhri 6 digits (ya khali chhodein)")
    payload = body.get("bill")
    if not isinstance(payload, dict) or not (payload.get("items") or []):
        raise _err(400, "Cart khali hai: pehle medicine daalein")
    cid = _txt(payload.get("client_id"), 80)
    if not cid:
        raise _err(400, "Bill ki pehchan (client_id) missing hai")
    paid = _money(payload.get("paid"))
    adv = max(0.0, _money(payload.get("adv_use")))
    charge = round(paid - min(adv, paid), 2)       # advance wala hissa customer se dobara nahi lena
    if charge <= 0:
        raise _err(400, "Payment request ke liye raqam 0 se zyada honi chahiye")
    cart = dict(payload)
    cart.pop("pay_pin", None)
    cart.pop("given", None)
    blob = json.dumps(cart, ensure_ascii=False)
    if len(blob) > 300000:
        raise _err(400, "Cart bahut bada hai")
    with _D["LOCK"]:
        _ensure()
        mode = _mode()
        if mode == "live" and not _ready(provider):
            raise _err(400, "%s ke merchant credentials Settings > Payments mein nahi hain" % provider)
        if _bill_by_client(cid):
            raise _err(409, "Ye bill pehle se save ho chuka hai")
        same = _D["q"]("SELECT * FROM pay_txn WHERE user=? AND client_id=? AND status='REQUESTED' AND superseded=0 "
                       "ORDER BY id DESC LIMIT 1", (u["username"], cid), one=True)
        if same:
            return _public(same)
        _D["CONN"].execute("UPDATE pay_txn SET status='CANCELLED', superseded=1, note=?, updated=? "
                           "WHERE client_id=? AND superseded=0 AND status IN ('REQUESTED','TIMEOUT','CANCELLED')",
                           ("Isi bill ke liye nayi request bheji gayi", _now(), cid))
        _D["CONN"].execute("UPDATE pay_txn SET status='CANCELLED', superseded=1, note=?, updated=? "
                           "WHERE user=? AND status='REQUESTED' AND superseded=0",
                           ("Cashier ne nayi request bheji; purani band", _now(), u["username"]))
        n = _now()
        cur = _D["CONN"].execute(
            "INSERT INTO pay_txn(provider,mode,amount,mobile_mask,gateway_ref,client_id,status,cart_json,user,"
            "created,updated,expires,superseded,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
            (provider, mode, charge, _mask(mobile), _new_ref(provider), cid, "REQUESTED", blob, u["username"],
             n, n, _plus(_timeout_sec()), "Request bheji ja rahi hai"))
        tid = cur.lastrowid
        _D["CONN"].commit()
        _UCACHE[tid] = dict(u)
        _D["audit"](u["username"], "pay_request", "#%d %s Rs %.2f %s %s" % (tid, provider, charge, _mask(mobile), mode))
        row = _row(tid)
    if mode == "live":
        threading.Thread(target=_send_async, args=(tid, mobile, cnic6), daemon=True).start()
    return _public(row)


def status(u, qs):
    _D["need"](u, "bill")
    tid = _id(_first(qs, "id") or 0)
    with _D["LOCK"]:
        _ensure()
        r = _row(tid)
        if not r:
            raise _err(404, "Request nahi mili")
        return _public(r)


def cancel(u, body):
    _D["need"](u, "bill")
    tid = _id(body.get("id"))
    with _D["LOCK"]:
        _ensure()
        t = _row(tid)
        if not t:
            raise _err(404, "Request nahi mili")
        if t["status"] != "REQUESTED":
            raise _err(409, "Sirf chalti hui request cancel ho sakti hai (abhi: %s)" % t["status"])
        _set(tid, status="CANCELLED", superseded=1,
             note="Cashier ne cancel kiya. Agar customer ne PIN daal diya to CONFLICT banega")
        _D["CONN"].commit()
        _D["audit"](u["username"], "pay_cancel", "#%d" % tid)
        return _public(_row(tid))


def confirm(u, body):
    """Cashier gateway ka transaction ID / RRN daal kar payment confirm karta hai (inquiry na ho, ya timeout ke baad)."""
    _D["need"](u, "bill")
    tid = _id(body.get("id"))
    ptxn = _txt(body.get("provider_txn"), 60)
    if len(ptxn) < 4:
        raise _err(400, "Transaction ID / RRN darj karein")
    with _D["LOCK"]:
        _ensure()
        if _pin_row():
            _check_pin(body.get("pay_pin"))
        t = _row(tid)
        if not t:
            raise _err(404, "Request nahi mili")
        if t["status"] not in ("REQUESTED", "TIMEOUT"):
            raise _err(409, "Ye request confirm nahi ho sakti (abhi: %s)" % t["status"])
        _approve(t, ptxn, u, "Cashier ne transaction ID se confirm kiya")
        return _public(_row(tid))


def sim_control(u, body):
    """Test mode ka simulator: customer ne PIN daala (approve) ya nahi (fail)."""
    _D["need"](u, "bill")
    if _mode() != "sim":
        raise _err(400, "Simulator sirf Test mode mein chalta hai")
    tid = _id(body.get("id"))
    action = _txt(body.get("action"), 10).lower()
    with _D["LOCK"]:
        _ensure()
        t = _row(tid)
        if not t:
            raise _err(404, "Request nahi mili")
        if action == "fail":
            if t["status"] not in ("REQUESTED", "TIMEOUT"):
                raise _err(409, "Ye request fail nahi ho sakti (abhi: %s)" % t["status"])
            _set(tid, status="FAILED", note="Simulator: customer ne PIN nahi daala")
            _D["CONN"].commit()
            return _public(_row(tid))
        if action == "approve":
            if t["status"] in ("APPROVED", "REVERSED", "FAILED"):
                raise _err(409, "Ye request approve nahi ho sakti (abhi: %s)" % t["status"])
            _approve(t, "SIM" + secrets.token_hex(5).upper(), u, "Simulator: approve")
            return _public(_row(tid))
    raise _err(400, "action approve ya fail hona chahiye")


def tick(now=None):
    """Poller: waqt khatam hone par TIMEOUT; live requests ka status gateway se (network LOCK se bahar)."""
    now_s = now or _now()
    watch = []
    with _D["LOCK"]:
        _ensure()
        _D["CONN"].execute("UPDATE pay_txn SET status='TIMEOUT', updated=?, note=? "
                           "WHERE status='REQUESTED' AND expires<>'' AND expires<?",
                           (now_s, "PIN ka waqt khatam; confirm karein ya dobara bhejein", now_s))
        _D["CONN"].commit()
        floor = _shift(now_s, -LATE_MIN * 60)
        rows = _D["q"]("SELECT * FROM pay_txn WHERE mode='live' AND (status='REQUESTED' OR "
                       "(status IN ('TIMEOUT','CANCELLED') AND updated>=?))", (floor,))
        mono = time.time()
        for r in rows:
            if mono - _INQ_AT.get(r["id"], 0.0) < INQ_GAP:
                continue
            _INQ_AT[r["id"]] = mono
            watch.append((dict(r), _gateway(r["provider"])))
    for row, gw in watch:
        try:
            res = gw.inquire(row)
        except Exception:
            continue
        if res.get("status") != "APPROVED":
            continue
        with _D["LOCK"]:
            _ensure()
            cur = _row(row["id"])
            if not cur or cur["status"] not in ("REQUESTED", "TIMEOUT", "CANCELLED"):
                continue
            try:
                _approve(cur, res.get("provider_txn") or cur["gateway_ref"], _actor(row["id"], cur),
                         "Approved (gateway status check)")
            except Exception:
                _D["CONN"].rollback()    # CONFLICT (agar bana) pehle hi commit ho chuka hai


def _poll_loop():
    while True:
        time.sleep(POLL_SEC)
        try:
            tick()
        except Exception:
            pass


def start():
    with _D["LOCK"]:
        _ensure()
    if _STARTED[0]:
        return
    _STARTED[0] = True
    threading.Thread(target=_poll_loop, daemon=True).start()


# ---------- normal bill save ke saath (server ki /api/bills POST par) ----------

def before_sale(u, body):
    """Normal bill save se pehle: is user ki khuli wallet requests band. Late approval CONFLICT banegi."""
    if not _D.get("CONN"):
        return
    with _D["LOCK"]:
        _ensure()
        _D["CONN"].execute("UPDATE pay_txn SET status='CANCELLED', superseded=1, note=?, updated=? "
                           "WHERE user=? AND status='REQUESTED'",
                           ("Cart normal tareeqe se save hua", _now(), u["username"]))
        _D["CONN"].execute("UPDATE pay_txn SET superseded=1 WHERE user=? AND status IN ('TIMEOUT','CANCELLED') "
                           "AND updated>=? AND superseded=0", (u["username"], _shift(_now(), -LATE_MIN * 60)))
        _D["CONN"].commit()


def check_ref(u, body):
    """Card / bank / online / wallet (manual) reference wali bill save: flag, duplicate reference, PIN."""
    if not _D.get("CONN"):
        return
    pm = _txt(body.get("pay_method"), 20) or "cash"
    if pm == "cash":
        return
    try:
        paid = float(body.get("paid") or 0)
    except (TypeError, ValueError):
        paid = 0.0
    if paid <= 0:
        return
    with _D["LOCK"]:
        _ensure()
        if pm in NONCASH and not _flag("feat_manual_ref"):
            raise _err(403, "Card / bank / online ka reference wala payment band hai (Settings > Payments)")
        ref = _txt(body.get("pay_ref"), 60)
        if ref:
            d = _D["q"]("SELECT id, bill_no FROM bills WHERE pay_ref=? AND pay_method=? "
                        "AND status NOT IN ('CANCELLED','TEST') LIMIT 1", (ref, pm), one=True)
            if d:
                raise _err(409, "Ye reference (%s) bill %s par pehle se darj hai; dobara darj nahi hoga"
                           % (ref, d["bill_no"]))
            if pm in WALLET and _D["q"]("SELECT id FROM pay_txn WHERE provider=? AND provider_txn=? "
                                        "AND status IN ('APPROVED','REVERSED') LIMIT 1", (pm, ref), one=True):
                raise _err(409, "Ye %s transaction pehle se darj hai" % pm)
        if _pin_row():
            _check_pin(body.get("pay_pin"))


# ---------- reverse ----------

def reverse(u, body):
    _D["need"](u, "edit_payment")
    tid = _id(body.get("id"))
    reason = _txt(body.get("reason"), 120) or "Reverse"
    cancel_sale = body.get("cancel_sale") in (True, 1, "1", "true", "yes", "on")
    if cancel_sale:
        _D["need"](u, "cancel_bill")     # bill cancel karne ki ijazat alag se chahiye
    with _D["LOCK"]:
        _ensure()
        t = _row(tid)
        if not t:
            raise _err(404, "Payment nahi mili")
        if t["status"] == "REVERSED":
            return _public(t)
        if t["status"] == "CONFLICT":
            _set(tid, status="REVERSED", note=("Refund confirm (CONFLICT): " + reason)[:300])
            _D["CONN"].commit()
            _D["audit"](u["username"], "pay_reversed", "#%d conflict refund %s" % (tid, reason[:60]))
            return _public(_row(tid))
        if t["status"] != "APPROVED":
            raise _err(409, "Sirf APPROVED ya CONFLICT payment reverse ho sakti hai (abhi: %s)" % t["status"])
        amt = _money(t["amount"])
        parts = []
        if t["bill_id"]:
            b = _D["q"]("SELECT id, total, paid, waived, status FROM bills WHERE id=?", (t["bill_id"],), one=True)
            if b and b["status"] != "CANCELLED":
                if cancel_sale:
                    _D["cancel_bill"](u, b["id"], "Payment reverse: " + reason)
                    parts.append("bill cancel, stock wapas")
                else:
                    paid = _money(max(0.0, _money(b["paid"]) - amt))
                    st = "PAID" if _D["settled"](_money(b["total"]), paid, _money(b["waived"])) else "DUE"
                    _D["CONN"].execute("UPDATE bills SET paid=?, status=? WHERE id=?", (paid, st, b["id"]))
                    _D["CONN"].commit()
                    _D["vmark"](b["id"])
                    parts.append("bill ki paid Rs %.2f kam hui" % amt)
        if t["provider"] in WALLET:
            parts.append("%s merchant portal se refund karein (Rs %.2f, ref %s)"
                         % (t["provider"], amt, t["provider_txn"] or t["gateway_ref"]))
        _set(tid, status="REVERSED", note=("REVERSED: %s | %s" % (reason, "; ".join(parts)))[:300])
        _D["CONN"].commit()
        _D["audit"](u["username"], "pay_reversed", "#%d Rs %.2f %s" % (tid, amt, reason[:60]))
        return _public(_row(tid))


# ---------- hisaab: hand / accounts / locker / owner ----------

def _flows(start=None, end=None):
    """Har bucket mein aana (inflow) aur jaana (outflow). start/end None ho to sab waqt."""
    inflow, outflow = {}, {}

    def add(d, k, v):
        d[k] = d.get(k, 0.0) + float(v or 0)

    def rng(col):
        parts, args = [], []
        if start:
            parts.append("%s >= ?" % col)
            args.append(start)
        if end:
            parts.append("%s <= ?" % col)
            args.append(end)
        return "".join(" AND " + p for p in parts), args

    w, a = rng("date(ts)")
    for r in _D["q"]("SELECT COALESCE(NULLIF(pay_method,''),'cash') m, "
                     "COALESCE(SUM(paid - COALESCE(adv_used,0)),0) amt FROM bills "
                     "WHERE status NOT IN ('CANCELLED','TEST')" + w + " GROUP BY m", a):
        add(inflow, METHOD_BUCKET.get(r["m"], "acct_other"), r["amt"])
    for kind, d in (("deposit", inflow), ("refund", outflow)):
        w, a = rng("date(ts)")
        for r in _D["q"]("SELECT COALESCE(NULLIF(pm,''),'cash') m, COALESCE(SUM(amount),0) amt "
                         "FROM advances WHERE kind=?" + w + " GROUP BY m", [kind] + a):
            add(d, METHOD_BUCKET.get(r["m"], "acct_other"), r["amt"])
    w, a = rng("date(ts)")
    for r in _D["q"]("SELECT COALESCE(NULLIF(refund_method,''),'cash') m, COALESCE(SUM(amount),0) amt "
                     "FROM bill_returns WHERE 1=1" + w + " GROUP BY m", a):
        add(outflow, METHOD_BUCKET.get(r["m"], "acct_other"), r["amt"])
    w, a = rng("substr(created,1,10)")
    for r in _D["q"]("SELECT from_b, to_b, COALESCE(SUM(amount),0) amt FROM pay_move WHERE 1=1" + w +
                     " GROUP BY from_b, to_b", a):
        add(outflow, r["from_b"], r["amt"])
        add(inflow, r["to_b"], r["amt"])
    return inflow, outflow


def _balance(key):
    inflow, outflow = _flows()
    return _money(inflow.get(key, 0.0) - outflow.get(key, 0.0))


def summary(qs):
    _need_flag("feat_payment_ledger", "Payments ka hisaab band hai (Settings > Payments)")
    start = _txt(_first(qs, "from"), 10) or _now()[:10]
    end = _txt(_first(qs, "to"), 10) or start
    with _D["LOCK"]:
        _ensure()
        all_in, all_out = _flows()
        per_in, per_out = _flows(start, end)
        owner_ok = _D["q"]("SELECT COALESCE(SUM(amount),0) s FROM pay_move WHERE to_b='owner' AND confirmed=1",
                           (), one=True)["s"]
        conf = _D["q"]("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM pay_txn WHERE status='CONFLICT'",
                       (), one=True)
    buckets = []
    for k, label in BUCKETS.items():
        buckets.append({"key": k, "label": label,
                        "balance": _money(all_in.get(k, 0.0) - all_out.get(k, 0.0)),
                        "period_in": _money(per_in.get(k, 0.0)), "period_out": _money(per_out.get(k, 0.0))})
    return {"from": start, "to": end, "as_of": _now(), "buckets": buckets,
            "accounts_total": _money(sum(b["balance"] for b in buckets if b["key"] in ACCOUNTS)),
            "owner_total": _money(all_in.get("owner", 0.0) - all_out.get("owner", 0.0)),
            "owner_confirmed": _money(owner_ok or 0),
            "conflicts": {"count": int(conf["n"] or 0), "amount": _money(conf["s"])}}


# ---------- locker / owner transfers ----------

def _move_row(mid):
    return _D["q"]("SELECT * FROM pay_move WHERE id=?", (mid,), one=True)


def move(u, body):
    _need_flag("feat_locker", "Security locker / owner transfer band hai (Settings > Payments)")
    _D["need"](u, "edit_payment")
    fb = _txt(body.get("from"), 20)
    tb = _txt(body.get("to"), 20)
    if fb not in MOVE_FROM or tb not in MOVE_TO or fb == tb:
        raise _err(400, "Transfer ka rasta galat hai")
    amt = round(_money(body.get("amount")), 2)
    if amt <= 0:
        raise _err(400, "Raqam 0 se zyada honi chahiye")
    note = _txt(body.get("note"), 120)
    with _D["LOCK"]:
        _ensure()
        bal = _balance(fb)
        if amt > bal + 0.005:
            raise _err(409, "%s mein sirf Rs %.2f hain" % (BUCKETS[fb], max(bal, 0.0)))
        cur = _D["CONN"].execute("INSERT INTO pay_move(created,from_b,to_b,amount,note,user) VALUES(?,?,?,?,?,?)",
                                 (_now(), fb, tb, amt, note, u["username"]))
        mid = cur.lastrowid
        _D["CONN"].commit()
        _D["audit"](u["username"], "pay_move", "#%d %s -> %s Rs %.2f" % (mid, fb, tb, amt))
        return _move_row(mid)


def move_confirm(u, body):
    _D["need_admin"](u)
    mid = _id(body.get("id"))
    with _D["LOCK"]:
        _ensure()
        cur = _D["CONN"].execute("UPDATE pay_move SET confirmed=1, confirmed_by=?, confirmed_at=? "
                                 "WHERE id=? AND to_b='owner' AND confirmed=0", (u["username"], _now(), mid))
        if cur.rowcount != 1:
            _D["CONN"].rollback()
            if _D["q"]("SELECT id FROM pay_move WHERE id=? AND to_b='owner' AND confirmed=1", (mid,), one=True):
                raise _err(409, "Ye transfer pehle se owner confirm ho chuki hai")
            raise _err(404, "Owner ke paas wali transfer nahi mili")
        _D["CONN"].commit()
        _D["audit"](u["username"], "pay_owner_confirm", "#%d" % mid)
        return _move_row(mid)


def moves_list(qs):
    _need_flag("feat_locker", "Security locker band hai (Settings > Payments)")
    with _D["LOCK"]:
        _ensure()
        return {"moves": _D["q"]("SELECT * FROM pay_move ORDER BY id DESC LIMIT 300")}


# ---------- ledger, search, CSV ----------

def _txn_where(qs):
    w, a = [], []
    s = _txt(_first(qs, "q"), 80)
    if s:
        like = "%" + s + "%"
        w.append("(mobile_mask LIKE ? OR gateway_ref LIKE ? OR provider_txn LIKE ? OR bill_no LIKE ? "
                 "OR user LIKE ? OR note LIKE ?)")
        a += [like] * 6
    st = _txt(_first(qs, "status"), 20).upper()
    if st:
        w.append("status=?")
        a.append(st)
    pv = _txt(_first(qs, "provider"), 20).lower()
    if pv:
        w.append("provider=?")
        a.append(pv)
    f = _txt(_first(qs, "from"), 10)
    t = _txt(_first(qs, "to"), 10)
    if f:
        w.append("created>=?")
        a.append(f + " 00:00:00")
    if t:
        w.append("created<=?")
        a.append(t + " 23:59:59")
    return ((" WHERE " + " AND ".join(w)) if w else ""), a


def ledger(qs, limit=500):
    _need_flag("feat_payment_ledger", "Payments ka hisaab band hai (Settings > Payments)")
    with _D["LOCK"]:
        _ensure()
        wh, a = _txn_where(qs)
        rows = _D["q"]("SELECT id, provider, mode, amount, mobile_mask, gateway_ref, provider_txn, status, bill_no, "
                       "bill_id, user, created, updated, expires, superseded, note FROM pay_txn" + wh +
                       " ORDER BY id DESC LIMIT %d" % int(limit), a)
        tot = _D["q"]("SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN status='APPROVED' THEN amount ELSE 0 END),0) ok "
                      "FROM pay_txn" + wh, a, one=True)
    return {"rows": rows, "count": tot["n"], "approved_total": _money(tot["ok"])}


def _cell(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s       # spreadsheet formula injection se bachav


def export(qs):
    what = _txt(_first(qs, "what"), 10) or "txn"
    buf = io.StringIO()
    w = csv.writer(buf)
    if what == "moves":
        _need_flag("feat_locker", "Security locker band hai (Settings > Payments)")
        with _D["LOCK"]:
            _ensure()
            rows = _D["q"]("SELECT * FROM pay_move ORDER BY id DESC LIMIT 5000")
        w.writerow(["ID", "Date/Time", "From", "To", "Amount", "Note", "By", "Owner confirmed",
                    "Confirmed by", "Confirmed at"])
        for r in rows:
            w.writerow([_cell(r["id"]), _cell(r["created"]), _cell(r["from_b"]), _cell(r["to_b"]),
                        _cell(r["amount"]), _cell(r["note"]), _cell(r["user"]), _cell(r["confirmed"]),
                        _cell(r["confirmed_by"]), _cell(r["confirmed_at"])])
    elif what == "summary":
        s = summary(qs)
        w.writerow(["Bucket", "Label", "Balance (abhi)", "Period in", "Period out"])
        for b in s["buckets"]:
            w.writerow([_cell(b["key"]), _cell(b["label"]), _cell(b["balance"]), _cell(b["period_in"]),
                        _cell(b["period_out"])])
    else:
        data = ledger(dict(qs or {}), limit=5000)
        w.writerow(["ID", "Date/Time", "Provider", "Mode", "Amount", "Mobile (masked)", "Gateway ref",
                    "Transaction ID", "Status", "Bill No", "By", "Note"])
        for r in data["rows"]:
            w.writerow([_cell(r["id"]), _cell(r["created"]), _cell(r["provider"]), _cell(r["mode"]),
                        _cell(r["amount"]), _cell(r["mobile_mask"]), _cell(r["gateway_ref"]),
                        _cell(r["provider_txn"]), _cell(r["status"]), _cell(r["bill_no"]), _cell(r["user"]),
                        _cell(r["note"])])
    return ("csv", "payments-%s-%s.csv" % (what, time.strftime("%Y%m%d-%H%M")), "﻿" + buf.getvalue())


# ---------- config (admin), supervisor PIN ----------

def config_get(u):
    full = u.get("role") == "admin" or "settings" in (u.get("perms") or [])
    with _D["LOCK"]:
        _ensure()
        out = {"mode": _mode(), "timeout_sec": _timeout_sec(),
               "flags": {k: _flag(k) for k in FLAG_DEFAULTS},
               "pin_set": bool(_pin_row()),
               "jazzcash_ready": _ready("jazzcash"), "easypaisa_ready": _ready("easypaisa")}
        if full:
            jc, ep = _gw_cfg("jazzcash"), _gw_cfg("easypaisa")
            out["jazzcash"] = {"env": _cfg("jc_env", "sandbox"), "merchant_id": _cfg("jc_merchant_id"),
                               "url": _cfg("jc_url"), "inquire_url": _cfg("jc_inquire_url"),
                               "password_set": bool(jc["password"]), "salt_set": bool(jc["salt"])}
            out["easypaisa"] = {"store_id": _cfg("ep_store_id"), "request_url": _cfg("ep_request_url"),
                                "inquire_url": _cfg("ep_inquire_url"), "credentials_set": bool(ep["credentials"])}
        return out


def config_set(u, body):
    _D["need_admin"](u)
    with _D["LOCK"]:
        _ensure()
        try:
            flags = body.get("flags") if isinstance(body.get("flags"), dict) else {}
            for k in FLAG_DEFAULTS:
                if k in flags:
                    _set_setting(k, "1" if flags[k] in (True, 1, "1", "true", "on", "yes") else "0")
            if "pay_mode" in body:
                m = _txt(body.get("pay_mode"), 10).lower()
                if m not in ("sim", "live"):
                    raise _err(400, "Mode sim ya live hona chahiye")
                _set_setting("pay_mode", m)
            if "pay_timeout_sec" in body:
                try:
                    t = int(float(body.get("pay_timeout_sec") or 180))
                except (TypeError, ValueError):
                    raise _err(400, "Timeout number hona chahiye")
                _set_setting("pay_timeout_sec", str(min(900, max(60, t))))
            if "jc_env" in body:
                v = _txt(body.get("jc_env"), 10).lower()
                if v not in ("sandbox", "live"):
                    raise _err(400, "JazzCash environment sandbox ya live hona chahiye")
                _set_setting("jc_env", v)
            for k in URL_KEYS:
                if k in body:
                    v = _txt(body.get(k), 300)
                    if v and not v.lower().startswith("https://"):
                        raise _err(400, "URL https:// se shuru hona chahiye")
                    _set_setting(k, v)
            for k in ("jc_merchant_id", "ep_store_id"):
                if k in body:
                    _set_setting(k, _txt(body.get(k), 40))
            for k in SECRET_KEYS:
                v = str(body.get(k) or "")
                if v:
                    _set_secret(k, v[:500])
            if _mode() == "live" and not (_ready("jazzcash") or _ready("easypaisa")):
                raise _err(400, "Live mode ke liye kam az kam ek provider ke merchant credentials chahiye")
            _D["CONN"].commit()
        except Exception:
            _D["CONN"].rollback()
            raise
        _D["audit"](u["username"], "pay_config", "mode=%s" % _mode())
    return config_get(u)


def _pin_row():
    return _secret("pin")


def _pin_hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", str(pin).encode("utf-8"), salt.encode("utf-8"), 120000).hex()


def _check_pin(pin):
    stored = _pin_row()
    if not stored:
        return
    now_t = time.time()
    if _PIN["fails"] >= MAX_PIN_FAILS and now_t - _PIN["since"] < LOCK_SEC:
        raise _err(429, "PIN ghalat bar bar daala gaya. 5 minute baad koshish karein.")
    salt, _, hh = stored.partition("$")
    p = _digits(pin)
    ok = bool(p) and hmac.compare_digest(_pin_hash(p, salt), hh)
    if not ok:
        if _PIN["fails"] == 0 or now_t - _PIN["since"] >= LOCK_SEC:
            _PIN["since"] = now_t
            _PIN["fails"] = 0
        _PIN["fails"] += 1
        raise _err(403, "PIN ghalat hai" if p else "Ye kaam supervisor PIN maangta hai")
    _PIN["fails"] = 0


def pin_set(u, body):
    _D["need_admin"](u)
    pin = _digits(body.get("pin"))
    if pin and not (4 <= len(pin) <= 8):
        raise _err(400, "PIN 4 se 8 digits ka hona chahiye (khali chhodne se PIN hat jata hai)")
    with _D["LOCK"]:
        _ensure()
        if pin:
            salt = secrets.token_hex(8)
            _set_secret("pin", salt + "$" + _pin_hash(pin, salt))
        else:
            _set_secret("pin", "")
        _D["CONN"].commit()
        _D["audit"](u["username"], "pay_pin", "set" if pin else "removed")
    return {"ok": 1, "pin_set": bool(pin)}


# ---------- dispatch: /api/pay/* ----------

_POST_ROUTES = {"/api/pay/config": config_set, "/api/pay/pin": pin_set, "/api/pay/request": request,
                "/api/pay/cancel": cancel, "/api/pay/confirm": confirm, "/api/pay/sim": sim_control,
                "/api/pay/reverse": reverse, "/api/pay/move": move, "/api/pay/move/confirm": move_confirm}


def api(method, path, qs, body, u):
    if not u:
        raise _err(401, "Login karein")
    body = body if isinstance(body, dict) else {}
    if method == "GET":
        if path == "/api/pay/config":
            return config_get(u)
        if path == "/api/pay/status":
            return status(u, qs)
        if path == "/api/pay/list":
            _D["need"](u, "reports")
            return ledger(qs)
        if path == "/api/pay/summary":
            _D["need"](u, "reports")
            return summary(qs)
        if path == "/api/pay/move/list":
            _D["need"](u, "reports")
            return moves_list(qs)
        if path == "/api/pay/export":
            _D["need"](u, "reports")
            return export(qs)
    elif method == "POST" and path in _POST_ROUTES:
        return _POST_ROUTES[path](u, body)
    raise _err(404, "Payment route nahi mila")
