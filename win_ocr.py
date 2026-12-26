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
    padded = cv2.copyMakeBorder(crop, max(4, H // 5), max(4, H // 5),
                                max(8, crop.shape[1] // 8),
                                max(4, H // 5),
                                cv2.BORDER_CONSTANT, value=(0, 0, 0))
    for h in (96, 120, 180):
        sc = float(h) / max(1, H)
        variants.append(('h%d' % h,
                         cv2.resize(crop, None, fx=sc, fy=sc,
                                    interpolation=cv2.INTER_CUBIC)))
        # Padding lets Windows OCR split tightly-clipped/partial labels
        # (e.g. '罗鱼' from a left-truncated 红腹雅罗鱼 crop).
        if h in (120, 180):
            variants.append(('pad%d' % h,
                             cv2.resize(padded, None,
                                        fx=float(h) / max(1, padded.shape[0]),
                                        fy=float(h) / max(1, padded.shape[0]),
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


# Common OCR confusions on the rare fish glyph 鮰 (rendered as tofu by the
# game font) and the game's stylised 鱼.  Only applied during calibration.
_OCR_FIXES = (
    ('茴', '鮰'), ('回', '鮰'), ('迥', '鮰'),
    ('宀', '鱼'), ('宝', '鱼'),
    ('又鱼', '汉鱼'),
    ('蝶螈', '蝾螈'), ('蝶蚣', '蝾螈'), ('蝶蜿', '蝾螈'),
)

_JUNK_HINTS = (
    '摄影机', '玩偶', '咖啡壶', '胶带', '螺丝', '弹簧', '水晶', '塑料',
    '布料', '皮革', '石棉', '齿轮', '黏着剂', '油罐', '金属', '零件',
    '瓶盖', '木头', '橡胶', '玻璃',
)


def calibrate_fish_name(raw: str):
    """Calibrate a raw OCR string to an official fish name.

    Returns (calibrated, kind, confidence) where kind is 'fish', 'junk' or
    'unknown'.  Handles full names, truncated tails such as '罗鱼'/'汉鱼',
    and OCR-confused rare glyphs such as '茴宀' -> 黄鮰鱼.
    """
    text = clean_fish_name(raw or '')
    if not text:
        return '', 'unknown', 0.0
    norm = text
    for bad, good in _OCR_FIXES:
        norm = norm.replace(bad, good)
    # exact
    if norm in KNOWN_FISH_NAMES:
        return norm, 'fish', 1.0
    # 1) full-string fuzzy match
    bn, br, sr = _best_known(norm)
    if bn and br >= 0.60 and (br - sr >= 0.08 or br >= 0.90):
        return bn, 'fish', br
    # 2) truncated/partial match: candidate is a suffix/prefix/substring of
    # one official fish name.  This is what maps '罗鱼'->红腹雅罗鱼,
    # '汉鱼'->镊颌银汉鱼 and '鮰鱼'->黄鮰鱼.
    if len(norm) >= 2:
        hits = []
        for n in KNOWN_FISH_NAMES:
            if norm in n:
                # full substring is very strong evidence when the tail is
                # distinctive ('罗鱼' only in 红腹雅罗鱼, '汉鱼' only in
                # 镊颌银汉鱼).
                hits.append((0.80 + 0.20 * len(norm) / max(1.0, len(n)), n))
                continue
            # best fuzzy substring window (allows one OCR glyph off)
            best_w = 0.0
            L = len(norm)
            if len(n) >= L:
                for st in range(0, len(n) - L + 1):
                    w = difflib.SequenceMatcher(None, norm, n[st:st + L]).ratio()
                    if w > best_w:
                        best_w = w
            if best_w >= 0.72:
                hits.append((0.65 + 0.20 * best_w, n))
        if hits:
            hits.sort(reverse=True)
            top_score, top_name = hits[0]
            second = hits[1][0] if len(hits) > 1 else 0.0
            # Ambiguous suffix (e.g. '锯腮鱼' matches 7 species) must not be
            # guessed; require a clear uniqueness margin.
            if top_score >= 0.78 and (top_score - second >= 0.10):
                return top_name, 'fish', min(1.0, top_score)
    # 3) rare glyph 鮰 is unique to 黄鮰鱼; any normalized form containing it
    if '鮰' in norm:
        return '黄鮰鱼', 'fish', 0.80
    # 4) junk / non-fish
    if len(text) >= 2 and (any(h in text for h in _JUNK_HINTS) or
                           (len(text) >= 6 and br < 0.45)):
        return '非鱼类', 'junk', 0.0
    return '', 'unknown', 0.0


def ocr_reward_label(crop, work_dir=None):
    """OCR a reward-label crop and return raw + calibrated info.

    Returns {'raw': str, 'calibrated': str, 'kind': 'fish'|'junk'|'unknown',
             'confidence': float}.  'raw' is the cleaned OCR text; 'calibrated'
    is the official fish name (or '非鱼类' for junk, '' when unresolved).
    """
    out = {'raw': '', 'calibrated': '', 'kind': 'unknown', 'confidence': 0.0}
    refined = _refine_crop(crop)
    if refined is None:
        return out
    cands = []
    tofu = _find_tofu(refined)
    if tofu is not None:
        name = _resolve_tofu(refined, tofu, work_dir)
        if name and name in KNOWN_FISH_NAMES:
            out.update(raw=name, calibrated=name, kind='fish', confidence=1.0)
            return out
        if name:
            cands.append(name)
    cands.extend(_ocr_candidates(refined, work_dir))
    # de-duplicate preserving order
    seen = set(); uniq = []
    for c in cands:
        if c and c not in seen:
            seen.add(c); uniq.append(c)
    cands = uniq
    if not cands:
        if tofu is not None:
            # Only one official species has a glyph missing from the game
            # font: 鮰 in 黄鮰鱼.
            out.update(raw='□鱼', calibrated='黄鮰鱼', kind='fish',
                       confidence=0.75)
        return out
    raw = max(cands, key=lambda c: (len(c), cands.count(c)))
    # score candidate calibrations; prefer fish matches with confidence
    best = None
    for c in cands:
        cal, kind, conf = calibrate_fish_name(c)
        score = conf + 0.10 * len(c)
        if kind == 'fish' and (best is None or score > best[0]):
            best = (score, cal, kind, conf, c)
    if best is not None:
        _sc, cal, kind, conf, c = best
        if tofu is not None and cal == '黄鮰鱼' and (
                '鱼' not in raw or raw in ('到色', '色', '回色', '鲍')):
            raw = '□鱼'
        out.update(raw=raw, calibrated=cal, kind='fish', confidence=conf)
        return out
    cal, kind, conf = calibrate_fish_name(raw)
    if kind == 'junk':
        out.update(raw=raw, calibrated='非鱼类', kind='junk', confidence=0.0)
    elif kind == 'fish':
        out.update(raw=raw, calibrated=cal, kind='fish', confidence=conf)
    else:
        # tofu present but OCR text unusable -> still 黄鮰鱼
        if tofu is not None and ('鱼' in raw or len(raw) <= 3):
            out.update(raw=raw, calibrated='黄鮰鱼', kind='fish',
                       confidence=0.70)
        else:
            out.update(raw=raw, calibrated='', kind='unknown', confidence=0.0)
    if tofu is not None and out.get('calibrated') == '黄鮰鱼' and (
            '鱼' not in out.get('raw', '') or
            out.get('raw') in ('到色', '色', '回色', '鲍')):
        out['raw'] = '□鱼'
    return out


def ocr_fish_name(crop, work_dir=None):
    """Backward-compatible wrapper returning the calibrated fish name (or '')."""
    info = ocr_reward_label(crop, work_dir)
    if info['kind'] == 'fish':
        return info['calibrated']
    return info['raw'] if info['raw'] else ''
