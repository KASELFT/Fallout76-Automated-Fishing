"""Vision detection for Fallout 76 fishing UI.

The fishing menu is a Scaleform SWF (interface/fishingmenu.swf).  Its layout is
defined in the SWF, which lets us infer the exact meaning of the HUD pieces:

  * WAITING state   : button hint bar shows  E) 抛竿   (CAST)
  * BOBBERING state : button hint bar shows  E) 开始卷线 (fish has bitten)
  * MINIGAME state  : a 300x300 logical-pixel dial is shown.  It has three
                      concentric rings, a center pivot dot, a catch-zone
                      "slice" (90 degrees wide in the BetterFishing SWF) and the
                      fish icon.  Fish position is given by
                      angle = fishAngle, radius = 15 + (150-15)*(1-fishProgress)
                      i.e. fish moves towards the center as it is reeled in.

We detect the HUD visually, which works with BetterFishing installed (it
changes the slice rendering but not the prompts or the fish icon).
"""
from __future__ import annotations

import math
import os
import cv2
import numpy as np


def _text_mask(img_bgr):
    """Bright gold/white HUD text -> binary foreground mask."""
    b = img_bgr[:, :, 0].astype(np.int16)
    g = img_bgr[:, :, 1].astype(np.int16)
    r = img_bgr[:, :, 2].astype(np.int16)
    m = (r > 140) & (g > 130) & (b > 70)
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
            img = cv2.imread(p, cv2.IMREAD_COLOR)
            if img is None:
                raise FileNotFoundError(p)
            self.templates[kind] = img
        self._scaled_cache = {}

    # ---------------- prompt / state detection ----------------
    def _prompt_template(self, kind: str, scale: float):
        key = (kind, round(scale, 4))
        if key not in self._scaled_cache:
            tm = self.templates[kind]
            if abs(scale - 1.0) > 0.01:
                tm = cv2.resize(tm, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            self._scaled_cache[key] = _text_mask(tm)
        return self._scaled_cache[key]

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
        cs, cl, csc = self.match_prompt(frame, 'cast', scales)
        rs, rl, rsc = self.match_prompt(frame, 'reel', scales)
        return {
            'cast': cs >= self.PROMPT_THRESHOLD,
            'reel': rs >= self.PROMPT_THRESHOLD,
            'cast_score': cs, 'cast_loc': cl,
            'reel_score': rs, 'reel_loc': rl,
        }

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

    def find_fish(self, frame, cx, cy, r):
        """Find the fish icon inside the dial.

        Returns dict {x, y, angle_deg, radius, progress, area} in frame pixel
        coordinates, or None if not found.
        """
        h, w = frame.shape[:2]
        x0 = max(0, int(cx - r * 1.08)); x1 = min(w, int(cx + r * 1.08) + 1)
        y0 = max(0, int(cy - r * 1.08)); y1 = min(h, int(cy + r * 1.08) + 1)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return None
        roi = frame[y0:y1, x0:x1]
        gm = _gold_mask(roi, strict=True)
        rh, rw = gm.shape
        lcx, lcy = cx - x0, cy - y0
        yy, xx = np.mgrid[0:rh, 0:rw]
        dist = np.hypot(xx - lcx, yy - lcy)
        gm = gm & (dist < r * 1.02).astype(np.uint8)
        k = max(3, int(round(r * 0.025)) | 1)
        op = cv2.morphologyEx(gm, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        n, lab, stats, cents = cv2.connectedComponentsWithStats(op, 8)
        min_area = max(24, int((r * 0.045) ** 2))
        comps = []
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < min_area:
                continue
            px, py = float(cents[i][0]), float(cents[i][1])
            rr = math.hypot(px - lcx, py - lcy)
            if rr > r * 1.01:
                continue
            comps.append((area, px, py, rr))
        if not comps:
            return None
        comps.sort(reverse=True)
        # ignore the center pivot dot when there is a bigger fish blob further out
        chosen = comps[0]
        if chosen[3] < r * 0.12:
            for c in comps[1:]:
                if c[0] > chosen[0] * 0.20 and c[3] > r * 0.15:
                    chosen = c
                    break
        area, px, py, rr = chosen
        gx, gy = px + x0, py + y0
        angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
        # from the SWF: radius = inner + (circle-inner)*(1-progress), inner=15, circle=150
        progress = 1.0 - (rr - r * 0.10) / (r * 0.90)
        progress = max(0.0, min(1.0, progress))
        return {'x': gx, 'y': gy, 'angle_deg': angle, 'radius': rr,
                'progress': progress, 'area': area}

    def find_ball(self, frame, cx, cy, r):
        """Find the BetterFishing mouse pointer 'ball' (Dot_mc) inside the dial.

        The ball is a small solid pale-gold circle (~12 px radius at R=327) while
        the pivot dot sits at the exact centre and the fish icon is much larger.
        Returns dict {x, y, angle_deg, radius, area} or None (e.g. ball is still
        at the centre overlapping the pivot, or merged with the fish when aligned).
        """
        h, w = frame.shape[:2]
        x0 = max(0, int(cx - r * 1.05)); x1 = min(w, int(cx + r * 1.05) + 1)
        y0 = max(0, int(cy - r * 1.05)); y1 = min(h, int(cy + r * 1.05) + 1)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return None
        roi = frame[y0:y1, x0:x1]
        gm = _gold_mask(roi, strict=True)
        rh, rw = gm.shape
        lcx, lcy = cx - x0, cy - y0
        yy, xx = np.mgrid[0:rh, 0:rw]
        dist = np.hypot(xx - lcx, yy - lcy)
        gm = gm & (dist < r * 1.02).astype(np.uint8)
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
            if bw < 5 or bh < 5 or bw > r * 0.25 or bh > r * 0.25:
                continue
            if bw / float(bh) > 2.2 or bh / float(bw) > 2.2:
                continue
            px, py = float(cents[i][0]), float(cents[i][1])
            rr = math.hypot(px - lcx, py - lcy)
            if rr < r * 0.07 or rr > r * 1.0:
                continue
            comps.append((area, px, py, rr))
        if not comps:
            return None
        comps.sort(reverse=True)
        area, px, py, rr = comps[0]
        gx, gy = px + x0, py + y0
        angle = math.degrees(math.atan2(py - lcy, px - lcx)) % 360.0
        return {'x': gx, 'y': gy, 'angle_deg': angle, 'radius': rr, 'area': area}

    # ---------------- high-level frame analysis ----------------
    def analyze(self, frame, scales):
        prompts = self.detect_prompts(frame, scales)
        dial = self.detect_dial(frame)
        fish = None
        if dial is not None:
            fish = self.find_fish(frame, dial['cx'], dial['cy'], dial['r'])
        return {'prompts': prompts, 'dial': dial, 'fish': fish}


class BobberTracker:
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
        self.reset()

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
        best = None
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
                sc = (0.26 * min(fill, 1.0) + 0.30 * comp + 0.16 * smooth +
                      0.12 * size_sc + 0.16 * color_sc)
                if best is None or sc > best[0]:
                    best = (sc, pol, i, area, x, y, bw, bh, x + bw // 2, y + bh // 2,
                            base_mask, op, lab,
                            float(chroma[py0:py1, px0:px1][rawm].mean()))
        if best is None:
            return False
        _, pol, i, area, x, y, bw, bh, cx, cy, base_mask, op, lab, mean_chroma = best
        pad = max(4, int(max(bw, bh) * 0.30))
        x0 = max(0, x - pad); y0 = max(0, y - pad)
        x1 = min(sw, x + bw + pad); y1 = min(sh, y + bh + pad)
        patch = small[y0:y1, x0:x1].copy()
        phsv = hsv[y0:y1, x0:x1]
        pmask = ((lab[y0:y1, x0:x1] == i) & (base_mask[y0:y1, x0:x1] > 0)).astype(np.uint8) * 255
        if int((pmask > 0).sum()) < 10:
            pmask = (lab[y0:y1, x0:x1] == i).astype(np.uint8) * 255
        hist = cv2.calcHist([phsv], [0, 1], pmask, [18, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist, alpha=1.0, beta=0.0, norm_type=cv2.NORM_L1)
        hang_x_norm = (cx / ds) / float(w)
        hang_y_norm = (cy / ds) / float(h)
        # The camera views are fixed; the landing zone of the bobber is fixed
        # relative to the view.  Normal view hangs at x~0.50 -> lands at x~0.63;
        # reverse view hangs at x~0.60 -> lands at x~0.475; facing-player view
        # hangs at x~0.49 -> lands near centre/right water.  Use the hanging x
        # to pick a narrow water ROI (normalized coords).
        if hang_x_norm < 0.55:
            landing_roi = (0.42, 0.55, 0.82, 0.88)   # normal / facing-player
        else:
            landing_roi = (0.35, 0.62, 0.58, 0.88)   # reverse view
        self.appearance = {
            'x': cx / ds, 'y': cy / ds, 'w': (x1 - x0) / ds, 'h': (y1 - y0) / ds,
            'cx_ds': float(cx), 'cy_ds': float(cy),
            'hang_nx': hang_x_norm, 'hang_ny': hang_y_norm,
            'landing_roi': landing_roi,
            'hist': hist, 'patch': patch, 'chroma': float(mean_chroma),
            'polarity': pol,
            'scale': ds,
        }
        if self.auto_roi:
            self.roi = landing_roi
        return True

    def reset(self):
        self.clusters = []      # [{x,y,n,score,x0,y0}]
        self.locked = None      # (x, y) in downscaled pixels
        self.lock_scale = 1.0
        self.lock_radius = 45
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
        learn = self.appearance
        hsv_small = cv2.cvtColor(small, cv2.COLOR_BGR2HSV) if learn is not None else None
        bg = cv2.GaussianBlur(gray, (0, 0), 12)
        contrast = gray.astype(np.int16) - bg.astype(np.int16)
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
            if area < 70 or area > 2400:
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
            cscore = min(max((p90 - 30.0) / 35.0, 0.0), 1.0)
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
        out.sort(key=lambda c: c[3] * c[0], reverse=True)
        return out[:11], ds, gray, raw

    def update(self, frame, now):
        """Feed a frame while in BOBBERING state. Returns a status dict."""
        if self.triggered:
            return {'state': 'triggered', 'bite': False, 'count': self.last_count}
        h, w = frame.shape[:2]
        ds = min(1.0, self.search_width / float(w))
        small = frame if ds == 1.0 else cv2.resize(frame, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

        if self.locked is None:
            # --- lock acquisition: temporal MEDIAN over a few frames ---
            # Water ripples / fog drift move; the bobber stays at one spot.
            # The median image removes transient water noise, so lock is much
            # more reliable across dawn/dusk/fog lighting changes.
            self.stack.append(small.copy())
            if len(self.stack) > self.search_buf:
                self.stack.pop(0)
            if len(self.stack) >= self.search_buf:
                med = np.median(np.stack(self.stack, axis=0), axis=0).astype(np.uint8)
                cands, ds2, g2, raw2 = self._analyze(med)
                if cands:
                    area, x, y, sc = max(cands, key=lambda c: c[3])
                    self.locked = (float(x), float(y))
                    self.lock_scale = ds
                    R = int(max(32, min(62, (area ** 0.5) * 1.5)))
                    self.template_R = R
                    xi, yi = int(round(x)), int(round(y))
                    tx0, ty0, tx1, ty1 = xi - R, yi - R, xi + R, yi + R
                    pad_l = max(0, -tx0); pad_t = max(0, -ty0)
                    pad_r = max(0, tx1 - g2.shape[1]); pad_b = max(0, ty1 - g2.shape[0])
                    tpl = g2[max(0, ty0):min(g2.shape[0], ty1),
                             max(0, tx0):min(g2.shape[1], tx1)]
                    if pad_l or pad_t or pad_r or pad_b:
                        tpl = cv2.copyMakeBorder(tpl, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE)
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
        margin = 16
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
        if bestloc is not None and corr >= 0.75:
            # follow small vertical bobbing smoothly
            ncx = bestloc[0] + tw / 2.0
            ncy = bestloc[1] + th / 2.0
            self.locked = (bx * 0.8 + ncx * 0.2, by * 0.8 + ncy * 0.2)
        count = int(round(max(0.0, min(1.0, corr)) * 100))
        self.last_count = count
        if self.baseline_corr is None:
            self.baseline_corr = corr
        thresh = max(0.38, min(0.65, self.baseline_corr * 0.72))
        present = corr >= thresh
        if present:
            self.seen_frames += 1
            self.miss_frames = 0
            self.miss_counts = []
            self.baseline_corr = 0.9 * self.baseline_corr + 0.1 * corr
            # slow template adaptation to ambient light drift
            if corr >= 0.88 and bestloc is not None:
                cur = reg[bestloc[1] - y0:bestloc[1] - y0 + th,
                          bestloc[0] - x0:bestloc[0] - x0 + tw]
                if cur.shape == tpl.shape:
                    self.template = cv2.addWeighted(tpl, 0.95, cur, 0.05, 0)
        else:
            self.miss_frames += 1
            self.miss_counts.append(corr)
            self.miss_counts = self.miss_counts[-2:]
        bite = False
        if (self.seen_frames >= 5 and self.miss_frames >= 2 and self.baseline_corr >= 0.45
                and len(self.miss_counts) >= 2
                and (self.miss_counts[-1] + self.miss_counts[-2]) * 0.5 < thresh * 0.85):
            bite = True
            self.triggered = True
        return {'state': 'locked', 'bite': bite, 'count': count,
                'baseline': (self.baseline_corr * 100.0 if self.baseline_corr is not None else 0.0),
                'miss_frames': self.miss_frames, 'corr': corr,
                'x': self.locked[0] / self.lock_scale, 'y': self.locked[1] / self.lock_scale}
