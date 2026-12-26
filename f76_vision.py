"""Vision detection for Fallout 76 fishing UI.

The fishing menu is a Scaleform SWF (interface/fishingmenu.swf).  Its layout is
defined in the SWF, which lets us infer the exact meaning of the HUD pieces:

  * WAITING state   : button hint bar shows  E) 抛竿   (CAST)
  * BOBBERING state : button hint bar shows  E) 开始卷线 (fish has bitten)
  * MINIGAME state  : a 300x300 logical-pixel dial is shown.  It has three
                      concentric rings, a center pivot dot, a catch-zone
                      "slice" (90 degrees wide in the vanilla fishing SWF) and the
                      fish icon.  Fish position is given by
                      angle = fishAngle, radius = 15 + (150-15)*(1-fishProgress)
                      i.e. fish moves towards the center as it is reeled in.

We detect the HUD visually for the vanilla fishing minigame.
"""
from __future__ import annotations

import math
import os
import sys
import time
import cv2
import numpy as np

from f76_io import imread, imwrite

if getattr(sys, 'frozen', False):
    _RES_DIR = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(sys.executable)))
else:
    _RES_DIR = os.path.dirname(os.path.abspath(__file__))


def _ui_downscale(frame, scales, max_h=1080):
    """Downscale very high resolutions (e.g. 4K) for cheap HUD matching.

    Templates are authored for 1440p; the passed scale list already includes
    frame_h/1440, so after downscaling by s every scale is multiplied by s.
    Returns (frame, scales, s).
    """
    h, w = frame.shape[:2]
    if h <= 1440:
        return frame, list(scales), 1.0
    s = float(max_h) / float(h)
    nw = max(1, int(round(w * s)))
    fr = cv2.resize(frame, (nw, int(max_h)), interpolation=cv2.INTER_AREA)
    return fr, [float(sc) * s for sc in scales], s


def _text_mask(img_bgr):
    """Black/white text mask using local bright-stroke contrast.

    A global threshold (Otsu) splits on bright scenery behind the
    semi-transparent bottom HUD bar and can miss the prompt in bright reverse
    views.  Subtracting a wide Gaussian local background keeps only bright
    text strokes -> pure black/white mask robust to lighting and view.
    """
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    bg = cv2.GaussianBlur(gray, (0, 0), 13.0)
    m = (gray - bg) > 18.0
    if not m.any():
        m = gray > 125.0
    return m.astype(np.float32)


def _gold_mask(img_bgr, strict=True):
    """Pale gold used by the dial rings, line, fish icon and center dot."""
    b = img_bgr[:, :, 0].astype(np.int16)
    g = img_bgr[:, :, 1].astype(np.int16)
    r = img_bgr[:, :, 2].astype(np.int16)
    if strict:
        return ((r > 175) & (g > 150) & (r - b > 35) & (g - b > 20)).astype(np.uint8)
    return ((r > 150) & (g > 130) & (r - b > 25) & (g - b > 15)).astype(np.uint8)


class Vision:
    PROMPT_THRESHOLD = 0.78

    def __init__(self, template_dir: str):
        self.template_dir = template_dir
        self.templates = {}
        for kind, fname in (('cast', 'prompt_cast.png'), ('reel', 'prompt_reel.png')):
            p = os.path.join(template_dir, fname)
            img = imread(p, cv2.IMREAD_COLOR)
            if img is None:
                raise FileNotFoundError(p)
            self.templates[kind] = img
        self._scaled_cache = {}
        # Bait name templates (Chinese UI) and "not enough bait" message template.
        self.bait_templates = {}
        for name in ('common', 'improved', 'superb'):
            p = os.path.join(template_dir, 'bait_%s.png' % name)
            img = imread(p, cv2.IMREAD_COLOR)
            if img is not None:
                self.bait_templates[name] = img
        self.msg_no_bait = imread(os.path.join(template_dir, 'msg_no_bait.png'), cv2.IMREAD_COLOR)
        self._bait_mask_cache = {}
        self._msg_mask_cache = {}
        # Adaptive UI-font scale hints (Microsoft Store / custom HUD sizes).
        self._prompt_scale_hint = None
        self._bait_scale_hint = None
        self._last_prompt_wide = 0.0
        self._last_bait_wide = 0.0

    # ---------------- prompt / state detection ----------------
    def _prompt_template(self, kind: str, scale: float):
        key = (kind, round(scale, 4))
        if key not in self._scaled_cache:
            tm = self.templates[kind]
            if abs(scale - 1.0) > 0.01:
                tm = cv2.resize(tm, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            self._scaled_cache[key] = _text_mask(tm)
        return self._scaled_cache[key]

    @staticmethod
    def _wide_scales(base_scales, hint=None):
        """Candidate template scales beyond the default +-10% range."""
        base = 1.0
        try:
            base = float(np.median(list(base_scales))) if base_scales else 1.0
        except Exception:
            base = 1.0
        out = []
        if hint:
            out.append(float(hint))
        for f in (0.62, 0.70, 0.78, 0.86, 0.94, 1.06, 1.14,
                  1.22, 1.32, 1.42, 1.54, 1.68, 1.84, 2.00):
            out.append(base * f)
        return out

    @staticmethod
    def _merge_scales(*lists):
        out = []
        for arr in lists:
            for v in arr:
                v = float(v)
                if v <= 0.05:
                    continue
                if any(abs(v - u) < max(0.012, u * 0.018) for u in out):
                    continue
                out.append(v)
        return out

    def match_prompt(self, frame, kind: str, scales):
        """Best template match of a bottom button-hint prompt.

        Returns (score, (x, y), scale).  x/y are frame pixel coordinates of the
        matched template's top-left corner.
        """
        h, w = frame.shape[:2]
        y0 = int(h * 0.75)
        roi = frame[y0:h, :, :]
        roi_mask = _text_mask(roi)
        best = (-1.0, (0, 0), 1.0)
        for sc in scales:
            tm = self._prompt_template(kind, sc)
            th, tw = tm.shape[:2]
            if th > roi_mask.shape[0] or tw > roi_mask.shape[1]:
                continue
            res = cv2.matchTemplate(roi_mask, tm, cv2.TM_CCORR_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx > best[0]:
                best = (float(mx), (int(loc[0]), int(loc[1] + y0)), float(sc))
        return best

    def detect_prompts(self, frame, scales):
        # 4K/fullscreen: downscale the whole frame before template matching;
        # this keeps the BOBBERING/bite loop fast enough to hook fish in time.
        fr, scs, s = _ui_downscale(frame, scales)
        # Fast path: once the HUD font scale was discovered, test only that
        # scale first (2 template matches instead of 10-30).
        if self._prompt_scale_hint:
            hs = [self._prompt_scale_hint]
            hcs, hcl, hcsc = self.match_prompt(fr, 'cast', hs)
            hrs, hrl, hrsc = self.match_prompt(fr, 'reel', hs)
            if max(hcs, hrs) >= self.PROMPT_THRESHOLD:
                cs, cl, csc = hcs, hcl, hcsc
                rs, rl, rsc = hrs, hrl, hrsc
                if s != 1.0:
                    cl = (int(round(cl[0] / s)), int(round(cl[1] / s)))
                    rl = (int(round(rl[0] / s)), int(round(rl[1] / s)))
                    csc = csc / s; rsc = rsc / s
                return {
                    'cast': True, 'reel': rs >= self.PROMPT_THRESHOLD,
                    'cast_score': cs, 'cast_loc': cl, 'cast_scale': csc,
                    'reel_score': rs, 'reel_loc': rl, 'reel_scale': rsc,
                }
        fast = self._merge_scales(list(scs), [self._prompt_scale_hint]
                                  if self._prompt_scale_hint else [])
        cs, cl, csc = self.match_prompt(fr, 'cast', fast)
        rs, rl, rsc = self.match_prompt(fr, 'reel', fast)
        # Microsoft Store / Game Pass / custom HUD can use a larger or smaller
        # font scale than the default +-10%.  Fall back to a wide scale sweep
        # (throttled while IDLE) and remember the discovered scale.
        if max(cs, rs) < max(0.70, self.PROMPT_THRESHOLD - 0.06):
            now = time.time()
            if now - self._last_prompt_wide >= 0.35:
                self._last_prompt_wide = now
                wide = self._merge_scales(
                    self._wide_scales(scs), fast)
                wcs, wcl, wcsc = self.match_prompt(fr, 'cast', wide)
                wrs, wrl, wrsc = self.match_prompt(fr, 'reel', wide)
                if wcs > cs:
                    cs, cl, csc = wcs, wcl, wcsc
                if wrs > rs:
                    rs, rl, rsc = wrs, wrl, wrsc
                best_sc = csc if cs >= rs else rsc
                if max(cs, rs) >= self.PROMPT_THRESHOLD:
                    self._prompt_scale_hint = float(best_sc)
        if s != 1.0:
            cl = (int(round(cl[0] / s)), int(round(cl[1] / s)))
            rl = (int(round(rl[0] / s)), int(round(rl[1] / s)))
            csc = csc / s
            rsc = rsc / s
        return {
            'cast': cs >= self.PROMPT_THRESHOLD,
            'reel': rs >= self.PROMPT_THRESHOLD,
            'cast_score': cs, 'cast_loc': cl,
            'cast_scale': csc,
            'reel_score': rs, 'reel_loc': rl,
            'reel_scale': rsc,
        }

    @staticmethod
    def find_reward_fish_label(frame):
        """Find the caught-fish label bar (top-left dark strip with golden text).

        Reward screen shows a black strip like "★★★ 石斑蝾螈" near the upper-left.
        Returns a tightly cropped BGR image of the full fish name (stars removed)
        for OCR, or None.  The crop is limited to the glyph cluster so long names
        are never truncated and bright scenery far to the right is ignored.
        """
        h, w = frame.shape[:2]
        if h < 120 or w < 200:
            return None
        x1 = min(w, int(w * 0.55))
        y0 = int(h * 0.20)
        y1 = int(h * 0.62)
        roi = frame[y0:y1, 0:x1]
        if roi.size == 0:
            return None
        b = roi[:, :, 0].astype(np.int16)
        g = roi[:, :, 1].astype(np.int16)
        r = roi[:, :, 2].astype(np.int16)
        yellow = ((r > 190) & (g > 150) & (b < 150) &
                  ((r - b) > 80) & ((g - b) > 45))
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        dark = gray < 45
        # The banner is a black strip starting at the left client edge; require
        # both a dark left margin and dark text background to avoid golden
        # scenery being mistaken for a label.
        lw = min(roi.shape[1], max(8, int(w * 0.22)))
        ew = min(roi.shape[1], max(3, int(w * 0.006)))
        ld = dark[:, :lw].mean(axis=1)
        ed = dark[:, :ew].mean(axis=1)
        pure = gray < 35
        cnt = yellow.sum(axis=1)
        row_thr = max(4, int(w * 0.0016))
        good = (ld > 0.68) & (ed > 0.45) & (cnt >= row_thr)
        ys = np.where(good)[0]
        if ys.size < 4:
            return None
        groups = []
        start = prev = int(ys[0])
        for y in ys[1:]:
            y = int(y)
            if y - prev <= 4:
                prev = y
            else:
                groups.append((start, prev))
                start = prev = y
        groups.append((start, prev))
        best = None
        for gy0, gy1 in groups:
            gh = gy1 - gy0 + 1
            if gh < max(8, int(h * 0.010)) or gh > int(h * 0.10):
                continue
            band = yellow[gy0:gy1 + 1].astype(np.uint8)
            n, _lab, stats, _cent = cv2.connectedComponentsWithStats(band, 8)
            comps = []
            for i in range(1, n):
                x, y, wc, hc, area = stats[i]
                if area < max(8, int(gh * gh * 0.02)):
                    continue
                if hc < max(4, int(gh * 0.32)) or hc > int(gh * 1.15):
                    continue
                if wc > int(gh * 1.8):
                    continue
                comps.append((int(x), int(y), int(wc), int(hc), int(area)))
            if not comps:
                continue
            comps.sort()
            lefts = [c for c in comps if c[0] < 0.25 * w]
            if not lefts:
                continue
            cur = [lefts[0]]
            right = lefts[0][0] + lefts[0][2]
            max_gap = max(8, int(gh * 1.15))
            for c in comps:
                if c[0] <= right:
                    continue
                if c[0] - right <= max_gap:
                    cur.append(c)
                    right = max(right, c[0] + c[2])
                else:
                    break
            cx0 = min(c[0] for c in cur)
            cx1 = max(c[0] + c[2] for c in cur)
            if (cx1 - cx0) < max(10, int(w * 0.008)):
                continue
            if len(cur) < 2:
                continue
            # A real reward label is a SOLID BLACK horizontal strip: it has
            # pure-black padding rows above and below the golden text and a
            # clean dark background behind the glyphs.  Validate EACH candidate
            # (not just the best-scoring one) so warm armour/rod/scenery blobs
            # are rejected without hiding a real label on the same frame.
            span = min(roi.shape[1], max(int(w * 0.18),
                                         cx1 + int(max(4, w * 0.01))))
            frac = pure[:, :span].mean(axis=1)
            up = 0
            yy = gy0 - 1
            while yy >= 0 and frac[yy] > 0.88:
                up += 1
                yy -= 1
            down = 0
            yy = gy1 + 1
            while yy < frac.size and frac[yy] > 0.88:
                down += 1
                yy += 1
            if up < 3 or down < 3 or up + down < max(6, int(gh * 0.5)):
                continue
            band_pure = pure[gy0:gy1 + 1, :span]
            band_yellow = yellow[gy0:gy1 + 1, :span]
            nony = ~band_yellow
            if nony.any() and float(band_pure[nony].mean()) < 0.78:
                continue
            score = (float(ld[gy0:gy1 + 1].mean()) +
                     float(ed[gy0:gy1 + 1].mean()) * 0.5 +
                     min(1.0, sum(c[4] for c in cur) / max(1.0, gh * gh * 2.0)))
            if best is None or score > best[0]:
                best = (score, gy0, gy1, cx0, cx1)
        if best is None:
            return None
        _, gy0, gy1, cx0, cx1 = best
        # Recover the full horizontal extent directly from golden columns in
        # this band.  Component filtering above can drop a merged/glowing
        # leading glyph cluster (width > 1.8*gh), which previously produced
        # truncated labels like '罗鱼' instead of '红腹雅罗鱼'.  Chain column
        # runs around the validated anchor while gaps stay character-sized.
        try:
            gh = gy1 - gy0 + 1
            band_y = yellow[gy0:gy1 + 1]
            col = (band_y.sum(axis=0) > 0).astype(np.uint8)
            kk = max(2, int(gh * 0.20))
            if kk > 1 and col.size:
                col = cv2.morphologyEx(col.reshape(1, -1), cv2.MORPH_CLOSE,
                                       np.ones(kk, np.uint8)).ravel()
            cruns = []
            on = False; st = 0
            for xi, vv in enumerate(col):
                if vv and not on:
                    st = xi; on = True
                elif not vv and on:
                    cruns.append((st, xi - 1)); on = False
            if on:
                cruns.append((st, len(col) - 1))
            if cruns:
                ai = max(range(len(cruns)),
                         key=lambda ii: max(0, min(cruns[ii][1], cx1) -
                                            max(cruns[ii][0], cx0)))
                ai = max(0, min(len(cruns) - 1, ai))
                lo, hi = ai, ai
                gap_lim = max(8, int(gh * 1.30))
                while lo > 0 and cruns[lo][0] - cruns[lo - 1][1] <= gap_lim:
                    lo -= 1
                while (hi + 1 < len(cruns) and
                       cruns[hi + 1][0] - cruns[hi][1] <= gap_lim and
                       cruns[hi + 1][0] < int(w * 0.58)):
                    hi += 1
                cx0 = min(cx0, cruns[lo][0])
                cx1 = max(cx1, cruns[hi][1])
        except Exception:
            pass
        pad = max(3, int(h * 0.005))
        px0 = max(0, cx0 - pad)
        px1 = min(roi.shape[1], cx1 + pad)
        py0 = max(0, gy0 - pad)
        py1 = min(roi.shape[0], gy1 + pad)
        crop = roi[py0:py1, px0:px1].copy()
        if crop.size == 0:
            return None
        # Remove leading rarity stars (★★★) by closing the gap between glyph
        # strokes first, then cutting at the large star-to-name gap.  This
        # avoids slicing radicals/characters of long fish names.
        try:
            cb = crop[:, :, 0].astype(np.int16)
            cg = crop[:, :, 1].astype(np.int16)
            cr = crop[:, :, 2].astype(np.int16)
            cm = ((cr > 190) & (cg > 150) & (cb < 150) &
                  ((cr - cb) > 80) & ((cg - cb) > 45)).astype(np.uint8)
            Hc = crop.shape[0]
            col = (cm.sum(axis=0) > 0).astype(np.uint8)
            k = max(3, int(Hc * 0.45))
            if k > 1 and col.size:
                col = cv2.morphologyEx(col.reshape(1, -1), cv2.MORPH_CLOSE,
                                       np.ones(k, np.uint8)).ravel()
            runs = []
            on = False
            st = 0
            for ci, cv_ in enumerate(col):
                if cv_ and not on:
                    st = ci
                    on = True
                elif not cv_ and on:
                    runs.append((st, ci - 1))
                    on = False
            if on:
                runs.append((st, len(col) - 1))
            if len(runs) >= 2:
                gaps = [(runs[i + 1][0] - runs[i][1], i)
                        for i in range(len(runs) - 1)]
                gap_w, gap_i = max(gaps)
                if gap_w >= max(5, int(Hc * 0.40)):
                    cut = runs[gap_i + 1][0]
                    crop = crop[:, max(0, cut - 2):]
        except Exception:
            pass
        return crop

    # ---------------- bait name / no-bait message detection ----------------
    @staticmethod
    def _bait_template_mask(img, scale):
        if abs(scale - 1.0) > 0.01:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        return _text_mask(img)

    def detect_bait(self, frame, scales):
        """Identify the currently selected bait name from the bottom bar.

        Supports both layouts:
          Steam/Xbox:  A) ★ 普通鱼饵 (37)(D)
          Microsoft Store: A) 鱼饵 - 普通 (181)(D)
        and adapts to larger/smaller HUD font scales.
        """
        if not self.bait_templates:
            return {'name': None, 'score': 0.0, 'scores': {}, 'loc': (0, 0)}
        fr, scs, s = _ui_downscale(frame, scales)
        h, w = fr.shape[:2]
        y0 = int(h * 0.86)
        roi = fr[y0:h, :, :]
        fm = _text_mask(roi)
        base_scores = {}

        def run_scales(scale_list, prefix_only=False):
            res_scores = dict(base_scores)
            best_name = None; best_score = -1.0; best_loc = (0, 0)
            best_scale = None
            for name, tmpl in self.bait_templates.items():
                variants = []
                if not prefix_only:
                    variants.append(('full', tmpl))
                cut = max(8, int(tmpl.shape[1] * 0.55))
                variants.append(('prefix', tmpl[:, :cut]))
                nm = res_scores.get(name, -1.0); nl = (0, 0)
                nsc = None
                for vtag, vt in variants:
                    for sc in scale_list:
                        key = (name, vtag, round(sc, 3))
                        if key not in self._bait_mask_cache:
                            self._bait_mask_cache[key] = \
                                self._bait_template_mask(vt, sc)
                        tm = self._bait_mask_cache[key]
                        th, tw = tm.shape[:2]
                        if th > fm.shape[0] or tw > fm.shape[1]:
                            continue
                        res = cv2.matchTemplate(fm, tm, cv2.TM_CCORR_NORMED)
                        _, mx, _, loc = cv2.minMaxLoc(res)
                        if mx > nm:
                            nm = float(mx)
                            nl = (int(loc[0]), int(loc[1] + y0))
                            nsc = sc
                res_scores[name] = nm
                if nm > best_score:
                    best_score = nm; best_name = name; best_loc = nl
                    best_scale = nsc
            return res_scores, best_name, best_score, best_loc, best_scale

        # Fast path: once a HUD font scale is known, match only that scale.
        if self._bait_scale_hint:
            scores, best_name, best_score, best_loc, best_scale = \
                run_scales([self._bait_scale_hint])
            ordered = sorted(scores.values(), reverse=True)
            accepted = not (len(ordered) >= 2 and (
                ordered[0] < 0.72 or ordered[0] - ordered[1] < 0.03))
            if accepted:
                if s != 1.0 and best_loc:
                    best_loc = (int(round(best_loc[0] / s)),
                                int(round(best_loc[1] / s)))
                return {'name': best_name, 'score': best_score,
                        'scores': scores, 'loc': best_loc}
        fast = self._merge_scales(list(scs), [self._bait_scale_hint]
                                  if self._bait_scale_hint else [])
        scores, best_name, best_score, best_loc, best_scale = run_scales(fast)
        ordered = sorted(scores.values(), reverse=True)
        accepted = not (len(ordered) >= 2 and (
            ordered[0] < 0.72 or ordered[0] - ordered[1] < 0.03))
        if not accepted:
            now = time.time()
            if now - self._last_bait_wide >= 0.50:
                self._last_bait_wide = now
                wide = self._merge_scales(
                    self._wide_scales(scs), fast)
                scores, best_name, best_score, best_loc, best_scale = \
                    run_scales(wide, prefix_only=True)
                ordered = sorted(scores.values(), reverse=True)
                accepted = not (len(ordered) >= 2 and (
                    ordered[0] < 0.72 or ordered[0] - ordered[1] < 0.03))
                if accepted and best_scale:
                    self._bait_scale_hint = float(best_scale)
        if s != 1.0 and best_loc:
            best_loc = (int(round(best_loc[0] / s)),
                        int(round(best_loc[1] / s)))
        if not accepted:
            return {'name': None, 'score': ordered[0] if ordered else 0.0,
                    'scores': scores, 'loc': best_loc}
        return {'name': best_name, 'score': best_score, 'scores': scores,
                'loc': best_loc}

    @staticmethod
    def _yellow_text_mask(img, scale=1.0):
        if abs(scale - 1.0) > 0.01:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        b, g, r = [img[:, :, i].astype(np.int16) for i in range(3)]
        return ((r > 130) & (g > 100) & (r - b > 45) & (g - b > 30)).astype(np.float32)

    def detect_no_bait_message(self, frame, scales, threshold=0.70):
        """Detect the yellow '此鱼饵数量不足。' message in the upper part of the screen."""
        if self.msg_no_bait is None:
            return False, 0.0, (0, 0)
        fr, _sc, s = _ui_downscale(frame, scales)
        h, w = fr.shape[:2]
        y1 = int(h * 0.58)
        roi = fr[0:y1, :, :]
        fm = self._yellow_text_mask(roi, 1.0)
        base = h / 1440.0
        msg_scales = [base * f for f in (0.70, 0.80, 0.90, 0.95, 1.0,
                                         1.05, 1.10, 1.20, 1.35, 1.50, 1.70)]
        _hint = self._prompt_scale_hint or self._bait_scale_hint
        if _hint:
            msg_scales.append(float(_hint))
        best = (-1.0, (0, 0))
        for sc in msg_scales:
            key = round(sc, 3)
            if key not in self._msg_mask_cache:
                self._msg_mask_cache[key] = self._yellow_text_mask(self.msg_no_bait, sc)
            tm = self._msg_mask_cache[key]
            th, tw = tm.shape[:2]
            if th > fm.shape[0] or tw > fm.shape[1]:
                continue
            res = cv2.matchTemplate(fm, tm, cv2.TM_CCORR_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx > best[0]:
                best = (float(mx), (int(loc[0]), int(loc[1])))
        loc = best[1]
        if s != 1.0:
            loc = (int(round(loc[0] / s)), int(round(loc[1] / s)))
        return best[0] >= threshold, best[0], loc

    # ---------------- dial / fish detection ----------------
    def detect_dial(self, frame):
        """Find the radial fishing dial. Returns dict or None.

        Result coordinates are in full-frame pixels: {cx, cy, r, score}
        """
        h, w = frame.shape[:2]
        ds = min(1.0, 1280.0 / float(w))
        if ds < 1.0:
            small = cv2.resize(frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
        else:
            small = frame
        sh, sw = small.shape[:2]
        # UI colours: outer ring is pale gold (#F9E390), inner rings are neutral
        # light grey.  Do NOT use a loose "warm" mask — bright green/yellow storm
        # skies match it and create phantom dials over the sky/treeline.
        srgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB).astype(np.int16)
        rr_, gg_, bb_ = srgb[:, :, 0], srgb[:, :, 1], srgb[:, :, 2]
        dial_gold = ((rr_ > 175) & (gg_ > 145) & (rr_ >= gg_ - 8) &
                     ((rr_ - bb_) > 50) & ((gg_ - bb_) > 30) & (bb_ > 55))
        gold = dial_gold.astype(np.uint8) * 255
        blur = cv2.GaussianBlur(gold, (5, 5), 1.5)
        min_r = max(12, int(0.12 * sh))
        max_r = max(min_r + 10, int(0.30 * sh))
        try:
            circles = cv2.HoughCircles(
                blur, cv2.HOUGH_GRADIENT, dp=1.2, minDist=max(30, int(0.15 * sh)),
                param1=80, param2=25, minRadius=min_r, maxRadius=max_r)
        except cv2.error:
            circles = None
        if circles is None:
            return None

        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        mx_ = np.maximum(np.maximum(rr_, gg_), bb_)
        mn_ = np.minimum(np.minimum(rr_, gg_), bb_)
        # neutral grey/white rings (low saturation, reasonably bright)
        neutral = (((mx_ - mn_) < 48) & (mn_ > 65) & (mx_ < 242)).astype(np.uint8) * 255
        # gold mask for the pivot dot (same pale gold as the outer ring)
        gold_u8 = gold

        def ring_coverage(mask, cx, cy, rad, band, n=180, thresh=70):
            hits = 0
            valid = 0
            for i in range(n):
                a = 2.0 * math.pi * i / n
                x = int(round(cx + rad * math.cos(a)))
                y = int(round(cy + rad * math.sin(a)))
                if x - band < 0 or y - band < 0 or x + band >= sw or y + band >= sh:
                    continue
                valid += 1
                patch = mask[y - band:y + band + 1, x - band:x + band + 1]
                if thresh is None:
                    if patch.max() > 0:
                        hits += 1
                elif patch.max() > thresh:
                    hits += 1
            return hits / float(max(1, valid))

        bright = gray
        cands = []
        for cx, cy, rad in circles[0][:16]:
            cx, cy, rad = float(cx), float(cy), float(rad)
            if not (0 <= cx < sw and 0 <= cy < sh):
                continue
            # dial must be fully on screen and away from HUD edges/corners
            if cx - rad < sw * 0.01 or cx + rad > sw * 0.99:
                continue
            if cy - rad < sh * 0.02 or cy + rad > sh * 0.98:
                continue
            if not (sw * 0.08 < cx < sw * 0.98 and sh * 0.10 < cy < sh * 0.88):
                continue
            band = max(2, int(round(rad * 0.025)))
            outer = ring_coverage(gold, cx, cy, rad, band, thresh=None)
            mid = ring_coverage(neutral, cx, cy, rad * 0.84, max(1, int(round(rad * 0.018))), thresh=None)
            inner = ring_coverage(neutral, cx, cy, rad * 0.25, max(1, int(round(rad * 0.018))), thresh=None)
            # center pivot dot is pale gold
            cband = max(2, int(round(rad * 0.07)))
            cx0, cy0 = int(round(cx)), int(round(cy))
            center_patch = gold_u8[max(0, cy0 - cband):cy0 + cband + 1,
                                  max(0, cx0 - cband):cx0 + cband + 1]
            center_ok = center_patch.size > 0 and center_patch.max() > 0
            # interior of the dial is a dark translucent overlay; bright sky/clouds
            # behind a phantom circle are not.  (Fish/slice/line occupy little area.)
            bx0, bx1 = max(0, int(cx - rad)), min(sw, int(cx + rad) + 1)
            by0, by1 = max(0, int(cy - rad)), min(sh, int(cy + rad) + 1)
            yy, xx = np.ogrid[by0:by1, bx0:bx1]
            dd = (xx - cx) ** 2 + (yy - cy) ** 2
            imask = (dd > (0.30 * rad) ** 2) & (dd < (0.80 * rad) ** 2)
            interior_mean = float(gray[by0:by1, bx0:bx1][imask].mean()) if imask.any() else 255.0
            dark_ok = interior_mean < 100.0
            score = 0.5 * outer + 0.25 * mid + 0.15 * inner + (0.10 if center_ok else 0.0)
            # Triple concentric ring signature (outer pale-gold + 0.84R / 0.25R grey
            # rings + pale-gold centre pivot + dark dial interior).
            if outer >= 0.75 and mid >= 0.45 and inner >= 0.38 and center_ok and dark_ok:
                cands.append((rad, score, cx, cy, outer, mid, inner))
        if not cands:
            return None
        # The dial has concentric rings; the outside (largest) ring is the dial boundary.
        cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
        rad, score, cx, cy, outer, mid, inner = cands[0]
        return {'cx': cx / ds, 'cy': cy / ds, 'r': rad / ds, 'score': score,
                'rings': (outer, mid, inner)}

    def find_fish(self, frame, cx, cy, r, hint=None):
        """Find the fish icon inside the dial (fast local search around hint)."""
        res = self._find_fish_region(frame, cx, cy, r, hint)
        if res is None and hint is not None:
            res = self._find_fish_region(frame, cx, cy, r, None)
        return res

    def _find_fish_region(self, frame, cx, cy, r, hint=None):
        h, w = frame.shape[:2]
        x0 = max(0, int(cx - r * 1.08)); x1 = min(w, int(cx + r * 1.08) + 1)
        y0 = max(0, int(cy - r * 1.08)); y1 = min(h, int(cy + r * 1.08) + 1)
        if hint is not None:
            pad = 95
            x0 = max(x0, int(hint[0]) - pad); x1 = min(x1, int(hint[0]) + pad + 1)
            y0 = max(y0, int(hint[1]) - pad); y1 = min(y1, int(hint[1]) + pad + 1)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return None
        roi = frame[y0:y1, x0:x1]
        lcx, lcy = cx - x0, cy - y0
        rh, rw = roi.shape[:2]
        yy, xx = np.mgrid[0:rh, 0:rw]
        dist = np.hypot(xx - lcx, yy - lcy)
        gm_all = _gold_mask(roi, strict=True)
        # 0) Gold fish body on the dark-filtered dial (primary).
        # On bright/red water the red outline threshold can latch onto water
        # glints near the centre while missing the pale-gold fish body; using
        # the compact bright gold body as the primary candidate fixes the
        # fish angle / progress alternating between the real fish and water.
        try:
            # The fish body is much brighter/more saturated gold than the
            # pale highlighted wedge (which also matches the permissive gold
            # mask).  Use a strict bright-gold mask so the wedge fan is never
            # mistaken for the fish when the wedge turns pale on bright water.
            _bch = roi[:, :, 0].astype(np.int16)
            _gch = roi[:, :, 1].astype(np.int16)
            _rch = roi[:, :, 2].astype(np.int16)
            _fish_gold = ((_rch > 215) & (_gch > 185) &
                          ((_rch - _bch) > 75) & ((_gch - _bch) > 45))
            gm_body = (_fish_gold.astype(np.uint8) &
                       (dist < r * 0.975).astype(np.uint8))
            _kb = max(3, int(round(r * 0.02)) | 1)
            op_body = cv2.morphologyEx(
                gm_body, cv2.MORPH_OPEN,
                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_kb, _kb)))
            _n, _lab, _st, _ce = cv2.connectedComponentsWithStats(op_body, 8)
            _gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)
            _inside = dist < r * 0.95
            _bg = float(np.median(_gray[_inside])) if _inside.any() else 0.0
            _min_a = max(30, int(0.006 * r * r))
            _max_a = int(0.09 * r * r)
            _bc = []
            for _i in range(1, _n):
                _area = int(_st[_i, cv2.CC_STAT_AREA])
                if _area < _min_a or _area > _max_a:
                    continue
                _px, _py = float(_ce[_i][0]), float(_ce[_i][1])
                _rr = math.hypot(_px - lcx, _py - lcy)
                if _rr < r * 0.06 or _rr > r * 0.96:
                    continue
                _bw = int(_st[_i, cv2.CC_STAT_WIDTH])
                _bh = int(_st[_i, cv2.CC_STAT_HEIGHT])
                if _bw <= 0 or _bh <= 0:
                    continue
                _fill = _area / float(_bw * _bh)
                if (_fill < 0.22 or _bw / float(_bh) > 4.5 or
                        _bh / float(_bw) > 4.5):
                    continue
                _gv = _gray[_lab == _i]
                _mg = float(_gv.mean()) if _gv.size else 0.0
                if _mg < max(150.0, _bg + 35.0):
                    continue
                _sc = (_area * (0.5 + 0.5 * min(1.0, _fill * 1.5)) *
                       (0.4 + 0.6 * _mg / 255.0))
                if hint is not None:
                    _dh = math.hypot(_px - (hint[0] - x0),
                                     _py - (hint[1] - y0))
                    if _dh < 80.0:
                        _sc *= 1.5
                _bc.append((_sc, _area, _px, _py, _rr))
            if _bc:
                _bc.sort(reverse=True)
                _, area, px, py, rr = _bc[0]
                gx, gy = px + x0, py + y0
                angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
                progress = 1.0 - (rr - r * 0.10) / (r * 0.90)
                progress = max(0.0, min(1.0, progress))
                return {'x': gx, 'y': gy, 'angle_deg': angle,
                        'radius': rr, 'progress': progress, 'area': area}
        except Exception:
            pass
        # 1) Bright red outline of the fish icon.  Near the centre the fish's
        # pale-gold fill overlaps the pivot/ball and gold-blob detection can
        # jump to the pointer ball or a water glint; the red outline does not
        # overlap the ball/pivot and keeps tracking the real fish.
        bch = roi[:, :, 0].astype(np.int16)
        gch = roi[:, :, 1].astype(np.int16)
        rch = roi[:, :, 2].astype(np.int16)
        # The fish outline is bright saturated red (G/B very low); background
        # red/orange scenery has much higher G/B, so use a strict threshold.
        red = ((rch > 160) & ((rch - gch) > 80) & ((rch - bch) > 85)).astype(np.uint8) * 255
        red = cv2.morphologyEx(red, cv2.MORPH_CLOSE,
                               cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
        rn_, rlab, rst, rce = cv2.connectedComponentsWithStats(red, 8)
        rmin = max(40, int(0.007 * r * r))
        rmax = max(420, int(0.060 * r * r))
        red_cands = []
        for i in range(1, rn_):
            area = int(rst[i, cv2.CC_STAT_AREA])
            if area < rmin or area > rmax:
                continue
            px, py = float(rce[i][0]), float(rce[i][1])
            rr = math.hypot(px - lcx, py - lcy)
            if rr > r * 1.01:
                continue
            bw = int(rst[i, cv2.CC_STAT_WIDTH])
            bh = int(rst[i, cv2.CC_STAT_HEIGHT])
            if bw / float(max(1, bh)) > 4.5 or bh / float(max(1, bw)) > 4.5:
                continue
            # Validate with the pale-gold fish body next to the red outline:
            # background red scenery has no gold fill and is rejected.  This
            # also prevents a success screen's background from looking like a
            # still-active fish after the real icon disappears.
            d2c = (xx - px) ** 2 + (yy - py) ** 2
            gold_disk = (d2c <= (r * 0.20) ** 2)
            gold_count = int(np.count_nonzero(gm_all[gold_disk]))
            if gold_count < max(10, int(0.0014 * r * r)):
                continue
            bw_ = int(rst[i, cv2.CC_STAT_WIDTH])
            bh_ = int(rst[i, cv2.CC_STAT_HEIGHT])
            fill_ = area / float(max(1, bw_ * bh_))
            if fill_ < 0.18:
                continue
            sc_ = float(area) + 0.35 * min(float(area), float(gold_count) * 3.0)
            if bw_ / float(max(1, bh_)) > 4.0 or bh_ / float(max(1, bw_)) > 4.0:
                continue
            if hint is not None:
                d_hint = math.hypot(px - (hint[0] - x0), py - (hint[1] - y0))
                if d_hint < 70.0:
                    sc_ *= 1.35
            red_cands.append((sc_, area, px, py, rr))
        if red_cands:
            red_cands.sort(reverse=True)
            _, area, px, py, rr = red_cands[0]
            gx, gy = px + x0, py + y0
            angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
            progress = 1.0 - (rr - r * 0.10) / (r * 0.90)
            progress = max(0.0, min(1.0, progress))
            return {'x': gx, 'y': gy, 'angle_deg': angle, 'radius': rr,
                    'progress': progress, 'area': area}
        gm = gm_all & (dist < r * 1.02).astype(np.uint8)
        k = max(3, int(round(r * 0.025)) | 1)
        op = cv2.morphologyEx(gm, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        n, lab, stats, cents = cv2.connectedComponentsWithStats(op, 8)
        min_area = max(24, int((r * 0.040) ** 2))
        max_area = max(300, int(0.085 * r * r))
        gray_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        inside = dist < r * 0.98
        bg_med = float(np.median(gray_roi[inside])) if inside.any() else 0.0
        comps = []
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < min_area or area > max_area:
                continue
            px, py = float(cents[i][0]), float(cents[i][1])
            rr = math.hypot(px - lcx, py - lcy)
            if rr > r * 1.01 or rr < r * 0.10:
                continue
            bw = int(stats[i, cv2.CC_STAT_WIDTH])
            bh = int(stats[i, cv2.CC_STAT_HEIGHT])
            if bw <= 0 or bh <= 0:
                continue
            fill = area / float(bw * bh)
            if fill < 0.22 or (bw / float(bh) > 4.5) or (bh / float(bw) > 4.5):
                continue
            # Dial dark-filter: fish body must be clearly brighter than the
            # darkened dial interior, rejecting dim water reflections.
            gvals = gray_roi[lab == i]
            if gvals.size and float(gvals.mean()) < bg_med + 28.0:
                continue
            sc = float(area) * (0.55 + 0.45 * min(1.0, fill * 1.5))
            if hint is not None:
                d_hint = math.hypot(px - (hint[0] - x0), py - (hint[1] - y0))
                if d_hint < 75.0:
                    sc *= 1.3
            comps.append((sc, area, px, py, rr))
        if not comps:
            return None
        comps.sort(reverse=True)
        _, area, px, py, rr = comps[0]
        gx, gy = px + x0, py + y0
        angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
        # from the SWF: radius = inner + (circle-inner)*(1-progress), inner=15, circle=150
        progress = 1.0 - (rr - r * 0.10) / (r * 0.90)
        progress = max(0.0, min(1.0, progress))
        return {'x': gx, 'y': gy, 'angle_deg': angle, 'radius': rr,
                'progress': progress, 'area': area}

    def find_ball(self, frame, cx, cy, r, near=None, max_jump=110.0):
        """Legacy pointer helper (unused in vanilla A/D mode).

        The ball is a small solid pale-gold circle (~12 px radius at R=327) while
        the pivot dot sits at the exact centre and the fish icon is much larger.
        Returns dict {x, y, angle_deg, radius, area} or None (e.g. ball is still
        at the centre overlapping the pivot, or merged with the fish when aligned).
        `near` is the last known ball position: when supplied, candidates far
        from it are ignored so bright-water/background gold blobs are not
        mistaken for the ball when it is hidden under the fish icon.
        """
        h, w = frame.shape[:2]
        # Ball can be pushed onto / slightly outside the outer gold ring
        # (observed at ~1.0-1.1R); include a generous margin so it can still
        # be reacquired and pulled back.
        x0 = max(0, int(cx - r * 1.22)); x1 = min(w, int(cx + r * 1.22) + 1)
        y0 = max(0, int(cy - r * 1.22)); y1 = min(h, int(cy + r * 1.22) + 1)
        if near is not None:
            pad = int(max_jump) + 45
            x0 = max(x0, int(near[0]) - pad); x1 = min(x1, int(near[0]) + pad + 1)
            y0 = max(y0, int(near[1]) - pad); y1 = min(y1, int(near[1]) + pad + 1)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return None
        roi = frame[y0:y1, x0:x1]
        gm = _gold_mask(roi, strict=True)
        rh, rw = gm.shape
        lcx, lcy = cx - x0, cy - y0
        yy, xx = np.mgrid[0:rh, 0:rw]
        dist = np.hypot(xx - lcx, yy - lcy)
        gm = gm & (dist < r * 1.20).astype(np.uint8)
        k = max(3, int(round(r * 0.025)) | 1)
        op = cv2.morphologyEx(gm, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        n, lab, stats, cents = cv2.connectedComponentsWithStats(op, 8)
        min_area = max(24, int(0.00045 * r * r))
        max_area = max(120, int(0.0060 * r * r))
        comps = []
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < min_area or area > max_area:
                continue
            bw = int(stats[i, cv2.CC_STAT_WIDTH]); bh = int(stats[i, cv2.CC_STAT_HEIGHT])
            if bw < 5 or bh < 5 or bw > r * 0.18 or bh > r * 0.18:
                continue
            if bw / float(bh) > 1.75 or bh / float(bw) > 1.75:
                continue
            fill = area / float(max(1, bw * bh))
            if fill < 0.52:  # the ball is a solid round dot
                continue
            px, py = float(cents[i][0]), float(cents[i][1])
            rr = math.hypot(px - lcx, py - lcy)
            if rr < r * 0.07 or rr > r * 1.18:
                continue
            score = area * (0.6 + fill)
            comps.append((score, area, px, py, rr))
        if not comps:
            # Fallback for the ball touching the gold fishing line (connected
            # component gets merged with the thin line and rejected above).
            # The ball is a filled disk: a distance-transform core isolates it
            # while thin lines/rings produce no core at all.
            dt = cv2.distanceTransform(gm, cv2.DIST_L2, 5)
            thr = max(3.0, 0.016 * r)
            core = (dt >= thr).astype(np.uint8)
            n2, lab2, st2, ce2 = cv2.connectedComponentsWithStats(core, 8)
            cmax = max(20, int(0.0020 * r * r))
            for j in range(1, n2):
                carea = int(st2[j, cv2.CC_STAT_AREA])
                if carea < 4 or carea > cmax:
                    continue
                bw2 = int(st2[j, cv2.CC_STAT_WIDTH]); bh2 = int(st2[j, cv2.CC_STAT_HEIGHT])
                if bw2 < 3 or bh2 < 3 or bw2 > r * 0.14 or bh2 > r * 0.14:
                    continue
                if bw2 / float(bh2) > 1.8 or bh2 / float(bw2) > 1.8:
                    continue
                px, py = float(ce2[j][0]), float(ce2[j][1])
                rr = math.hypot(px - lcx, py - lcy)
                if rr < r * 0.07 or rr > r * 1.18:
                    continue
                mdt = float(dt[lab2 == j].max())
                if mdt < thr or mdt > 0.055 * r:
                    continue
                # disk-like core fill (area vs bounding box)
                fill2 = carea / float(max(1, bw2 * bh2))
                if fill2 < 0.45:
                    continue
                comps.append((carea * 3.0, carea * 3, px, py, rr))
        if not comps:
            return None
        if near is not None:
            close = []
            for c in comps:
                gx = c[2] + x0; gy = c[3] + y0
                dist = math.hypot(gx - near[0], gy - near[1])
                if dist <= max_jump:
                    close.append((c[0] - 0.35 * dist, c[1], c[2], c[3], c[4], dist))
            if not close:
                return None
            close.sort(reverse=True)
            _, area, px, py, rr, _ = close[0]
        else:
            comps.sort(reverse=True)
            _, area, px, py, rr = comps[0]
        gx, gy = px + x0, py + y0
        angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
        return {'x': gx, 'y': gy, 'angle_deg': angle, 'radius': rr, 'area': area}

    def find_vanilla_sector_radial(self, frame, cx, cy, r,
                                   hint=None, hint_half=25.0, hint_age=0.0):
        """Wedge detection via signed radial brightness/colour evidence.

        The wedge is a translucent overlay that is consistently brighter and
        differently coloured across all radii at the same angle, either:
          * pale highlighted wedge: brighter + less red/more neutral (common
            on bright acid/orange water), or
          * red wedge: brighter + more red.
        For each radius subtract the circular median, keep SIGNED deviations,
        average over radii, smooth over angle and pick the best contiguous arc.
        The old unsigned |deviation| score matched bright water reflections and
        returned badly wrong angles on pale wedges.
        """
        h, w = frame.shape[:2]
        if any(v is None for v in (cx, cy, r)) or r <= 8:
            return None
        try:
            b = frame[:, :, 0].astype(np.float32)
            g = frame[:, :, 1].astype(np.float32)
            rr = frame[:, :, 2].astype(np.float32)
            red_ex = rr - 0.5 * (g + b)
            lum = 0.3 * rr + 0.59 * g + 0.11 * b
            rads = np.linspace(0.34, 0.90, 20) * r
            angs = np.arange(360.0)
            rad_ang = np.deg2rad(angs)
            ca = np.cos(rad_ang); sa = np.sin(rad_ang)
            xs_all = np.clip(np.rint(cx + rads[:, None] * ca[None, :]).astype(np.int32),
                             0, w - 1)
            ys_all = np.clip(np.rint(cy + rads[:, None] * sa[None, :]).astype(np.int32),
                             0, h - 1)
            prs = {}
            for name, ch in (('red', red_ex), ('lum', lum)):
                pr = ch[ys_all, xs_all]
                med = np.median(pr, axis=1, keepdims=True)
                d = pr - med
                # vectorized angular smoothing per radius
                ds = np.zeros_like(d)
                for _sh in range(-4, 5):
                    ds += np.roll(d, _sh, axis=1)
                ds /= 9.0
                prs[name] = ds
            dl = prs['lum']; dr = prs['red']
            # pale overlay: brighter and less red-excess; red overlay: brighter
            # and more red-excess.  Keep both hypotheses.
            ev_pale = (np.clip(dl, 0.0, None) +
                       0.8 * np.clip(-dr, 0.0, None)).mean(axis=0)
            ev_red = (0.6 * np.clip(dl, 0.0, None) +
                      1.2 * np.clip(dr, 0.0, None)).mean(axis=0)
            profiles = {}
            for mode, ev in (('pale', ev_pale), ('red', ev_red)):
                sm = np.array([ev[np.arange(i - 3, i + 4) % 360].mean()
                               for i in range(360)], np.float32)
                mx = float(sm.max()) or 1.0
                profiles[mode] = sm / mx
            cands = []
            for mode, p in profiles.items():
                mask = p >= 0.42
                if bool(mask.all()) or int(mask.sum()) < 16:
                    continue
                start = int(np.where(~mask)[0][0])
                runs = []
                cur = 0; st = 0
                for k in range(1, 361):
                    idx = (start + k) % 360
                    if mask[idx]:
                        if cur == 0:
                            st = k
                        cur += 1
                    elif cur:
                        runs.append((st, cur)); cur = 0
                if cur:
                    runs.append((st, cur))
                for st, ln in runs:
                    if ln < 18 or ln > 100:
                        continue
                    idxs = [(start + st + j) % 360 for j in range(ln)]
                    sc = float(p[idxs].mean())
                    cen = (start + st + (ln - 1) / 2.0) % 360.0
                    # width prior: vanilla wedge is roughly 30-65 degrees
                    wpen = 1.0 - 0.25 * min(1.0, abs(ln - 42.0) / 58.0)
                    cands.append((sc * wpen, sc, ln, cen, mode))
                    # also allow sub-runs if a run is broader than the wedge
                    if ln > 55:
                        for halfw in (20, 24, 28):
                            l2 = 2 * halfw
                            if ln <= l2:
                                continue
                            # find the best window of length l2 inside run
                            best_sc = -1.0; best_s = st
                            for off in range(0, ln - l2 + 1, 2):
                                i2 = [(start + st + off + j) % 360
                                      for j in range(l2)]
                                s2 = float(p[i2].mean())
                                if s2 > best_sc:
                                    best_sc = s2; best_s = st + off
                            sc2 = best_sc
                            c2 = (start + best_s + (l2 - 1) / 2.0) % 360.0
                            cands.append((sc2, sc2, l2, c2, mode))
            if not cands:
                return None
            _hint_ok = (hint is not None and hint_age <= 0.55)
            _held = None
            if _hint_ok:
                _held = {'center_deg': float(hint) % 360.0,
                         'half_deg': float(hint_half),
                         'width_deg': 2.0 * float(hint_half),
                         'score': 0.0, 'red_frac': 0.0, 'held': True,
                         'radial': True, 'mode': 'held'}
                _max_jump = min(50.0, 14.0 + 80.0 * max(0.0, float(hint_age)))
                near = []
                for wsc, sc, ln, cen, mode in cands:
                    dist = abs(((cen - float(hint) + 180.0) % 360.0) - 180.0)
                    if dist <= _max_jump and sc >= 0.68:
                        near.append((wsc, sc, ln, cen, mode))
                if near:
                    wsc, sc, ln, cen, mode = max(near)
                elif hint_age >= 0.18:
                    # Hint is stale/wrong: re-acquire globally instead of
                    # freezing on a bad angle for the full hint window.
                    wsc, sc, ln, cen, mode = max(cands)
                else:
                    return dict(_held)
            else:
                wsc, sc, ln, cen, mode = max(cands)
            if sc < 0.66:
                return None
            return {'center_deg': float(cen), 'half_deg': ln / 2.0,
                    'width_deg': float(ln), 'score': float(sc),
                    'red_frac': 0.0, 'held': False, 'radial': True,
                    'mode': mode}
        except Exception:
            return None

    def find_vanilla_sector(self, frame, cx, cy, r, hint=None, hint_half=25.0, hint_age=0.0):
        """Find the red wedge of the vanilla (no-mod) fishing minigame.

        The vanilla dial has a translucent red sector from the centre to the
        outer ring rotated by A/D; covering the fish wins.  Returns
        {'center_deg','half_deg','width_deg','score','red_frac'} in the same
        screen-angle convention as fish (0=right, +90=down), or None.
        """
        h, w = frame.shape[:2]
        if any(v is None for v in (cx, cy, r)):
            return None
        if r <= 8:
            return None
        # Robust radial color/brightness anomaly detector first.
        _rad = self.find_vanilla_sector_radial(
            frame, cx, cy, r, hint=hint, hint_half=hint_half,
            hint_age=hint_age)
        if _rad is not None:
            return _rad
        x0 = max(0, int(cx - r * 1.02))
        x1 = min(w, int(cx + r * 1.02) + 1)
        y0 = max(0, int(cy - r * 1.02))
        y1 = min(h, int(cy + r * 1.02) + 1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            return None
        roi = frame[y0:y1, x0:x1]
        bch = roi[:, :, 0].astype(np.int16)
        gch = roi[:, :, 1].astype(np.int16)
        rch = roi[:, :, 2].astype(np.int16)
        # Translucent red wedge over the dark scene: R clearly dominates G/B
        # but is not the bright saturated red outline of the fish icon.
        red = ((rch > 45) & ((rch - gch) > 18) & ((rch - bch) > 14) &
               (rch > 1.32 * gch) & (rch > 1.22 * bch))
        lcx, lcy = cx - x0, cy - y0
        rads = np.linspace(0.34, 0.94, 22) * r
        angs = np.arange(360.0)
        vals = np.zeros(360, np.float32)
        for i, deg in enumerate(angs):
            a = math.radians(deg)
            ca, sa = math.cos(a), math.sin(a)
            xs = np.rint(lcx + rads * ca).astype(np.int32)
            ys = np.rint(lcy + rads * sa).astype(np.int32)
            ok = (xs >= 0) & (xs < red.shape[1]) & (ys >= 0) & (ys < red.shape[0])
            if ok.any():
                vals[i] = float(red[ys[ok], xs[ok]].mean())
        # Circular smoothing (+-3 degrees).
        k = 3
        sm = np.array([vals[(np.arange(i - k, i + k + 1)) % 360].mean()
                       for i in range(360)], np.float32)
        mask = sm >= 0.55
        _hint_ok = (hint is not None and hint_age <= 0.55)
        _held = None
        if _hint_ok:
            _held = {'center_deg': float(hint) % 360.0,
                     'half_deg': float(hint_half),
                     'width_deg': 2.0 * float(hint_half),
                     'score': 0.0, 'red_frac': 0.0, 'held': True}
        if int(mask.sum()) < 14:
            return dict(_held) if _hint_ok else None
        if bool(mask.all()):
            return dict(_held) if _hint_ok else None
        # Find circular runs of wedge angles.
        start = int(np.where(~mask)[0][0])
        runs = []
        cur_len = 0
        cur_st = 0
        for k2 in range(1, 361):
            idx = (start + k2) % 360
            if mask[idx]:
                if cur_len == 0:
                    cur_st = k2
                cur_len += 1
            elif cur_len:
                runs.append((cur_st, cur_len))
                cur_len = 0
        if cur_len:
            runs.append((cur_st, cur_len))
        if not runs:
            return dict(_held) if _hint_ok else None
        # Water / orange reflections also satisfy the red mask and can form
        # longer runs than the real wedge.  The real translucent wedge has a
        # much higher and radially consistent red fill fraction, so pick the
        # highest-score valid run instead of the longest one.
        cands = []
        for st, ln in runs:
            if ln < 18 or ln > 130:
                continue
            in_arc = [vals[(start + st + k2) % 360] for k2 in range(ln)]
            sc = float(np.mean(in_arc)) if in_arc else 0.0
            cen = (start + st + (ln - 1) / 2.0) % 360.0
            cands.append((sc, ln, cen))
        if not cands:
            if hint is not None:
                return {'center_deg': float(hint) % 360.0,
                        'half_deg': float(hint_half), 'width_deg': 2.0 * float(hint_half),
                        'score': 0.0, 'red_frac': 0.0, 'held': True}
            return None
        chosen = None
        use_hint = (hint is not None and hint_age <= 0.55)
        if use_hint:
            # When the fish enters the wedge, the wedge can switch from red
            # tint to a pale highlight; red runs then come from background
            # water.  Track smoothly and reject impossible angle jumps.
            near = []
            # Real A/D wedge rotation is gradual; the longer since the last
            # confirmed angle, the more movement is allowed, but a sudden
            # 40-100 degree jump to red water is always rejected.
            _max_jump = min(55.0, 16.0 + 90.0 * max(0.0, float(hint_age)))
            for sc, ln, cen in cands:
                dist = abs(((cen - float(hint) + 180.0) % 360.0) - 180.0)
                if dist <= _max_jump and sc >= 0.55:
                    near.append((sc, ln, cen))
            if near:
                chosen = max(near, key=lambda t: t[0])
            else:
                return {'center_deg': float(hint) % 360.0,
                        'half_deg': float(hint_half), 'width_deg': 2.0 * float(hint_half),
                        'score': 0.0, 'red_frac': 0.0, 'held': True}
        else:
            chosen = max(cands, key=lambda t: t[0])
        score, best_len, center = chosen
        width = float(best_len)
        if score < 0.55:
            return None
        return {'center_deg': float(center), 'half_deg': width / 2.0,
                'width_deg': width, 'score': score,
                'red_frac': float(vals.mean()), 'held': False}

    # ---------------- high-level frame analysis ----------------
    def analyze(self, frame, scales):
        prompts = self.detect_prompts(frame, scales)
        dial = self.detect_dial(frame)
        fish = None
        if dial is not None:
            fish = self.find_fish(frame, dial['cx'], dial['cy'], dial['r'])
        return {'prompts': prompts, 'dial': dial, 'fish': fish}


class BobberTracker:
    # Landing zones of the three fishing camera views (1280x720 normalized).
    VIEW_ZONES = {
        'normal': (0.57, 0.68, 0.69, 0.85),   # camera behind player
        'reverse': (0.40, 0.66, 0.56, 0.84),  # character on the right
        'facing': (0.56, 0.48, 0.72, 0.70),   # character far left / wide view
    }
    # Fallback player silhouette boxes (normalized) for preview display when
    # the silhouette component is temporarily unavailable in a dark frame.
    PLAYER_PRIORS = {
        'normal': (0.11, 0.24, 0.43, 0.98),
        'reverse': (0.59, 0.22, 0.94, 0.98),
        'facing': (0.09, 0.05, 0.34, 0.52),
    }

    """Detect the float (bobber) after casting and notice when it goes under.

    Game mechanics: the 'E) 开始卷线' prompt appears as soon as the line is out and
    stays visible while waiting for a bite, so it is NOT a bite signal.  The fish
    bite is shown by the bobber being pulled below the water (it disappears /
    brightness at its position drops) for a short window (~1.5 s at the time of
    testing) and the player has to press E inside that window.

    Detection is done on a 1280-wide downscale:
      * while waiting, find compact bright blobs in the water region and lock onto
        the one that persists across frames (the bobber);
      * track the bright-pixel count in a small ROI around it.  When the count
        collapses for 2 consecutive frames after having been stable -> bite.
    """

    def __init__(self, roi=(0.06, 0.56, 0.99, 0.88), search_width=1280, auto_roi=True):
        # ROI is (x0, y0, x1, y1) in normalized frame coordinates.  With
        # auto_roi=True, learn_appearance() narrows it to the fixed landing zone
        # of the detected camera view (normal / reverse / facing player).
        self.roi = roi
        self.search_width = search_width
        self.auto_roi = auto_roi
        # Learned before each cast while the lure/bobber hangs on the rod.
        self.appearance = None
        self.forced_view = None
        self.last_view_scores = {}
        self.last_view_boxes = {}
        self._v_allow_until = 0.0
        self.success_memory = None
        self._last_small_shape = None
        self._stable_view = None
        self._view_candidate = None
        self._view_candidate_count = 0
        self._view_candidate_since = 0.0
        self._view_candidate_last = 0.0
        # Pre-cast water reference (no bobber / line out) at the fixed view.
        self.water_ref = None
        self.precast_stack = []
        # Optional tiny reference-conditioned bite model (ml/weights/bite_model.npz)
        self.bite_model = None
        # Optional dedicated bail/bobber landing-location patch scorer
        self.landing_model = None
        self._landing_last = None
        self._landing_hits = 0
        # Center-disk presence baseline (robust on colored/orange water)
        self.center_diff_base = None
        self._center_base_samples = []
        self._center_gone_streak = 0
        self._center_diff_last = None
        # Optional bobber appearance templates for environments where the
        # bobber merges with bright water/shore in blob segmentation.
        self.bobber_templates = []
        tpl_dir = os.path.join(_RES_DIR, 'ml', 'weights')
        if os.path.isdir(tpl_dir):
            for fn in sorted(os.listdir(tpl_dir)):
                if fn.startswith('bobber_tpl_') and fn.endswith('.png'):
                    im = imread(os.path.join(tpl_dir, fn), cv2.IMREAD_GRAYSCALE)
                    if im is not None and im.size > 0:
                        self.bobber_templates.append(im)
        self.reset()

    def load_bite_model(self, path):
        """Load the tiny NumPy reference-conditioned bite model."""
        if not path or not os.path.isfile(path):
            return False
        try:
            from ml.features import (extract_patches, features_from_gray_sequence,
                                     patch_stats, cache_centered_patch,
                                     features_from_cache,
                                     FEATURE_DIM, PATCH_SIZE, HISTORY)
            z = np.load(path)
            if int(z['feature_dim']) != FEATURE_DIM:
                print('咬钩模型特征维度不匹配: %s != %s' % (int(z['feature_dim']), FEATURE_DIM))
                return False
            self.bite_model = {
                'W1': z['W1'].astype(np.float32),
                'b1': z['b1'].astype(np.float32),
                'W2': z['W2'].astype(np.float32),
                'b2': z['b2'].astype(np.float32),
                'mean': z['mean'].astype(np.float32),
                'std': z['std'].astype(np.float32),
                'threshold': float(z['threshold']) if 'threshold' in z else 0.5,
                'patch_size': int(z['patch_size']) if 'patch_size' in z else PATCH_SIZE,
                'history': int(z['history']) if 'history' in z else HISTORY,
                'extract_patches': extract_patches,
                'features_seq': features_from_gray_sequence,
                'features_cache': features_from_cache,
                'cache_centered': cache_centered_patch,
                'patch_stats': patch_stats,
                'path': path,
            }
            return True
        except Exception as e:
            print('加载咬钩模型失败:', e)
            self.bite_model = None
            return False

    def load_landing_model(self, path):
        if not path or not os.path.isfile(path):
            return False
        try:
            from ml.landing_model import load_landing_model
            self.landing_model = load_landing_model(path)
            return self.landing_model is not None
        except Exception:
            self.landing_model = None
            return False

    def _landing_model_probe(self, small, now):
        """Run the landing-location patch scorer inside the active ROI.

        Requires 2 consecutive confident predictions within 12px before it
        can override/replace the hand-crafted landing detector.
        """
        if self.landing_model is None or self.water_ref is None:
            return None
        if self.water_ref.shape[:2] != small.shape[:2]:
            return None
        try:
            from ml.landing_model import locate_landing
            res = locate_landing(small, self.water_ref, self.roi,
                                 self.landing_model, step=10, refine_step=2)
            if res is None:
                return None
            x, y, score = res
            if score < 0.85:
                self._landing_last = None
                self._landing_hits = 0
                return None
            last = self._landing_last
            if (last is not None and now - last[2] <= 1.2 and
                    math.hypot(x - last[0], y - last[1]) <= 12.0):
                self._landing_hits = int(getattr(self, '_landing_hits', 0)) + 1
            else:
                self._landing_hits = 1
            self._landing_last = (x, y, now)
            return {'x': float(x), 'y': float(y), 'score': float(score),
                    'hits': int(self._landing_hits)}
        except Exception:
            return None

    def clear_water_reference(self):
        """Forget the pre-cast water reference (call when entering WAITING)."""
        self.water_ref = None
        self.precast_stack = []
        self.water_ref_postcast = False

    def _ensure_postcast_reference(self, small):
        """After a view switch invalidates the pre-cast reference, build a
        local water reference estimate by inpainting the locked bobber center.

        Used after a view switch so the 35-block bite models and model view
        keep working with a water baseline in the new view (the bobber is
        inpainted out of the synthetic reference).
        """
        if self.water_ref is not None or self.locked is None or small is None:
            return
        try:
            ref = small.copy()
            sh, sw = ref.shape[:2]
            xi = int(round(self.locked[0])); yi = int(round(self.locked[1]))
            half = 32; size = 64
            x0 = xi - half; y0 = yi - half
            x1 = x0 + size; y1 = y0 + size
            pad_l = max(0, -x0); pad_t = max(0, -y0)
            pad_r = max(0, x1 - sw); pad_b = max(0, y1 - sh)
            crop = ref[max(0, y0):min(sh, y1), max(0, x0):min(sw, x1)]
            if crop.size == 0:
                return
            if pad_l or pad_t or pad_r or pad_b:
                crop = cv2.copyMakeBorder(crop, pad_t, pad_b, pad_l, pad_r,
                                          cv2.BORDER_REPLICATE)
            yy, xx = np.ogrid[:size, :size]
            disk = ((xx - half) ** 2 + (yy - half) ** 2 <= 27 ** 2)
            mask = (disk.astype(np.uint8)) * 255
            try:
                filled = cv2.inpaint(crop, mask, 5, cv2.INPAINT_TELEA)
            except Exception:
                filled = crop.copy()
                ring = ~disk
                if ring.any():
                    med = np.median(crop[ring], axis=0).astype(np.uint8)
                    filled[disk] = med
                else:
                    filled[disk] = (30, 30, 30)
            ry0 = max(0, y0); ry1 = min(sh, y1)
            rx0 = max(0, x0); rx1 = min(sw, x1)
            filled_crop = filled[ry0 - y0:ry1 - y0, rx0 - x0:rx1 - x0]
            ref[ry0:ry1, rx0:rx1] = filled_crop
            self.water_ref = ref
            self.water_ref_postcast = True
            self.baseline_water_diff = None
            self.baseline_color_diff = None
            self.recent_water_diff = []
            self.recent_color_diff = []
            self.miss_water = []
            self.miss_color = []
            self.model_base = None
            self.model_base_samples = []
            self.patch_history = []
            self.model_blocks = []
            self._highlight_block_idx = None
            self.prob_history = []
            self.model_hit_streak = 0
            self.disappear_frames = 0
            self.disappear_since = None
        except Exception:
            pass

    def add_precast_frame(self, frame):
        """Collect clean WAITING frames and build a median water reference.

        The landing area has no bobber before casting, so its water appearance
        is the ideal 'bobber is completely under water' reference.  Returns the
        number of collected frames.
        """
        h, w = frame.shape[:2]
        ds = min(1.0, self.search_width / float(w))
        small = frame if ds == 1.0 else cv2.resize(frame, None, fx=ds, fy=ds,
                                                   interpolation=cv2.INTER_AREA)
        self.precast_stack.append(small.copy())
        if len(self.precast_stack) > 5:
            self.precast_stack.pop(0)
        if len(self.precast_stack) >= 3:
            self.water_ref = np.median(np.stack(self.precast_stack, axis=0),
                                       axis=0).astype(np.uint8)
            self.water_ref_postcast = False
        return len(self.precast_stack)

    def on_view_key(self, now):
        """V key pressed: reset candidate; one-shot detection follows."""
        self._v_allow_until = 0.0
        self._view_candidate = None
        self._view_candidate_count = 0
        self._view_candidate_since = 0.0
        self._view_candidate_last = 0.0

    def observe_view(self, frame, now):
        try:
            h, w = frame.shape[:2]
            ds = min(1.0, self.search_width / float(w))
            small = frame if ds == 1.0 else cv2.resize(
                frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
            raw = self._classify_waiting_view(small)
            return self._stabilize_view(raw, float(now))
        except Exception:
            return getattr(self, '_stable_view', None)

    def force_detect_view(self, frame, now):
        """One-shot position detection (fishing start / each V press)."""
        try:
            h, w = frame.shape[:2]
            ds = min(1.0, self.search_width / float(w))
            small = frame if ds == 1.0 else cv2.resize(
                frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
            raw = self._classify_waiting_view(small)
            forced = getattr(self, 'forced_view', None)
            if forced in self.VIEW_ZONES:
                new_v = forced
            elif raw in self.VIEW_ZONES:
                new_v = raw
            else:
                new_v = getattr(self, '_stable_view', None) or 'normal'
            old_v = getattr(self, '_stable_view', None)
            self._stable_view = new_v
            self._view_candidate = None
            self._view_candidate_count = 0
            self._view_candidate_since = 0.0
            self._view_candidate_last = now
            self._v_allow_until = 0.0
            self.active_view = new_v
            if getattr(self, 'auto_roi', True) and new_v in self.VIEW_ZONES:
                self.roi = self.VIEW_ZONES[new_v]
            changed = bool(old_v is not None and old_v != new_v)
            if changed or (self.success_memory is not None and
                           self.success_memory.get('view') != new_v):
                self.success_memory = None
            if changed and self.locked is not None:
                self._drop_lock_for_reacquire(small, now)
                self._lock_need_frames = self.search_buf
            elif changed or self.locked is None:
                self.locked = None
                self.lock_method = ''
                self.stable_spot_info = None
                self.last_diff_info = None
                self.last_diff_debug = None
                self.water_ref = None
                self.precast_stack = []
                self.water_ref_postcast = False
                self.stack = []
                self.search_start_time = now
                self._lock_need_frames = self.search_buf
            return old_v, new_v, changed
        except Exception:
            return getattr(self, '_stable_view', None), getattr(self, '_stable_view', None), False

    def remember_success_spot(self, view=None):
        """Remember the locked bobber position that reached the minigame."""
        try:
            if self.locked is None:
                return None
            shp = self._last_small_shape
            if shp:
                sh, sw = int(shp[0]), int(shp[1])
            else:
                sw = int(self.search_width); sh = int(sw * 9 / 16)
            v = (view or getattr(self, 'active_view', None) or
                 (self.appearance or {}).get('view') or
                 getattr(self, '_stable_view', None) or 'normal')
            mem = {
                'view': v,
                'xn': max(0.0, min(1.0, float(self.locked[0]) / max(1.0, sw))),
                'yn': max(0.0, min(1.0, float(self.locked[1]) / max(1.0, sh))),
                'roi': tuple(self.roi),
                'ts': time.time(),
            }
            self.success_memory = mem
            return mem
        except Exception:
            return None

    def clear_success_memory(self, reason=''):
        had = getattr(self, 'success_memory', None) is not None
        self.success_memory = None
        return had

    def _stabilize_view(self, raw_view, now):
        """Time hysteresis for view classification.

        Player-position detection may be momentarily weak on dark frames; a
        new view must win for 3 consecutive calls spanning >=0.25 s before it
        replaces the stable view.  This prevents the ROI from flapping while
        the camera is untouched.
        """
        forced = getattr(self, 'forced_view', None)
        if forced in self.VIEW_ZONES:
            self._stable_view = forced
            return forced
        if raw_view not in self.VIEW_ZONES:
            raw_view = getattr(self, '_stable_view', None) or 'normal'
        if getattr(self, '_stable_view', None) not in self.VIEW_ZONES:
            self._stable_view = raw_view
            self._view_candidate = None
            self._view_candidate_count = 0
            self._view_candidate_since = 0.0
            self._view_candidate_last = now
            return raw_view
        if raw_view == self._stable_view:
            self._view_candidate = None
            self._view_candidate_count = 0
            self._view_candidate_since = 0.0
            self._view_candidate_last = now
            return raw_view
        # View changes only after V / forced detection; no self-drift.
        if now > getattr(self, '_v_allow_until', 0.0):
            self._view_candidate = None
            self._view_candidate_count = 0
            self._view_candidate_since = 0.0
            self._view_candidate_last = now
            return self._stable_view
        if (raw_view == getattr(self, '_view_candidate', None) and
                now - getattr(self, '_view_candidate_last', 0.0) <= 1.2):
            self._view_candidate_count += 1
        else:
            self._view_candidate = raw_view
            self._view_candidate_count = 1
            self._view_candidate_since = now
        self._view_candidate_last = now
        if (self._view_candidate_count >= 3 and
                now - self._view_candidate_since >= 0.25):
            self._stable_view = raw_view
            self._view_candidate = None
            self._view_candidate_count = 0
            self._view_candidate_since = 0.0
            return raw_view
        return self._stable_view

    def _classify_waiting_view(self, small):
        """Classify the three fishing camera views from the player position.

        Camera-anchored player locations:
          * normal  : large lower body silhouette, left  (cx~0.24, bottom~0.84)
          * reverse : large lower body silhouette, right (cx~0.78, bottom~0.84)
          * facing  : small player standing upper-left  (cx~0.20, cy~0.27)
        Thresholds adapt to the frame's brightness percentiles so dark/night
        scenes and bright scenes both work; silhouette aspect ratio rejects
        flat dark-water patches at the bottom.
        """
        forced = getattr(self, 'forced_view', None)
        if forced in self.VIEW_ZONES:
            self.last_view_scores = {forced: 1.0}
            return forced
        sh, sw = small.shape[:2]
        if sh < 16 or sw < 16:
            return 'normal'
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        V = hsv[:, :, 2]
        S = hsv[:, :, 1]
        scores = {'normal': 0.0, 'reverse': 0.0, 'facing': 0.0}
        comp_scores = {'normal': 0.0, 'reverse': 0.0, 'facing': 0.0}
        boxes = {}
        box_scores = {'normal': 0.0, 'reverse': 0.0, 'facing': 0.0}
        area_img = float(sw * sh)

        # Adaptive + fixed darkness thresholds (night scenes get low adaptive
        # thresholds; bright scenes use the fixed thresholds too).  Keep points
        # closer than 1.5 only once so dark-scene percentiles (e.g. 9/10/11/12)
        # all contribute instead of collapsing to a single fragile component.
        thrs = []
        for p in (5, 8, 12, 16, 22, 30, 40):
            thrs.append(float(np.percentile(V, p)))
        thrs += [35.0, 50.0, 70.0, 90.0, 110.0]
        uniq = []
        for t in sorted(thrs):
            if t < 6.0:
                continue
            if all(abs(t - u) > 1.5 for u in uniq):
                uniq.append(t)
        for vt in uniq:
            m = ((V < vt) & (S < 180)).astype(np.uint8)
            m[int(sh * 0.84):, :] = 0   # ignore HUD/HP bar & bottom prompt
            m = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                                 np.ones((3, 3), np.uint8))
            m = cv2.dilate(m, np.ones((7, 7), np.uint8))
            n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
            for i in range(1, n):
                area = int(st[i, cv2.CC_STAT_AREA])
                af = area / area_img
                if af < 0.004:
                    continue
                x, y, ww, hh = [int(v) for v in st[i, :4]]
                cx = float(ce[i][0]) / sw
                cy = float(ce[i][1]) / sh
                bottom = (y + hh) / float(sh)
                top = y / float(sh)
                aspect = ww / float(max(1, hh))
                # Tall-ish lower-body silhouette (normal/reverse).  Flat dark
                # water patches have aspect > 1.3 and are rejected.
                if (0.018 <= af <= 0.30 and hh >= 0.20 * sh and
                        aspect <= 1.25 and ww <= 0.55 * sw and
                        bottom >= 0.62 and top <= 0.58 and
                        0.40 <= cy <= 0.88):
                    wt = min(1.4, af / 0.045) * (1.0 if bottom >= 0.72 else 0.7)
                    if 0.08 <= cx <= 0.49:
                        scores['normal'] += wt
                        comp_scores['normal'] += wt
                        if wt > box_scores['normal']:
                            box_scores['normal'] = wt
                            boxes['normal'] = (x / float(sw), top,
                                               (x + ww) / float(sw),
                                               max(bottom, 0.96))
                    elif 0.51 <= cx <= 0.92:
                        scores['reverse'] += wt
                        comp_scores['reverse'] += wt
                        if wt > box_scores['reverse']:
                            box_scores['reverse'] = wt
                            boxes['reverse'] = (x / float(sw), top,
                                                (x + ww) / float(sw),
                                                max(bottom, 0.96))
                # Facing: player near upper-left, above the lower-body band.
                elif (0.006 <= af <= 0.085 and hh >= 0.12 * sh and
                      aspect <= 2.0 and ww <= 0.45 * sw and
                      0.08 <= cx <= 0.42 and 0.10 <= cy <= 0.48 and
                      bottom <= 0.64 and top <= 0.32):
                    wt = min(1.0, af / 0.018) * 0.9
                    scores['facing'] += wt
                    comp_scores['facing'] += wt
                    if wt > box_scores['facing']:
                        box_scores['facing'] = wt
                        boxes['facing'] = (x / float(sw), top,
                                           (x + ww) / float(sw), bottom)

        # Lower-band dark-mass / edge cues for cases where silhouettes merge
        # with the landscape (only meaningful when the bands are not saturated).
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)

        def band_stats(x0, x1, y0, y1):
            xa, xb = int(x0 * sw), int(x1 * sw)
            ya, yb = int(y0 * sh), int(y1 * sh)
            reg = gray[ya:yb, xa:xb]
            rv = V[ya:yb, xa:xb]
            rs = S[ya:yb, xa:xb]
            if reg.size == 0:
                return 0.0, 0.0
            dark = float(((rv < 88) & (rs < 175)).mean())
            ed = float(cv2.Canny(reg.astype(np.uint8), 50, 130).mean()) / 255.0
            return dark, ed

        d_ll, e_ll = band_stats(0.08, 0.45, 0.40, 0.82)
        d_lr, e_lr = band_stats(0.55, 0.95, 0.40, 0.82)
        d_ul, e_ul = band_stats(0.12, 0.35, 0.08, 0.55)
        vmean_ll = float(V[int(0.40 * sh):int(0.82 * sh),
                            int(0.08 * sw):int(0.45 * sw)].mean()) if sh > 4 else 0.0
        vmean_lr = float(V[int(0.40 * sh):int(0.82 * sh),
                            int(0.55 * sw):int(0.95 * sw)].mean()) if sh > 4 else 0.0
        # Median luminance of lower-left/right also works in very dark scenes
        # where absolute dark masks are saturated: the big player body makes
        # its side noticeably darker than the other side; in facing view both
        # lower bands are similar dark water.
        m_ll = float(np.median(V[int(0.40 * sh):int(0.82 * sh),
                                  int(0.08 * sw):int(0.45 * sw)])) if sh > 4 else 0.0
        m_lr = float(np.median(V[int(0.40 * sh):int(0.82 * sh),
                                  int(0.55 * sw):int(0.95 * sw)])) if sh > 4 else 0.0
        bands_saturated = bool(d_ll > 0.86 and d_lr > 0.86)
        side_norm = d_ll - d_lr * 1.30
        side_rev = d_lr - d_ll * 1.30
        if not bands_saturated:
            if d_ll >= 0.20 and side_norm >= 0.12:
                scores['normal'] += 1.5 * min(1.0, side_norm / 0.22)
            if d_lr >= 0.20 and side_rev >= 0.12:
                scores['reverse'] += 1.5 * min(1.0, side_rev / 0.22)
            if (max(d_ll, d_lr) < 0.17 and d_ul >= 0.07 and
                    e_ul >= 0.09 and comp_scores['normal'] < 0.5 and
                    comp_scores['reverse'] < 0.5):
                scores['facing'] += 1.3
            if d_ll > 0.25 and d_lr > 0.25:
                if e_ll > e_lr * 1.25:
                    scores['normal'] += 0.7
                elif e_lr > e_ll * 1.25:
                    scores['reverse'] += 0.7
        # Full-character preview box: detected silhouette unioned with the
        # view's full-body prior (and prior fallback when not detected).
        for _k, _pr in self.PLAYER_PRIORS.items():
            _bb = boxes.get(_k)
            if _bb is not None:
                boxes[_k] = (min(_bb[0], _pr[0]), min(_bb[1], _pr[1]),
                             max(_bb[2], _pr[2]), max(_bb[3], _pr[3]))
            else:
                boxes[_k] = _pr
        self.last_view_boxes = {k: tuple(round(float(v), 4) for v in bb)
                                for k, bb in boxes.items()}
        self.last_view_scores = {
            'scores': {k: round(v, 2) for k, v in scores.items()},
            'components': {k: round(v, 2) for k, v in comp_scores.items()},
            'bands': {'ll': round(d_ll, 3), 'lr': round(d_lr, 3),
                      'ul': round(d_ul, 3), 'sat': bands_saturated,
                      'mll': round(m_ll, 1), 'mlr': round(m_lr, 1),
                      'edgeL': round(e_ll, 1), 'edgeR': round(e_lr, 1),
                      'vL': round(vmean_ll, 1), 'vR': round(vmean_lr, 1)},
        }
        # 1) Strong band dominance (bright/moderate scenes).
        if not bands_saturated:
            if d_lr >= 0.35 and side_rev >= 0.25:
                return 'reverse'
            if d_ll >= 0.35 and side_norm >= 0.20:
                return 'normal'
        # 2) Silhouette components.  A lower-body silhouette wins over the
        # smaller upper-left facing candidate.
        cn = comp_scores['normal']
        cr = comp_scores['reverse']
        cf = comp_scores['facing']
        if max(cn, cr) >= 0.5:
            if cn >= cr * 1.10:
                return 'normal'
            if cr >= cn * 1.10:
                return 'reverse'
            if cf >= max(cn, cr) * 1.05:
                return 'facing'
            return 'normal' if cn >= cr else 'reverse'
        # Night/dark saturated scene: large-player side by edge/texture
        # density + mean brightness; takes precedence over weak fake facing.
        if bands_saturated:
            left_player = bool(e_ll > max(0.05, e_lr * 2.0) and
                               vmean_ll < 36.0)
            right_player = bool(e_lr > max(0.05, e_ll * 2.0) and
                                vmean_lr < 36.0)
            if left_player and not right_player and cn >= cr:
                return 'normal'
            if right_player and not left_player and cr >= cn:
                return 'reverse'
        if cf >= 0.5:
            return 'facing'
        # 3) No silhouette in a very dark/saturated scene.  Use lower-band
        # luminance asymmetry: a large player body darkens its side; if both
        # lower bands are equally dark => no lower body => facing view.
        if bands_saturated or max(scores.values()) < 0.5:
            # Both lower bands very dark (night water) => no lower-body
            # silhouette => facing view.  Only use luminance asymmetry when
            # at least one side is actually lit (not both near-black water).
            if max(m_ll, m_lr) < 24.0:
                return 'facing'
            if m_ll > 0 and m_lr > 0:
                if m_lr >= m_ll * 1.28 and (m_lr - m_ll) >= 4.0:
                    return 'normal'
                if m_ll >= m_lr * 1.28 and (m_ll - m_lr) >= 4.0:
                    return 'reverse'
            if bands_saturated:
                return 'facing'
        best = max(scores, key=lambda k: scores[k])
        if scores[best] >= 0.5:
            return best
        if getattr(self, 'active_view', None) in self.VIEW_ZONES:
            return self.active_view
        return 'normal'

    def learn_appearance(self, frame):
        """Learn the lure/bobber appearance while it hangs on the rod (WAITING).

        Called when the bottom prompt shows 'E) 抛竿' (before casting).  Finds the
        most colourful compact blob in the upper/rod area, stores its crop and
        HSV H-S histogram.  After casting, candidate scoring uses the histogram
        similarity, so bright/dark ambient lighting changes do not confuse the
        bobber with grey rocks/armour.
        Returns True if learned.
        """
        h, w = frame.shape[:2]
        ds = min(1.0, self.search_width / float(w))
        small = frame if ds == 1.0 else cv2.resize(frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
        sh, sw = small.shape[:2]
        view_guess = self._classify_waiting_view(small)
        self._stable_view = view_guess
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        gray_s = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        maxc = small.max(axis=2); minc = small.min(axis=2)
        chroma = maxc.astype(np.int16) - minc.astype(np.int16)
        bg = cv2.GaussianBlur(gray_s, (0, 0), 25)
        diff = gray_s.astype(np.int16) - bg.astype(np.int16)
        rx0, ry0, rx1, ry1 = int(sw * 0.38), int(sh * 0.26), int(sw * 0.68), int(sh * 0.48)

        def in_band(m):
            m = m.copy()
            m[:ry0, :] = 0; m[ry1:, :] = 0
            m[:, :rx0] = 0; m[:, rx1:] = 0
            return m

        # Bright scenes: lure is bright/colourful against trees.  Very dark /
        # sepia scenes: lure is a DARK silhouette against bright fog (diff < 0).
        # Try both polarities and let the best compact blob win.
        masks = [
            ('dark', in_band((diff < -12).astype(np.uint8))),
            ('bright', in_band(((diff > 10) & (gray_s > 40)).astype(np.uint8))),
        ]
        best_a = None   # normal / facing-player group
        best_b = None   # reverse-view group
        cand_log = []
        for pol, base_mask in masks:
            # 5x5 opening removes the thin rod line so the lure is separated.
            op = cv2.morphologyEx(base_mask, cv2.MORPH_OPEN,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
            md = cv2.dilate(op, np.ones((7, 7), np.uint8))
            n, lab, st, ce = cv2.connectedComponentsWithStats(md, 8)
            for i in range(1, n):
                area = int(st[i, cv2.CC_STAT_AREA])
                x, y, bw, bh = [int(v) for v in st[i, :4]]
                if area < 80 or area > 4200:
                    continue
                if bw < 8 or bh < 8 or bw > 160 or bh > 160:
                    continue
                if bw / float(bh) > 4.0 or bh / float(bw) > 4.0:
                    continue
                fill = area / float(bw * bh)
                if fill < 0.15:
                    continue
                cx_, cy_ = ce[i]
                nx_, ny_ = cx_ / float(sw), cy_ / float(sh)
                # Hanging lure is at a fixed spot for each of the 3 camera views:
                # normal ~(0.50,0.345), reverse ~(0.60,0.34), facing-player ~(0.49,0.32).
                # Reject unrelated dark blobs on the rod/character/trees.
                if not any(abs(nx_ - ax) <= rx and abs(ny_ - ay) <= ry
                           for ax, ay, rx, ry in ((0.495, 0.347, 0.050, 0.045),
                                                  (0.551, 0.350, 0.050, 0.045),
                                                  (0.322, 0.030, 0.050, 0.050))):
                    continue
                R = max(bw, bh)
                ex = int(R) + 4
                px0 = max(0, int(cx_) - ex); px1 = min(sw, int(cx_) + ex + 1)
                py0 = max(0, int(cy_) - ex); py1 = min(sh, int(cy_) + ex + 1)
                patch_g = gray_s[py0:py1, px0:px1]
                pml = (lab[py0:py1, px0:px1] == i).astype(np.uint8)
                rawm = ((lab[py0:py1, px0:px1] == i) & (base_mask[py0:py1, px0:px1] > 0))
                if rawm.sum() < 5 or patch_g.size < 30:
                    continue
                blob_mean = float(patch_g[rawm].mean())
                nearm = cv2.dilate(pml, np.ones((7, 7), np.uint8)) > 0
                ring = patch_g[~nearm]
                if ring.size < 20:
                    ring = patch_g.ravel()
                rm = float(ring.mean()); rs = float(ring.std())
                comp = min(abs(blob_mean - rm) / max(18.0, rm * 0.75), 1.0)
                smooth = max(0.0, 1.0 - rs / max(24.0, rm * 0.9))
                size_sc = min(1.0, (area ** 0.5) / 40.0)
                cp_ = chroma[py0:py1, px0:px1][rawm]
                p90_ = float(np.percentile(cp_, 90)) if cp_.size else 0.0
                color_sc = min(max((p90_ - 25.0) / 40.0, 0.0), 1.0)
                # Relative colorfulness: count pixels clearly more saturated than
                # the local background (works for sepia fog and dark dusk scenes;
                # trees/fog are desaturated, the lure has red/green paint).
                cp_patch = chroma[py0:py1, px0:px1]
                med_c = float(np.median(cp_patch))
                sat_thr = max(18.0, med_c * 1.5 + 5.0)
                n_sat = int((cp_patch > sat_thr).sum())
                sat_sc = min(1.0, n_sat / 25.0)
                # Fixed hanging-lure positions: normal/facing-player group vs
                # reverse-view group.  Score each group separately so a bright
                # background object at x~0.60 (e.g. a yellow machine/bunker)
                # cannot hijack a normal-view cast; reverse view must win by a
                # clear margin (12%).
                prox_a = max(
                    np.exp(-(((nx_ - ax) / 0.035) ** 2 + ((ny_ - ay) / 0.028) ** 2))
                    for ax, ay in ((0.495, 0.347), (0.322, 0.030)))
                prox_b = float(np.exp(-(((nx_ - 0.551) / 0.035) ** 2 +
                                        ((ny_ - 0.350) / 0.028) ** 2)))
                base_sc = (0.16 * min(fill, 1.0) + 0.20 * comp + 0.10 * smooth +
                           0.08 * size_sc + 0.16 * color_sc + 0.20 * sat_sc)
                cand = (pol, i, area, x, y, bw, bh, x + bw // 2, y + bh // 2,
                        base_mask, op, lab,
                        float(chroma[py0:py1, px0:px1][rawm].mean()))
                sc_a = base_sc + 0.10 * float(prox_a)
                if prox_a > 0.12 and (best_a is None or sc_a > best_a[0]):
                    best_a = (sc_a,) + cand
                sc_b = base_sc + 0.10 * prox_b
                if prox_b > 0.12 and (best_b is None or sc_b > best_b[0]):
                    best_b = (sc_b,) + cand
                cand_log.append((round(float(base_sc), 3), round(float(sc_a), 3),
                                 round(float(nx_), 3), round(float(ny_), 3),
                                 pol, int(area), round(float(fill), 2),
                                 round(float(sat_sc), 2), round(float(color_sc), 2),
                                 round(float(comp), 2)))
        self.last_lure_candidates = sorted(cand_log, reverse=True)
        if best_a is None and best_b is None:
            best = None
        elif best_a is None:
            # Reverse view needs a very strong, unambiguous candidate;
            # otherwise default to the normal/facing-player view (background
            # branches in fog frequently fake a reverse-view candidate).
            best = best_b if best_b[0] >= 0.88 else None
        elif best_b is None:
            best = best_a
        else:
            best = (best_b if (best_b[0] > best_a[0] * 1.20 and best_b[0] >= 0.88)
                    else best_a)
        if view_guess == 'reverse':
            ax, ay = 0.551, 0.350
            landing_roi = self.VIEW_ZONES['reverse']
            view = 'reverse'
        elif view_guess == 'facing':
            ax, ay = 0.322, 0.022
            landing_roi = self.VIEW_ZONES['facing']
            view = 'facing'
        else:
            ax, ay = 0.495, 0.347
            # Use the calibrated normal-view zone (0.57, 0.68, 0.69, 0.85).
            # The old (0.58, 0.75, 0.68, 0.90) started just BELOW the actual
            # landing point (bobber observed at y~0.73), so the pre/post diff
            # only found a false edge response at the bottom of the box.
            landing_roi = self.VIEW_ZONES['normal']
            view = 'normal'
        cx_ds, cy_ds = ax * sw, ay * sh
        if best is None:
            half = 28
            xi, yi = int(cx_ds), int(cy_ds)
            patch = small[max(0, yi - half):min(sh, yi + half),
                          max(0, xi - half):min(sw, xi + half)].copy()
            # Even when the compact-blob search fails (dark/foggy scene), the
            # fixed hanging-lure patch often still contains the lure.  Build a
            # colour histogram from it so post-cast candidates can still be
            # scored by lure appearance.
            f_hist = None
            f_chroma = 0.0
            f_reliable = False
            if patch.size:
                phsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                p_s = phsv[:, :, 1]
                p_v = phsv[:, :, 2]
                pmask = ((p_s > 45) & (p_v > 45)).astype(np.uint8) * 255
                if int((pmask > 0).sum()) < 25:
                    pmask = np.full(phsv.shape[:2], 255, dtype=np.uint8)
                f_hist = cv2.calcHist([phsv], [0, 1], pmask, [18, 8], [0, 180, 0, 256])
                cv2.normalize(f_hist, f_hist, alpha=1.0, beta=0.0, norm_type=cv2.NORM_L1)
                p_cp = patch.max(axis=2).astype(np.int16) - patch.min(axis=2).astype(np.int16)
                f_chroma = float(p_cp.mean())
                f_reliable = bool((p_cp > 20).sum() >= 20)
            self.appearance = {
                'x': cx_ds / ds, 'y': cy_ds / ds,
                'w': patch.shape[1] / ds, 'h': patch.shape[0] / ds,
                'cx_ds': float(cx_ds), 'cy_ds': float(cy_ds),
                'hang_nx': ax, 'hang_ny': ay,
                'landing_roi': landing_roi,
                'hist': f_hist, 'patch': patch, 'chroma': f_chroma,
                'hist_reliable': f_reliable, 'polarity': 'fallback',
                'fallback': True, 'scale': ds, 'view': view,
                'blob_cx_ds': None, 'blob_cy_ds': None,
            }
            if self.auto_roi:
                self.roi = landing_roi
            return True
        _, pol, i, area, x, y, bw, bh, cx, cy, base_mask, op, lab, mean_chroma = best
        half = 28
        xi, yi = int(round(cx_ds)), int(round(cy_ds))
        patch = small[max(0, yi - half):min(sh, yi + half),
                      max(0, xi - half):min(sw, xi + half)].copy()
        phsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        # use coloured pixels of the lure patch for the histogram (ignore most
        # background branches/sky); fall back to the whole patch if too few.
        p_s = phsv[:, :, 1]
        p_v = phsv[:, :, 2]
        pmask = ((p_s > 45) & (p_v > 45)).astype(np.uint8) * 255
        if int((pmask > 0).sum()) < 25:
            pmask = np.full(phsv.shape[:2], 255, dtype=np.uint8)
        hist = cv2.calcHist([phsv], [0, 1], pmask, [18, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist, alpha=1.0, beta=0.0, norm_type=cv2.NORM_L1)
        self.appearance = {
            'x': cx_ds / ds, 'y': cy_ds / ds,
            'w': patch.shape[1] / ds, 'h': patch.shape[0] / ds,
            'cx_ds': float(cx_ds), 'cy_ds': float(cy_ds),
            'hang_nx': ax, 'hang_ny': ay,
            'landing_roi': landing_roi,
            'hist': hist, 'patch': patch, 'chroma': float(mean_chroma),
            'hist_reliable': bool(mean_chroma >= 14.0),
            'polarity': pol, 'view': view,
            'fallback': False,
            'scale': ds,
            'blob_cx_ds': float(cx), 'blob_cy_ds': float(cy),
        }
        if self.auto_roi:
            self.roi = landing_roi
        self.active_view = view
        return True

    def reset(self):
        self.clusters = []      # [{x,y,n,score,x0,y0}]
        self.locked = None      # (x, y) in downscaled pixels
        self.lock_scale = 1.0
        self.lock_radius = 45
        self.active_view = None
        self._cross_last = None
        _av = (self.appearance or {}).get('view') if getattr(self, 'appearance', None) else None
        if _av in self.VIEW_ZONES:
            self._stable_view = _av
        elif not hasattr(self, '_stable_view'):
            self._stable_view = None
        self._view_candidate = None
        self._view_candidate_count = 0
        self._view_candidate_since = 0.0
        self._view_candidate_last = 0.0
        self._v_allow_until = 0.0
        self.last_view_boxes = {}
        self.water_ref_postcast = False
        self.baseline = None
        self.miss_frames = 0
        self.seen_frames = 0
        self.triggered = False
        self.last_count = 0
        self.lock_time = 0.0
        self.miss_counts = []
        self.stack = []
        self.template = None
        self.template_R = 45
        self.baseline_corr = None
        self.search_buf = 6
        self._lock_need_frames = 6
        self._view_switch_last = None
        self._view_switch_stack = []
        self.search_start_time = 0.0
        # Seconds to ignore after BOBBERING starts.  Default 0: the game shows
        # E) 开始卷线 only once the bobber is already sitting stably in water,
        # so frames from that moment are used directly for the reference
        # position (option --bobber-settle remains for unusual cast delays).
        self.lock_settle = 0.0
        self.roi_expand_stage = 0
        self.last_diff_info = None
        self.last_diff_debug = None
        self.lock_method = ''
        self.stable_spot_info = None
        self.baseline_water_diff = None
        self.baseline_color_diff = None
        self.recent_water_diff = []
        self.recent_color_diff = []
        self.miss_water = []
        self.miss_color = []
        self.miss_probs = []
        self.locked_water_diff = None
        self.model_base_samples = []
        self.model_base = None
        self.patch_history = []
        self.model_blocks = []
        self._highlight_block_idx = None
        self.prob_history = []
        self.model_hit_streak = 0
        self.strong_hit_streak = 0
        self.disappear_since = None
        self.disappear_frames = 0
        self.last_gray_ratio = (0.0, 0.0)
        self.last_model_ref = None
        self.last_model_patch = None
        self.last_model_blocks = []
        self.last_model_stats = None
        self.last_model_base = None
        self.last_model_tex = None
        self.last_model_prob = None
        self.last_model_hold = 0.0
        self.last_model_active = False

    def _analyze(self, frame):
        """Find compact bright blobs using LOCAL CONTRAST (lighting-adaptive).

        Works at different ambient light: the bobber is a small bright object
        against locally smooth water, so gray - local_background highlights it
        even if the overall scene is bright/dark.  Ring statistics around each
        blob score how water-like its surroundings are (rejects armour/rocks).
        """
        h, w = frame.shape[:2]
        ds = min(1.0, self.search_width / float(w))
        small = frame if ds == 1.0 else cv2.resize(frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
        sh, sw = small.shape[:2]
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        maxc = small.max(axis=2)
        minc = small.min(axis=2)
        chroma = maxc.astype(np.int16) - minc.astype(np.int16)
        # Compare candidate blobs to the hanging-lure colour histogram learned
        # seconds earlier in the same cast/lighting.  (Cross-session histograms
        # were unreliable, but within one cast they help distinguish the bobber
        # from shoreline rocks/water glare.)
        learn = None
        hsv_small = None
        if self.appearance and self.appearance.get('hist') is not None:
            learn = self.appearance
            hsv_small = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        bg = cv2.GaussianBlur(gray, (0, 0), 12)
        contrast = gray.astype(np.int16) - bg.astype(np.int16)
        # Lighting-adaptive colorfulness reference: in dusky/sepia scenes the
        # whole frame has low chroma, so a fixed chroma threshold would treat
        # every blob as grey.  Compare each blob's chroma to the scene median.
        scene_med_chroma = float(np.median(chroma))
        # Adaptive to very dark/foggy scenes: a bobber in deep shadow can be
        # only ~gray 40 over water ~25 (contrast ~14, max channel ~55).  Use low
        # absolute floors; scoring/clustering rejects water noise.
        dark_scene = float(np.median(gray)) < 70.0
        if dark_scene:
            raw = ((contrast > 7) & (gray > 22) & (maxc > 28)).astype(np.uint8)
        else:
            raw = ((contrast > 9) & (gray > 28) & (maxc > 38)).astype(np.uint8)
        x0n, y0n, x1n, y1n = self.roi
        raw[:int(sh * y0n), :] = 0
        raw[int(sh * y1n):, :] = 0
        raw[:, :int(sw * x0n)] = 0
        raw[:, int(sw * x1n):] = 0
        mask = cv2.dilate(raw, np.ones((5, 5), np.uint8))
        n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)
        out = []
        for i in range(1, n):
            area = int(st[i, cv2.CC_STAT_AREA])
            x, y, bw, bh = [int(v) for v in st[i, :4]]
            if area < 180 or area > 2400:
                continue
            if bw < 7 or bh < 7 or bw > 130 or bh > 130:
                continue
            if bw / float(bh) > 4.0 or bh / float(bw) > 4.0:
                continue
            fill = area / float(bw * bh)
            if fill < 0.12:
                continue
            cx, cy = float(ce[i][0]), float(ce[i][1])
            R = max(bw, bh)
            ex = int(R * 1.0) + 4
            px0 = max(0, int(cx) - ex); px1 = min(sw, int(cx) + ex + 1)
            py0 = max(0, int(cy) - ex); py1 = min(sh, int(cy) + ex + 1)
            patch = gray[py0:py1, px0:px1]
            pm = (lab[py0:py1, px0:px1] == i).astype(np.uint8)
            pm_raw = ((lab[py0:py1, px0:px1] == i) & (raw[py0:py1, px0:px1] > 0))
            if pm.sum() < 5 or patch.size < 30:
                continue
            if pm_raw.sum() >= 5:
                blob_mean = float(patch[pm_raw].mean())
            else:
                blob_mean = float(patch[pm > 0].mean())
            nearm = cv2.dilate(pm, np.ones((7, 7), np.uint8)) > 0
            ring = patch[~nearm]
            if ring.size < 20:
                ring = patch.ravel()
            ring_mean = float(ring.mean())
            ring_std = float(ring.std())
            # relative contrast vs local water brightness (works in dark shadow)
            comp = min(max((blob_mean - ring_mean) / max(18.0, ring_mean * 0.75), 0.0), 1.0)
            smooth = max(0.0, 1.0 - ring_std / max(24.0, ring_mean * 0.9))
            # Bobbers have saturated paint/white-red-blue details; shoreline
            # rocks/armour highlights in fog are low-chroma grey.
            cp = chroma[py0:py1, px0:px1]
            cvals = cp[pm_raw] if pm_raw.sum() >= 5 else cp[pm > 0]
            p90 = float(np.percentile(cvals, 90)) if cvals.size else 0.0
            chroma_ref = max(6.0, scene_med_chroma)
            cscore = min(max((p90 / chroma_ref - 1.15) / 0.8, 0.0), 1.0)
            if learn is not None:
                chsv = hsv_small[py0:py1, px0:px1]
                cm = ((pm_raw > 0) & (chroma[py0:py1, px0:px1] > 36) &
                      (maxc[py0:py1, px0:px1] > 70))
                hmask = cm.astype(np.uint8) * 255
                if int(cm.sum()) < 5:
                    hmask = (pm_raw.astype(np.uint8) * 255
                             if pm_raw.sum() >= 5 else (pm * 255).astype(np.uint8))
                chist = cv2.calcHist([chsv], [0, 1], hmask,
                                     [18, 8], [0, 180, 0, 256])
                cv2.normalize(chist, chist, alpha=1.0, beta=0.0, norm_type=cv2.NORM_L1)
                hsim = float(cv2.compareHist(chist, learn['hist'], cv2.HISTCMP_CORREL))
                hsim = max(0.0, min(1.0, hsim))
                score = (0.19 * min(fill, 1.0) + 0.19 * comp + 0.12 * smooth +
                         0.18 * cscore + 0.32 * hsim)
            else:
                score = 0.28 * min(fill, 1.0) + 0.28 * comp + 0.20 * smooth + 0.24 * cscore
            if score < 0.40:
                continue
            out.append((area, cx, cy, score))
        out.sort(key=lambda c: c[3] * (c[0] ** 0.15), reverse=True)
        return out[:11], ds, gray, raw

    def _bright_bobber(self, small):
        """Find the multicolour bobber on bright orange/yellow water.

        In sunny weather the orange water is very saturated; the bobber's
        white/red/green cap and dark body are the only non-water compact blob.
        Returns a sorted list of (score, x, y, area) at 1280-scale coordinates.
        Only active on bright saturated water; dark/fog scenes return [].
        """
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        H = hsv[:, :, 0].astype(np.int16)
        S = hsv[:, :, 1].astype(np.int16)
        V = hsv[:, :, 2].astype(np.int16)
        sh, sw = small.shape[:2]
        # Keep strictly to the working landing band: widening it catches bright
        # shoreline rocks/foam outside the water that fake a high score.
        bx0, by0, bx1, by1 = self.roi
        if bx1 - bx0 > 0.16 or by1 - by0 > 0.20:
            if self.roi[2] <= 0.62:
                bx0, bx1, by0, by1 = 0.34, 0.58, 0.60, 0.90
            else:
                bx0, bx1, by0, by1 = 0.58, 0.68, 0.74, 0.90
        gx0, gx1 = int(bx0 * sw), int(bx1 * sw)
        gy0, gy1 = int(by0 * sh), int(by1 * sh)
        # gate: only bright, highly saturated warm water
        medS = float(np.median(S[gy0:gy1, gx0:gx1]))
        medV = float(np.median(V[gy0:gy1, gx0:gx1]))
        medH = float(np.median(H[gy0:gy1, gx0:gx1]))
        if not (medS >= 105.0 and medV >= 112.0 and (medH <= 32 or medH >= 165)):
            return []
        white = (S < 105) & (V > 115)
        colored = (((H < 6) | (H > 168) | ((H > 30) & (H < 100))) &
                   (S > 45) & (V > 60))
        dark = (V < 105) & (S > 50)
        colmask = (white | colored).astype(np.uint8)
        near_dark = dark & (cv2.dilate(colmask, np.ones((13, 13), np.uint8)) > 0)
        mask = ((colmask > 0) | near_dark).astype(np.uint8) * 255
        mask[:max(0, gy0 - 20), :] = 0
        mask[min(sh, gy1 + 20):, :] = 0
        mask[:, :max(0, gx0 - 20)] = 0
        mask[:, min(sw, gx1 + 20):] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        bg = cv2.medianBlur(gray, 31)
        anom = np.abs(gray.astype(np.int16) - bg.astype(np.int16))
        out = []
        for i in range(1, n):
            x, y, w, h, area = st[i]
            if area < 10 or area > 1500:
                continue
            if w / float(max(1, h)) > 4.5 or h / float(max(1, w)) > 4.5:
                continue
            cx, cy = ce[i]
            cx, cy = int(round(cx)), int(round(cy))
            if not (gx0 <= cx <= gx1 and gy0 <= cy <= gy1):
                continue
            comp = lab == i
            colc = int((colored & comp).sum())
            wh = int((white & comp).sum())
            dk = int((dark & comp).sum())
            if colc < 2:
                continue
            xa, xb = max(0, cx - 22), min(sw, cx + 23)
            ya, yb = max(0, cy - 22), min(sh, cy + 23)
            a = float(anom[ya:yb, xa:xb].mean())
            score = area * 0.25 + colc * 1.5 + wh * 0.4 + dk * 0.12 + a * 1.5
            out.append((float(score), cx, cy, int(area)))
        out.sort(reverse=True)
        return out[:5]

    def _bright_lock(self, stack):
        """Vote with the bright-water colour detector across the lock stack."""
        if len(stack) < 3:
            return None
        hits = []
        for frm in stack:
            c = self._bright_bobber(frm)
            if c and c[0][0] >= 115.0:
                hits.append(c[0])
        if len(hits) < max(3, len(stack) - 2):
            return None
        xs = [h[1] for h in hits]; ys = [h[2] for h in hits]
        medx = float(np.median(xs)); medy = float(np.median(ys))
        max_dev = max(max(abs(x - medx), abs(y - medy)) for x, y in zip(xs, ys))
        if max_dev > 14.0:
            return None
        return medx, medy

    def _water_bobber(self, small, roi):
        """Low-saturation/white bobber detector on saturated dark-red water.

        The bobber has grey/white/cream parts while the water is highly
        saturated red/purple; connected low-saturation blobs are validated by a
        smooth, saturated water ring around them (rejects character/land).
        """
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        H = hsv[:, :, 0].astype(np.int16)
        S = hsv[:, :, 1].astype(np.int16)
        V = hsv[:, :, 2].astype(np.int16)
        sh, sw = small.shape[:2]
        bx0, by0, bx1, by1 = roi
        gx0, gx1 = int(bx0 * sw), int(bx1 * sw)
        gy0, gy1 = int(by0 * sh), int(by1 * sh)
        if gx1 - gx0 < 20 or gy1 - gy0 < 20:
            return []
        zoneS = float(np.median(S[gy0:gy1, gx0:gx1]))
        zoneH = float(np.median(H[gy0:gy1, gx0:gx1]))
        if zoneS < 105.0 or not (zoneH <= 30 or zoneH >= 160):
            return []
        mask = (((S < 115) & (V > 35)).astype(np.uint8)) * 255
        mask[:gy0, :] = 0; mask[gy1:, :] = 0
        mask[:, :gx0] = 0; mask[:, gx1:] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        bg = cv2.medianBlur(g, 31)
        anom = np.abs(g.astype(np.int16) - bg.astype(np.int16))
        gb = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 3)
        hp = np.abs(g.astype(np.float32) - gb)
        yy, xx = np.ogrid[:sh, :sw]
        out = []
        for i in range(1, n):
            x, y, w, h, area = st[i]
            if area < 20 or area > 1600:
                continue
            if w / float(max(1, h)) > 4.5 or h / float(max(1, w)) > 4.5:
                continue
            cx, cy = ce[i]
            cx, cy = int(round(cx)), int(round(cy))
            if not (gx0 - 10 <= cx <= gx1 + 10 and gy0 - 10 <= cy <= gy1 + 10):
                continue
            comp = lab == i
            lowS = int((S[comp] < 100).sum())
            xa, xb = max(0, cx - 22), min(sw, cx + 23)
            ya, yb = max(0, cy - 22), min(sh, cy + 23)
            a = float(anom[ya:yb, xa:xb].mean())
            d2 = (xx - cx) ** 2 + (yy - cy) ** 2
            ring = (d2 >= 28 ** 2) & (d2 <= 45 ** 2)
            rg = float(hp[ring].mean())
            rs = float(S[ring].mean())
            if not (rg <= 7.0 and rs >= max(90.0, 0.93 * zoneS)):
                continue
            score = area * 0.2 + lowS * 0.8 + a * 2.0
            out.append((float(score), cx, cy))
        out.sort(reverse=True)
        return out[:4]

    def _detect_water_views(self, small):
        """Top low-saturation bobber candidate in each of the three view zones."""
        out = []
        for view, roi in self.VIEW_ZONES.items():
            c = self._water_bobber(small, roi)
            if c:
                out.append((c[0][0], view, c[0][1], c[0][2], roi))
        out.sort(reverse=True)
        return out

    def _water_view_lock(self, stack):
        if len(stack) < 3:
            return None
        votes = {}
        for frm in stack:
            for sc, view, x, y, roi in self._detect_water_views(frm):
                if sc < 75.0:
                    continue
                found = None
                for key, cl in votes.items():
                    if cl['view'] == view and abs(cl['x'] - x) <= 25 and abs(cl['y'] - y) <= 25:
                        found = cl; break
                if found is None:
                    votes[(view, x // 25, y // 25)] = {
                        'view': view, 'roi': roi, 'x': float(x), 'y': float(y),
                        'n': 1, 'sum': float(sc), 'sumx': float(x), 'sumy': float(y)}
                else:
                    found['n'] += 1; found['sum'] += sc
                    found['sumx'] += x; found['sumy'] += y
        need = max(3, len(stack) - 2)
        good = [cl for cl in votes.values() if cl['n'] >= need and cl['sum'] / cl['n'] >= 80.0]
        if not good:
            return None
        cl = max(good, key=lambda c: c['sum'] / c['n'])
        return (cl['sumx'] / cl['n'], cl['sumy'] / cl['n'], cl['view'], cl['roi'])

    def _reanchor(self, x, y, view, gray, ds):
        self.locked = (float(x), float(y))
        self.lock_scale = ds
        self.active_view = view
        if view in self.VIEW_ZONES:
            self._stable_view = view
            self.roi = self.VIEW_ZONES[view]
            if self.appearance is not None:
                self.appearance['view'] = view
                self.appearance['landing_roi'] = self.roi
        self._smooth_pos = None
        self._bright_last = None
        self._cross_last = None
        R = self.template_R
        xi, yi = int(round(x)), int(round(y))
        tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
        pl = max(0, -tx0); pt = max(0, -ty0)
        pr = max(0, tx1 - gray.shape[1]); pb = max(0, ty1 - gray.shape[0])
        cur = gray[max(0, ty0):min(gray.shape[0], ty1),
                   max(0, tx0):min(gray.shape[1], tx1)]
        if pl or pt or pr or pb:
            cur = cv2.copyMakeBorder(cur, pt, pb, pl, pr, cv2.BORDER_REPLICATE)
        if self.template is None or cur.shape == self.template.shape:
            self.template = cur.copy()
        self.baseline = None
        self.baseline_corr = None
        self.miss_frames = 0
        self.seen_frames = 0
        self.miss_counts = []
        self.baseline_water_diff = None
        self.locked_water_diff = None
        self.model_base = None
        self.model_base_samples = []
        self.patch_history = []
        self.model_blocks = []
        self._highlight_block_idx = None
        self.prob_history = []
        self.model_hit_streak = 0
        self.disappear_frames = 0
        self.disappear_since = 0.0

    def _drop_lock_for_reacquire(self, small, now):
        """Drop a stale/invalid lock and restart acquisition in current ROI."""
        self.locked = None
        self._landing_last = None
        self._landing_hits = 0
        self.center_diff_base = None
        self._center_base_samples = []
        self._center_gone_streak = 0
        self._center_diff_last = None
        self.lock_method = ''
        self.stable_spot_info = None
        self.last_diff_debug = None
        self.last_diff_info = None
        self.water_ref = None
        self.precast_stack = []
        self.water_ref_postcast = False
        self.template = None
        self.baseline = None
        self.baseline_corr = None
        self.miss_frames = 0
        self.seen_frames = 0
        self.miss_counts = []
        self.baseline_water_diff = None
        self.baseline_color_diff = None
        self.recent_water_diff = []
        self.recent_color_diff = []
        self.miss_water = []
        self.miss_color = []
        self.miss_probs = []
        self.locked_water_diff = None
        self.model_base = None
        self.model_base_samples = []
        self.patch_history = []
        self.model_blocks = []
        self._highlight_block_idx = None
        self.prob_history = []
        self.model_hit_streak = 0
        self.disappear_frames = 0
        self.disappear_since = None
        self.last_model_ref = None
        self.last_model_patch = None
        self.last_model_blocks = []
        self.last_model_stats = None
        self.last_model_base = None
        self.last_model_tex = None
        self.last_model_prob = None
        self.last_model_hold = 0.0
        self.last_model_active = False
        self._smooth_pos = None
        self._bright_last = None
        self._water_last = None
        self.stack = [small.copy()] if small is not None else []
        self.search_start_time = now
        self._lock_need_frames = min(3, self.search_buf)

    def _diff_lock(self, stack, ds):
        """Locate the new compact anomaly after casting using pre-cast water ref.

        The camera/lighting is identical to the WAITING reference taken seconds
        earlier, so static scenery cancels; the newly landed bobber is a strong
        local peak in |current - water_ref|.  Only used for the normal-view
        landing zone and only when clearly stronger than water-wave noise.
        """
        if self.water_ref is None or not stack:
            return None
        # Never widen the landing region: the three view landing zones are
        # fixed, and widening them made the bottom HUD prompt get locked as a
        # fake "bobber".  Allow the narrow fixed zones of all views only.
        if self.roi[3] > 0.92 or (self.roi[2] - self.roi[0]) > 0.30:
            return None
        ref = self.water_ref
        if ref.shape[:2] != stack[0].shape[:2]:
            ref = cv2.resize(ref, (stack[0].shape[1], stack[0].shape[0]),
                             interpolation=cv2.INTER_AREA)
        sh, sw = stack[0].shape[:2]
        x0n, y0n, x1n, y1n = self.roi
        x0, x1 = int(x0n * sw), int(x1n * sw)
        y0, y1 = int(y0n * sh), int(y1n * sh)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return None
        if len(stack) < 3:
            return None

        def _norm_roi(ch, roi_box):
            rx0, ry0, rx1, ry1 = roi_box
            reg = ch[ry0:ry1, rx0:rx1]
            mu = float(reg.mean()) if reg.size else float(ch.mean())
            sd = max(2.0, float(reg.std()) if reg.size else float(ch.std()))
            return np.clip((ch - mu) / sd * 48.0 + 128.0, 0.0, 255.0)

        def _reps(bgr, roi_box):
            g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
            rx0, ry0, rx1, ry1 = roi_box
            reg = g[ry0:ry1, rx0:rx1]
            mu = float(reg.mean()) if reg.size else float(g.mean())
            sd = max(2.0, float(reg.std()) if reg.size else float(g.std()))
            # 1) 黑白：原始灰度
            bw = g
            # 2) 曝光：落水区局部均值/标准差归一化，抵消整体明暗变化
            exposure = np.clip((g - mu) / sd * 48.0 + 128.0, 0.0, 255.0)
            # 3) 负片：局部曝光归一化后 1%-99% 拉伸并反相
            p1, p99 = (np.percentile(reg, [1.0, 99.0]) if reg.size
                       else (float(g.min()), float(g.max())))
            stretched = np.clip((g - p1) / max(1.0, p99 - p1) * 255.0,
                                0.0, 255.0)
            negative = 255.0 - stretched
            # 4) 颜色差：局部归一化的彩度(max-min)，对彩色浮漂敏感
            bch = bgr[:, :, 0].astype(np.float32)
            gch = bgr[:, :, 1].astype(np.float32)
            rch = bgr[:, :, 2].astype(np.float32)
            chroma = np.maximum(np.maximum(bch, gch), rch) - \
                np.minimum(np.minimum(bch, gch), rch)
            color_chroma = _norm_roi(chroma, roi_box)
            # 5) 局部对比度：高通（原图 - 高斯模糊），突出小浮漂的局部边缘，
            # 抑制大范围水面明暗变化
            hp = g - cv2.GaussianBlur(g, (0, 0), 3.0)
            local_contrast = _norm_roi(hp, roi_box)
            # 7) 黑白二值：落水前后各自 Otsu 黑白化再异或
            try:
                thr_b, _ = cv2.threshold(
                    reg.astype(np.uint8), 0, 255,
                    cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                bw_binary = (g >= float(thr_b)).astype(np.float32) * 255.0
            except Exception:
                bw_binary = bw
            return {'black_white': bw, 'exposure': exposure,
                    'negative': negative, 'color_chroma': color_chroma,
                    'local_contrast': local_contrast,
                    'bw_binary': bw_binary}

        roi_box = (x0, y0, x1, y1)
        ref_reps = _reps(ref, roi_box)
        frame_reps = [_reps(fr, roi_box) for fr in stack]
        best = None
        dbg_reps = {}
        for name in ('black_white', 'exposure', 'negative',
                     'color_chroma', 'local_contrast',
                     'stable_black_white', 'bw_binary'):
            if name == 'stable_black_white':
                # 6) 时间稳定性：每帧灰度差取 25% 分位，落水后持续存在的
                # 浮漂会保留，而间歇出现的水波/反光会被压低
                diffs = [cv2.GaussianBlur(
                    np.abs(fr_reps['black_white'] - ref_reps['black_white']),
                    (0, 0), 2.5) for fr_reps in frame_reps]
                med = np.percentile(np.stack(diffs, axis=0), 25, axis=0)
            else:
                diffs = [cv2.GaussianBlur(np.abs(fr_reps[name] - ref_reps[name]),
                                          (0, 0), 2.5) for fr_reps in frame_reps]
                med = np.median(np.stack(diffs, axis=0), axis=0)
            reg = med[y0:y1, x0:x1]
            if reg.size == 0:
                continue
            _, mx, _, loc = cv2.minMaxLoc(reg)
            cx, cy = x0 + loc[0], y0 + loc[1]
            vals = [float(d[max(0, cy - 6):cy + 7,
                             max(0, cx - 6):cx + 7].max()) for d in diffs]
            # Require the change to persist in most frames (waves/ripples move).
            hits = sum(1 for v in vals if v >= max(4.0, 0.40 * mx))
            base = float(np.median(reg))
            mad = float(np.median(np.abs(reg - base))) + 1.0
            prominence = (float(mx) - base) / mad
            # Response compactness: a real bobber is a small round blob, while
            # water-wave bands are long horizontal streaks.  Measure the aspect
            # ratio and fill of the half-height response around the peak.
            compact = 0.05
            try:
                xa = max(0, int(cx) - 48); xb = min(sw, int(cx) + 49)
                ya = max(0, int(cy) - 48); yb = min(sh, int(cy) + 49)
                sub = med[ya:yb, xa:xb]
                thr_c = base + 0.45 * (float(mx) - base)
                binm = (sub >= thr_c).astype(np.uint8)
                nc, lb_, st_, _ce = cv2.connectedComponentsWithStats(binm, 8)
                lc = int(lb_[int(cy) - ya, int(cx) - xa]) if binm.size else 0
                if lc > 0:
                    wc = float(st_[lc, cv2.CC_STAT_WIDTH])
                    hc = float(st_[lc, cv2.CC_STAT_HEIGHT])
                    ac = float(st_[lc, cv2.CC_STAT_AREA])
                    aspect = min(wc, hc) / max(1.0, max(wc, hc))
                    fill = ac / max(1.0, wc * hc)
                    compact = max(0.05, min(1.0, aspect * (0.5 + 0.5 * fill)))
            except Exception:
                compact = 0.05
            ok = not (hits < max(3, len(stack) - 2) or
                      mx < 6.0 or prominence < 2.5 or compact < 0.20)
            # Keep the visual check map for the live snapshot.
            mmax = float(med.max()) if med.size else 0.0
            if mmax > 1e-3:
                map_u8 = np.clip(med * (255.0 / mmax), 0, 255).astype(np.uint8)
            else:
                map_u8 = np.zeros(med.shape[:2], np.uint8)
            dbg_reps[name] = {
                'xy': [int(cx), int(cy)], 'peak': round(float(mx), 2),
                'prominence': round(float(prominence), 2),
                'compact': round(float(compact), 2),
                'hits': int(hits), 'ok': bool(ok), 'map': map_u8,
            }
            if not ok:
                continue
            # Use noise-normalized prominence * compactness (NOT raw peak,
            # which is incomparable across the three luminance transforms:
            # exposure/negative can amplify water waves by 2-3x).
            score = max(0.5, float(prominence)) * float(compact)
            if best is None or score > best[0]:
                best = (score, cx, cy, name, float(mx), prominence)
        # Multi-representation voting: peaks from different representations
        # that are close together belong to the same physical landing point.
        # Votes are weighted by confidence (prominence * compactness) so two
        # correlated noisy wave streaks cannot beat one clean compact bobber.
        # Each candidate cluster is additionally verified by directly comparing
        # the pre-cast and post-cast image patches at that exact position; this
        # local before/after change score carries a high weight.
        def _patch_fn(cx_, cy_):
            return self._patch_change_score(ref, stack, cx_, cy_, sw, sh)

        cluster = self._vote_diff_peaks(dbg_reps, sw, patch_fn=_patch_fn)
        self.last_diff_debug = {
            'roi': [round(float(v), 3) for v in self.roi],
            'frame_w': int(sw), 'frame_h': int(sh),
            'reps': dbg_reps,
            'chosen': ('+'.join(cluster['names']) if cluster else None),
            'cluster': cluster,
        }
        if cluster is None:
            self.last_diff_info = None
            return None
        cx, cy = cluster['xy']
        self.last_diff_info = {
            'method': 'vote_' + '+'.join(cluster['names']),
            'peak': round(float(cluster['peak']), 2),
            'prominence': round(float(cluster['prominence']), 2),
            'votes': int(cluster['votes']),
        }
        self.lock_method = 'diff_vote_' + '+'.join(cluster['names'])
        return float(cx), float(cy)

    def _patch_change_score(self, ref, stack, cx, cy, sw, sh):
        """Directly compare pre-cast vs post-cast patches at (cx, cy).

        Returns (score, info).  A real landing spot has a compact, temporally
        stable change centered at the candidate; a water-wave band has a large
        ring change / elongated shape and receives a much lower score.
        """
        if ref is None or not stack:
            return 0.0, {}
        try:
            R = max(16, int(round(0.024 * float(sw))))  # ~31 px at 1280
            xa = int(round(cx)) - R
            xb = int(round(cx)) + R + 1
            ya = int(round(cy)) - R
            yb = int(round(cy)) + R + 1
            xa = max(0, min(sw - 1, xa)); xb = max(1, min(sw, xb))
            ya = max(0, min(sh - 1, ya)); yb = max(1, min(sh, yb))
            if xb - xa < 12 or yb - ya < 12:
                return 0.0, {}
            if ref.shape[:2] != (sh, sw):
                ref = cv2.resize(ref, (sw, sh), interpolation=cv2.INTER_AREA)
            rg = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY).astype(np.float32)
            pr = rg[ya:yb, xa:xb]
            if pr.size < 25:
                return 0.0, {}
            mu = float(pr.mean()); sd = max(2.0, float(pr.std()))
            prn = (pr - mu) / sd * 48.0 + 128.0
            lx = float(cx - xa); ly = float(cy - ya)
            yy, xx = np.mgrid[0:pr.shape[0], 0:pr.shape[1]]
            dd = np.hypot(xx - lx, yy - ly)
            center = dd <= max(3.0, R * 0.42)
            ring = (dd >= R * 0.62) & (dd <= R * 0.98)
            if not center.any() or not ring.any():
                return 0.0, {}
            diffs = []
            for fr in stack:
                fg = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).astype(np.float32)
                pc = fg[ya:yb, xa:xb]
                mu2 = float(pc.mean()); sd2 = max(2.0, float(pc.std()))
                pcn = (pc - mu2) / sd2 * 48.0 + 128.0
                diffs.append(np.abs(pcn - prn))
            stk = np.stack(diffs, axis=0)
            med = np.median(stk, axis=0)
            cm = float(med[center].mean())
            rm = float(med[ring].mean())
            base = float(np.median(med))
            peak = float(med.max())
            _, _, _, loc = cv2.minMaxLoc(med)
            pkx, pky = int(loc[0]), int(loc[1])
            off = math.hypot(pkx - lx, pky - ly) / max(1.0, R)
            compact = 0.05
            try:
                thr = base + 0.45 * (peak - base)
                binm = (med >= thr).astype(np.uint8)
                nc, lb_, st_, _ = cv2.connectedComponentsWithStats(binm, 8)
                lc = int(lb_[pky, pkx])
                if lc > 0:
                    wc = float(st_[lc, cv2.CC_STAT_WIDTH])
                    hc = float(st_[lc, cv2.CC_STAT_HEIGHT])
                    ac = float(st_[lc, cv2.CC_STAT_AREA])
                    aspect = min(wc, hc) / max(1.0, max(wc, hc))
                    fill = ac / max(1.0, wc * hc)
                    compact = max(0.05, min(1.0, aspect * (0.5 + 0.5 * fill)))
            except Exception:
                compact = 0.05
            hits = 0
            for D in diffs:
                cmean = float(D[center].mean())
                rmean = float(D[ring].mean())
                if cmean >= max(4.0, 0.55 * cm) and cmean > rmean + 2.0:
                    hits += 1
            stability = hits / float(max(1, len(diffs)))
            contrast = max(0.0, cm - 0.75 * rm)
            center_factor = max(0.0, 1.0 - off / 0.9)
            score = contrast * compact * stability * center_factor
            # Build explicit before/after/diff patch images for the live
            # snapshot's high-score comparison panel.
            try:
                pre_bgr = ref[ya:yb, xa:xb].copy()
                post_stack = np.stack(
                    [fr[ya:yb, xa:xb] for fr in stack], axis=0)
                post_bgr = np.median(post_stack, axis=0).astype(np.uint8)
                dmax = max(1.0, float(med.max()))
                diff_u8 = np.clip(med * (255.0 / dmax), 0, 255).astype(np.uint8)
            except Exception:
                pre_bgr = post_bgr = diff_u8 = None
            info = {
                'score': round(float(score), 2),
                'center': round(cm, 2), 'ring': round(rm, 2),
                'peak': round(peak, 2), 'offset': round(off, 2),
                'compact': round(compact, 2),
                'stability': round(stability, 2),
                'main_xy': [int(xa + pkx), int(ya + pky)],
                'xy': [int(round(cx)), int(round(cy))],
                'main_local': [pkx, pky],
                'radius': int(R),
            }
            if pre_bgr is not None:
                info['pre'] = pre_bgr
                info['post'] = post_bgr
                info['diff'] = diff_u8
            return float(score), info
        except Exception:
            return 0.0, {}

    @staticmethod
    def _vote_diff_peaks(reps, sw, patch_fn=None):
        """Cluster peaks of different representations; patch comparison is a
        high-weight verification score for each candidate cluster."""
        pts = []
        for name in ('black_white', 'exposure', 'negative',
                     'color_chroma', 'local_contrast', 'stable_black_white'):
            info = reps.get(name)
            if not info or not info.get('ok'):
                continue
            xy = info.get('xy') or [0, 0]
            prom = max(0.0, float(info.get('prominence', 0.0)))
            comp = max(0.05, float(info.get('compact', 0.5)))
            q = max(0.5, prom) * comp
            pts.append({'name': name, 'x': float(xy[0]), 'y': float(xy[1]),
                        'q': q, 'peak': float(info.get('peak', 0.0)),
                        'prominence': prom, 'compact': comp})
        if not pts:
            return None
        dist_thr = max(20.0, 0.026 * float(sw))  # ~33 px at 1280
        pts.sort(key=lambda p: p['q'], reverse=True)
        clusters = []
        for p in pts:
            best_c = None
            best_d = None
            for cl in clusters:
                # distance to current weighted centroid
                d = ((p['x'] - cl['sx'] / cl['sq']) ** 2 +
                     (p['y'] - cl['sy'] / cl['sq']) ** 2) ** 0.5
                if d <= dist_thr and (best_d is None or d < best_d):
                    best_d = d
                    best_c = cl
            if best_c is None:
                clusters.append({
                    'names': [p['name']], 'sx': p['x'] * p['q'],
                    'sy': p['y'] * p['q'], 'sq': p['q'],
                    'peak_sum': p['peak'], 'prom_sum': p['prominence'],
                })
            else:
                best_c['names'].append(p['name'])
                best_c['sx'] += p['x'] * p['q']
                best_c['sy'] += p['y'] * p['q']
                best_c['sq'] += p['q']
                best_c['peak_sum'] += p['peak']
                best_c['prom_sum'] += p['prominence']
        # High-weight local patch verification: compare the pre-cast and
        # post-cast images at each candidate position.
        for cl in clusters:
            cl['cx'] = cl['sx'] / cl['sq']
            cl['cy'] = cl['sy'] / cl['sq']
            cl['patch'] = 0.0
            cl['patch_info'] = {}
            if patch_fn is not None:
                try:
                    ps, pinfo = patch_fn(cl['cx'], cl['cy'])
                    cl['patch'] = float(ps)
                    cl['patch_info'] = pinfo or {}
                except Exception:
                    cl['patch'] = 0.0
                    cl['patch_info'] = {}
            cl['total'] = cl['sq'] + 6.0 * cl['patch']
        clusters.sort(key=lambda c: c['total'], reverse=True)
        top = clusters[0]
        multi = [c for c in clusters if len(c['names']) >= 2]
        chosen = None
        if len(top['names']) >= 2:
            chosen = top
        else:
            second = clusters[1] if len(clusters) > 1 else None
            second_total = second['total'] if second else 0.0
            # Usually require >=2 agreeing representations.  Exception: a
            # single representation can win only if it is decisively stronger
            # (>=1.5x) than the runner-up AND has meaningful absolute quality;
            # this prevents noisy exposure/negative wave bands from outvoting
            # one clean compact black/white bobber.
            if top['total'] >= max(4.0, 1.5 * second_total):
                chosen = top
            elif multi:
                chosen = max(multi, key=lambda c: (len(c['names']), c['total']))
            elif top['total'] >= 4.0:
                chosen = top
        if chosen is None:
            return None
        n = len(chosen['names'])
        return {
            'xy': [chosen['cx'], chosen['cy']],
            'names': chosen['names'], 'votes': n,
            'peak': chosen['peak_sum'] / n,
            'prominence': chosen['prom_sum'] / n,
            'score': chosen['sq'],
            'total_score': chosen['total'],
            'patch': chosen['patch'],
            'patch_info': chosen['patch_info'],
            'single_strong': bool(n == 1),
        }

    def _stable_spot_lock(self, stack, ds):
        """Locate the bobber directly from the stable in-water frames after
        E) 开始卷线 appears (no dependence on pre-cast pose/lighting).

        The bobber is a compact local contrast/colour anomaly that stays at
        one spot; water waves are suppressed by the temporal median and by
        down-weighting pixels with high frame-to-frame variance.
        """
        if not stack:
            return None
        sh, sw = stack[0].shape[:2]
        x0n, y0n, x1n, y1n = self.roi
        x0, x1 = max(0, int(x0n * sw)), min(sw, int(x1n * sw))
        y0, y1 = max(0, int(y0n * sh)), min(sh, int(y1n * sh))
        if x1 - x0 < 16 or y1 - y0 < 16:
            return None
        grays = []
        chromas = []
        for fr in stack:
            g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).astype(np.float32)
            grays.append(g)
            mx = fr.max(axis=2).astype(np.float32)
            mn = fr.min(axis=2).astype(np.float32)
            chromas.append(mx - mn)
        gmed = np.median(np.stack(grays, axis=0), axis=0)
        cmed = np.median(np.stack(chromas, axis=0), axis=0)
        tstd = np.std(np.stack(grays, axis=0), axis=0)
        bg = cv2.GaussianBlur(gmed, (0, 0), 9.0)
        lc = np.abs(gmed - bg)
        cbg = cv2.GaussianBlur(cmed, (0, 0), 9.0)
        cc = np.abs(cmed - cbg)
        wstab = 1.0 / (1.0 + (tstd / 7.0) ** 2)
        smap = (0.75 * lc + 0.55 * cc) * wstab
        # Pre/post-fishing black-white landing difference: binarize the
        # pre-cast water reference and the post-cast stable frame with the
        # same Otsu threshold, then XOR.  A newly landed bobber is a compact
        # black/white change; static scenery cancels and moving waves are
        # suppressed by the temporal stability weight.
        if getattr(self, 'water_ref', None) is not None:
            try:
                refs = self.water_ref
                if refs.shape[:2] != (sh, sw):
                    refs = cv2.resize(refs, (sw, sh),
                                      interpolation=cv2.INTER_AREA)
                refg = cv2.cvtColor(refs, cv2.COLOR_BGR2GRAY)
                ref_roi = refg[y0:y1, x0:x1]
                if ref_roi.size >= 20:
                    thr_bw, _ = cv2.threshold(
                        ref_roi, 0, 1,
                        cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                    ref_bw = (refg >= thr_bw).astype(np.float32)
                    cur_bw = (gmed >= thr_bw).astype(np.float32)
                    xor_bw = np.abs(cur_bw - ref_bw) * 255.0
                    xor_bw = cv2.GaussianBlur(xor_bw, (0, 0), 2.5)
                    smap = smap + 0.08 * xor_bw * wstab
            except Exception:
                pass
        reg0 = smap[y0:y1, x0:x1]
        if reg0.size < 20:
            return None
        base0 = float(np.median(reg0))
        _, mx_raw, _, raw_loc = cv2.minMaxLoc(reg0)
        raw_prom = (float(mx_raw) - base0) / (
            float(np.median(np.abs(reg0 - base0))) + 1.0)
        raw_px = x0 + raw_loc[0]
        raw_py = y0 + raw_loc[1]
        # Successful fishing position memory: same view / same fishing UI.
        # It assists ambiguous frames, but must NEVER override a confident
        # current peak elsewhere (that made a correctly aimed cast jump to an
        # old wrong remembered position).
        mem_used = False
        mem_info = None
        mem = getattr(self, 'success_memory', None)
        view_now = (getattr(self, 'active_view', None) or
                    (self.appearance or {}).get('view') or
                    getattr(self, '_stable_view', None) or 'normal')
        if mem is not None and mem.get('view') == view_now:
            sx = float(mem.get('xn', 0.0)) * sw
            sy = float(mem.get('yn', 0.0)) * sh
            if (x0 - 24 <= sx <= x1 + 24 and y0 - 24 <= sy <= y1 + 24):
                raw_confident = (float(mx_raw) >= 8.0 and raw_prom >= 2.5)
                raw_far = math.hypot(raw_px - sx, raw_py - sy) > 45.0
                if not (raw_confident and raw_far):
                    amp = (max(30.0, 2.5 * max(float(mx_raw), 8.0))
                           if not raw_confident else
                           max(18.0, 1.2 * float(mx_raw)))
                    sigma = 22.0
                    yy_, xx_ = np.ogrid[y0:y1, x0:x1]
                    bonus = amp * np.exp(
                        -(((xx_ - sx) ** 2 + (yy_ - sy) ** 2) /
                          (2.0 * sigma * sigma)))
                    smap[y0:y1, x0:x1] = smap[y0:y1, x0:x1] + bonus
                    mem_used = True
                    mem_info = (sx, sy, amp)
                else:
                    # keep the confident real peak; record that memory was
                    # intentionally ignored for transparency/debug
                    self._mem_ignored_for_current_peak = True
        reg = smap[y0:y1, x0:x1]
        base = float(np.median(reg))
        _, mxv, _, loc = cv2.minMaxLoc(reg)
        prom = (float(mxv) - base) / (float(np.median(np.abs(reg - base))) + 1.0)
        if mxv < 7.0 or (prom < 2.5 and not mem_used):
            return None
        cx = x0 + loc[0]; cy = y0 + loc[1]
        # shape compactness of the local contrast blob
        compact = 0.05
        try:
            xa = max(0, int(cx) - 20); xb = min(sw, int(cx) + 21)
            ya = max(0, int(cy) - 20); yb = min(sh, int(cy) + 21)
            sub = smap[ya:yb, xa:xb]
            thr = base + 0.45 * (float(mxv) - base)
            binm = (sub >= thr).astype(np.uint8)
            nc, lb_, st_, _ = cv2.connectedComponentsWithStats(binm, 8)
            lc_id = int(lb_[int(cy) - ya, int(cx) - xa]) if binm.size else 0
            if lc_id > 0:
                wc = float(st_[lc_id, cv2.CC_STAT_WIDTH])
                hc = float(st_[lc_id, cv2.CC_STAT_HEIGHT])
                ac = float(st_[lc_id, cv2.CC_STAT_AREA])
                aspect = min(wc, hc) / max(1.0, max(wc, hc))
                fill = ac / max(1.0, wc * hc)
                compact = max(0.05, min(1.0, aspect * (0.5 + 0.5 * fill)))
        except Exception:
            compact = 0.05
        if compact < 0.22:
            return None
        # temporal stability around the candidate center
        yy, xx = np.ogrid[:sh, :sw]
        d2 = (xx - cx) ** 2 + (yy - cy) ** 2
        disk = d2 <= 7 * 7
        ring = (d2 >= 13 * 13) & (d2 <= 24 * 24)
        if not disk.any() or not ring.any():
            return None
        cmean = float(smap[disk].mean())
        rmean = float(smap[ring].mean())
        if cmean < 0.8 * rmean + 1.5:
            # fall back to comparing temporal stability: stationary spot wins
            if float(tstd[disk].mean()) > float(tstd[ring].mean()) * 0.85:
                return None
        score = max(0.0, cmean - 0.6 * rmean) * compact
        self.stable_spot_info = {
            'x': float(cx), 'y': float(cy),
            'score': round(float(score), 2),
            'peak': round(float(mxv), 2),
            'prominence': round(float(prom), 2),
            'compact': round(float(compact), 2),
            'center': round(cmean, 2), 'ring': round(rmean, 2),
        }
        if mem_used and mem_info is not None:
            self.stable_spot_info['success_memory'] = True
            self.stable_spot_info['memory_dist'] = round(
                float(math.hypot(cx - mem_info[0], cy - mem_info[1])), 1)
            self.stable_spot_info['memory_bonus'] = round(float(mem_info[2]), 1)
        try:
            ps, pinfo = self._patch_change_score(
                self.water_ref, stack, cx, cy, sw, sh)
            self.stable_spot_info['patch'] = round(float(ps), 2)
            self.stable_spot_info['patch_info'] = pinfo
        except Exception:
            self.stable_spot_info['patch'] = 0.0
            self.stable_spot_info['patch_info'] = {}
        self.lock_method = 'stable_spot'
        return float(cx), float(cy)

    def _template_lock(self, stack, ds):
        """Try locating the bobber by appearance templates across the stack.

        Used for bright golden water where the bobber touches the shore/wave
        edges and blob segmentation merges it into a huge component.  Requires
        stable position and score across >=4 of 6 frames.
        """
        if not self.bobber_templates or not stack:
            return None
        sh, sw = stack[0].shape[:2]
        if self.roi[2] <= 0.62:
            cx0n, cx1n, cy0n, cy1n = 0.34, 0.58, 0.60, 0.88
        else:
            cx0n, cx1n, cy0n, cy1n = 0.55, 0.72, 0.64, 0.88
        cx0, cx1 = int(cx0n * sw), int(cx1n * sw)
        cy0, cy1 = int(cy0n * sh), int(cy1n * sh)
        th, tw = self.bobber_templates[0].shape[:2]
        x0 = max(0, cx0 - tw // 2); x1 = min(sw, cx1 + tw // 2)
        y0 = max(0, cy0 - th // 2); y1 = min(sh, cy1 + th // 2)
        hits = []
        for fr in stack:
            gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
            reg = gray[y0:y1, x0:x1]
            if reg.shape[0] < th or reg.shape[1] < tw:
                continue
            best_sc = -1.0; best_xy = None
            for tpl in self.bobber_templates:
                t_h, t_w = tpl.shape[:2]
                if t_h > reg.shape[0] or t_w > reg.shape[1]:
                    continue
                res = cv2.matchTemplate(reg, tpl, cv2.TM_CCOEFF_NORMED)
                _, mx, _, loc = cv2.minMaxLoc(res)
                cx = x0 + loc[0] + t_w / 2.0
                cy = y0 + loc[1] + t_h / 2.0
                if not (cx0 <= cx <= cx1 and cy0 <= cy <= cy1):
                    continue
                if mx > best_sc:
                    best_sc = float(mx); best_xy = (cx, cy)
            if best_xy is not None:
                hits.append((best_sc, best_xy[0], best_xy[1]))
        if len(hits) < max(3, len(stack) - 2):
            return None
        scores = [h[0] for h in hits]
        xs = [h[1] for h in hits]
        ys = [h[2] for h in hits]
        mean_sc = float(np.mean(scores))
        medx = float(np.median(xs)); medy = float(np.median(ys))
        max_dev = max(max(abs(x - medx), abs(y - medy)) for x, y in zip(xs, ys))
        good = sum(1 for s in scores if s >= 0.45)
        # Templates are full-screen-scale bobber patches from the bright-water
        # environment, where they match at 0.65~1.0.  Requiring >= 0.55 keeps
        # them from latching onto the fishing line / generic water in other
        # environments.
        if mean_sc < 0.55 or max_dev > 12.0 or good < max(3, len(stack) - 2):
            return None
        return medx, medy

    def update(self, frame, now):
        """Feed a frame while in BOBBERING state. Returns a status dict."""
        if self.triggered:
            return {'state': 'triggered', 'bite': False, 'count': self.last_count}
        h, w = frame.shape[:2]
        ds = min(1.0, self.search_width / float(w))
        small = frame if ds == 1.0 else cv2.resize(frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
        self._last_small_shape = (int(small.shape[0]), int(small.shape[1]))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        raw_view_now = self._classify_waiting_view(small)
        cur_view_now = self._stabilize_view(raw_view_now, now)

        # Hard invariant: a locked point must lie inside the current view ROI.
        # If a view switch (or any path) left a stale lock outside the ROI,
        # drop it immediately and re-acquire inside the new ROI.
        if self.locked is not None:
            _bx0, _by0, _bx1, _by1 = self.roi
            _sh, _sw = gray.shape[:2]
            _lx, _ly = self.locked
            if not (_bx0 * _sw - 18 <= _lx <= _bx1 * _sw + 18 and
                    _by0 * _sh - 18 <= _ly <= _by1 * _sh + 18):
                self._drop_lock_for_reacquire(small, now)
                return {'state': 'searching', 'bite': False, 'count': 0,
                        'locked': None, 'hits': 1,
                        'view_switch': cur_view_now}

        if self.locked is None:
            # --- lock acquisition: temporal voting over a few frames ---
            # Analyze each frame separately, vote for recurring positions, and
            # combine with adaptive-chroma candidate scores.  Water ripples move
            # (no stable cluster); the bobber stays at one spot and ranks high in
            # every frame, so it wins the vote even in dusk/fog scenes.  A pure
            # median image can blur a bobbing bobber while leaving static rocks.
            if self.search_start_time == 0.0:
                self.search_start_time = now
            # Keep the view ROI synchronized with the current camera view while
            # acquiring/re-acquiring (e.g. player switched view just before cast).
            try:
                app_view = (self.appearance or {}).get('view')
                roi_view = None
                for _vv, _rr in self.VIEW_ZONES.items():
                    if all(abs(_rr[i] - self.roi[i]) < 0.01 for i in range(4)):
                        roi_view = _vv
                        break
                known_view = (getattr(self, 'active_view', None) or
                              app_view or roi_view or 'normal')
                if cur_view_now != known_view:
                    lastv = getattr(self, '_view_switch_last', None)
                    if (lastv is not None and lastv[0] == cur_view_now and
                            now - lastv[1] <= 0.8):
                        vstreak = lastv[2] + 1
                    else:
                        vstreak = 1
                    self._view_switch_last = (cur_view_now, now, vstreak)
                    if vstreak >= 2:
                        self.active_view = cur_view_now
                        self.roi = self.VIEW_ZONES[cur_view_now]
                        if self.appearance is not None:
                            self.appearance['view'] = cur_view_now
                            self.appearance['landing_roi'] = self.roi
                        # Camera changed after pre-cast reference -> invalidate it.
                        self.water_ref = None
                        self.precast_stack = []
                        self.stack = []
                        self.search_start_time = now
                        self.last_diff_debug = None
                        self.last_diff_info = None
                        self._lock_need_frames = min(3, self.search_buf)
                        self._view_switch_last = None
                        self._view_switch_stack = []
                else:
                    self._view_switch_last = None
                    if getattr(self, 'active_view', None) is None:
                        self.active_view = cur_view_now
            except Exception:
                pass
            self.roi_expand_stage = 0
            # Wait for the bobber to actually land: the game shows the reeling
            # prompt before the line/bobber finishes flying, and cast-animation
            # frames otherwise produce a strong false change peak in the ROI.
            if (self.lock_settle > 0.0 and
                    now - self.search_start_time < self.lock_settle):
                self.stack = []
                self.last_diff_debug = None
                self.last_diff_info = None
                return {'state': 'searching', 'bite': False, 'count': 0,
                        'locked': None, 'hits': 0, 'settling': True}
            self.stack.append(small.copy())
            if len(self.stack) > self.search_buf:
                self.stack.pop(0)
            need_buf = max(2, int(getattr(self, '_lock_need_frames',
                                          self.search_buf)))
            if len(self.stack) >= need_buf:
                # Dedicated landing-location model: scan the active ROI for
                # the bait's landing patch and require 2 stable hits.
                lm_cand = None
                try:
                    lm_cand = self._landing_model_probe(small, now)
                except Exception:
                    lm_cand = None
                lm_xy = ((lm_cand['x'], lm_cand['y'])
                         if (lm_cand is not None and
                             (lm_cand.get('hits', 0) >= 2 or
                              lm_cand.get('score', 0.0) >= 0.94))
                         else None)
                # First: locate the stable in-water bobber directly from the
                # frames recorded right after E) 开始卷线 appears.
                self.stable_spot_info = None
                tlock = self._stable_spot_lock(self.stack, ds)
                if tlock is not None:
                    # Also fill the diff debug panels for the snapshot without
                    # overriding the stable-spot lock result.
                    self.lock_method = 'stable_spot'
                    try:
                        self._diff_lock(self.stack, ds)
                    except Exception:
                        pass
                    # Merge the E-prompt stable-spot location with the nearest
                    # diff-vote cluster (if close), then re-run the high-score
                    # before/after patch comparison at the combined position.
                    try:
                        cl_ = (self.last_diff_debug or {}).get('cluster')
                        ssp_ = self.stable_spot_info
                        if cl_ and cl_.get('xy') is not None and ssp_:
                            sx_ = float(tlock[0]); sy_ = float(tlock[1])
                            cx_ = float(cl_['xy'][0]); cy_ = float(cl_['xy'][1])
                            sh_, sw_ = self.stack[0].shape[:2]
                            dist_ = math.hypot(sx_ - cx_, sy_ - cy_)
                            if dist_ <= max(35.0, 0.040 * float(sw_)):
                                fx_ = 0.5 * (sx_ + cx_)
                                fy_ = 0.5 * (sy_ + cy_)
                                ps_, pinfo_ = self._patch_change_score(
                                    self.water_ref, self.stack, fx_, fy_,
                                    sw_, sh_)
                                sp_ = dict(ssp_)
                                sp_['x'] = float(fx_); sp_['y'] = float(fy_)
                                sp_['combined'] = True
                                sp_['combined_from'] = {
                                    'stable_spot': [sx_, sy_],
                                    'nearest_diff_cluster': [cx_, cy_],
                                    'distance': round(float(dist_), 2),
                                }
                                sp_['patch'] = round(float(ps_), 2)
                                sp_['patch_info'] = pinfo_
                                self.stable_spot_info = sp_
                                tlock = (fx_, fy_)
                                self.last_diff_debug['stable_spot'] = dict(sp_)
                                self.last_diff_debug['chosen'] = \
                                    'stable_spot+closest_vote'
                                self.lock_method = 'stable_spot+closest_vote'
                    except Exception:
                        pass
                else:
                    tlock = self._template_lock(self.stack, ds)
                    if tlock is None:
                        tlock = self._bright_lock(self.stack)
                    if tlock is None:
                        tlock = self._diff_lock(self.stack, ds)
                if lm_xy is not None:
                    # The landing model scans the whole active ROI and needs
                    # either 2 stable hits or one very high-confidence hit;
                    # it takes precedence over the hand detector.
                    tlock = lm_xy
                    self.lock_method = 'landing_model'
                if tlock is not None:
                    x, y = tlock
                    # Reject candidates outside the active view ROI.
                    _rx0, _ry0, _rx1, _ry1 = self.roi
                    _sh, _sw = gray.shape[:2]
                    if not (_rx0 * _sw - 14 <= x <= _rx1 * _sw + 14 and
                            _ry0 * _sh - 14 <= y <= _ry1 * _sh + 14):
                        tlock = None
                        self.lock_method = ''
                        self.stable_spot_info = None
                if tlock is not None:
                    x, y = tlock
                    self.locked = (float(x), float(y))
                    self.lock_scale = ds
                    if (self.stable_spot_info is None and
                            lm_cand is not None):
                        self.stable_spot_info = {
                            'x': float(x), 'y': float(y), 'model': True,
                            'model_score': float(lm_cand.get('score', 0.0)),
                            'patch': 0.0, 'patch_info': {}}
                    if str(self.lock_method).startswith('landing_model'):
                        self._landing_last = None
                        self._landing_hits = 0
                    # Never infer the camera view from overlapping ROI
                    # coordinates; trust the stabilized view classifier.
                    if cur_view_now in self.VIEW_ZONES:
                        self.active_view = cur_view_now
                    elif getattr(self, 'active_view', None) not in self.VIEW_ZONES:
                        self.active_view = (
                            (self.appearance or {}).get('view') or
                            getattr(self, '_stable_view', None) or 'normal')
                    R = 40
                    self.template_R = R
                    g_last = cv2.cvtColor(self.stack[-1], cv2.COLOR_BGR2GRAY)
                    xi, yi = int(round(x)), int(round(y))
                    tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
                    pad_l = max(0, -tx0); pad_t = max(0, -ty0)
                    pad_r = max(0, tx1 - g_last.shape[1]); pad_b = max(0, ty1 - g_last.shape[0])
                    tpl = g_last[max(0, ty0):min(g_last.shape[0], ty1),
                                 max(0, tx0):min(g_last.shape[1], tx1)]
                    if pad_l or pad_t or pad_r or pad_b:
                        tpl = cv2.copyMakeBorder(tpl, pad_t, pad_b, pad_l, pad_r,
                                                 cv2.BORDER_REPLICATE)
                    self.template = tpl.copy()
                    self.baseline = None
                    self.baseline_corr = None
                    self.miss_frames = 0
                    self.seen_frames = 0
                    self.miss_counts = []
                    self.lock_time = now
                    self.stack = []
                    if self.stable_spot_info:
                        try:
                            if self.last_diff_debug is not None:
                                self.last_diff_debug['stable_spot'] = dict(self.stable_spot_info)
                                self.last_diff_debug['chosen'] = 'stable_spot'
                        except Exception:
                            pass
                    return {'state': 'searching', 'bite': False, 'count': 0,
                            'locked': None, 'hits': self.search_buf, 'tmpl_lock': True,
                            'lock_method': self.lock_method,
                            'stable_spot': self.stable_spot_info}
                clusters = []
                for frm in self.stack:
                    cands, ds2, g2, raw2 = self._analyze(frm)
                    for rank, (area, x, y, sc) in enumerate(cands[:3]):
                        rw = 1.0 if rank == 0 else (0.72 if rank == 1 else 0.48)
                        weight = sc * rw
                        found = None
                        for cl in clusters:
                            cx = cl['x'] / cl['w']; cy = cl['y'] / cl['w']
                            if abs(cx - x) <= 24 and abs(cy - y) <= 24:
                                found = cl; break
                        if found is None:
                            clusters.append({'x': x * weight, 'y': y * weight,
                                             'w': weight, 'votes': 1,
                                             'area': area, 'best_sc': sc})
                        else:
                            found['x'] += x * weight; found['y'] += y * weight
                            found['w'] += weight; found['votes'] += 1
                            found['area'] = max(found['area'], area)
                            found['best_sc'] = max(found['best_sc'], sc)
                # Validate clusters by actual colorful-bobber pixels in the
                # latest frame.  Static rocks / median water patches have no
                # paint-colored pixels, so they are rejected even if they won
                # the position vote during a splash or a dark frame.
                last_small = self.stack[-1]
                lmax = last_small.max(axis=2); lmin = last_small.min(axis=2)
                lchroma = lmax.astype(np.int16) - lmin.astype(np.int16)
                lh, lw = lchroma.shape
                lyy, lxx = np.ogrid[:lh, :lw]

                def spot_color(cx, cy):
                    rad = 30
                    d2 = (lxx - cx) ** 2 + (lyy - cy) ** 2
                    disk = d2 <= rad * rad
                    ring = (d2 >= (rad + 6) ** 2) & (d2 <= (rad + 28) ** 2)
                    if not ring.any():
                        return 0
                    bgc = float(np.median(lchroma[ring]))
                    thr = max(10.0, bgc + 15.0)
                    return int(np.count_nonzero(lchroma[disk] > thr))

                good = []
                for cl in clusters:
                    cx = cl['x'] / cl['w']; cy = cl['y'] / cl['w']
                    if cl['votes'] >= 2 and spot_color(cx, cy) >= 4:
                        good.append(cl)
                if not good:
                    for cl in clusters:
                        cx = cl['x'] / cl['w']; cy = cl['y'] / cl['w']
                        if spot_color(cx, cy) >= 4:
                            good.append(cl)
                if good:
                    cl = max(good, key=lambda c: c['w'] * c['best_sc'])
                    x = cl['x'] / cl['w']; y = cl['y'] / cl['w']
                    area = cl['area']
                    self.locked = (float(x), float(y))
                    self.lock_scale = ds
                    R = int(max(32, min(66, (area ** 0.5) * 1.5)))
                    self.template_R = R
                    xi, yi = int(round(x)), int(round(y))
                    # use the latest raw frame for a crisp template
                    g_last = cv2.cvtColor(self.stack[-1], cv2.COLOR_BGR2GRAY)
                    tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
                    pad_l = max(0, -tx0); pad_t = max(0, -ty0)
                    pad_r = max(0, tx1 - g_last.shape[1]); pad_b = max(0, ty1 - g_last.shape[0])
                    tpl = g_last[max(0, ty0):min(g_last.shape[0], ty1),
                                 max(0, tx0):min(g_last.shape[1], tx1)]
                    if pad_l or pad_t or pad_r or pad_b:
                        tpl = cv2.copyMakeBorder(tpl, pad_t, pad_b, pad_l, pad_r,
                                                 cv2.BORDER_REPLICATE)
                    self.template = tpl.copy()
                    self.baseline = None
                    self.baseline_corr = None
                    self.miss_frames = 0
                    self.seen_frames = 0
                    self.miss_counts = []
                    self.lock_time = now
                    self.stack = []
                    return {'state': 'searching', 'bite': False, 'count': 0,
                            'locked': None, 'hits': self.search_buf}
            return {'state': 'searching', 'bite': False, 'count': 0,
                    'locked': None, 'hits': len(self.stack)}

        # --- locked: normalized template correlation (lighting invariant) ---
        # While the bobber floats, correlation with the median template stays
        # very high (>0.9); when it is pulled under, correlation collapses
        # (~0.2-0.3).  TM_CCOEFF_NORMED is invariant to brightness/contrast
        # changes, so gradual light changes do not break detection.
        tpl = self.template
        th, tw = tpl.shape[:2]
        R = self.template_R
        bx, by = self.locked
        margin = 22
        x0 = max(0, int(bx) - R - margin); y0 = max(0, int(by) - R - margin)
        x1 = min(gray.shape[1], int(bx) + R + margin + 1)
        y1 = min(gray.shape[0], int(by) + R + margin + 1)
        reg = gray[y0:y1, x0:x1]
        corr = 0.0
        bestloc = None
        if reg.shape[0] >= th and reg.shape[1] >= tw:
            res = cv2.matchTemplate(reg, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            corr = float(mx)
            bestloc = (x0 + loc[0], y0 + loc[1])
        # Follow slow bobber drift on moving water.  The landing position is
        # correct, but bright-water currents can carry the bobber tens of pixels
        # away over 10-20s; keeping the center fixed then leaves the model
        # staring at empty water.  Only move when template correlation is
        # confident (floating bobber) and the shift is small; when the bobber is
        # pulled under, correlation collapses and the center stays put.
        if bestloc is not None and corr >= 0.55:
            ncx = bestloc[0] + tw / 2.0
            ncy = bestloc[1] + th / 2.0
            if getattr(self, '_smooth_pos', None) is None:
                self._smooth_pos = (float(bx), float(by))
                self._track_updates = 0
            sx, sy = self._smooth_pos
            dx = ncx - sx; dy = ncy - sy
            # Heavy low-pass: sustained current drift (several px/s) is followed,
            # while bobbing (±10px within a few frames) is averaged out.
            sx += max(-2.0, min(2.0, 0.06 * dx))
            sy += max(-2.0, min(2.0, 0.06 * dy))
            self._smooth_pos = (sx, sy)
            off = math.hypot(sx - bx, sy - by)
            # Dead zone: small offsets (normal bobbing/landing approximation) do
            # NOT move the locked center, so the model's floating baseline stays
            # valid.  Only a persistent drift >=14 px re-anchors the center; then
            # the baseline is re-learned at the new position.
            if off >= 14.0 and corr >= 0.62:
                self.locked = (float(sx), float(sy))
                self._smooth_pos = (float(sx), float(sy))
                self._track_updates = getattr(self, '_track_updates', 0) + 1
                self.baseline = None
                self.baseline_corr = None
                self.miss_frames = 0
                self.seen_frames = 0
                self.miss_counts = []
                self.baseline_water_diff = None
                self.locked_water_diff = None
                self.model_base = None
                self.model_base_samples = []
                self.patch_history = []
                self.model_blocks = []
                self._highlight_block_idx = None
                self.prob_history = []
                self.model_hit_streak = 0
                self.disappear_frames = 0
                self.disappear_since = 0.0
                bx, by = self.locked
            elif off <= 3.0 and corr >= 0.82:
                # Refresh the template only when re-anchored/settled on the bobber.
                self._track_updates = getattr(self, '_track_updates', 0) + 1
                if self._track_updates % 40 == 0:
                    xi, yi = int(round(bx)), int(round(by))
                    tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
                    pl = max(0, -tx0); pt = max(0, -ty0)
                    pr = max(0, tx1 - gray.shape[1]); pb = max(0, ty1 - gray.shape[0])
                    cur_tpl = gray[max(0, ty0):min(gray.shape[0], ty1),
                                   max(0, tx0):min(gray.shape[1], tx1)]
                    if pl or pt or pr or pb:
                        cur_tpl = cv2.copyMakeBorder(cur_tpl, pt, pb, pl, pr,
                                                     cv2.BORDER_REPLICATE)
                    if cur_tpl.shape == tpl.shape:
                        self.template = cv2.addWeighted(tpl, 0.93, cur_tpl, 0.07, 0)
        # --- Camera-view switch re-anchor (character-layout classifier) ---
        # Pressing V during BOBBERING changes which of the three fixed views is
        # active; classify the camera layout, then locate the bobber in that
        # view's landing zone with the low-saturation water detector.
        active_view = getattr(self, 'active_view', None)
        if active_view not in self.VIEW_ZONES:
            active_view = cur_view_now if cur_view_now in self.VIEW_ZONES else 'normal'
            self.active_view = active_view
            if getattr(self, 'auto_roi', True):
                self.roi = self.VIEW_ZONES[active_view]
        cur_view = cur_view_now
        if cur_view != active_view:
            lastv = getattr(self, '_view_switch_last', None)
            if lastv is not None and lastv[0] == cur_view and now - lastv[1] <= 0.8:
                vstreak = lastv[2] + 1
            else:
                vstreak = 1
            self._view_switch_last = (cur_view, now, vstreak)
            self._view_switch_stack.append(small.copy())
            if len(self._view_switch_stack) > 3:
                self._view_switch_stack = self._view_switch_stack[-3:]
            if vstreak >= 2:
                # View switched during BOBBERING: switch ROI immediately and
                # re-lock the bobber in the new view's landing zone.  The old
                # lock is NEVER kept outside the new ROI.
                new_roi = self.VIEW_ZONES[cur_view]
                self.active_view = cur_view
                self.roi = new_roi
                if self.appearance is not None:
                    self.appearance['view'] = cur_view
                    self.appearance['landing_roi'] = new_roi
                self.water_ref = None
                self.precast_stack = []
                self.last_diff_info = None
                self.last_diff_debug = None
                self.stable_spot_info = None
                self._smooth_pos = None
                self._bright_last = None
                self._water_last = None
                self._view_switch_last = None
                stack_use = list(self._view_switch_stack) or [small.copy()]
                # Try direct stable-spot detection in the new view first.
                try:
                    self.lock_method = ''
                    tlock = self._stable_spot_lock(stack_use, ds)
                except Exception:
                    tlock = None
                cand_xy = None
                cand_method = ''
                if tlock is not None:
                    cand_xy = tlock
                    cand_method = 'stable_spot'
                if cand_xy is None:
                    try:
                        wc = self._water_bobber(small, new_roi)
                    except Exception:
                        wc = []
                    if wc and wc[0][0] >= 45.0:
                        cand_xy = (wc[0][1], wc[0][2])
                        cand_method = 'water_view_relock'
                if cand_xy is None:
                    try:
                        bc = self._bright_bobber(small)
                    except Exception:
                        bc = []
                    if bc and bc[0][0] >= 95.0:
                        cand_xy = (bc[0][1], bc[0][2])
                        cand_method = 'bright_view_relock'
                self._view_switch_stack = []
                if cand_xy is not None:
                    self._reanchor(cand_xy[0], cand_xy[1], cur_view,
                                   gray, ds)
                    self._lock_need_frames = self.search_buf
                    self.lock_method = cand_method
                    if cand_method.startswith('water') or \
                            cand_method.startswith('bright'):
                        # _reanchor reset lock_method info; keep label
                        self.lock_method = cand_method
                    lx_, ly_ = self.locked
                    return {'state': 'locked', 'bite': False, 'count': 0,
                            'baseline': None, 'miss_frames': 0, 'corr': 0.0,
                            'water_diff': None, 'water_corr': None,
                            'color_diff': None, 'prob': None,
                            'model_hit': False, 'hold': 0.0,
                            'tex_avg': None, 'wd_ratio': None,
                            'peak_ratio': None,
                            'x': lx_ / self.lock_scale,
                            'y': ly_ / self.lock_scale,
                            'view_relocked': cur_view,
                            'lock_method': self.lock_method}
                # No candidate yet: drop old lock and re-acquire in new ROI.
                self.locked = None
                self.stack = [small.copy()]
                self.search_start_time = now
                self._lock_need_frames = min(3, self.search_buf)
                self.lock_method = ''
                return {'state': 'searching', 'bite': False, 'count': 0,
                        'locked': None, 'hits': 1, 'view_switch': cur_view}
        else:
            self._view_switch_last = None
            self._view_switch_stack = []
        # Same-view dark-red-water drift tracking (reverse/facing views).
        if active_view in ('reverse', 'facing'):
            wcand2 = self._water_bobber(small, self.roi)
            if wcand2 and wcand2[0][0] >= 85.0:
                _ws, _wx, _wy = wcand2[0]
                lastw = getattr(self, '_water_last', None)
                if (lastw is not None and now - lastw[2] <= 0.6 and
                        math.hypot(_wx - lastw[0], _wy - lastw[1]) <= 22.0):
                    wstreak = min(6, lastw[3] + 1)
                else:
                    wstreak = 1
                self._water_last = (_wx, _wy, now, wstreak)
                if wstreak >= 3 and 12.0 <= math.hypot(_wx - bx, _wy - by) <= 140.0:
                    self._reanchor(_wx, _wy, active_view, gray, ds)
                    bx, by = self.locked
            else:
                self._water_last = None
        # --- Bright-water bobber drift re-anchor ---
        # On sunny orange water the multicolour bobber detector is far more
        # reliable than grey template correlation (the template is mostly
        # water).  If the bobber drifts >=12 px away from the locked center for
        # 2 consecutive frames, follow it and re-learn the floating baseline at
        # the new position.  Small positions differences/bobbing are ignored.
        if self.roi[2] > 0.62:
            bb = self._bright_bobber(small)
            if bb and bb[0][0] >= 110.0:
                csc, ccx, ccy = bb[0][0], bb[0][1], bb[0][2]
                last = getattr(self, '_bright_last', None)
                if (last is not None and now - last[2] <= 0.6 and
                        math.hypot(ccx - last[0], ccy - last[1]) <= 20.0):
                    streak = min(6, last[3] + 1)
                else:
                    streak = 1
                self._bright_last = (ccx, ccy, now, streak)
                dist_b = math.hypot(ccx - bx, ccy - by)
                if streak >= 3 and 12.0 <= dist_b <= 120.0:
                    self.locked = (float(ccx), float(ccy))
                    self._smooth_pos = None
                    self._bright_last = None
                    # refresh local template around the new bobber position
                    xi, yi = int(round(ccx)), int(round(ccy))
                    tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
                    pl = max(0, -tx0); pt = max(0, -ty0)
                    pr = max(0, tx1 - gray.shape[1]); pb = max(0, ty1 - gray.shape[0])
                    cur_tpl = gray[max(0, ty0):min(gray.shape[0], ty1),
                                   max(0, tx0):min(gray.shape[1], tx1)]
                    if pl or pt or pr or pb:
                        cur_tpl = cv2.copyMakeBorder(cur_tpl, pt, pb, pl, pr,
                                                     cv2.BORDER_REPLICATE)
                    if cur_tpl.shape == self.template.shape:
                        self.template = cur_tpl.copy()
                    self.baseline = None
                    self.baseline_corr = None
                    self.miss_frames = 0
                    self.seen_frames = 0
                    self.miss_counts = []
                    self.baseline_water_diff = None
                    self.locked_water_diff = None
                    self.model_base = None
                    self.model_base_samples = []
                    self.patch_history = []
                    self.model_blocks = []
                    self._highlight_block_idx = None
                    self.prob_history = []
                    self.model_hit_streak = 0
                    self.disappear_frames = 0
                    self.disappear_since = 0.0
                    bx, by = self.locked
            else:
                self._bright_last = None
        count = int(round(max(0.0, min(1.0, corr)) * 100))
        self.last_count = count
        if self.baseline_corr is None:
            self.baseline_corr = corr
        thresh = max(0.38, min(0.65, self.baseline_corr * 0.72))
        corr_low = corr < thresh

        # --- Color presence at the locked bobber spot ---
        # The bobber has red/white/blue/orange paint: chroma clearly above the
        # surrounding water.  Water ripples/bobbing change the background
        # correlation (corr) all the time, but the colorful bobber pixels remain
        # until the fish pulls it under; then they vanish.  This distinguishes
        # "bobbing/ripples" from a real bite even in dark/fog scenes.
        maxc = small.max(axis=2); minc = small.min(axis=2)
        chroma2 = maxc.astype(np.int16) - minc.astype(np.int16)
        bx_l, by_l = self.locked
        rad = int(max(22, min(40, round(self.template_R * 0.75))))
        rin = rad + 6; rout = rad + 30
        yy, xx = np.ogrid[:gray.shape[0], :gray.shape[1]]
        d2 = (xx - bx_l) ** 2 + (yy - by_l) ** 2
        disk = d2 <= rad * rad
        ring = (d2 >= rin * rin) & (d2 <= rout * rout)
        bg_c = float(np.median(chroma2[ring])) if ring.any() else float(np.median(chroma2))
        thr_ch = max(10.0, bg_c + 15.0)
        color_count = int(np.count_nonzero(chroma2[disk] > thr_ch))

        # After a V-switch the old-view pre-cast reference was dropped.  Build
        # an in-painted post-cast reference so the model view keeps showing
        # REF/CURRENT/history (model decision is disabled for this synthetic
        # reference; colour disappearance / rules still detect the bite).
        if self.water_ref is None and self.locked is not None:
            self._ensure_postcast_reference(small)

        # --- Water-reference check (pre-cast water vs current patch) ---
        # When the fish pulls the bobber completely under, the water surface at
        # that spot looks the same as it did before casting.  Compare the current
        # patch with the median pre-cast water reference taken during WAITING:
        # submerged -> stripped local difference drops sharply and correlation
        # rises; floating/bobbing -> bobber makes the difference stay high.
        water_diff = None
        water_corr = None
        color_diff = None
        if (self.water_ref is not None and
                self.water_ref.shape[:2] == gray.shape[:2]):
            R_w = int(max(24, min(40, round(self.template_R * 0.8))))
            xi, yi = int(round(self.locked[0])), int(round(self.locked[1]))
            xa = max(0, xi - R_w); xb = min(gray.shape[1], xi + R_w)
            ya = max(0, yi - R_w); yb = min(gray.shape[0], yi + R_w)
            if xb - xa >= 12 and yb - ya >= 12:
                gcur = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.5)
                gref = cv2.GaussianBlur(
                    cv2.cvtColor(self.water_ref, cv2.COLOR_BGR2GRAY).astype(np.float32),
                    (0, 0), 1.5)
                cur_p = gcur[ya:yb, xa:xb]
                ref_p = gref[ya:yb, xa:xb]
                ph, pw = cur_p.shape
                pyy, pxx = np.ogrid[:ph, :pw]
                cxp, cyp = xi - xa, yi - ya
                pdisk = (pxx - cxp) ** 2 + (pyy - cyp) ** 2 <= (R_w * 0.62) ** 2
                if pdisk.any():
                    a = cur_p - float(cur_p[pdisk].mean())
                    b = ref_p - float(ref_p[pdisk].mean())
                    water_diff = float(np.abs(a - b)[pdisk].mean())
                    water_corr = float(
                        (a[pdisk] * b[pdisk]).sum() /
                        max(1e-6, np.sqrt((a[pdisk] ** 2).sum() * (b[pdisk] ** 2).sum())))
                    # Opponent-color (LAB Delta-E) difference vs pre-cast water:
                    # rain changes brightness/noise but the bobber's red/blue/
                    # orange paint changes a*/b* strongly; when submerged the
                    # color returns close to the pre-cast water reference.
                    lab_cur = cv2.cvtColor(small[ya:yb, xa:xb],
                                           cv2.COLOR_BGR2LAB).astype(np.float32)
                    lab_ref = cv2.cvtColor(self.water_ref[ya:yb, xa:xb],
                                           cv2.COLOR_BGR2LAB).astype(np.float32)
                    ldiff = lab_cur - lab_ref
                    color_diff = float(
                        np.sqrt((ldiff * ldiff).sum(axis=2))[pdisk].mean())

        # --- Grayscale motion-trajectory tiny model (color-free) ---
        # Multi-block ensemble: the landing area around the locked bobber is
        # split into a 3x3 grid of 64x64 patches (step 36 px on 1280x720).
        # Each block has its own reference/history/baseline/probability — i.e.
        # multiple independent model instances — and ANY block reporting a
        # sustained bite triggers the hook.
        prob = None
        gray_close = False
        wd_ratio = None
        peak_ratio = None
        tex_avg = None
        self._mb_active = False
        self._mb_cluster_size = 0
        self._mb_cluster_marker = False
        self._mb_strong = False
        self._mb_gray = False
        self._mb_prob = None
        self._mb_tex = None
        self._mb_frames = 0
        self._mb_since = None
        self._mb_hold = 0.0
        self._mb_since = None
        self._mb_blocks_active = 0
        self.last_model_block = None
        if (self.bite_model is not None and self.water_ref is not None and
                self.water_ref.shape[:2] == small.shape[:2]):
            try:
                bm = self.bite_model
                if not hasattr(self, 'model_blocks') or self.model_blocks is None:
                    self.model_blocks = []
                    self._highlight_block_idx = None
                _roi_now = tuple(self.roi)
                if (not self.model_blocks or
                        getattr(self, '_model_blocks_roi', None) != _roi_now):
                    # Tile the ENTIRE active landing ROI (per view) with a
                    # 7x5 = 35 block grid of 64x64 patches (dense coverage:
                    # an extra view between every pair of rows/columns).  Columns/rows are
                    # spaced so the patches fully cover the ROI rectangle
                    # (step <= 64 px, edge patches flush with ROI edges).
                    _sh0, _sw0 = small.shape[:2]
                    _rx0 = max(0.0, float(self.roi[0]) * _sw0)
                    _ry0 = max(0.0, float(self.roi[1]) * _sh0)
                    _rx1 = min(float(_sw0), float(self.roi[2]) * _sw0)
                    _ry1 = min(float(_sh0), float(self.roi[3]) * _sh0)
                    _bw = max(1.0, _rx1 - _rx0)
                    _bh = max(1.0, _ry1 - _ry0)
                    _cols, _rows = 7, 5
                    _half = bm['patch_size'] / 2.0
                    _xlo = _rx0 + min(_half, _bw / 2.0)
                    _xhi = _rx1 - min(_half, _bw / 2.0)
                    _ylo = _ry0 + min(_half, _bh / 2.0)
                    _yhi = _ry1 - min(_half, _bh / 2.0)
                    _xs = ([_xlo] if _cols <= 1 else
                           [_xlo + (_xhi - _xlo) * i / (_cols - 1)
                            for i in range(_cols)])
                    _ys = ([_ylo] if _rows <= 1 else
                           [_ylo + (_yhi - _ylo) * j / (_rows - 1)
                            for j in range(_rows)])
                    _offs = []
                    for _yy0 in _ys:
                        for _xx0 in _xs:
                            _offs.append((_xx0, _yy0))
                    self.model_blocks = [
                        {'idx': _i, 'cx': _cx, 'cy': _cy,
                         'dx': _cx - self.locked[0],
                         'dy': _cy - self.locked[1],
                         'hist': [], 'stats_hist': [], 'centered_hist': [],
                         'base': None, 'base_samples': [],
                         'ref': None, 'patch': None, 'stats': None,
                         'prob': None, 'tex': None, 'wd': None, 'peak': None,
                         'active': False, 'since': None, 'frames': 0,
                         'hold': 0.0, 'gray': False, 'near_marker': False}
                        for _i, (_cx, _cy) in enumerate(_offs)
                    ]
                    self._model_blocks_roi = _roi_now
                _any_active = False
                _any_strong = False
                _any_gray = False
                _active_best = None   # (frames, hold, prob, idx)
                _prob_best = None     # (prob, -tex, idx)
                _max_prob = None
                _max_tex = None
                _blocks_snapshot = []
                for _blk in self.model_blocks:
                    _cx = float(_blk.get('cx', self.locked[0] + _blk['dx']))
                    _cy = float(_blk.get('cy', self.locked[1] + _blk['dy']))
                    rp, cp = bm['extract_patches'](
                        self.water_ref, small, _cx, _cy, bm['patch_size'])
                    _blk['ref'] = rp
                    _blk['patch'] = cp
                    _blk['hist'].append(cp)
                    if len(_blk['hist']) > bm['history']:
                        _blk['hist'] = _blk['hist'][-bm['history']:]
                    st = bm['patch_stats'](rp, cp)
                    _blk['stats'] = st
                    _blk['stats_hist'].append(st)
                    if len(_blk['stats_hist']) > bm['history']:
                        _blk['stats_hist'] = _blk['stats_hist'][-bm['history']:]
                    if 'cache_centered' in bm:
                        _cs = bm['cache_centered'](cp)
                        _blk['centered_hist'].append(_cs)
                        if len(_blk['centered_hist']) > bm['history']:
                            _blk['centered_hist'] = _blk['centered_hist'][-bm['history']:]
                    if _blk['base'] is None:
                        _blk['base_samples'].append(
                            (st[0], st[1], st[2], st[4], st[5], st[6], st[7]))
                        if len(_blk['base_samples']) >= 6:
                            arr = np.array(_blk['base_samples'], dtype=np.float32)
                            _blk['base'] = tuple(
                                float(v) for v in np.median(arr, axis=0))
                            _blk['base_samples'] = []
                    _p = None
                    _tex = None
                    _wd = None
                    _pk = None
                    _gclose = False
                    if _blk['base'] is not None:
                        _base = _blk['base']
                        if ('features_cache' in bm and
                                _blk.get('centered_hist')):
                            feat = bm['features_cache'](
                                _blk['stats_hist'], _blk['centered_hist'], _base)
                        else:
                            feat = bm['features_seq'](rp, _blk['hist'], _base)
                        x = (feat - bm['mean']) / bm['std']
                        z1 = x @ bm['W1'] + bm['b1']
                        a1 = np.maximum(0.0, z1)
                        logit = float((a1 @ bm['W2'] + bm['b2'])[0])
                        _p = float(1.0 / (1.0 + np.exp(
                            -max(-30.0, min(30.0, logit)))))
                        _wd = min(3.0, max(0.0, st[0] / max(0.5, _base[0])))
                        _pk = min(3.0, max(0.0, st[2] / max(0.5, _base[2])))
                        _lap_r = st[4] / max(0.25, _base[3])
                        _grad_r = st[5] / max(0.25, _base[4])
                        _std_r = st[6] / max(0.25, _base[5])
                        _tex = (_lap_r + _grad_r + _std_r) / 3.0
                        _gclose = bool(
                            (_wd < 0.65 and _pk < 0.70) or
                            (_lap_r < 0.78 and _std_r < 0.78))
                        if _max_prob is None or _p > _max_prob:
                            _max_prob = _p
                        if _max_tex is None or _tex < _max_tex:
                            _max_tex = _tex
                        if (_prob_best is None or
                                (_p, -_tex) > (_prob_best[0], -_prob_best[1])):
                            _prob_best = (_p, _tex, _blk['idx'])
                    _blk['prob'] = _p
                    _blk['tex'] = _tex
                    _blk['wd'] = _wd
                    _blk['peak'] = _pk
                    _blk['gray'] = _gclose
                    # Automatic sensitivity: blocks around the locked marker
                    # point use easier thresholds ("那一小片更敏感"), while
                    # the rest of the ROI stays conservative to avoid false
                    # yellow noise.
                    _near_marker = bool(
                        abs(_cx - self.locked[0]) <= 22.0 and
                        abs(_cy - self.locked[1]) <= 22.0)
                    _blk['near_marker'] = _near_marker
                    # High model confidence always lights yellow: on orange
                    # water the texture can stay high even after the bobber
                    # is truly gone; prob=1.00 blocks must not stay green.
                    if _p is not None and _p >= 0.92:
                        _b_act = True
                    elif _near_marker:
                        _b_act = bool(
                            (_p is not None and _tex is not None and
                             _p >= 0.48 and _tex < 0.88) or
                            (_p is not None and _tex is not None and
                             _p >= 0.28 and _tex < 0.66))
                    else:
                        _b_act = bool(
                            (_p is not None and _tex is not None and
                             _p >= 0.72 and _tex < 0.78) or
                            (_p is not None and _tex is not None and
                             _p >= 0.52 and _tex < 0.56))
                    _blk['active'] = _b_act
                    _blocks_snapshot.append({
                        'idx': _blk['idx'], 'dx': _blk['dx'], 'dy': _blk['dy'],
                        'ref': rp, 'patch': cp, 'prob': _p, 'tex': _tex,
                        'active': _b_act, 'frames': _blk['frames'],
                        'hold': _blk['hold'] if _b_act else 0.0,
                        'gray': _gclose, 'near_marker': _near_marker,
                    })
                    if _b_act:
                        if _blk['since'] is None:
                            _blk['since'] = now
                        _blk['frames'] += 1
                        _blk['hold'] = now - _blk['since']
                        _any_active = True
                        if _blk['tex'] is not None and _blk['tex'] < 0.62:
                            _any_strong = True
                        if _gclose:
                            _any_gray = True
                        _key = (_blk['frames'], _blk['hold'],
                                _p if _p is not None else 0.0)
                        if _active_best is None or _key > _active_best[0]:
                            _active_best = (_key, _blk)
                    else:
                        _blk['since'] = None
                        _blk['frames'] = 0
                        _blk['hold'] = 0.0
                # choose best block to display and aggregate state
                if _active_best is not None:
                    _bb = _active_best[1]
                    self._mb_active = True
                    self._mb_since = _bb['since']
                    self._mb_frames = _bb['frames']
                    self._mb_hold = _bb['hold']
                    self._mb_blocks_active = sum(
                        1 for _b2 in self.model_blocks if _b2['active'])
                else:
                    _bb = None
                    if _prob_best is not None:
                        _bb = self.model_blocks[_prob_best[2]]
                    else:
                        _bb = self.model_blocks[4]
                self._mb_strong = _any_strong
                self._mb_gray = _any_gray
                self._mb_prob = _max_prob
                self._mb_tex = _max_tex
                # A real bite makes a CONNECTED CLUSTER of overlapping
                # blocks go active together (the large yellow patch in the
                # 7x5 preview).  Compute the largest 8-connected component of
                # active blocks; an associated cluster is itself a bite
                # signal (not only a single block).
                _cols_c = 7
                _act_set = {int(_b3['idx']) for _b3 in self.model_blocks
                            if _b3.get('active')}
                _seen = set()
                _cluster = []
                for _st in _act_set:
                    if _st in _seen:
                        continue
                    _stack = [_st]
                    _comp = []
                    _seen.add(_st)
                    while _stack:
                        _cur = _stack.pop()
                        _comp.append(_cur)
                        _cr, _cc = divmod(_cur, _cols_c)
                        for _dr in (-1, 0, 1):
                            for _dc in (-1, 0, 1):
                                if _dr == 0 and _dc == 0:
                                    continue
                                _nr, _nc = _cr + _dr, _cc + _dc
                                if not (0 <= _nr < 5 and 0 <= _nc < _cols_c):
                                    continue
                                _ni = _nr * _cols_c + _nc
                                if _ni in _act_set and _ni not in _seen:
                                    _seen.add(_ni)
                                    _stack.append(_ni)
                    if len(_comp) > len(_cluster):
                        _cluster = _comp
                self._mb_cluster_size = len(_cluster)
                self._mb_cluster_marker = bool(
                    any(self.model_blocks[_ci3].get('near_marker')
                        for _ci3 in _cluster))
                self.last_model_cluster = _cluster
                self.last_model_cluster_size = len(_cluster)
                self.last_model_cluster_marker = self._mb_cluster_marker
                for _snap in _blocks_snapshot:
                    _snap['active_raw'] = bool(_snap.get('active'))
                    # Show the whole associated yellow cluster in the preview.
                    _snap['active'] = bool(_snap.get('active_raw'))
                self.last_model_blocks = _blocks_snapshot
                self.last_model_block = _bb['idx']
                self.last_model_ref = _bb['ref']
                self.last_model_patch = _bb['patch']
                self.last_model_stats = _bb['stats']
                self.last_model_base = _bb['base']
                self.patch_history = list(_bb['hist'])
                self.model_base = _bb['base']
                prob = _bb['prob']
                tex_avg = _bb['tex']
                wd_ratio = _bb['wd']
                peak_ratio = _bb['peak']
                gray_close = _bb['gray']
                self.last_model_prob = _bb['prob']
                self.last_model_tex = _bb['tex']
                self.last_model_hold = _bb['hold']
                self.last_model_active = _bb['active']
                self.last_gray_ratio = (
                    _bb['wd'] if _bb['wd'] is not None else 0.0,
                    _bb['peak'] if _bb['peak'] is not None else 0.0)
                self.last_model_block_dx = _bb['dx']
                self.last_model_block_dy = _bb['dy']
            except Exception:
                prob = None
                gray_close = False
        if self.baseline is None:
            self.baseline = float(max(color_count, 1))
        # Independent recent water/colour reference differences (updated on
        # EVERY frame, regardless of colour presence).  This catches a real
        # bite even on bright/neutral bobbers where chroma presence never
        # drops, while a still-visible bobber keeps water_diff high and can
        # never be mistaken for a bite.
        if water_diff is not None:
            self.recent_water_diff.append(float(water_diff))
            self.recent_water_diff = self.recent_water_diff[-3:]
        else:
            self.recent_water_diff = []
        if color_diff is not None:
            self.recent_color_diff.append(float(color_diff))
            self.recent_color_diff = self.recent_color_diff[-3:]
        else:
            self.recent_color_diff = []
        # Learn the floating-bobber water/colour baselines even when the
        # bobber is neutral-coloured (e.g. a glowing white/cyan Quantum Cola
        # bobber has low chroma and may never satisfy the colour presence rule).
        if (not self.triggered and water_diff is not None and
                (self.baseline_water_diff is None or
                 (now - self.lock_time <= 1.2 and self.seen_frames < 5))):
            if self.baseline_water_diff is None:
                self.baseline_water_diff = float(water_diff)
            else:
                self.baseline_water_diff = (0.9 * self.baseline_water_diff +
                                            0.1 * float(water_diff))
        if (not self.triggered and color_diff is not None and
                (self.baseline_color_diff is None or
                 (now - self.lock_time <= 1.2 and self.seen_frames < 5))):
            if self.baseline_color_diff is None:
                self.baseline_color_diff = float(color_diff)
            else:
                self.baseline_color_diff = (0.9 * self.baseline_color_diff +
                                            0.1 * float(color_diff))
        # Has the patch returned to the pre-cast water reference?  Requires
        # two consecutive frames agreeing on both grayscale and LAB change.
        has_water_ref = self.water_ref is not None
        wd_ok = True
        if has_water_ref:
            if self.baseline_water_diff is None:
                wd_ok = False
            elif len(self.recent_water_diff) >= 2:
                avg_wd2 = (self.recent_water_diff[-1] +
                           self.recent_water_diff[-2]) * 0.5
                wd_ok = bool(avg_wd2 < self.baseline_water_diff * 0.62)
            else:
                wd_ok = False
        cd_ok = True
        if (has_water_ref and self.baseline_color_diff is not None and
                self.baseline_color_diff > 1.0):
            if len(self.recent_color_diff) >= 2:
                avg_cd2 = (self.recent_color_diff[-1] +
                           self.recent_color_diff[-2]) * 0.5
                cd_ok = bool(avg_cd2 < self.baseline_color_diff * 0.60)
            else:
                cd_ok = False
        ref_gone = bool(has_water_ref and wd_ok and cd_ok)
        present = color_count >= max(4, self.baseline * 0.32)
        # Center-disk presence metric: compare current locked center disk
        # against the pre-cast water reference.  On orange/acid water the raw
        # color-count "present" flag stays high for water itself, so it is not
        # usable to confirm disappearance; the center-disk residual drops
        # sharply when the bobber is actually gone.
        center_diff = None
        center_gone = False
        try:
            if (self.water_ref is not None and
                    self.water_ref.shape[:2] == small.shape[:2] and
                    self.locked is not None):
                _bx = int(round(self.locked[0])); _by = int(round(self.locked[1]))
                if 0 <= _bx < small.shape[1] and 0 <= _by < small.shape[0]:
                    _rr, _cc = 20, 20
                    _x0 = max(0, _bx - _rr); _x1 = min(small.shape[1], _bx + _rr + 1)
                    _y0 = max(0, _by - _rr); _y1 = min(small.shape[0], _by + _rr + 1)
                    _cg = cv2.cvtColor(small[_y0:_y1, _x0:_x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
                    _rg = cv2.cvtColor(self.water_ref[_y0:_y1, _x0:_x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
                    if _cg.shape == _rg.shape and _cg.size:
                        _yy, _xx = np.ogrid[:_cg.shape[0], :_cg.shape[1]]
                        _dcx = _bx - _x0; _dcy = _by - _y0
                        _disk = ((_xx - _dcx) ** 2 + (_yy - _dcy) ** 2) <= 11 * 11
                        if _disk.any():
                            center_diff = float(np.abs(_cg - _rg)[_disk].mean())
            if center_diff is not None:
                self._center_diff_last = center_diff
                if self.center_diff_base is None:
                    self._center_base_samples.append(center_diff)
                    if len(self._center_base_samples) >= 6:
                        self.center_diff_base = float(np.median(self._center_base_samples))
                        self._center_base_samples = []
                else:
                    # On dark/low-contrast scenes the floating-baseline
                    # center_diff can be only ~5, so an absolute floor of 3.5
                    # made ordinary ripples count as "gone".  Only use this
                    # gate when the baseline has real contrast (>=8), with a
                    # relative threshold and a smaller floor.
                    if self.center_diff_base >= 8.0:
                        _cthr = max(2.0, self.center_diff_base * 0.36)
                        center_gone = bool(center_diff < _cthr)
                    else:
                        center_gone = False
                    self._center_gone_streak = (self._center_gone_streak + 1
                                                if center_gone else 0)
                    if not center_gone and not self.triggered:
                        # slow lighting/water drift adaptation while visible
                        self.center_diff_base = (0.985 * self.center_diff_base +
                                                 0.015 * center_diff)
        except Exception:
            center_diff = None
            center_gone = False
        if present:
            self.seen_frames += 1
            self.miss_frames = 0
            self.miss_counts = []
            self.miss_water = []
            self.miss_color = []
            self.miss_probs = []
            self.baseline = 0.9 * self.baseline + 0.1 * color_count
            self.baseline_corr = 0.9 * self.baseline_corr + 0.1 * corr
            if water_diff is not None:
                if self.baseline_water_diff is None:
                    self.baseline_water_diff = water_diff
                elif water_diff >= self.baseline_water_diff * 0.72:
                    # Don't let the baseline chase a real disappearance.
                    self.baseline_water_diff = (0.9 * self.baseline_water_diff +
                                                0.1 * water_diff)
            if color_diff is not None:
                if self.baseline_color_diff is None:
                    self.baseline_color_diff = color_diff
                elif color_diff >= self.baseline_color_diff * 0.72:
                    self.baseline_color_diff = (0.9 * self.baseline_color_diff +
                                                0.1 * color_diff)
            # slow template adaptation to ambient light drift
            if corr >= 0.88 and bestloc is not None:
                cur = reg[bestloc[1] - y0:bestloc[1] - y0 + th,
                          bestloc[0] - x0:bestloc[0] - x0 + tw]
                if cur.shape == tpl.shape:
                    self.template = cv2.addWeighted(tpl, 0.95, cur, 0.05, 0)
        else:
            self.miss_frames += 1
            self.miss_counts.append(color_count)
            self.miss_counts = self.miss_counts[-2:]
            self.miss_water.append(water_diff)
            self.miss_water = self.miss_water[-2:]
            self.miss_color.append(color_diff)
            self.miss_color = self.miss_color[-2:]
            self.miss_probs.append(prob)
            self.miss_probs = self.miss_probs[-2:]
        water_ok = bool(wd_ok and cd_ok) if has_water_ref else True
        color_ok = False
        if len(self.miss_counts) >= 2:
            color_ok = ((self.miss_counts[-1] + self.miss_counts[-2]) * 0.5
                        < self.baseline * 0.25)
        # Chroma presence is less reliable for white/neutral bobbers; when no
        # colourful baseline was ever learned, fall back to template
        # correlation + water-reference disappearance instead of never firing.
        chroma_reliable = bool(self.baseline >= 8)
        seen_ok = bool(self.seen_frames >= 5 or
                       (not chroma_reliable and
                        now - self.lock_time >= 1.0))
        color_ok_eff = bool(color_ok) if chroma_reliable else True
        # Colour-disappearance rule: on many fish/bobber combinations the
        # bobber's painted pixels vanish completely for several consecutive
        # frames (miss_frames >= 3) while the pre-cast water reference differs
        # because of waves/lighting (water_diff stays high), and the tiny model
        # may also stay below its texture threshold.  Sustained colour removal
        # is already strong evidence of a real bite and must not require
        # water-reference agreement.
        color_gone = bool(chroma_reliable and self.miss_frames >= 3 and
                          len(self.miss_counts) >= 2 and color_ok and seen_ok)
        base_ok = bool(seen_ok and self.miss_frames >= 2 and
                       color_ok_eff and
                       ((water_ok and corr_low) or color_gone))
        # Reference-return rule: works even when colour presence never dropped
        # (bright/neutral bobber).  Requires two frames matching pre-cast water
        # + low template correlation, so a still-visible bobbing bobber cannot
        # trigger it early.
        rule_ok = bool(base_ok or (ref_gone and corr_low and seen_ok))

        # Model decision: continuous process, attention on the locked-bobber
        # center disk only.  A real bite is a sustained huge disappearance:
        # center probability stays >= 0.60 and center texture collapses below
        # 70% of its floating baseline continuously for >= 0.60 seconds.
        # Brief dips and surrounding-water wave fluctuations are ignored.
        self.prob_history.append(prob)
        self.prob_history = self.prob_history[-5:]
        model_active = bool(getattr(self, '_mb_active', False))
        strong_collapse = bool(getattr(self, '_mb_strong', False))
        active = bool(model_active or strong_collapse)
        if active and self._mb_since is not None:
            self.disappear_since = self._mb_since
            self.disappear_frames = max(1, int(self._mb_frames))
            self.model_hit_streak = self.disappear_frames
            hold_s = float(self._mb_hold)
            gray_close = bool(getattr(self, '_mb_gray', gray_close))
        else:
            self.disappear_since = None
            self.disappear_frames = 0
            self.model_hit_streak = 0
            hold_s = 0.0
        self.last_model_hold = hold_s
        self.last_model_active = active
        model_enabled = bool(self.bite_model is not None and self.water_ref is not None
                             and self.water_ref.shape[:2] == small.shape[:2])
        # A synthetic post-cast reference (after V view switch) is inpainted
        # with the locked bobber removed, so the 35-block model still has a
        # valid water baseline and must be allowed to trigger.  The generic
        # disappeared_ok + >=2 frames + >=0.12s hold gates still run.
        model_decision_enabled = bool(model_enabled)
        # A real bite must remove the bobber, not merely make the tiny model
        # nervous: require >=2 missing frames + water-reference agreement so
        # E is not pressed before the fish actually pulls the bobber under.
        # A real bite must visually remove the bobber.  ref_gone alone could
        # become true while the bobber is still visible (flowing acid water
        # changes water_diff/color_diff), which caused false hook presses.
        _absence_color = bool((not present) or self.miss_frames >= 2)
        _cdb = self.center_diff_base
        if _cdb is not None and _cdb >= 8.0 and center_diff is not None:
            # High-contrast scenes: accept center residual below 36% (2 frames),
            # OR color/correlation-confirmed absence when the center residual
            # ALSO drops clearly below baseline (<65%).  The second branch is
            # needed because flowing water can keep residual at ~40-60% even
            # after the bobber vanished, while a visible bobber on currents
            # stays ~0.7-1.5x baseline and is still rejected.
            _cd_drop = bool(center_diff < _cdb * 0.65)
            visually_gone = bool(
                self._center_gone_streak >= 2 or
                ((_absence_color or not chroma_reliable) and corr_low and
                 _cd_drop))
        elif _cdb is not None and _cdb < 8.0:
            # low-contrast night: center residual is noisy, use colour count
            # disappearance (fast when bobber really vanished) or corr drop.
            visually_gone = bool((self.miss_frames >= 3 and color_count <= 2) or
                                 ((_absence_color or not chroma_reliable) and corr_low))
        else:
            visually_gone = bool((self._center_gone_streak >= 2) or
                                 ((_absence_color or not chroma_reliable) and corr_low))
        if not visually_gone:
            # Hard water / fake jitter with the bobber still visible: do not
            # light any model block yellow or report a yellow cluster, even
            # if the raw network probability is high.
            for _sn in (getattr(self, 'last_model_blocks', None) or []):
                _sn['active_raw'] = False
                _sn['active'] = False
            self.last_model_cluster_size = 0
            self.last_model_cluster = []
            self.last_model_active = False
            self._highlight_block_idx = None
        disappeared_ok = bool(
            visually_gone and
            (ref_gone or
             ((not present) and self.miss_frames >= 2 and water_ok and
              (corr_low or (self.baseline >= 8 and color_ok)))))
        _near_hl = bool((self.last_model_block is not None and
                         0 <= int(self.last_model_block) < len(self.model_blocks) and
                         self.model_blocks[int(self.last_model_block)].get('near_marker')))
        model_ok = bool(model_decision_enabled and self.model_base is not None and
                        self.disappear_frames >= 2 and
                        hold_s >= (0.12 if _near_hl else 0.14) and
                        disappeared_ok)
        # Associated-cluster bite rule: the marker region is automatically
        # more sensitive (cluster >=3 / 0.12 s), while clusters elsewhere
        # still need >=5 blocks / 0.14 s.
        _csize = int(getattr(self, '_mb_cluster_size', 0))
        _cmarker = bool(getattr(self, '_mb_cluster_marker', False))
        _cmin = 3 if _cmarker else 5
        _chold = 0.12 if _cmarker else 0.14
        _cbig = 5 if _cmarker else 8
        # Sustained large yellow cluster: real fish bites in colored/acid
        # water show a connected cluster of >=7 blocks with prob~1.0 and
        # deeply collapsed texture lasting ~1s.  Short flowing-water bursts
        # (<=0.48 s, <=6 blocks) do NOT satisfy this; so this path can fire
        # even when center-color presence stays high on orange water.
        sustained_cluster = bool(
            model_decision_enabled and self.model_base is not None and
            visually_gone and
            _csize >= 7 and self.disappear_frames >= 2 and hold_s >= 0.50 and
            prob is not None and prob >= 0.95)
        cluster_ok = bool((model_decision_enabled and self.model_base is not None and
                           _csize >= _cmin and self.disappear_frames >= 2 and
                           hold_s >= _chold and visually_gone and
                           (disappeared_ok or _csize >= _cbig)) or
                          sustained_cluster)
        # Otherwise fall back to the rule detector even when the model is
        # loaded: some bobbers/scenes are rejected by the tiny model, and the
        # rule path is what catches those real bites.
        _rule_eff = bool(rule_ok and (visually_gone or not model_decision_enabled))
        bite = bool((model_ok or cluster_ok or _rule_eff)
                    if model_decision_enabled else rule_ok)
        if bite:
            self.triggered = True
        return {'state': 'locked', 'bite': bite, 'count': color_count,
                'baseline': self.baseline,
                'miss_frames': self.miss_frames, 'corr': corr,
                'center_diff': center_diff,
                'center_diff_base': self.center_diff_base,
                'center_gone_streak': int(self._center_gone_streak),
                'water_diff': water_diff, 'water_corr': water_corr,
                'color_diff': color_diff, 'prob': prob,
                'model_hit': model_ok, 'model_cluster': cluster_ok,
                'model_sustained': sustained_cluster,
                'cluster_size': _csize,
                'cluster_marker': _cmarker,
                'hold': hold_s, 'tex_avg': tex_avg,
                'wd_ratio': wd_ratio, 'peak_ratio': peak_ratio,
                'x': self.locked[0] / self.lock_scale, 'y': self.locked[1] / self.lock_scale}
