"""Code 128 (Code Set B) encoder for MedStore stock labels. Pure stdlib, Python 3.8+.

PATTERNS holds the bar/space widths of each symbol (elements of 1-4 modules, starting
with a bar), copied from the C128 array in static/barcode.js:
  0-102 data values; 103 Start A, 104 Start B, 105 Start C (6 elements = 11 modules);
  106 Stop 2331112 (7 elements = 13 modules), which barcode.js keeps as a separate pattern.
Only Code Set B is used (ASCII 0x20-0x7E), so every symbol starts with Start B (104).
"""
import math
from xml.sax.saxutils import escape as _xml_escape

PATTERNS = [
    '212222', '222122', '222221', '121223', '121322', '131222', '122213', '122312',
    '132212', '221213', '221312', '231212', '112232', '122132', '122231', '113222',
    '123122', '123221', '223211', '221132', '221231', '213212', '223112', '312131',
    '311222', '321122', '321221', '312212', '322112', '322211', '212123', '212321',
    '232121', '111323', '131123', '131321', '112313', '132113', '132311', '211313',
    '231113', '231311', '112133', '112331', '132131', '113123', '113321', '133121',
    '313121', '211331', '231131', '213113', '213311', '213131', '311123', '311321',
    '331121', '312113', '312311', '332111', '314111', '221411', '431111', '111224',
    '111422', '121124', '121421', '141122', '141221', '112214', '112412', '122114',
    '122411', '142112', '142211', '241211', '221114', '413111', '241112', '134111',
    '111242', '121142', '121241', '114212', '124112', '124211', '411212', '421112',
    '421211', '212141', '214121', '412121', '111143', '111341', '131141', '114113',
    '114311', '411113', '411311', '113141', '114131', '311141', '411131', '211412',
    '211214', '211232',
    '2331112',
]
START_B = 104
STOP = 106


def code128_clean(text):
    """Keep ASCII 0x20-0x7E; any other character becomes '?'."""
    text = '' if text is None else str(text)
    return ''.join(ch if 0x20 <= ord(ch) <= 0x7E else '?' for ch in text)


def code128_values(text):
    """[Start B] + [ord(c) - 32 for each cleaned char] + [mod-103 check value]."""
    data = [ord(ch) - 32 for ch in code128_clean(text)]
    check = (START_B + sum((i + 1) * v for i, v in enumerate(data))) % 103
    return [START_B] + data + [check]


def code128_modules(text):
    """Element widths (bar, space, bar, ... starting with a bar) of the whole symbol,
    stop included. sum(widths) == 11 * (len(cleaned) + 2) + 13."""
    widths = []
    for v in code128_values(text):
        widths.extend(int(d) for d in PATTERNS[v])
    widths.extend(int(d) for d in PATTERNS[STOP])
    return widths


def _num(x):
    """Short number text for SVG attributes: 40, 33.3333, 0.25."""
    s = '%.4f' % x
    return s.rstrip('0').rstrip('.') if '.' in s else s


def code128_svg(text, module_mm=0.25, height_mm=10.0, quiet=10):
    """Standalone SVG: white background, one black rect per bar, x in module units.
    Returns (svg_string, width_mm, height_mm)."""
    quiet = int(quiet)
    widths = code128_modules(text)
    vb_w = sum(widths) + 2 * quiet          # viewBox width, in modules
    h = _num(height_mm / module_mm)         # viewBox height, in modules
    width_mm = vb_w * module_mm
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%smm" height="%smm" viewBox="0 0 %d %s" '
        'shape-rendering="crispEdges">' % (_num(width_mm), _num(height_mm), vb_w, h),
        '<title>%s</title>' % _xml_escape(code128_clean(text)),
        '<rect x="0" y="0" width="%d" height="%s" fill="#fff"/>' % (vb_w, h),
    ]
    x = quiet
    for i, w in enumerate(widths):
        if i % 2 == 0:                      # even index = bar
            parts.append('<rect x="%d" y="0" width="%d" height="%s" fill="#000"/>' % (x, w, h))
        x += w
    parts.append('</svg>')
    return ''.join(parts), round(width_mm, 4), round(height_mm, 4)


def code128_tspl(text, x, y, narrow=2, height=60):
    """One TSPL command, no line ending: BARCODE x,y,"128",height,0,0,narrow,narrow*3,"data".
    Double quotes become apostrophes (same rule as server.py tspl_text)."""
    narrow = int(narrow)
    data = code128_clean(text).replace('"', "'")
    return 'BARCODE %d,%d,"128",%d,0,0,%d,%d,"%s"' % (
        int(x), int(y), int(height), narrow, narrow * 3, data)


def code128_fits(text, width_mm, quiet=10, min_module_mm=0.2, max_module_mm=0.4):
    """Largest module width (0.01 mm steps, rounded down, capped at max_module_mm) at which
    the symbol plus quiet zones fits in width_mm. None if even min_module_mm does not fit."""
    total = sum(code128_modules(text)) + 2 * int(quiet)
    if total * min_module_mm > width_mm:
        return None
    m = math.floor(min(width_mm / total, max_module_mm) * 100 + 1e-9) / 100
    return max(m, min_module_mm)
