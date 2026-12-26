"""Compact grayscale reference/motion-trajectory features for bite detection.

Only black-and-white (grayscale) information is used; no color / HSV / LAB.
Each feature vector is normalized by the current cast's floating baseline so
it transfers across lighting, weather and fishing locations.

Input per frame:
  R = pre-cast water reference patch (64x64 BGR, converted to gray)
  history = last 3 current patches around the locked bobber (oldest -> newest)
  base = (base_wd, base_corr, base_peak) measured while the bobber was floating

Feature vector (14 dims):
  wd_t / base_wd           for t = oldest, prev, current   (3)
  corr_t - base_corr       for t = oldest, prev, current   (3)
  peak_t / base_peak       for t = oldest, prev, current   (3)
  motion_ratio new / old   grayscale frame-to-frame motion (2)
  min(wd_ratio, peak_ratio), trend, max_motion              (3)
"""
import cv2
import numpy as np

TARGET_W, TARGET_H = 1280, 720
PATCH_SIZE = 64
# Continuous process: learn the last 5 frames (attention is on the central
# locked-bobber disk only, never on surrounding-ring water waves).
HISTORY = 5
FEATURE_DIM = 45


def resize_small(frame):
    if frame is None:
        return None
    if frame.shape[1] == TARGET_W and frame.shape[0] == TARGET_H:
        return frame
    return cv2.resize(frame, (TARGET_W, TARGET_H), interpolation=cv2.INTER_AREA)


def crop_patch(frame, cx, cy, size=PATCH_SIZE):
    half = size // 2
    x0 = int(round(cx)) - half
    y0 = int(round(cy)) - half
    h, w = frame.shape[:2]
    x1 = x0 + size
    y1 = y0 + size
    pad_l = max(0, -x0)
    pad_t = max(0, -y0)
    pad_r = max(0, x1 - w)
    pad_b = max(0, y1 - h)
    crop = frame[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
    if pad_l or pad_t or pad_r or pad_b:
        crop = cv2.copyMakeBorder(crop, pad_t, pad_b, pad_l, pad_r,
                                  cv2.BORDER_REPLICATE)
    return crop


def extract_patches(ref_frame, cur_frame, cx, cy, size=PATCH_SIZE):
    r = resize_small(ref_frame)
    c = resize_small(cur_frame)
    return crop_patch(r, cx, cy, size), crop_patch(c, cx, cy, size)


def _gray_norm(patch):
    g = cv2.cvtColor(np.asarray(patch, dtype=np.uint8), cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.2)
    h, w = g.shape
    yy, xx = np.ogrid[:h, :w]
    cx, cy = w // 2, h // 2
    R = max(8, int(round(w * 0.40)))
    d2 = (xx - cx) ** 2 + (yy - cy) ** 2
    disk = d2 <= R * R
    ring = (d2 >= (R * 1.3) ** 2) & (d2 <= (R * 1.95) ** 2)
    if not ring.any():
        ring = ~disk
    noise = max(6.0, float(g[ring].std()))
    centered = g - float(g[disk].mean())
    return centered, noise, disk, ring


def _center_disk(patch):
    """Blurred grayscale patch, center disk mask, and center-only metrics.

    All attention is restricted to the locked-bobber center disk; the
    surrounding water ring is never included in the features.
    """
    g = cv2.cvtColor(np.asarray(patch, dtype=np.uint8), cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.2)
    h, w = g.shape
    yy, xx = np.ogrid[:h, :w]
    cx, cy = w // 2, h // 2
    R = max(8, int(round(w * 0.40)))
    disk = ((xx - cx) ** 2 + (yy - cy) ** 2) <= R * R
    return g, disk


def center_metrics(patch):
    """Center-only grayscale texture/brightness metrics (no ring)."""
    g, disk = _center_disk(patch)
    lap = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.sqrt(gx * gx + gy * gy)
    return (float(lap[disk].mean()), float(grad[disk].mean()),
            float(g[disk].std()), float(g[disk].mean()))


def patch_stats(r_patch, c_patch):
    """Center-disk stats of current patch vs reference + center-only texture.

    Returns (wd, corr, peak, noise, center_lap, center_grad, center_std,
    center_mean).
    """
    rg, rn, disk, _ = _gray_norm(r_patch)
    cg, cn, _, _ = _gray_norm(c_patch)
    wd = float(np.abs(cg - rg)[disk].mean())
    corr = float((cg * rg)[disk].sum() /
                 max(1e-6, np.sqrt(((cg * cg)[disk]).sum() * ((rg * rg)[disk]).sum())))
    peak = float(np.percentile(np.abs(cg - rg)[disk], 95))
    lap, grad, sd, mean = center_metrics(c_patch)
    return wd, corr, peak, max(rn, cn), lap, grad, sd, mean


def features_from_gray_sequence(r_patch, hist_patches, base):
    """44-dim center-focused continuous trajectory feature vector.

    Only the locked-bobber center disk is observed across the last 5 frames:
      * 5-frame reference residual trajectory (wd / corr / peak)       (15)
      * 5-frame center texture + brightness trajectory                 (20)
      * 4 center-only frame-to-frame motion magnitudes                 (4)
      * min residual, residual trend, center-texture minimum,
        max motion, motion trend                                      (5)
    Surrounding water waves are outside the disk and ignored.
    """
    hist = list(hist_patches)
    if not hist:
        raise ValueError('empty history')
    while len(hist) < HISTORY:
        hist.insert(0, hist[0])
    hist = hist[-HISTORY:]
    base_wd, base_corr, base_peak = [float(v) for v in base[:3]]
    base_wd = max(0.5, base_wd)
    base_peak = max(0.5, base_peak)
    base_lap = max(0.25, float(base[3]) if len(base) > 3 else 1.0)
    base_grad = max(0.25, float(base[4]) if len(base) > 4 else 1.0)
    base_std = max(0.25, float(base[5]) if len(base) > 5 else 1.0)
    base_mean = float(base[6]) if len(base) > 6 else 128.0

    stats = [patch_stats(r_patch, h) for h in hist]
    wd_r = [min(3.0, max(0.0, st[0] / base_wd)) for st in stats]
    corr_d = [max(-1.0, min(1.0, st[1] - base_corr)) for st in stats]
    peak_r = [min(3.0, max(0.0, st[2] / base_peak)) for st in stats]
    lap_r = [min(3.0, max(0.0, st[4] / base_lap)) for st in stats]
    grad_r = [min(3.0, max(0.0, st[5] / base_grad)) for st in stats]
    std_r = [min(3.0, max(0.0, st[6] / base_std)) for st in stats]
    mean_d = [min(3.0, max(-3.0, (st[7] - base_mean) / max(4.0, base_std)))
              for st in stats]

    # Center-only frame-to-frame motion (consecutive process)
    gs = []
    for h in hist:
        g, disk = _center_disk(h)
        gs.append(g - float(g[disk].mean()))
    motions = []
    for k in range(1, HISTORY):
        m = float(np.abs(gs[k] - gs[k - 1])[disk].mean()) / max(4.0, base_std)
        motions.append(min(3.0, m))

    last = HISTORY - 1
    min_r = min(wd_r[last], peak_r[last])
    trend = wd_r[last] - wd_r[last - 1]
    tex_now = (lap_r[last] + grad_r[last] + std_r[last]) / 3.0
    tex_min = min((lap_r[k] + grad_r[k] + std_r[k]) / 3.0 for k in range(HISTORY))
    mot_max = max(motions)
    mot_trend = motions[-1] - motions[0]
    feat = np.array(
        wd_r + corr_d + peak_r +
        lap_r + grad_r + std_r + mean_d +
        motions +
        [min_r, trend, tex_now, tex_min, mot_max, mot_trend],
        dtype=np.float32)
    return feat


def cache_centered_patch(patch):
    """Precompute the mean-centered blurred center-disk gray vector.

    Used by the multi-block ensemble so each frame only computes per-patch
    statistics once; the 5-frame history reuses cached vectors instead of
    re-running Gaussian blur / Sobel / Laplacian on old frames.
    """
    g, disk = _center_disk(patch)
    return (g[disk] - float(g[disk].mean())).astype(np.float32)


def features_from_cache(stats_seq, centered_seq, base):
    """Same feature vector as features_from_gray_sequence, using cached data."""
    stats_in = list(stats_seq)
    cent_in = list(centered_seq)
    if not stats_in:
        raise ValueError('empty history')
    while len(stats_in) < HISTORY:
        stats_in.insert(0, stats_in[0])
        cent_in.insert(0, cent_in[0])
    stats = stats_in[-HISTORY:]
    cent = cent_in[-HISTORY:]
    base_wd, base_corr, base_peak = [float(v) for v in base[:3]]
    base_wd = max(0.5, base_wd)
    base_peak = max(0.5, base_peak)
    base_lap = max(0.25, float(base[3]) if len(base) > 3 else 1.0)
    base_grad = max(0.25, float(base[4]) if len(base) > 4 else 1.0)
    base_std = max(0.25, float(base[5]) if len(base) > 5 else 1.0)
    base_mean = float(base[6]) if len(base) > 6 else 128.0

    wd_r = [min(3.0, max(0.0, st[0] / base_wd)) for st in stats]
    corr_d = [max(-1.0, min(1.0, st[1] - base_corr)) for st in stats]
    peak_r = [min(3.0, max(0.0, st[2] / base_peak)) for st in stats]
    lap_r = [min(3.0, max(0.0, st[4] / base_lap)) for st in stats]
    grad_r = [min(3.0, max(0.0, st[5] / base_grad)) for st in stats]
    std_r = [min(3.0, max(0.0, st[6] / base_std)) for st in stats]
    mean_d = [min(3.0, max(-3.0, (st[7] - base_mean) / max(4.0, base_std)))
              for st in stats]

    motions = []
    for k in range(1, HISTORY):
        m = float(np.abs(cent[k] - cent[k - 1]).mean()) / max(4.0, base_std)
        motions.append(min(3.0, m))

    last = HISTORY - 1
    min_r = min(wd_r[last], peak_r[last])
    trend = wd_r[last] - wd_r[last - 1]
    tex_now = (lap_r[last] + grad_r[last] + std_r[last]) / 3.0
    tex_min = min((lap_r[k] + grad_r[k] + std_r[k]) / 3.0
                  for k in range(HISTORY))
    mot_max = max(motions)
    mot_trend = motions[-1] - motions[0]
    return np.array(
        wd_r + corr_d + peak_r +
        lap_r + grad_r + std_r + mean_d +
        motions +
        [min_r, trend, tex_now, tex_min, mot_max, mot_trend],
        dtype=np.float32)


def _rain_overlay(img, rng, prob=0.5):
    out = img.copy()
    if rng.random() > prob:
        return out
    h, w = out.shape[:2]
    n = int(rng.integers(3, 14))
    for _ in range(n):
        x = int(rng.integers(0, w))
        y = int(rng.integers(0, h))
        length = int(rng.integers(2, 7))
        val = int(rng.integers(140, 235))
        cv2.line(out, (x, y), (x - 1, min(h - 1, y + length)),
                 (val, val, val), 1, cv2.LINE_AA)
    return out


def _replace_center_with_ref(c_patch, r_patch, rng):
    c = c_patch.astype(np.float32).copy()
    r = r_patch.astype(np.float32)
    h, w = c.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    cx, cy = w // 2, h // 2
    R = w * 0.30
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    alpha = np.clip((R + 2.0 - d) / 4.0, 0.0, 1.0)[..., None]
    src = np.roll(r, (int(rng.integers(-1, 2)), int(rng.integers(-1, 2))), axis=(0, 1))
    src = src + rng.normal(0, 3.0, r.shape)
    return np.clip(c * (1.0 - alpha) + src * alpha, 0, 255).astype(np.uint8)


def augment_sequence(r_patch, hist_patches, rng, gone_mode=None):
    r = r_patch.astype(np.uint8).copy()
    hist = [p.astype(np.uint8).copy() for p in hist_patches]
    if len(hist) < HISTORY:
        while len(hist) < HISTORY:
            hist.insert(0, hist[0].copy())
    hist = hist[-HISTORY:]
    if gone_mode == 'last':
        hist[-1] = _replace_center_with_ref(hist[-1], r, rng)
    elif gone_mode == 'trail':
        hist[-1] = _replace_center_with_ref(hist[-1], r, rng)
        hist[-2] = _replace_center_with_ref(hist[-2], r, rng)
    elif gone_mode == 'all':
        hist = [_replace_center_with_ref(p, r, rng) for p in hist]

    r_f = r.astype(np.float32)
    base_gain = float(1.0 + rng.uniform(-0.18, 0.18))
    base_bias = float(rng.uniform(-14, 14))
    r_f = r_f * base_gain + base_bias
    out_hist = []
    for p in hist:
        g = base_gain * (1.0 + rng.uniform(-0.05, 0.05))
        b = base_bias + rng.uniform(-5, 5)
        q = p.astype(np.float32) * g + b
        sigma = float(rng.uniform(0.0, 6.0))
        if sigma > 0:
            q += rng.normal(0, sigma, q.shape)
        q = np.clip(q, 0, 255).astype(np.uint8)
        if rng.random() < 0.6:
            q = _rain_overlay(q, rng, 0.5)
        out_hist.append(q)
    r = np.clip(r_f + rng.normal(0, float(rng.uniform(0, 3.0)), r.shape), 0, 255).astype(np.uint8)
    if rng.random() < 0.5:
        r = _rain_overlay(r, rng, 0.4)
    return r, out_hist
