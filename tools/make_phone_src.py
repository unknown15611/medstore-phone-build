#!/usr/bin/env python3
"""Generate the phone (Chaquopy) Python + static folders from the MedStore 5.8 PC working copy.

Every patch is an exact-match replacement that must hit exactly once; if the PC source changes
and a patch no longer matches, this script stops instead of shipping a half-patched copy.
PC source is never modified. Output: MedStorePhone/app/src/main/python and res/mipmap icons.
"""
import os
import re
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
MOB = os.path.dirname(HERE)  # the folder that holds MedStorePhone/, phone_src/ and tools/
# The MedStore 5.8 PC project is the source of truth: set MEDSTORE_PC_SRC to it, or copy it to pc_source/.
PC = os.environ.get("MEDSTORE_PC_SRC") or os.path.join(MOB, "pc_source")
PHONE_SRC = os.path.join(MOB, "phone_src")
PROJ = os.path.join(MOB, "MedStorePhone")
PY = os.path.join(PROJ, "app", "src", "main", "python")
RES = os.path.join(PROJ, "app", "src", "main", "res")


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def patch_once(text, old, new, label, regex=False):
    if regex:
        hits = len(re.findall(old, text))
    else:
        hits = text.count(old)
    if hits != 1:
        raise SystemExit("PATCH FAILED (%s): found %d times, expected 1" % (label, hits))
    if regex:
        return re.sub(old, lambda m: new, text, count=1)
    return text.replace(old, new, 1)


def main():
    if os.path.isdir(PY):
        shutil.rmtree(PY)
    os.makedirs(PY)

    # --- server.py: plain import of license (Chaquopy cannot load a .py by file path from the APK)
    srv = read(os.path.join(PC, "server.py"))
    srv = patch_once(srv, r"def _import_license\(\):[\s\S]*?LIC = _import_license\(\)",
                     "import license as LIC  # phone build: plain import", "server license import", regex=True)
    srv = patch_once(srv, '"ads_on": "0", "ads_pub": "", "ads_slot": "", ', "", "server ad default settings")
    srv = patch_once(srv, '"ads_on", "ads_pub", "ads_slot", ', "", "server ad settings list")
    write(os.path.join(PY, "server.py"), srv)

    # --- license.py: machine id from Android ID, integrity check replaced by APK signing
    lic = read(os.path.join(PC, "license.py"))
    lic = patch_once(lic, 'def machine_id():\n    raw = ""\n',
                     'def machine_id():\n'
                     '    raw = (os.environ.get("MEDSTORE_MACHINE_ID") or "").strip()\n'
                     '    if raw:\n'
                     '        h = hashlib.sha256(("medstore|" + raw).encode()).hexdigest()[:16].upper()\n'
                     '        return "-".join(h[i:i + 4] for i in range(0, 16, 4))\n'
                     '    raw = ""\n', "license machine id")
    lic = patch_once(lic, "def _integrity_check():\n    pub = vendor_public()\n",
                     "def _integrity_check():\n"
                     '    if os.environ.get("MEDSTORE_PHONE") == "1":\n'
                     '        return (True, "apk")  # phone: the APK signature protects the program files\n'
                     "    pub = vendor_public()\n", "license integrity")
    write(os.path.join(PY, "license.py"), lic)

    # --- other program files
    shutil.copy2(os.path.join(PC, "s3bk.py"), os.path.join(PY, "s3bk.py"))
    # server.py imports these (same folder): 5.8 ones, 5.9 localai + hwlinks, and payhub (5.9 payment hub).
    # nfchub.py is deliberately NOT copied (being removed).
    for mod in ("medsync.py", "intel.py", "bkcrypt.py", "code128.py", "localai.py", "hwlinks.py", "payhub.py"):
        shutil.copy2(os.path.join(PC, mod), os.path.join(PY, mod))
    shutil.copy2(os.path.join(PC, "vendor_public.key"), os.path.join(PY, "vendor_public.key"))
    shutil.copy2(os.path.join(PC, "vendor_info.json"), os.path.join(PY, "vendor_info.json"))
    shutil.copy2(os.path.join(PHONE_SRC, "android_main.py"), os.path.join(PY, "android_main.py"))
    shutil.copy2(os.path.join(PHONE_SRC, "phone_backup.py"), os.path.join(PY, "phone_backup.py"))

    # --- static: everything except the service worker (phone shell is served locally, never cached)
    st_src = os.path.join(PC, "static")
    st_dst = os.path.join(PY, "static")
    os.makedirs(st_dst)
    for name in sorted(os.listdir(st_src)):
        if name == "sw.js" or name.startswith("."):
            continue
        p = os.path.join(st_src, name)
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(st_dst, name))
    html = read(os.path.join(st_src, "index.html"))
    html = patch_once(html, r"// Ads \(web, AdSense\)[\s\S]*?adsMount\(\);return r\}\}",
                      "/* phone build: PC-only block removed */", "index PC-only block", regex=True)
    html = patch_once(html, r'<div class="card"><h3>Ads \(web, AdSense\)</h3>[\s\S]*?(?=<div class="card"><h3>Store ka mobile)',
                      "", "index ads settings card", regex=True)
    html = patch_once(html, "{const e=$('#s_ads');if(e)o.ads_on=e.checked?'1':'0'};{const e=$('#s_adpub');if(e)o.ads_pub=e.value.trim()};{const e=$('#s_adslot');if(e)o.ads_slot=e.value.trim()};",
                      "", "index settings save ad fields")
    html = patch_once(html, "if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});",
                      "/* phone: no service worker */", "index service worker")
    html = patch_once(html, "</body>", '<script src="/phone_shim.js"></script>\n</body>', "index shim tag")
    write(os.path.join(st_dst, "index.html"), html)
    shutil.copy2(os.path.join(PHONE_SRC, "phone_shim.js"), os.path.join(st_dst, "phone_shim.js"))

    # --- launcher icons (brand icons from the 5.8 static folder)
    icon192 = os.path.join(st_src, "icon-192.png")
    icon512 = os.path.join(st_src, "icon-512.png")
    for d, src in (("mipmap-xxhdpi", icon192), ("mipmap-xxxhdpi", icon512)):
        os.makedirs(os.path.join(RES, d), exist_ok=True)
        shutil.copy2(src, os.path.join(RES, d, "ic_launcher.png"))
        shutil.copy2(src, os.path.join(RES, d, "ic_launcher_round.png"))

    print("phone python folder:", PY)
    for root, _dirs, files in os.walk(PY):
        for f in sorted(files):
            p = os.path.join(root, f)
            print("  %-40s %9d" % (os.path.relpath(p, PY), os.path.getsize(p)))


if __name__ == "__main__":
    main()
