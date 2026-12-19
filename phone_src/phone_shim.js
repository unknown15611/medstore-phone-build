/* MedStore phone shim. Loaded last in index.html (static/phone_shim.js).
 * 1. Downloads and printing go to the Android app (WebView has no built-in save or print).
 * 2. Screen preferences (theme, zoom, layout, language) are saved in the database, so they
 *    come back with a backup on a new phone.
 * 3. PC-only settings cards are hidden (Drive, S3, software update).
 * Runs in a plain browser too: every native call is guarded, so nothing breaks there.
 */
(function () {
  'use strict';
  var N = window.MedStoreNative || null;

  var style = document.createElement('style');
  style.textContent = '#lgg{display:none!important}';
  document.head.appendChild(style);

  // ---- 1. downloads: blob: and same-origin download links are fetched here and handed to Android
  function blobToB64(b) {
    return new Promise(function (res, rej) {
      var fr = new FileReader();
      fr.onload = function () { var s = String(fr.result); res(s.slice(s.indexOf(',') + 1)); };
      fr.onerror = function () { rej(fr.error); };
      fr.readAsDataURL(b);
    });
  }
  function saveUrl(url, name) {
    fetch(url, { credentials: 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.blob().then(function (b) {
        return blobToB64(b).then(function (b64) { N.saveFile(name, b.type || 'application/octet-stream', b64); });
      });
    }).catch(function (e) { alert('Download nahi hua: ' + ((e && e.message) || e)); });
  }
  var rawClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    var href = this.getAttribute('href') || '';
    if (N && this.hasAttribute('download') && href) {
      var name = this.getAttribute('download') ||
        decodeURIComponent(href.split('?')[0].split('/').pop() || 'download');
      saveUrl(this.href, name);
      return;
    }
    return rawClick.call(this);
  };

  // ---- printing: index.html prints through printFrame(url); on the phone the page is printed natively
  var rawPrintFrame = window.printFrame;
  window.printFrame = function (url) {
    if (N && N.printUrl) { N.printUrl(new URL(url, location.href).href); return; }
    if (rawPrintFrame) return rawPrintFrame(url);
  };

  // ---- 2. screen preferences follow the user through the database (ui_prefs)
  var SYNC = /^(theme|hc|fs|tl|tz|lang:.+)$/;
  var rawSet = Storage.prototype.setItem;
  var pushTimer = 0;
  function token() { try { return localStorage.getItem('tok'); } catch (e) { return null; } }
  function pushPrefs() {
    var t = token();
    if (!t) return;
    var body = {};
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (SYNC.test(k)) body[k] = localStorage.getItem(k);
      }
    } catch (e) { return; }
    fetch('/api/ui_prefs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + t },
      body: JSON.stringify(body)
    }).catch(function () {});
  }
  function schedulePush() { clearTimeout(pushTimer); pushTimer = setTimeout(pushPrefs, 700); }
  function pullPrefs() {
    var t = token();
    if (!t) return;
    fetch('/api/ui_prefs', { headers: { 'Authorization': 'Bearer ' + t } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (p) {
        if (!p) return;
        var changed = false;
        Object.keys(p).forEach(function (k) {
          if (SYNC.test(k) && localStorage.getItem(k) !== String(p[k])) {
            rawSet.call(localStorage, k, String(p[k]));
            changed = true;
          }
        });
        var applied = sessionStorage.getItem('ui_applied');
        if (changed && !applied) { sessionStorage.setItem('ui_applied', '1'); location.reload(); }
        else if (!changed) sessionStorage.removeItem('ui_applied');
      })
      .catch(function () {});
  }
  Storage.prototype.setItem = function (k, v) {
    rawSet.call(this, k, v);
    if (this === localStorage) {
      if (k === 'tok') setTimeout(pullPrefs, 0);
      else if (SYNC.test(k)) schedulePush();
    }
  };

  // ---- 3. hide the PC-only settings cards (matched by their headings)
  var HIDE = [/^Google account \(Drive backup\)/, /^Doosra backup \(S3/, /^Software update/];
  function hideCards() {
    document.querySelectorAll('.card > h3').forEach(function (h) {
      var t = (h.textContent || '').trim();
      var card = h.parentElement;
      if (card && card.style.display !== 'none' && HIDE.some(function (re) { return re.test(t); })) {
        card.style.display = 'none';
      }
    });
  }
  // ---- 4. Live sync card (5.11): the phone joins a PC by address and code, but it does not open a pairing code
  //         (it has no HTTPS server for other devices). Its Google Drive folder is chosen in the block added at the end (5.16).
  function syncPhoneNotes() {
    var f = document.getElementById('sy_drive');
    if (f && f.parentNode && f.parentNode.style.display !== 'none') f.parentNode.style.display = 'none';
    var p = document.getElementById('sy_popen');
    if (p && p.parentNode && p.parentNode.style.display !== 'none') {
      p.parentNode.style.display = 'none';
      var note = document.createElement('div');
      note.className = 'muted';
      note.style.marginTop = '6px';
      note.textContent = 'Phone par pairing code nahi khulta. PC par "Pairing shuru karein" dabayein, phir yahan us PC ka address, port aur code likhein.';
      p.parentNode.parentNode.insertBefore(note, p.parentNode);
    }
    var a = document.getElementById('sy_lanaddr');
    if (a && a.style.display !== 'none') a.style.display = 'none';
  }
  function hidePcOnly() { hideCards(); syncPhoneNotes(); }
  new MutationObserver(hidePcOnly).observe(document.documentElement, { childList: true, subtree: true });
  hidePcOnly();
  pullPrefs();
})();

/* 5.13 (phone app only): first start (new store, backup, or link to a PC) and the app update.
 * The server answers /api/store/* and /api/app/update* only in the phone app. Nothing here runs on the PC. */
(function () {
  'use strict';
  var N = window.MedStoreNative || null;
  var HOUR = 3600 * 1000;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function val(id) { var e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; }
  function getJson(url) {
    return fetch(url, { credentials: 'same-origin' }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, body: j || {} }; }, function () { return { ok: false, body: {} }; });
    }).catch(function () { return { ok: false, body: {} }; });
  }
  function postJson(url, data) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {})
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, body: j || {} }; }, function () { return { ok: r.ok, body: {} }; });
    }).catch(function () { return { ok: false, body: { error: 'Network nahi mila. Dobara try karein.' } }; });
  }

  // ---- A. first start: this phone has no store yet
  function card(id, title, text, inner) {
    return '<div id="' + id + '" style="background:#fff;border:1px solid #d0d7de;border-radius:12px;padding:12px 14px;margin-bottom:12px">' +
      '<div style="font-weight:700;font-size:17px">' + title + '</div>' +
      '<div style="color:#444;font-size:14px;margin:4px 0 10px">' + text + '</div>' + inner + '</div>';
  }
  function field(id, label, type, extra) {
    return '<label style="display:block;font-size:13px;color:#333;margin:6px 0 2px">' + label + '</label>' +
      '<input id="' + id + '" type="' + type + '"' + (extra || '') +
      ' style="width:100%;box-sizing:border-box;padding:9px;border:1px solid #7c858e;border-radius:8px;font:inherit">';
  }
  function button(id, label, primary) {
    return '<button id="' + id + '" style="margin-top:10px;width:100%;padding:11px;border-radius:10px;border:' +
      (primary ? '0' : '1px solid #7c858e') + ';background:' + (primary ? '#1e3a8a' : '#fff') + ';color:' +
      (primary ? '#fff' : '#1b1f23') + ';font:inherit;font-weight:700">' + label + '</button>';
  }
  function storeSetup() {
    if (document.getElementById('storesetup')) return;
    var box = document.createElement('div');
    box.id = 'storesetup';
    box.style.cssText = 'position:fixed;inset:0;z-index:9000;background:#f3f6fa;overflow:auto;padding:16px 14px 40px;' +
      'font:15px/1.4 system-ui,Arial,sans-serif;color:#1b1f23;box-sizing:border-box';
    box.innerHTML = '<div style="max-width:520px;margin:0 auto">' +
      '<h2 style="margin:8px 0 4px">Store shuru karein</h2>' +
      '<div style="color:#444;margin-bottom:12px">Ye phone pehli dafa khula hai. Teen mein se ek chunein:</div>' +
      card('ss_card_new', '🏪 Naya store', 'Ye phone naye store ke liye hai. Data khali shuru hoga.',
        field('ss_name', 'Store ka naam *', 'text', ' maxlength="80"') +
        field('ss_phone', 'Phone (optional)', 'tel', ' maxlength="30"') +
        field('ss_addr', 'Address (optional)', 'text', ' maxlength="200"') +
        button('ss_new', 'Naya store banayein', true)) +
      card('ss_card_restore', '📂 Purana store (backup se)',
        'Pehle kisi phone ya PC ka MedStore backup folder chunein. Data, settings aur photos wapas aa jayen ge.',
        button('ss_restore', 'Backup folder chunein', false)) +
      card('ss_card_pc', '🔗 PC se judein (abhi taiyar nahi)',
        'Ye phone abhi PC ke store se nahi judega, kyunki phone ko pehle PC ka store chahiye. Ye option agle step mein chalega. Abhi naya store banayein ya purana backup chunein.',
        field('ss_addr_pc', 'PC ka address (jaise 192.168.1.10)', 'text', '') +
        field('ss_port', 'Port (PC par dikhaya hua)', 'number', '') +
        field('ss_code', '6 digit code', 'text', ' inputmode="numeric" maxlength="6"') +
        button('ss_pc', 'PC se judein', true)) +
      '<div id="ss_msg" style="min-height:22px;margin-top:4px;font-weight:600"></div></div>';
    document.body.appendChild(box);
    ['ss_pc', 'ss_addr_pc', 'ss_port', 'ss_code'].forEach(function (id) {   // PC link: not ready yet
      var el = document.getElementById(id); if (el) el.disabled = true;
    });
    var msg = document.getElementById('ss_msg');
    function say(t, bad) { msg.textContent = t; msg.style.color = bad ? '#b42318' : '#1a7f37'; }
    function busy(id, on) { var b = document.getElementById(id); if (b) b.disabled = on; }
    document.getElementById('ss_new').onclick = function () {
      if (!val('ss_name')) return say('Store ka naam likhein.', true);
      busy('ss_new', true); say('Save ho raha hai...');
      postJson('/api/store/setup', { mode: 'new', name: val('ss_name'), phone: val('ss_phone'), address: val('ss_addr') })
        .then(function (r) {
          if (r.ok) return location.reload();
          busy('ss_new', false); say(r.body.error || 'Save nahi hua.', true);
        });
    };
    document.getElementById('ss_restore').onclick = function () {
      if (N && N.restoreBackup) { N.restoreBackup(); say('Backup folder chunein. Restore ke baad app dobara khulegi.'); }
      else say('Backup sirf MedStore phone app mein hota hai.', true);
    };
    document.getElementById('ss_pc').onclick = function () {
      var port = parseInt(val('ss_port'), 10);
      if (!val('ss_addr_pc')) return say('PC ka address likhein.', true);
      if (!(port > 0)) return say('Port likhein (PC par dikhaya hua).', true);
      if (!/^\d{6}$/.test(val('ss_code'))) return say('6 digit ka code likhein.', true);
      busy('ss_pc', true); say('PC se jud raha hai...');
      postJson('/api/store/setup', { mode: 'pc', addr: val('ss_addr_pc'), port: port, code: val('ss_code') })
        .then(function (r) {
          if (r.ok) return location.reload();
          busy('ss_pc', false); say(r.body.error || 'PC se nahi judaa.', true);
        });
    };
  }
  getJson('/api/store/state').then(function (r) {
    if (r.ok && r.body.needs_setup) storeSetup();
  });

  // ---- B. app update: the app downloads a newer APK; one tap installs it (Android asks to confirm)
  function banner(text, label, onClick) {
    var b = document.getElementById('appupd');
    if (!b) {
      b = document.createElement('div');
      b.id = 'appupd';
      b.style.cssText = 'position:fixed;left:8px;right:8px;bottom:8px;z-index:8000;background:#fff;border:1px solid #c5ccd3;' +
        'border-radius:10px;box-shadow:0 4px 16px rgba(0,0,0,.2);padding:10px 12px;display:flex;gap:8px;align-items:center;' +
        'flex-wrap:wrap;font:14px system-ui,Arial,sans-serif;color:#1b1f23';
      document.body.appendChild(b);
    }
    b.innerHTML = '<span style="flex:1;min-width:170px">' + esc(text) + '</span>' +
      (label ? '<button id="appupd_go" style="padding:8px 12px;border-radius:8px;border:0;background:#1e3a8a;color:#fff;font-weight:700">' + esc(label) + '</button>' : '') +
      '<button id="appupd_x" style="padding:8px 10px;border-radius:8px;border:1px solid #c5ccd3;background:#fff">Baad mein</button>';
    document.getElementById('appupd_x').onclick = function () { b.remove(); };
    if (label && onClick) document.getElementById('appupd_go').onclick = onClick;
  }
  function appUpdate() {
    if (!N || !N.installUpdate || document.getElementById('storesetup')) return;
    getJson('/api/app/update').then(function (r) {
      var u = r.body;
      if (!r.ok || !u.available) return;
      var name = u.versionName ? ' ' + u.versionName : '';
      banner('Naya version' + name + ' aa gaya hai. Download ho raha hai...', '', null);
      postJson('/api/app/update/fetch', {}).then(function (d) {
        if (!d.ok || !d.body.path) return banner('Update download nahi hua. ' + (d.body.error || ''), '', null);
        banner('Naya version' + name + ' tayyar hai.', 'Abhi install karein', function () {
          if (N.installUpdate(d.body.path) === 'NEED_PERMISSION') {
            banner('Pehle is app ko "Unknown apps" ki ijazat dein (Settings khul rahi hai). Phir dobara dabayein.', '', null);
          }
        });
      });
    });
  }
  setTimeout(appUpdate, 4000);
  setInterval(appUpdate, 6 * HOUR);
})();

/* 5.13: phone backup menu. The native menu (three dots) went with the action bar, so its three backup actions
   sit behind a button in the web header. Shown only when the native bridge has them. */
(function () {
  var N = window.MedStoreNative;
  if (!N || typeof N.backupNow !== 'function') return;
  var BTN = 'border:1px solid #c7d0db;border-radius:10px;background:#fff;color:#1b1f23;padding:10px 12px;margin-top:8px;' +
    'width:100%;text-align:left;font:15px/1.3 system-ui,Arial,sans-serif;cursor:pointer';
  function hideSheet() { var s = document.getElementById('phbk_sheet'); if (s) s.style.display = 'none'; }
  function act(fn) { return function () { hideSheet(); try { fn(); } catch (e) { /* the native side shows its own message */ } }; }
  function buildSheet() {
    var s = document.createElement('div');
    s.id = 'phbk_sheet';
    s.style.cssText = 'position:fixed;inset:0;z-index:8500;background:rgba(0,0,0,.35);display:none;align-items:flex-end;justify-content:center';
    s.innerHTML = '<div style="background:#fff;color:#1b1f23;width:100%;max-width:520px;border-radius:14px 14px 0 0;' +
      'padding:14px 14px 20px;box-sizing:border-box;font:15px/1.4 system-ui,Arial,sans-serif">' +
      '<div style="font-weight:700;font-size:16px">Backup</div>' +
      '<div id="phbk_state" style="color:#555;margin-top:4px"></div>' +
      '<button id="phbk_now" style="' + BTN + '">Abhi backup karein</button>' +
      '<button id="phbk_folder" style="' + BTN + '">Backup folder chunein (Google Drive folder bhi)</button>' +
      '<button id="phbk_restore" style="' + BTN + '">Purana backup wapas lein</button>' +
      '<button id="phbk_close" style="' + BTN + ';text-align:center;color:#b42318">Band karein</button>' +
      '</div>';
    document.body.appendChild(s);
    s.addEventListener('click', function (e) { if (e.target === s) hideSheet(); });
    document.getElementById('phbk_now').onclick = act(function () { N.backupNow(); });
    document.getElementById('phbk_folder').onclick = act(function () { N.chooseBackupFolder(); });
    document.getElementById('phbk_restore').onclick = act(function () { N.restoreBackup(); });
    document.getElementById('phbk_close').onclick = hideSheet;
    return s;
  }
  function showSheet() {
    var s = document.getElementById('phbk_sheet') || buildSheet();
    var st = document.getElementById('phbk_state');
    var has = typeof N.hasBackupFolder === 'function' && N.hasBackupFolder();
    if (st) st.textContent = has ? 'Backup folder chuna hua hai.' : 'Pehle "Backup folder chunein" dabayein.';
    s.style.display = 'flex';
  }
  function ensure() {
    var h = document.querySelector('header.top');
    if (!h || document.getElementById('phbk')) return;
    var b = document.createElement('button');
    b.id = 'phbk';
    b.type = 'button';
    b.title = 'Backup';
    b.setAttribute('aria-label', 'Backup');
    b.textContent = '💾';
    b.style.cssText = 'border:1px solid #c7d0db;border-radius:10px;background:#fff;padding:2px 10px;font-size:16px;line-height:1.3;cursor:pointer';
    b.onclick = showSheet;
    h.appendChild(b);
  }
  ensure();
  new MutationObserver(ensure).observe(document.body, { childList: true, subtree: true });
})();

/* 5.14 (phone app only): "Google se login" on the phone login screen. The page's own Google button does not work
 * inside the Android WebView, so this button asks Android for a Google account (Credential Manager). The app
 * returns a Google ID token; /api/phone/google_login checks it the same way as the PC does. The button shows only
 * when this APK was built with a Web client ID. Nothing here runs in a plain browser. */
(function () {
  'use strict';
  var BTN = 'display:block;width:100%;box-sizing:border-box;margin-top:10px;padding:11px;border-radius:10px;' +
    'border:1px solid #7c858e;background:#fff;color:#1b1f23;font:inherit;font-weight:700;cursor:pointer';
  var busy = false;

  function say(text, bad) {
    var m = document.getElementById('phgg_msg');
    if (!m) return;
    m.textContent = text;
    m.style.color = bad ? '#b42318' : '#1a7f37';
  }
  function setBusy(on) {
    busy = on;
    var b = document.getElementById('phgg');
    if (b) b.disabled = on;
  }
  function post(url, data) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {})
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, body: j || {} }; }, function () { return { ok: r.ok, body: {} }; });
    }).catch(function () { return { ok: false, body: { error: 'Network nahi mila. Dobara try karein.' } }; });
  }

  // Called by the Android app with JSON: {"ok":true,"credential":"..."} or {"ok":false,"error":"..."}
  window.medstoreGoogleResult = function (raw) {
    var r = {};
    try { r = JSON.parse(raw) || {}; } catch (e) { r = {}; }
    if (!r.ok || !r.credential) {
      setBusy(false);
      say(r.error === 'not_configured' ? 'Google login is phone par set nahi hai.'
        : 'Google login nahi hua ya band kar diya gaya. Dobara try karein.', true);
      return;
    }
    post('/api/phone/google_login', { credential: r.credential }).then(function (x) {
      if (x.ok && x.body.token) {
        try { localStorage.setItem('tok', x.body.token); } catch (e) { setBusy(false); say('Login save nahi ho saka.', true); return; }
        location.reload();
        return;
      }
      setBusy(false);
      say(x.body.error || 'Google login nahi hua.', true);
    });
  };

  function addButton() {
    var n = window.MedStoreNative;
    if (!n || typeof n.googleSignIn !== 'function' || typeof n.googleConfigured !== 'function') return;
    var lb = document.getElementById('lb');   // the login button of the login screen
    if (!lb || document.getElementById('phgg')) return;
    if (!n.googleConfigured()) return;
    var b = document.createElement('button');
    b.id = 'phgg';
    b.type = 'button';
    b.textContent = 'Google se login';
    b.style.cssText = BTN;
    var m = document.createElement('div');
    m.id = 'phgg_msg';
    m.style.cssText = 'min-height:18px;margin-top:6px;font-size:14px;font-weight:600';
    b.onclick = function () {
      if (busy) return;
      setBusy(true);
      say('Google account chunein...');
      try { n.googleSignIn(); } catch (e) { setBusy(false); say('Google login is phone par abhi nahi chal sakta.', true); }
    };
    lb.parentNode.insertBefore(b, lb.nextSibling);
    lb.parentNode.insertBefore(m, b.nextSibling);
  }
  new MutationObserver(addButton).observe(document.body, { childList: true, subtree: true });
  addButton();
})();

/* 5.16 (phone app only): Google Drive folder for live sync. The owner picks one folder in Android's folder picker; this
 * phone copies its store's sync files in and out of it (DriveSync.kt), and so do the other devices of the store.
 * The PC keeps its own Drive folder path (Settings > Live sync). Shown above the Live sync buttons. */
(function () {
  'use strict';
  var N = window.MedStoreNative || null;
  if (!N || typeof N.chooseSyncFolder !== 'function' || typeof N.syncFolderNow !== 'function') return;
  var waiting = false;
  var waitTimer = 0;

  function $(id) { return document.getElementById(id); }
  function say(text) { var m = $('dfold_msg'); if (m) m.textContent = text || ''; }
  function wait(text) {
    waiting = true;
    clearTimeout(waitTimer);
    waitTimer = setTimeout(function () { waiting = false; }, 120000);   // never stuck on a "please wait" text
    say(text);
  }
  function info() {
    try { return JSON.parse(N.syncFolderInfo() || '{}') || {}; } catch (e) { return {}; }
  }
  // Shows the folder name; returns the info, or null when the block is not on the page
  function showName() {
    var name = $('dfold_name');
    if (!name) return null;
    var i = info();
    name.textContent = i.set ? 'Folder: ' + (i.name || '(naam nahi mila)') : 'Abhi koi Drive folder nahi chuna gaya';
    return i;
  }
  function refresh() {
    var i = showName();
    if (i && !waiting) say(i.status ? i.status + (i.at ? ' (' + i.at + ')' : '') : '');
  }
  // The Android app calls this after a folder change or a sync round, with the message to show
  window.medstoreDriveResult = function (msg) {
    waiting = false;
    clearTimeout(waitTimer);
    say(String(msg || ''));
    showName();
  };

  function ensure() {
    if ($('dfold')) return;
    var save = $('sy_save');   // the Live sync button row: "Save karein", "Sync on karein", ...
    if (!save || !save.parentNode || !save.parentNode.parentNode) return;
    var box = document.createElement('div');
    box.id = 'dfold';
    box.className = 'fld';
    box.style.marginTop = '8px';
    box.innerHTML =
      '<label>Google Drive folder (is store ke sab devices ke liye ek hi folder)</label>' +
      '<div id="dfold_name" style="font-weight:700;margin:4px 0"></div>' +
      '<div class="muted">Upar "Is device ka naam" aur "Store ka naam" likh kar "Save karein" dabayein, phir folder chunein. ' +
      'Har device par wahi store ka naam aur wahi Drive folder chunein. Phir "Sync on karein" dabayein.</div>' +
      '<div class="row" style="margin-top:6px">' +
      '<button class="btn" id="dfold_pick">Drive folder chunein</button> ' +
      '<button class="btn" id="dfold_now">Abhi sync karein</button> ' +
      '<button class="btn" id="dfold_clear">Folder hatayein</button></div>' +
      '<div id="dfold_msg" class="muted" style="margin-top:6px;min-height:18px"></div>';
    save.parentNode.parentNode.insertBefore(box, save.parentNode);
    $('dfold_pick').onclick = function () { wait('Folder chunein...'); N.chooseSyncFolder(); };
    $('dfold_now').onclick = function () { wait('Sync ho raha hai, intezar karein...'); N.syncFolderNow(); };
    $('dfold_clear').onclick = function () { wait('Folder hata raha hai...'); N.clearSyncFolder(); };
    refresh();
  }
  new MutationObserver(ensure).observe(document.body, { childList: true, subtree: true });
  setInterval(refresh, 20000);
  ensure();
})();
