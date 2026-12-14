/* QBarcode - small offline 1D barcode reader (EAN-13, EAN-8, UPC-A, Code 128). No library, works in any browser.
   QBarcode.decodeGray(gray, w, h) -> text|null ; QBarcode.decodeCanvas(canvas) -> text|null */
(function (G) {
  var L = ['3211', '2221', '2122', '1411', '1132', '1231', '1114', '1312', '1213', '3112'];
  var GG = ['1123', '1222', '2212', '1141', '2311', '1321', '4111', '2131', '3121', '2113'];
  var PAR = ['LLLLLL', 'LLGLGG', 'LLGGLG', 'LLGGGL', 'LGLLGG', 'LGGLLG', 'LGGGLL', 'LGLGLG', 'LGLGGL', 'LGGLGL'];
  var C128 = '212222,222122,222221,121223,121322,131222,122213,122312,132212,221213,221312,231212,112232,122132,122231,113222,123122,123221,223211,221132,221231,213212,223112,312131,311222,321122,321221,312212,322112,322211,212123,212321,232121,111323,131123,131321,112313,132113,132311,211313,231113,231311,112133,112331,132131,113123,113321,133121,313121,211331,231131,213113,213311,213131,311123,311321,331121,312113,312311,332111,314111,221411,431111,111224,111422,121124,121421,141122,141221,112214,112412,122114,122411,142112,142211,241211,221114,413111,241112,134111,111242,121142,121241,114212,124112,124211,411212,421112,421211,212141,214121,412121,111143,111341,131141,114113,114311,411113,411311,113141,114131,311141,411131,211412,211214,211232'.split(',');

  function dist(runs, off, pat) {            // squared error of normalised runs against a pattern string
    var n = pat.length, s = 0, m = 0, i;
    for (i = 0; i < n; i++) { s += runs[off + i]; m += +pat[i]; }
    var u = s / m, e = 0;
    for (i = 0; i < n; i++) { var d = runs[off + i] / u - +pat[i]; e += d * d; }
    return e;
  }
  function bestOf(runs, off, list) {
    var bi = -1, be = 1e9;
    for (var i = 0; i < list.length; i++) { var e = dist(runs, off, list[i]); if (e < be) { be = e; bi = i; } }
    return [bi, be];
  }
  function ean(runs, st, n8) {
    var half = n8 ? 4 : 6, total = 3 + half * 4 + 5 + half * 4 + 3;
    if (st + total > runs.length) return null;
    var g = [runs[st], runs[st + 1], runs[st + 2]], u = (g[0] + g[1] + g[2]) / 3;
    for (var i = 0; i < 3; i++) if (g[i] < u * 0.5 || g[i] > u * 1.7) return null;
    var p = st + 3, out = '', par = '', tot = 0, k;
    for (k = 0; k < half; k++, p += 4) {
      var a = bestOf(runs, p, L), b = bestOf(runs, p, GG);
      if (a[1] <= b[1]) { out += a[0]; par += 'L'; tot += a[1]; } else { out += b[0]; par += 'G'; tot += b[1]; }
      if (Math.min(a[1], b[1]) > 1.2) return null;
    }
    var c = [runs[p], runs[p + 1], runs[p + 2], runs[p + 3], runs[p + 4]], cs = c[0] + c[1] + c[2] + c[3] + c[4];
    for (i = 0; i < 5; i++) if (c[i] / (cs / 5) < 0.5 || c[i] / (cs / 5) > 1.7) return null;
    p += 5;
    for (k = 0; k < half; k++, p += 4) {
      var r = bestOf(runs, p, L);
      if (r[1] > 1.2) return null;
      out += r[0]; tot += r[1];
    }
    var e = [runs[p], runs[p + 1], runs[p + 2]], es = e[0] + e[1] + e[2];
    for (i = 0; i < 3; i++) if (e[i] / (es / 3) < 0.5 || e[i] / (es / 3) > 1.7) return null;
    if (!n8) {
      var f = PAR.indexOf(par);
      if (f < 0) return null;
      out = f + out;
    }
    var sum = 0, len = out.length;
    for (i = 0; i < len - 1; i++) sum += +out[i] * (((len - 1 - i) % 2) ? 3 : 1);
    if ((10 - sum % 10) % 10 !== +out[len - 1]) return null;
    if (!n8 && out[0] === '0') out = out.slice(1);      // UPC-A
    return out;
  }
  function code128(runs, st) {
    var sc = bestOf(runs, st, C128.slice(103, 106));
    if (sc[1] > 1.0 || st + 6 > runs.length) return null;
    var set = 'ABC'[sc[0]], sum = 103 + sc[0], out = '', pos = 1, p = st + 6, last = -1, mult = 0;
    for (;;) {
      if (p + 6 > runs.length) return null;
      var b = bestOf(runs, p, C128.slice(0, 103));
      if (b[1] > 1.3) {
        // maybe the stop pattern (7 runs: 2331112)
        var stp = [2, 3, 3, 1, 1, 1, 2];
        if (p + 7 <= runs.length) {
          var s = 0, e = 0, i; for (i = 0; i < 7; i++) s += runs[p + i];
          var u = s / 13; for (i = 0; i < 7; i++) { var d = runs[p + i] / u - stp[i]; e += d * d; }
          if (e < 1.5 && last >= 0) {
            var chk = last; sum -= last * (pos - 1);
            if (sum % 103 === chk) return out;
          }
        }
        return null;
      }
      var v = b[0];
      if (last >= 0) { /* previous symbol was data */ }
      // we always decode one symbol ahead: treat v as next; first check whether it is the checksum (followed by stop)
      var nxt = p + 6, isLast = false;
      if (nxt + 7 <= runs.length) {
        var s2 = 0, e2 = 0, i2, stp2 = [2, 3, 3, 1, 1, 1, 2]; for (i2 = 0; i2 < 7; i2++) s2 += runs[nxt + i2];
        var u2 = s2 / 13; for (i2 = 0; i2 < 7; i2++) { var d2 = runs[nxt + i2] / u2 - stp2[i2]; e2 += d2 * d2; }
        isLast = e2 < 1.5;
      }
      if (isLast) { return (sum % 103 === v) ? out : null; }
      sum += v * pos; pos++;
      if (set === 'C') { if (v < 100) out += (v < 10 ? '0' : '') + v; else if (v === 100) set = 'B'; else if (v === 101) set = 'A'; else if (v === 102) { } }
      else if (set === 'B') { if (v < 96) out += String.fromCharCode(32 + v); else if (v === 99) set = 'C'; else if (v === 101) set = 'A'; }
      else { if (v < 64) out += String.fromCharCode(32 + v); else if (v < 96) out += String.fromCharCode(v - 64); else if (v === 99) set = 'C'; else if (v === 100) set = 'B'; }
      p += 6; last = v;
    }
  }
  function tryRuns(runs) {                 // runs[0] is a bar
    var n = runs.length, i, r;
    for (i = 0; i + 3 < n; i += 2) {
      r = ean(runs, i, false) || ean(runs, i, true);
      if (r) return r;
    }
    for (i = 0; i + 7 < n; i += 2) {
      r = code128(runs, i);
      if (r) return r;
    }
    return null;
  }
  function rowToRuns(row, w) {
    var win = Math.max(15, (w / 8) | 0), i, acc = 0, thr = new Float32Array(w), q = [];
    var pre = new Float32Array(w + 1);
    for (i = 0; i < w; i++) pre[i + 1] = pre[i] + row[i];
    for (i = 0; i < w; i++) {
      var a = Math.max(0, i - win), b = Math.min(w, i + win + 1);
      thr[i] = (pre[b] - pre[a]) / (b - a) * 0.93;
    }
    var runs = [], cur = row[0] < thr[0] ? 1 : 0, len = 0;
    if (cur === 0) { /* start with a space: drop it so runs[0] is a bar */ }
    var started = cur === 1;
    for (i = 0; i < w; i++) {
      var bit = row[i] < thr[i] ? 1 : 0;
      if (bit === cur) len++;
      else { if (started) runs.push(len); else started = true; cur = bit; len = 1; if (!runs.length && bit === 1) started = true; }
    }
    if (started) runs.push(len);
    if (!runs.length) return runs;
    return runs;
  }
  function scanRows(gray, w, h) {
    var ys = [0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82, 0.1, 0.9], k, x, y;
    for (k = 0; k < ys.length; k++) {
      y = Math.min(h - 2, Math.max(1, Math.round(h * ys[k])));
      var row = new Float32Array(w);
      for (x = 0; x < w; x++) row[x] = (gray[(y - 1) * w + x] + gray[y * w + x] + gray[(y + 1) * w + x]) / 3;
      var runs = rowToRuns(row, w), r;
      // first run must be a bar: rowToRuns starts at the first bar already
      if (runs.length > 20) {
        r = tryRuns(runs); if (r) return r;
        r = tryRuns(runs.slice().reverse().length % 2 === runs.length % 2 ? runs.slice().reverse() : runs.slice().reverse()); if (r) return r;
        if (runs.length % 2 === 0) { r = tryRuns(runs.slice(1).reverse()); if (r) return r; }
        r = tryRuns(runs.slice(1)); if (r) return r;
      }
    }
    return null;
  }
  function transpose(gray, w, h) {
    var o = new Uint8Array(w * h), x, y;
    for (y = 0; y < h; y++) for (x = 0; x < w; x++) o[x * h + y] = gray[y * w + x];
    return o;
  }
  var API = {
    decodeGray: function (gray, w, h) {
      return scanRows(gray, w, h) || scanRows(transpose(gray, w, h), h, w);
    },
    decodeCanvas: function (cv) {
      var maxw = 900, s = Math.min(1, maxw / Math.max(cv.width, cv.height));
      var c2 = document.createElement('canvas'); c2.width = Math.round(cv.width * s); c2.height = Math.round(cv.height * s);
      var cx = c2.getContext('2d'); cx.drawImage(cv, 0, 0, c2.width, c2.height);
      var d = cx.getImageData(0, 0, c2.width, c2.height).data, g = new Uint8Array(c2.width * c2.height);
      for (var i = 0, j = 0; i < d.length; i += 4, j++) g[j] = (d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8;
      return API.decodeGray(g, c2.width, c2.height);
    }
  };
  G.QBarcode = API;
  if (typeof module !== 'undefined') module.exports = API;
})(typeof window !== 'undefined' ? window : globalThis);
