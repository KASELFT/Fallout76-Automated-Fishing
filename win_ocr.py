"""Windows built-in OCR helper (Windows.Media.Ocr via PowerShell WinRT).

No third-party OCR package is required.  The OCR engine is only invoked on the
caught-fish label crop (once per catch), in a background thread, so it never
blocks the fishing control loop.

The game font is missing the rare glyph ``鮰`` used by 黄鮰鱼; it is rendered
as a solid golden rectangle (tofu).  We detect that box geometrically and match
it against the known Fallout 76 species names instead of trusting OCR on the
tofu glyph.  Multiple preprocessing passes are voted to cope with Windows OCR
occasionally truncating long names.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import sys
from collections import Counter

import cv2
import numpy as np

from f76_io import imwrite

if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, '_MEIPASS', BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR
PS_SCRIPT = os.path.join(RES_DIR, 'tools', 'win_ocr.ps1')

# Simplified-Chinese Fallout 76 fishing species (39 fish + 12 newts), from
# Bethesda's official fishing guide.  Used for conservative OCR correction and
# for resolving the missing-glyph tofu character.
KNOWN_FISH_NAMES = [
    '镊颌银汉鱼', '暗色狗鱼', '红腹雅罗鱼', '脊鳟鱼', '红鲑鱼', '啸日鱼',
    '玻璃梭鲈', '黄鮰鱼',
    '高山锯腮鱼', '沼泽锯腮鱼', '泥浆锯腮鱼', '毒性锯腮鱼', '炭黑锯腮鱼',
    '静电锯腮鱼', '森林锯腮鱼',
    '盔棘鱼', '灰白伏击鱼', '血鲶', '水泡鱼', '蓝鳍电鱼', '潜沼鱼', '鬼颚鱼',
    '噬食鱼', '卡诺瓦水虎鱼', '棱皮鱼', '圆腹鲑鳟鱼', '紫色辐射弹涂鱼',
    '尖刺鲷鱼', '风暴鱼',
    '荧光伏击鱼', '荧光潜沼鱼', '荧光噬食鱼', '荧光卡诺瓦水虎鱼',
    '荧光圆腹鲑鳟鱼', '荧光棘鱼', '荧光风暴鱼',
    '绞肠鲶', '“降世之颚”汭·坎诺斯', '激浪威拉德',
    '炭黑蝾螈', '粉色蝾螈', '黏土蝾螈', '圆点蝾螈', '紫色蝾螈', '带状蝾螈',
    '鳞片蝾螈', '条纹蝾螈', '阴影蝾螈', '花斑蝾螈', '斑点蝾螈', '石斑蝾螈',
    '黄金蝾螈',
]

_STAR_CHARS = set('★☆*✩✪✦✧女男●○◆◇■□▲△▼▽')


def _yellow_mask(img):
    b = img[:, :, 0].astype(np.int16)
    g = img[:, :, 1].astype(np.int16)
    r = img[:, :, 2].astype(np.int16)
    return ((r > 190) & (g > 150) & (b < 150) &
            ((r - b) > 80) & ((g - b) > 45)).astype(np.uint8)


def clean_fish_name(text: str) -> str:
    """Normalize OCR output like '女 女 女 石 斑 蝾 螈' -> '石斑蝾螈'."""
    if not text:
        return ''
    toks = [t.strip() for t in re.split(r'\s+', text.strip()) if t.strip()]
    out = []
    for tok in toks:
        if all(ch in _STAR_CHARS for ch in tok):
            continue
        # OCR noise such as 'n', '0', '£', '《', '。' is stripped; keep CJK
        # and the middle dot used by a legendary fish name.
        tok = re.sub(r'[^\u4e00-\u9fff·]', '', tok)
        if tok:
            out.append(tok)
    name = ''.join(out).strip()
    # Common OCR confusion for an actual game fish name (newt/salamander).
    for bad in ('蝶螈', '蝶蚣', '蝶蜿'):
        name = name.replace(bad, '蝾螈')
    return name


def windows_ocr(image_path: str, timeout: float = 8.0) -> str:
    """Run Windows.Media.Ocr on an image and return plain UTF-8 text."""
    if not os.path.isfile(image_path) or not os.path.isfile(PS_SCRIPT):
        return ''
    exe = shutil.which('powershell.exe') or shutil.which('powershell')
    if not exe:
        default_ps = r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
        if os.path.isfile(default_ps):
            exe = default_ps
    if not exe:
        return ''
    try:
        cp = subprocess.run(
            [exe, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
             PS_SCRIPT, '-Path', os.path.abspath(image_path)],
            capture_output=True, timeout=timeout)
        if cp.returncode != 0:
            return ''
        return cp.stdout.decode('utf-8', 'replace').strip()
    except Exception:
        return ''


def _refine_crop(crop):
    """Trim a loose label crop down to the actual golden glyph cluster."""
    if crop is None or crop.size == 0:
        return None
    H, W = crop.shape[:2]
    if H < 8 or W < 8:
        return None
    ym = _yellow_mask(crop)
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(ym, 8)
    comps = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if (area >= max(12, int(H * W * 0.00015)) and
                0.32 * H <= h <= 1.10 * H and
                w <= 1.8 * H and area >= 0.03 * h * w):
            comps.append((int(x), int(y), int(w), int(h), int(area)))
    if not comps:
        return None
    comps.sort()
    max_gap = max(6, int(H * 1.15))
    groups = []
    cur = [comps[0]]
    right = comps[0][0] + comps[0][2]
    for c in comps[1:]:
        if c[0] - right <= max_gap:
            cur.append(c)
            right = max(right, c[0] + c[2])
        else:
            groups.append(cur)
            cur = [c]
            right = c[0] + c[2]
    groups.append(cur)
    grp = max(groups, key=lambda g: sum(c[4] for c in g))
    x0 = min(c[0] for c in grp)
    x1 = max(c[0] + c[2] for c in grp)
    y0 = min(c[1] for c in grp)
    y1 = max(c[1] + c[3] for c in grp)
    pad = max(2, int(H * 0.05))
    out = crop[max(0, y0 - pad):min(H, y1 + pad),
               max(0, x0 - pad):min(W, x1 + pad)].copy()
    if out.size == 0 or out.shape[1] < max(6, int(out.shape[0] * 0.15)):
        return None
    return out


def _find_tofu(crop):
    """Detect a solid missing-glyph rectangle (tofu) inside a text crop."""
    H = crop.shape[0]
    ym = _yellow_mask(crop)
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(ym, 8)
    best = None
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if h <= 0 or w <= 0:
            continue
        fill = area / float(w * h)
        if (0.30 * H <= h <= 0.96 * H and 0.16 * h <= w <= 0.80 * h and
                fill >= 0.88 and area >= 0.25 * h * h):
            if best is None or area > best[4]:
                best = (int(x), int(y), int(w), int(h), int(area))
    return best


def _char_blocks(crop):
    """Column blocks roughly corresponding to one glyph each."""
    H = crop.shape[0]
    ym = _yellow_mask(crop)
    col = (ym.sum(axis=0) > 0).astype(np.uint8)
    k = max(3, int(H * 0.16))
    if k > 1 and col.size:
        col = cv2.morphologyEx(col.reshape(1, -1), cv2.MORPH_CLOSE,
                               np.ones(k, np.uint8)).ravel()
    runs = []
    on = False
    st = 0
    for i, v in enumerate(col):
        if v and not on:
            st = i
            on = True
        elif not v and on:
            runs.append((st, i - 1))
            on = False
    if on:
        runs.append((st, len(col) - 1))
    return runs


def _is_rare_char(ch):
    """Characters outside GB2312 are candidates for the game's missing glyph."""
    if ch in '·“”':
        return False
    try:
        ch.encode('gb2312')
        return False
    except Exception:
        return True


def _best_known(cand):
    """Return (best_name, best_ratio, second_ratio) against known species."""
    if not cand:
        return '', 0.0, 0.0
    if cand in KNOWN_FISH_NAMES:
        return cand, 1.0, 0.0
    scored = sorted(
        ((difflib.SequenceMatcher(None, cand, n).ratio(), n)
         for n in KNOWN_FISH_NAMES),
        reverse=True)
    if not scored:
        return '', 0.0, 0.0
    second = scored[1][0] if len(scored) > 1 else 0.0
    return scored[0][1], scored[0][0], second


def _resolve_tofu(crop, tofu, work_dir):
    """Resolve a missing-glyph fish name using slot geometry + known species."""
    runs = _char_blocks(crop)
    if not runs:
        return ''
    tx, ty, tw, th, _area = tofu
    tcx = tx + tw / 2.0
    # Slot index = the glyph block overlapping the tofu box.
    idx = None
    for k, (a, b) in enumerate(runs):
        if b >= tx and a <= tx + tw:
            idx = k
            break
    if idx is None:
        idx = min(range(len(runs)),
                  key=lambda k: abs((runs[k][0] + runs[k][1]) / 2.0 - tcx))
    total = len(runs)
    if total >= 1:
        idx = max(0, min(total - 1, idx))
        # The only known species whose character at this slot is outside
        # GB2312 (i.e. likely missing from the game font) e.g. 黄鮰鱼.
        rare = [n for n in KNOWN_FISH_NAMES
                if len(n) == total and _is_rare_char(n[idx])]
        if len(rare) == 1:
            return rare[0]
    # Fallback: OCR with the tofu box erased, then align characters to slots
    # and vote per non-tofu position.
    erased = crop.copy()
    erased[max(0, ty - 2):min(erased.shape[0], ty + th + 2),
           max(0, tx - 4):min(erased.shape[1], tx + tw + 4)] = 0
    cands = _ocr_candidates(erased, work_dir)
    votes = []
    for c in cands:
        ch = list(c)
        if len(ch) == total:
            votes.append(ch)
        elif len(ch) == total - 1:
            votes.append(ch[:idx] + ['□'] + ch[idx:])
    pattern = ''
    if votes:
        slots = []
        for pos in range(total):
            if pos == idx:
                slots.append('□')
            else:
                cnt = Counter(v[pos] for v in votes if pos < len(v) and v[pos] != '□')
                slots.append(cnt.most_common(1)[0][0] if cnt else '□')
        pattern = ''.join(slots)
    candidates = [pattern] if pattern else []
    if pattern:
        wc = [n for n in KNOWN_FISH_NAMES if len(n) == len(pattern)]
        scored = []
        for n in wc:
            fixed = sum(1 for i, ch in enumerate(pattern)
                        if ch != '□' and ch == n[i])
            denom = max(1, sum(1 for ch in pattern if ch != '□'))
            scored.append((fixed / denom, n))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 0.5:
            if len(scored) == 1 or scored[0][0] > scored[1][0]:
                return scored[0][1]
    return pattern or ''


def _ocr_candidates(crop, work_dir):
    """Run several OCR preprocessing variants and return cleaned candidates."""
    H = crop.shape[0]
    variants = []
    for h in (96, 120, 180):
        sc = float(h) / max(1, H)
        variants.append(('h%d' % h,
                         cv2.resize(crop, None, fx=sc, fy=sc,
                                    interpolation=cv2.INTER_CUBIC)))
        if h == 120:
            g = cv2.cvtColor(variants[-1][1], cv2.COLOR_BGR2GRAY)
            _, bw = cv2.threshold(g, 100, 255, cv2.THRESH_BINARY)
            variants.append(('bin120', bw))
            # Pure black/white Otsu variant (gold/white fish name -> white
            # glyphs on black background), robust to brightness/tint changes.
            try:
                _, bwo = cv2.threshold(
                    g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                variants.append(('otsu120', bwo))
            except Exception:
                pass
    if work_dir and not os.path.isdir(work_dir):
        try:
            os.makedirs(work_dir, exist_ok=True)
        except Exception:
            work_dir = None
    if not work_dir:
        work_dir = BASE_DIR
    outs = []
    for i, (_tag, img) in enumerate(variants):
        p = os.path.join(work_dir, '_ocr_variant_%d.png' % i)
        try:
            imwrite(p, img)
            raw = windows_ocr(p)
            c = clean_fish_name(raw)
            if c:
                outs.append(c)
        except Exception:
            pass
        finally:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
    return outs


def ocr_fish_name(crop, work_dir=None):
    """OCR a reward-label crop and return the best fish name (or '')."""
    refined = _refine_crop(crop)
    if refined is None:
        return ''
    tofu = _find_tofu(refined)
    if tofu is not None:
        name = _resolve_tofu(refined, tofu, work_dir)
        if name:
            return name
    cands = _ocr_candidates(refined, work_dir)
    if not cands:
        return ''
    # Score every candidate against the official species list; a full name
    # scores higher than a truncated OCR result.
    scored = []
    for c in cands:
        bn, br, sr = _best_known(c)
        scored.append((br, len(c), c, bn, sr))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    best_ratio, _blen, best_c, best_name, second_ratio = scored[0]
    if (best_name and best_ratio >= 0.60 and
            (best_ratio - second_ratio >= 0.08 or best_ratio >= 0.90)):
        return best_name
    # Ambiguous/unknown: prefer the most common longest OCR output.
    counts = Counter(c for c in cands)
    longest = max(len(c) for c in cands)
    pool = [c for c in cands if len(c) == longest]
    return max(pool, key=lambda c: counts[c]) if pool else best_c
