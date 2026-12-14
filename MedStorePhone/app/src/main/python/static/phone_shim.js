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
  new MutationObserver(hideCards).observe(document.documentElement, { childList: true, subtree: true });
  hideCards();
  pullPrefs();
})();
