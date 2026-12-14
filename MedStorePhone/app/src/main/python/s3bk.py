"""S3-compatible cloud backup for MedStore (standard library only, Python 3.8+).

Works with Backblaze B2, Cloudflare R2, Wasabi and other S3-compatible services.
Path-style addressing: <endpoint>/<bucket>/<key>, AWS Signature Version 4.
Limits: one PUT per object (up to 5 GB). Multipart upload is not implemented.
Secrets are never put into error messages.
"""
import datetime
import hashlib
import hmac
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MAX_SINGLE_PUT = 5 * 1024 ** 3
RETRY_DELAYS = (0.5, 1.5)

FRIENDLY = {
    "InvalidAccessKeyId": "Access Key ghalat hai (Settings mein dobara likhein)",
    "SignatureDoesNotMatch": "Secret Key ghalat hai (Settings mein dobara likhein)",
    "AccessDenied": "Is key ko bucket ki ijazat nahi (key ko Read aur Write dein)",
    "NoSuchBucket": "Bucket ka naam ghalat hai, ya bucket bana hi nahi",
    "InvalidBucketName": "Bucket ka naam ghalat hai",
    "NetworkError": "Internet nahi hai, ya endpoint ghalat hai",
    "RequestTimeTooSkewed": "PC ki tareekh ya time ghalat hai (sahi karein)",
    "SlowDown": "Server abhi busy hai, thori dair baad dobara koshish karein",
    "EntityTooLarge": "File 5 GB se bari hai (ye backup ki hadd se zyada hai)",
}


class S3Error(Exception):
    def __init__(self, code, message="", http_status=0):
        Exception.__init__(self, "%s %s" % (code, message))
        self.code = code
        self.message = message
        self.http_status = http_status


def explain(code):
    """Store ke liye saaf Roman Urdu/English jumla (secret ya raw XML kabhi nahi)."""
    return FRIENDLY.get(code) or "Cloud backup mein masla aaya (%s)" % code


# ---------------------------------------------------------------- endpoints

def preset_endpoint(provider, region_or_account=""):
    """(endpoint, region) for a provider. R2 takes the Cloudflare account id; B2 and Wasabi take the region."""
    p = (provider or "").strip().lower()
    r = (region_or_account or "").strip()
    if p == "b2":
        if not r:
            raise ValueError("Backblaze B2 ka region likhein (jaise us-west-004)")
        return "https://s3.%s.backblazeb2.com" % r, r
    if p == "r2":
        if not r:
            raise ValueError("Cloudflare R2 ka Account ID likhein")
        return "https://%s.r2.cloudflarestorage.com" % r, "auto"
    if p == "wasabi":
        if not r:
            raise ValueError("Wasabi ka region likhein (jaise us-east-1)")
        return "https://s3.%s.wasabisys.com" % r, r
    raise ValueError("Provider ghalat hai (b2, r2 ya wasabi chunein)")


def check_endpoint(url):
    u = urllib.parse.urlsplit(url or "")
    if u.scheme == "https" and u.hostname:
        return
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"):   # sirf test ke liye
        return
    raise ValueError("Endpoint https:// se shuru hona chahiye")


def make_cfg(endpoint, region, bucket, access_key, secret_key, prefix=""):
    endpoint = (endpoint or "").strip().rstrip("/")
    check_endpoint(endpoint)
    if not (bucket or "").strip():
        raise ValueError("Bucket ka naam likhein")
    if not (access_key or "").strip() or not (secret_key or "").strip():
        raise ValueError("Access Key aur Secret Key dono likhein")
    pre = (prefix or "").strip().lstrip("/")
    if pre and not pre.endswith("/"):
        pre += "/"
    return {"endpoint": endpoint, "region": (region or "auto").strip() or "auto", "bucket": bucket.strip(),
            "access_key": access_key.strip(), "secret_key": secret_key.strip(), "prefix": pre}


# ---------------------------------------------------------------- signing (AWS SigV4)

def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8") if isinstance(msg, str) else msg, hashlib.sha256).digest()


def sign_v4(method, canonical_uri, canonical_query, headers, payload_hash, amz_date, region, service,
            access_key, secret_key):
    """Authorization header value. headers: name -> value (names are lowercased and values trimmed here)."""
    hd = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
    signed = sorted(hd)
    canon_headers = "".join("%s:%s\n" % (k, hd[k]) for k in signed)
    signed_headers = ";".join(signed)
    creq = "\n".join([method, canonical_uri, canonical_query, canon_headers, signed_headers, payload_hash])
    day = amz_date[:8]
    scope = "%s/%s/%s/aws4_request" % (day, region, service)
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(creq.encode("utf-8")).hexdigest()])
    k = _hmac(("AWS4" + secret_key).encode("utf-8"), day)
    k = _hmac(k, region)
    k = _hmac(k, service)
    k = _hmac(k, "aws4_request")
    sig = hmac.new(k, sts.encode("utf-8"), hashlib.sha256).hexdigest()
    return "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (access_key, scope, signed_headers, sig)


def _enc(s):
    return urllib.parse.quote(s, safe="-_.~")


def _canon_query(query):
    return "&".join("%s=%s" % (_enc(str(k)), _enc(str(v))) for k, v in sorted(query.items()))


def _parse_error(data, status):
    code, msg = "", ""
    try:
        for el in ET.fromstring(data).iter():
            tag = el.tag.split("}")[-1]
            if tag == "Code" and not code:
                code = (el.text or "").strip()
            elif tag == "Message" and not msg:
                msg = (el.text or "").strip()
    except ET.ParseError:
        pass
    if not code:
        code = {403: "AccessDenied", 404: "NoSuchKey"}.get(status, "HTTP%d" % status)
    return S3Error(code, msg[:300], status)


def _utc_stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _build(cfg, method, key, query, body, content_type, amz_date):
    endpoint = cfg["endpoint"]
    check_endpoint(endpoint)
    bucket = cfg["bucket"]
    path = "/" + _enc(bucket) + ("/" + "/".join(_enc(seg) for seg in key.split("/")) if key else "")
    qs = _canon_query(query) if query else ""
    url = endpoint + path + ("?" + qs if qs else "")
    host = urllib.parse.urlsplit(endpoint).netloc
    payload_hash = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256
    hdrs = {"host": host, "x-amz-date": amz_date, "x-amz-content-sha256": payload_hash}
    if content_type:
        hdrs["content-type"] = content_type
    auth = sign_v4(method, path, qs, hdrs, payload_hash, amz_date, cfg["region"], "s3",
                   cfg["access_key"], cfg["secret_key"])
    send = dict(hdrs)
    send["Authorization"] = auth
    data = body if method in ("PUT", "POST") else None
    return urllib.request.Request(url, data=data, method=method, headers=send)


def _do(cfg, method, key="", query=None, body=b"", content_type=None, timeout=60):
    """One signed request with up to 3 tries on network errors, 500/502/503 and SlowDown. Returns body bytes."""
    last = None
    for attempt in range(3):
        req = _build(cfg, method, key, query, body, content_type, _utc_stamp())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            err = _parse_error(e.read(), e.code)
            last = err
            if e.code in (500, 502, 503) or err.code == "SlowDown":
                if attempt < 2:
                    time.sleep(RETRY_DELAYS[attempt])
                    continue
            raise err
        except (urllib.error.URLError, OSError) as e:      # socket timeout is an OSError too
            last = S3Error("NetworkError", str(getattr(e, "reason", e))[:200])
            if attempt < 2:
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise last
    raise last


# ---------------------------------------------------------------- public operations

def put_object(cfg, key, data, content_type="application/octet-stream", timeout=120):
    if len(data) > MAX_SINGLE_PUT:
        raise S3Error("EntityTooLarge", "", 0)
    _do(cfg, "PUT", key, body=data, content_type=content_type, timeout=timeout)
    return True


def get_object(cfg, key, timeout=300):
    return _do(cfg, "GET", key, timeout=timeout)


def delete_object(cfg, key, timeout=30):
    _do(cfg, "DELETE", key, timeout=timeout)
    return True


def list_objects(cfg, prefix="", timeout=60, max_keys=1000):
    """[{key, size, last_modified}] for every object under prefix (follows continuation tokens)."""
    out, token = [], None
    while True:
        q = {"list-type": "2", "max-keys": str(max_keys), "prefix": prefix}
        if token:
            q["continuation-token"] = token
        root = ET.fromstring(_do(cfg, "GET", "", query=q, timeout=timeout))
        for el in root.iter():
            if el.tag.split("}")[-1] != "Contents":
                continue
            item = {}
            for ch in el:
                t = ch.tag.split("}")[-1]
                if t == "Key":
                    item["key"] = ch.text or ""
                elif t == "Size":
                    item["size"] = int(ch.text or 0)
                elif t == "LastModified":
                    item["last_modified"] = ch.text or ""
            if "key" in item:
                item.setdefault("size", 0)
                item.setdefault("last_modified", "")
                out.append(item)
        truncated = any(c.tag.split("}")[-1] == "IsTruncated" and (c.text or "").lower() == "true" for c in root)
        token = None
        for c in root:
            if c.tag.split("}")[-1] == "NextContinuationToken":
                token = c.text
        if not (truncated and token):
            return out


def plan_prune(items, keep, daily_days=30, today=None):
    """Keys to delete. Keeps the newest `keep` backups, plus the newest backup of each day for the last `daily_days` days.
    items: [{key, last_modified}] where last_modified starts with YYYY-MM-DD (S3 ISO time)."""
    if keep < 1:
        raise ValueError("Kam se kam 1 backup rakhna zaroori hai")
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    ordered = sorted(items, key=lambda i: (i.get("last_modified") or "", i["key"]), reverse=True)
    keep_keys = set(i["key"] for i in ordered[:keep])
    seen_days = set()
    for it in ordered:
        day = (it.get("last_modified") or "")[:10]
        if not day or day in seen_days:
            continue
        seen_days.add(day)
        try:
            d = datetime.date.fromisoformat(day)
        except ValueError:
            continue
        if 0 <= (today - d).days < daily_days:
            keep_keys.add(it["key"])
    return [i["key"] for i in ordered if i["key"] not in keep_keys]


def prune(cfg, prefix, keep, suffix=".db.gz", daily_days=30):
    """Applies plan_prune under prefix only (same suffix). Other keys are never touched. Returns deleted count."""
    items = [i for i in list_objects(cfg, prefix) if i["key"].startswith(prefix) and i["key"].endswith(suffix)]
    doomed = plan_prune(items, keep, daily_days)
    for key in doomed:
        delete_object(cfg, key)
    return len(doomed)


def check_connection(cfg):
    """Upload, download and delete one small test object. Returns {ok, code, message}."""
    probe = cfg["prefix"] + "connection-test.txt"
    payload = ("medstore connection test " + _utc_stamp()).encode("utf-8")
    try:
        put_object(cfg, probe, payload, content_type="text/plain")
        got = get_object(cfg, probe)
        delete_object(cfg, probe)
    except S3Error as e:
        return {"ok": False, "code": e.code, "message": explain(e.code)}
    except ValueError as e:
        return {"ok": False, "code": "Config", "message": str(e)}
    if got != payload:
        return {"ok": False, "code": "Mismatch", "message": "Upload hua lekin wapas wahi data nahi mila"}
    return {"ok": True, "code": "OK", "message": "Cloud se connection theek hai (upload, download aur delete chale)"}
