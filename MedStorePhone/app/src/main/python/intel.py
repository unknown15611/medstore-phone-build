"""Qadam MedStore: local intelligence (no account, no internet, no high-end PC).

- ocr_image_text(path): reads a photo with the Windows built-in OCR engine (Windows 10/11, offline,
  free). Returns None on other systems or when OCR is not installed for the PC language.
- parse_invoice_text(text): rules that find medicine lines, batch, expiry, qty, rate and amount in OCR text.
  Returns None when no product line is found.
- local_invoice(path, mime): the same dict shape the Gemini reader returns, so the invoice pipeline
  handles both the same way. Doubtful lines still go to review; nothing is posted blindly.
"""
import base64
import datetime
import os
import re
import shutil
import subprocess
import tempfile

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}

_RX_INV = re.compile(r"\b(?:invoice|inv|bill|cash\s*memo|receipt|challan)\b\s*(?:no\.?|number|nbr|#)?\s*[:#.\-]*\s*"
                     r"([A-Za-z0-9][A-Za-z0-9\-/]{2,19})", re.I)
_RX_DATE = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})\b")
_RX_MON = re.compile(r"\b([A-Za-z]{3,4})[/.\-\s]?((?:20)\d{2}|\d{2})\b")
_RX_MY = re.compile(r"\b(\d{1,2})[/\-](20\d{2}|\d{2})\b")
_RX_PURE = re.compile(r"^\d[\d,]*(\.\d+)?$")
_RX_INT = re.compile(r"^\d{1,5}$")
_RX_DEC = re.compile(r"^\d{1,7}\.\d{1,2}$")
_RX_PACK = re.compile(r"^\d{1,3}(s|gm|gms|ml|x\d{1,3}|x\d{1,3}s)$", re.I)
_RX_STRENGTH = re.compile(r"^\d+(\.\d+)?(mg|mcg|iu|%)$", re.I)
_RX_BATCH = re.compile(r"^[A-Za-z0-9\-]{4,14}$")
_SKIP = ("total", "grand", "tax", "bank", "a/c", "account", "signature", "page", "continued", "amount in words",
         "invoice", "date", "phone", "tel", "cell", "email", "address", "ntn", "strn", "s.no", "sr.", "sr no",
         "description", "particulars", "net amount", "discount total", "gross total", "received", "remarks",
         "terms", "license", "licence", "customer", "salesman", "print")
_UNITS = ("ml", "gm", "g", "mg", "mcg", "iu", "%", "tab", "tabs", "cap", "caps", "s", "x", "vial", "amp", "ampule")
_SUPPLIER_WORDS = ("pharma", "pvt", "ltd", "laborator", "traders", "distribut", "company", "corporation",
                   "enterprise", "agency", "limited", "medicine", "healthcare")

_OCR_PS = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $t) { $m = $asTask.MakeGenericMethod($t); $task = $m.Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync(__SRC__)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($eng -eq $null) { exit 3 }
$res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$lines = @()
foreach ($l in $res.Lines) { $lines += $l.Text }
[IO.File]::WriteAllText(__DST__, ($lines -join "`n"), (New-Object System.Text.UTF8Encoding($false)))
"""


def _ps_literal(s):
    return "'" + str(s).replace("'", "''") + "'"


def _run_powershell(script, timeout, sta=False):
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
    if sta:
        args.append("-STA")
    args += ["-EncodedCommand", enc]
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0


def ocr_available():
    return os.name == "nt" and bool(shutil.which("powershell") or shutil.which("powershell.exe"))


def ocr_image_text(path, timeout=120):
    """Text of a photo (lines joined by newline) from the Windows OCR engine, or None."""
    if not ocr_available() or not os.path.exists(path):
        return None
    d = tempfile.mkdtemp(prefix="msocr_")
    try:
        dst = os.path.join(d, "out.txt")
        script = _OCR_PS.replace("__SRC__", _ps_literal(os.path.abspath(path))).replace("__DST__", _ps_literal(dst))
        if not _run_powershell(script, timeout) or not os.path.exists(dst):
            return None
        with open(dst, encoding="utf-8") as f:
            text = f.read()
        return text if text.strip() else None
    except OSError:
        return None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _month_year(mo, yy):
    y = int(yy)
    if y < 100:
        y += 2000
    if 1 <= int(mo) <= 12 and 2000 <= y <= 2100:
        return "%02d/%04d" % (int(mo), y)
    return ""


def _is_batch(tok):
    return bool(_RX_BATCH.match(tok)) and re.search(r"\d", tok) and re.search(r"[A-Za-z]", tok) \
        and not _RX_PACK.match(tok) and not _RX_STRENGTH.match(tok)


def _parse_row(line):
    """One OCR line -> medicine line dict, or None when the line does not have name + qty + a number."""
    s = re.sub(r"\s+", " ", line).strip()
    s = re.sub(r"^\d{1,3}[.)]?\s+", "", s, count=1)          # serial number at the start of the row
    expiry = ""
    for m in _RX_MON.finditer(s):
        key = m.group(1).lower()
        mo = MONTHS.get(key) or MONTHS.get(key[:3])
        if mo:
            expiry = _month_year(mo, m.group(2))
            if expiry:
                s = s[:m.start()] + " " + s[m.end():]
                break
    if not expiry:
        m = _RX_DATE.search(s)
        if m and len(m.group(3)) == 4:                       # 15/07/2031 -> 07/2031
            expiry = _month_year(m.group(2), m.group(3))
            if expiry:
                s = s[:m.start()] + " " + s[m.end():]
    if not expiry:
        m = _RX_MY.search(s)
        if m:
            expiry = _month_year(m.group(1), m.group(2))
            if expiry:
                s = s[:m.start()] + " " + s[m.end():]
    toks = [t.strip(".,;:|") for t in s.split(" ") if t.strip(".,;:|")]
    batch, keep = "", []
    for t in toks:
        if not batch and _is_batch(t):
            batch = t
            continue
        keep.append(t)
    name_parts, pack, cut = [], "", None
    i = 0
    while i < len(keep):
        t = keep[i]
        nxt = keep[i + 1].lower().rstrip(".") if i + 1 < len(keep) else ""
        if _RX_PURE.match(t.replace(",", "")) and nxt in _UNITS:      # "1 ml", "10 gm": pack, not a number
            pack = (t + nxt).upper()
            i += 2
            continue
        if _RX_PURE.match(t.replace(",", "")) and not _RX_STRENGTH.match(t):
            cut = i
            break
        if _RX_PACK.match(t):
            pack = t.upper()
            i += 1
            continue
        name_parts.append(t)
        i += 1
    if cut is None:
        cut = len(keep)
    name = " ".join(name_parts).strip(" -")
    if len(re.findall(r"[A-Za-z]", name)) < 3:
        return None
    nums = [t.replace(",", "") for t in keep[cut:]]
    ints = [t for t in nums if _RX_INT.match(t)]
    decs = [t for t in nums if _RX_DEC.match(t)]
    qty = next((float(t) for t in ints if 0 < int(t) <= 99999), None)
    if qty is None:
        return None
    if decs:
        cost = float(decs[0])
    else:
        rest = [t for t in ints if int(t) != int(qty)]
        if not rest:
            return None
        cost = float(rest[0])
    amount = float(decs[-1]) if len(decs) >= 2 else None
    return {"name": name, "pack": pack, "batch_no": batch, "expiry": expiry, "qty": qty, "cost": cost,
            "discount_pct": 0, "amount": amount, "tax_amount": None, "mrp": None, "barcode": ""}


def parse_invoice_text(text):
    """OCR text of a supplier invoice -> {invoice_no, date, supplier, lines, unread} or None."""
    if not text or not str(text).strip():
        return None
    raw_lines = [re.sub(r"\s+", " ", l).strip() for l in str(text).splitlines()]
    raw_lines = [l for l in raw_lines if l]
    whole = "\n".join(raw_lines)
    inv_no = ""
    m = _RX_INV.search(whole)
    if m:
        inv_no = m.group(1).strip("-/")
    date = ""
    for m in _RX_DATE.finditer(whole):
        d_, mo, yy = int(m.group(1)), int(m.group(2)), m.group(3)
        yr = int(yy) + (2000 if len(yy) == 2 else 0)
        if 1 <= d_ <= 31 and 1 <= mo <= 12 and 2000 <= yr <= 2100:
            date = "%04d-%02d-%02d" % (yr, mo, d_)
            break
    supplier = ""
    for l in raw_lines[:8]:
        low = l.lower()
        if "invoice" not in low and any(w in low for w in _SUPPLIER_WORDS):
            supplier = l[:80]
            break
    lines, unread = [], []
    skip_rx = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(w) for w in _SKIP))
    for l in raw_lines:
        low = l.lower()
        if not re.search(r"\d", l) or skip_rx.search(low):
            continue
        row = _parse_row(l)
        if row:
            lines.append(row)
        elif len(re.findall(r"[A-Za-z]", l)) >= 3 and re.search(r"\d", l):
            unread.append(l[:120])
    if not lines:
        return None
    return {"invoice_no": inv_no, "date": date, "supplier": supplier, "lines": lines, "unread": unread[:30]}


def local_invoice(path, mime):
    """Photo -> invoice dict (same shape as the Gemini reader), or None when this PC cannot read it."""
    if not str(mime or "").startswith("image/"):
        return None
    text = ocr_image_text(path)
    if not text:
        return None
    return parse_invoice_text(text)


def today_iso():
    return datetime.date.today().isoformat()


def win_pick_folder(title="Backup folder chunein", timeout=600):
    """Windows folder dialog. Returns the chosen path, or '' when cancelled / not Windows."""
    if os.name != "nt":
        return ""
    d = tempfile.mkdtemp(prefix="mspick_")
    try:
        dst = os.path.join(d, "path.txt")
        script = ("Add-Type -AssemblyName System.Windows.Forms\n"
                  "$f = New-Object System.Windows.Forms.FolderBrowserDialog\n"
                  "$f.Description = " + _ps_literal(title) + "\n"
                  "$f.ShowNewFolderButton = $true\n"
                  "if ($f.ShowDialog() -eq 'OK') { [IO.File]::WriteAllText(" + _ps_literal(dst) +
                  ", $f.SelectedPath, (New-Object System.Text.UTF8Encoding($false))) }\n")
        _run_powershell(script, timeout, sta=True)
        if os.path.exists(dst):
            with open(dst, encoding="utf-8") as f:
                return f.read().strip()
        return ""
    except OSError:
        return ""
    finally:
        shutil.rmtree(d, ignore_errors=True)
