"""Licensing: 7-day trial + unlock code bound to this PC.
Pure Python (no extra installs). Unlock codes are Ed25519 signatures: this program can only CHECK
a code (it holds the public key), only the owner (private key) can MAKE one.
"""
import os, sys, time, hashlib, base64, uuid, json, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
TRIAL_DAYS = 7

# ------------------------------------------------------------------ Ed25519 (RFC 8032 reference)
_p = 2 ** 255 - 19
_q = 2 ** 252 + 27742317777372353535851937790883648493


def _sha512(s):
    return hashlib.sha512(s).digest()


def _inv(x):
    return pow(x, _p - 2, _p)


_d = -121665 * _inv(121666) % _p
_sqrt_m1 = pow(2, (_p - 1) // 4, _p)


def _recover_x(y, sign):
    if y >= _p:
        return None
    x2 = (y * y - 1) * _inv(_d * y * y + 1)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p != 0:
        x = x * _sqrt_m1 % _p
    if (x * x - x2) % _p != 0:
        return None
    if (x & 1) != sign:
        x = _p - x
    return x


_gy = 4 * _inv(5) % _p
_gx = _recover_x(_gy, 0)
_G = (_gx, _gy, 1, _gx * _gy % _p)


def _add(P, Q):
    A, B = (P[1] - P[0]) * (Q[1] - Q[0]) % _p, (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C, D = 2 * P[3] * Q[3] * _d % _p, 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _eq(P, Q):
    return (P[0] * Q[2] - Q[0] * P[2]) % _p == 0 and (P[1] * Q[2] - Q[1] * P[2]) % _p == 0


def _compress(P):
    zi = _inv(P[2])
    x, y = P[0] * zi % _p, P[1] * zi % _p
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(s):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _p)


def _expand(secret):
    h = _sha512(secret)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= (1 << 254)
    return a, h[32:]


def _h(s):
    return int.from_bytes(_sha512(s), "little") % _q


def secret_from_password(password):
    """Owner's signing key derived from a password (no key file to lose). Use a long passphrase (12+ characters)."""
    import unicodedata
    pw = unicodedata.normalize("NFKC", password or "")
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), b"qadam-medstore-owner-v1", 400000, 32)


def public_from_secret(secret):
    return _compress(_mul(_expand(secret)[0], _G))


def sign(secret, msg):
    a, prefix = _expand(secret)
    A = _compress(_mul(a, _G))
    r = _h(prefix + msg)
    Rs = _compress(_mul(r, _G))
    s = (r + _h(Rs + A + msg) * a) % _q
    return Rs + int.to_bytes(s, 32, "little")


def verify(public, msg, sig):
    try:
        if len(public) != 32 or len(sig) != 64:
            return False
        A = _decompress(public)
        R = _decompress(sig[:32])
        if A is None or R is None:
            return False
        s = int.from_bytes(sig[32:], "little")
        if s >= _q:
            return False
        h = _h(sig[:32] + public + msg)
        return _eq(_mul(s, _G), _add(R, _mul(h, A)))
    except Exception:
        return False


# ------------------------------------------------------------------ seal: signed hashes of program files
def _sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def program_files(folder=None):
    """Files covered by the seal: server and license (.py or compiled .pyc, whichever exist) and static/**."""
    folder = folder or BASE
    out = [stem + ext for stem in ("server", "license") for ext in (".py", ".pyc")
           if os.path.exists(os.path.join(folder, stem + ext))]
    for root, _, files in os.walk(os.path.join(folder, "static")):
        for f in files:
            out.append(os.path.relpath(os.path.join(root, f), folder).replace("\\", "/"))
    return sorted(out)


def make_seal(secret, folder):
    """Owner tool: write integrity.sig (signed hashes) into the program folder."""
    files = {rel: _sha256_file(os.path.join(folder, *rel.split("/"))) for rel in program_files(folder)}
    canon = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    with open(os.path.join(folder, "integrity.sig"), "w") as f:
        json.dump({"files": files, "sig": sign(secret, canon).hex()}, f, indent=1)
    return len(files)


_integ = [0.0, (True, "unsealed")]


def reset_integrity_cache():
    _integ[0] = 0.0


def _integrity_check():
    if os.environ.get("MEDSTORE_PHONE") == "1":
        return (True, "apk")  # phone: the APK signature protects the program files
    pub = vendor_public()
    if pub is None:
        return (True, "unsealed")  # developer copy without owner key
    try:
        with open(os.path.join(BASE, "integrity.sig")) as f:
            m = json.load(f)
        files, sig = m["files"], bytes.fromhex(m["sig"])
    except Exception:
        return (False, "missing")
    canon = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    if not verify(pub, canon, sig):
        return (False, "signature")
    for rel, h in files.items():
        try:
            if _sha256_file(os.path.join(BASE, *rel.split("/"))) != h:
                return (False, "changed:" + rel)
        except OSError:
            return (False, "missing:" + rel)
    for f in os.listdir(BASE):  # an extra .py/.pyc next to the program could hijack imports
        if f.endswith((".py", ".pyc")) and f not in files:
            return (False, "extra:" + f)
    return (True, "ok")


def integrity():
    """(ok, reason). Re-checked every 5 minutes."""
    if time.time() - _integ[0] > 300:
        _integ[1] = _integrity_check()
        _integ[0] = time.time()
    return _integ[1]


# ------------------------------------------------------------------ keys / machine id
def vendor_public():
    """Owner's public key (hex in vendor_public.key next to the program). None if not set up yet."""
    try:
        with open(os.path.join(BASE, "vendor_public.key")) as f:
            return bytes.fromhex(f.read().strip())
    except (OSError, ValueError):
        return None


def machine_id():
    raw = (os.environ.get("MEDSTORE_MACHINE_ID") or "").strip()
    if raw:
        h = hashlib.sha256(("medstore|" + raw).encode()).hexdigest()[:16].upper()
        return "-".join(h[i:i + 4] for i in range(0, 16, 4))
    raw = ""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                           0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0))
        raw = winreg.QueryValueEx(k, "MachineGuid")[0]
    except Exception:
        for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                raw = open(p).read().strip()
                break
            except OSError:
                pass
    if not raw and os.name != "nt":
        # Android (Termux) etc.: no machine-id file, MAC address may change -> keep one stable random id in the home folder
        pf = os.path.join(os.path.expanduser("~"), ".medstore_machine_id")
        try:
            raw = open(pf).read().strip()
        except OSError:
            raw = ""
        if not raw:
            raw = uuid.uuid4().hex
            try:
                with open(pf, "w") as f:
                    f.write(raw)
            except OSError:
                raw = ""
    if not raw:
        raw = str(uuid.getnode())
    h = hashlib.sha256(("medstore|" + raw).encode()).hexdigest()[:16].upper()
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


# ------------------------------------------------------------------ unlock code
_EMAIL = [""]
_VIA_EMAIL = [""]
_FLAGS = [set()]


def split_term(t):
    """'6m+u+x' -> ('6m', {'u','x'}).  u = unlimited PCs, x = view/export only."""
    p = (t or "life").strip().lower().split("+")
    return p[0], set(f for f in p[1:] if f in ("u", "x") or (f[:1] == "p" and f[1:].isdigit() and 0 < int(f[1:]) <= 999))


def pc_limit(flags):
    """'u' -> 'unlimited'; 'p5' -> 5; nothing -> 2 (the normal licence)."""
    if "u" in flags:
        return "unlimited"
    for f in flags:
        if f[:1] == "p" and f[1:].isdigit():
            return int(f[1:])
    return 2


def make_code(secret, machine, hospital, expiry=None, flags=""):
    """expiry: None = lifetime, else 'YYYY-MM-DD' (license valid through that day)."""
    hosp = hospital.strip()[:40].replace("|", " ")
    payload = ("MS2|%s|%s|%s%s" % (machine, hosp, expiry or "L", "".join("+" + f for f in sorted(flags) if f in ("u", "x") or (f[:1] == "p" and f[1:].isdigit())))).encode("utf-8")
    raw = bytes([len(payload)]) + payload + sign(secret, payload)
    b = base64.b32encode(raw).decode().rstrip("=")
    return "-".join(b[i:i + 6] for i in range(0, len(b), 6))


def norm_term(t):
    """Aasan likhai ko code ki muddat bana do: '2 hafte', '10 days', '3 mahine', '1 saal', 'hamesha', '2w' -> '14d','10d','3m','1y','life'.  Flags (+u, +x, +p5) waise hi rehte hain."""
    t = (t or "life").strip().lower()
    head, plus, rest = t.partition("+")
    h = head.replace(" ", "")
    import re as _re
    if h in ("life", "lifetime", "l", "hamesha", "forever", "lifelong"):
        h = "life"
    else:
        m = _re.fullmatch(r"(\d+)(d|day|days|din|w|week|weeks|hafta|hafte|hafta|haftay|m|month|months|mahina|mahine|mahinay|y|year|years|saal|sal)", h)
        if m:
            n, u = int(m.group(1)), m.group(2)
            if u in ("w", "week", "weeks", "hafta", "hafte", "haftay"):
                h = "%dd" % (n * 7)
            elif u in ("d", "day", "days", "din"):
                h = "%dd" % n
            elif u in ("m", "month", "months", "mahina", "mahine", "mahinay"):
                h = "%dm" % n
            else:
                h = "%dy" % n
    return h + plus + rest


def term_expiry(term, today=None):
    """'life' -> None; '1m','6m' (months), '1y','5y','10y' (years) -> 'YYYY-MM-DD'.  Flags after '+' are ignored here."""
    t = split_term(norm_term(term))[0]
    if t in ("life", "lifetime", "l"):
        return None
    d = today or datetime.date.today()
    if t.endswith("d") and t[:-1].isdigit() and 0 < int(t[:-1]) <= 3650:
        return (d + datetime.timedelta(days=int(t[:-1]))).isoformat()
    if t.endswith("m") and t[:-1].isdigit() and 0 < int(t[:-1]) <= 600:
        mo = d.month - 1 + int(t[:-1])
        y, m = d.year + mo // 12, mo % 12 + 1
        import calendar
        return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1])).isoformat()
    if not (t.endswith("y") and t[:-1].isdigit() and 0 < int(t[:-1]) <= 50):
        raise ValueError("Muddat life, 7d, 2w (hafte), 1m, 6m, 1y, 5y, 10y jaisi ho (aakhir mein +u = unlimited PC, +x = sirf export/view)")
    n = int(t[:-1])
    try:
        return d.replace(year=d.year + n).isoformat()
    except ValueError:                      # 29 Feb
        return d.replace(year=d.year + n, day=28).isoformat()


def make_key(secret, hospital, term="life", serial=None):
    """Pre-issued key (no machine id): binds to the first PC that activates it. term: life, 1y, 5y, 10y (counted from activation)."""
    term_expiry(term)                                   # validates the term
    base, fl = split_term(term)
    t = ("L" if base in ("life", "lifetime", "l") else base) + "".join("+" + f for f in sorted(fl))
    serial = serial or os.urandom(4).hex().upper()
    hosp = hospital.strip()[:40].replace("|", " ")
    payload = ("MS3|%s|%s|%s" % (hosp, t, serial)).encode("utf-8")
    raw = bytes([len(payload)]) + payload + sign(secret, payload)
    b = base64.b32encode(raw).decode().rstrip("=")
    return "-".join(b[i:i + 6] for i in range(0, len(b), 6))


def _parse_key(code, pub=None):
    pub = pub or vendor_public()
    if not pub or not code:
        return None
    try:
        b = "".join(code.split()).replace("-", "").upper()
        raw = base64.b32decode(b + "=" * (-len(b) % 8))
        n = raw[0]
        payload, sig = raw[1:1 + n], raw[1 + n:1 + n + 64]
        if not verify(pub, payload, sig):
            return None
        parts = payload.decode("utf-8").split("|")
        if parts[0] == "MS3" and len(parts) == 4:
            return parts[1], parts[2], parts[3]
    except Exception:
        pass
    return None


def _bind_token(serial, mid):
    return float(int(hashlib.sha256(("%s|%s" % (serial, mid)).encode()).hexdigest()[:12], 16))


def resolve(code, mid, get, put, activate=False):
    """Returns (hospital, expiry or None) for a valid code, else None; with activate=True a pre-issued key binds to this PC.
    Raises ValueError('bound') if a pre-issued key is already bound to another PC."""
    _FLAGS[0] = set()
    _VIA_EMAIL[0] = ""
    full = read_code_full(code, mid)
    if full is not None:
        if _VIA_EMAIL[0]:                 # Gmail wala code: pehle PC ki Machine ID se khud jur jata hai (dusre PC par nahi chalta)
            serial = "gm" + hashlib.sha256(_VIA_EMAIL[0].encode()).hexdigest()[:12]
            want = _bind_token(serial, mid)
            bound = _read_marks("bind_" + serial)
            v = get("bind:" + serial)
            if v:
                try:
                    bound.append(float(v))
                except ValueError:
                    pass
            if any(b != want for b in bound):
                raise ValueError("bound")
            if not bound:
                _write_marks("bind_" + serial, want)
                put("bind:" + serial, str(want))
        return full
    k = _parse_key(code)
    if k is None:
        return None
    hosp, term, serial = k
    _FLAGS[0] = split_term(term)[1]
    want = _bind_token(serial, mid)
    bound = _read_marks("bind_" + serial)
    v = get("bind:" + serial)
    if v:
        try:
            bound.append(float(v))
        except ValueError:
            pass
    if any(b != want for b in bound):
        raise ValueError("bound")
    acts = _read_marks("act_" + serial)
    v = get("act:" + serial)
    if v:
        try:
            acts.append(float(v))
        except ValueError:
            pass
    if not bound:
        if not activate:
            return None
        _write_marks("bind_" + serial, want)
        put("bind:" + serial, str(want))
    if acts:
        ts = min(acts)
    else:
        if not activate and not bound:
            return None
        ts = time.time()
    if not acts or len(set(acts)) != 1:
        _write_marks("act_" + serial, ts)
        put("act:" + serial, str(ts))
    if split_term(term)[0] == "l":
        return hosp, None
    return hosp, term_expiry(term, datetime.date.fromtimestamp(ts))


def read_code_full(code, machine, pub=None):
    """Returns (hospital, expiry 'YYYY-MM-DD' or None for lifetime) if the code is genuine for this machine, else None.
    (Does not check the date; status() does.)"""
    pub = pub or vendor_public()
    if not pub or not code:
        return None
    try:
        b = "".join(code.split()).replace("-", "").upper()
        raw = base64.b32decode(b + "=" * (-len(b) % 8))
        n = raw[0]
        payload, sig = raw[1:1 + n], raw[1 + n:1 + n + 64]
        if not verify(pub, payload, sig):
            return None
        parts = payload.decode("utf-8").split("|")
        if parts[0] == "MS1" and len(parts) >= 3 and parts[1] == machine:
            return parts[2], None            # old codes: lifetime
        if parts[0] == "MS2" and len(parts) == 4 and (parts[1] == machine or ("@" in parts[1] and parts[1].lower() == _EMAIL[0])):
            _VIA_EMAIL[0] = parts[1].lower() if parts[1] != machine and "@" in parts[1] else ""
            ex, fl = split_term(parts[3])
            _FLAGS[0] = fl
            if ex == "l":
                return parts[2], None
            datetime.date.fromisoformat(ex)
            return parts[2], ex
        return None
    except Exception:
        return None


def read_code(code, machine, pub=None):
    """Returns hospital name if code is genuine for this machine (even if its term has ended), else None."""
    r = read_code_full(code, machine, pub)
    return r[0] if r else None


# ------------------------------------------------------------------ owner password-reset code
def make_reset_code(secret, machine, username, expires):
    payload = ("RS1|%s|%s|%s" % (machine, username.strip().lower(), expires)).encode("utf-8")
    raw = bytes([len(payload)]) + payload + sign(secret, payload)
    b = base64.b32encode(raw).decode().rstrip("=")
    return "-".join(b[i:i + 6] for i in range(0, len(b), 6))


def read_reset_code(code, machine, username, today, pub=None):
    """True if the owner-signed code is for this PC and this user and not past its last day (YYYY-MM-DD)."""
    pub = pub or vendor_public()
    if not pub or not code:
        return False
    try:
        b = "".join(code.split()).replace("-", "").upper()
        raw = base64.b32decode(b + "=" * (-len(b) % 8))
        n = raw[0]
        payload, sig = raw[1:1 + n], raw[1 + n:1 + n + 64]
        if not verify(pub, payload, sig):
            return False
        tag, mid, uname, exp = payload.decode("utf-8").split("|", 3)
        return tag == "RS1" and mid == machine and uname == username.strip().lower() and exp >= today
    except Exception:
        return False


# ------------------------------------------------------------------ trial (kept in several places)
def _marks():
    data = os.environ.get("MEDSTORE_DATA") or os.path.join(BASE, "data")
    out = [os.path.join(data, ".sysid")]
    if os.environ.get("MEDSTORE_KEEP_ADMIN") != "1":   # Oracle gateway ke demo/tenant: har ka apna trial (ek HOME share nahi hota)
        out.append(os.path.join(os.path.expanduser("~"), ".medstore_sys"))
    return out


def _read_marks(kind):
    vals = []
    for p in _marks():
        try:
            d = json.loads(base64.b64decode(open(p).read()).decode())
            if kind in d:
                vals.append(float(d[kind]))
        except Exception:
            pass
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MedStoreSys")
        vals.append(float(winreg.QueryValueEx(k, kind)[0]))
    except Exception:
        pass
    return vals


def _write_marks(kind, value):
    for p in _marks():
        try:
            try:
                d = json.loads(base64.b64decode(open(p).read()).decode())
            except Exception:
                d = {}
            d[kind] = value
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(base64.b64encode(json.dumps(d).encode()).decode())
        except Exception:
            pass
    try:
        import winreg
        k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\MedStoreSys")
        winreg.SetValueEx(k, kind, 0, winreg.REG_SZ, str(value))
    except Exception:
        pass


_last_touch = [0.0]


def _status(get, put, box):
    """get(key)->str|None, put(key,value) persist in the app database. Returns a dict for the UI."""
    mid = machine_id()
    # Seal/integrity ab bills ko kabhi block nahi karta (sirf licence/trial dekha jata hai)
    now = time.time()
    seen = _read_marks("seen")
    lv = get("seen")
    if lv:
        try:
            seen.append(float(lv))
        except ValueError:
            pass
    last = max(seen) if seen else now
    tampered = now < last - 12 * 3600
    if not tampered and now - _last_touch[0] > 60:
        _last_touch[0] = now
        _write_marks("seen", max(now, last))
        put("seen", str(max(now, last)))
    try:
        full = resolve(get("license_code"), mid, get, put)
    except ValueError:                    # code is already bound to another PC (naya PC): UI ko bataana hai
        full = None
        box["bound"] = True
    if full is not None:
        hosp, exp = full
        ex = {"mode": "export" if "x" in _FLAGS[0] else "full", "pcs": pc_limit(_FLAGS[0])}
        if exp is None:
            return dict({"state": "licensed", "machine_id": mid, "hospital": hosp, "days_left": None, "expires": None}, **ex)
        if tampered:
            return {"state": "expired", "machine_id": mid, "hospital": hosp, "days_left": 0, "reason": "clock", "expires": exp}
        end = datetime.datetime.combine(datetime.date.fromisoformat(exp), datetime.time(23, 59, 59)).timestamp()
        left = (end - now) / 86400.0
        if left <= 0:
            return {"state": "expired", "machine_id": mid, "hospital": hosp, "days_left": 0, "reason": "license", "expires": exp}
        return dict({"state": "licensed", "machine_id": mid, "hospital": hosp, "days_left": int(left) + 1, "expires": exp}, **ex)
    # trial start = earliest value found anywhere; restore it everywhere
    cands = _read_marks("t0")
    v = get("t0")
    if v:
        try:
            cands.append(float(v))
        except ValueError:
            pass
    t0 = min(cands) if cands else now
    if not cands or len(set(cands)) != 1 or not v:
        _write_marks("t0", t0)
        put("t0", str(t0))
    left = (t0 + TRIAL_DAYS * 86400 - now) / 86400.0
    if tampered:
        return {"state": "expired", "machine_id": mid, "days_left": 0, "reason": "clock"}
    if left <= 0:
        return {"state": "expired", "machine_id": mid, "days_left": 0}
    return {"state": "trial", "machine_id": mid, "days_left": round(left, 1)}


def status(get, put):
    """Same as _status. Agar code kisi aur PC par lag chuka ho to reason 'other_pc' hota hai (Machine ID bhejne ka message)."""
    box = {}
    st_ = _status(get, put, box)
    if box.get("bound") and st_.get("state") != "licensed":
        st_["reason"] = "other_pc"
    return st_
