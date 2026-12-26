"""Dedicated bobber/bait LANDING-LOCATION patch scorer (pure NumPy)."""
import numpy as np
import cv2

FEATURE_DIM = 4 * 16 * 16
PATCH = 64


def _crop(frame, cx, cy, size=PATCH):
    h, w = frame.shape[:2]
    half = size // 2
    x0 = int(round(cx)) - half
    y0 = int(round(cy)) - half
    pad_l = max(0, -x0); pad_t = max(0, -y0)
    pad_r = max(0, x0 + size - w); pad_b = max(0, y0 + size - h)
    crop = frame[max(0, y0):min(h, y0 + size),
                 max(0, x0):min(w, x0 + size)]
    if pad_l or pad_t or pad_r or pad_b:
        crop = cv2.copyMakeBorder(crop, pad_t, pad_b, pad_l, pad_r,
                                  cv2.BORDER_REPLICATE)
    return crop


def extract_features(frame, ref, cx, cy):
    """4-channel local-contrast/change patch features -> 1024 dims."""
    cur = _crop(frame, cx, cy)
    rf = _crop(ref, cx, cy)
    cg = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY).astype(np.float32)
    rg = cv2.cvtColor(rf, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lc = cg - cv2.GaussianBlur(cg, (0, 0), 12.0)
    rlc = rg - cv2.GaussianBlur(rg, (0, 0), 12.0)
    dg = lc - rlc
    cd = np.abs(cur.astype(np.float32) - rf.astype(np.float32)).mean(axis=2)
    cd_lc = cd - cv2.GaussianBlur(cd, (0, 0), 12.0)
    center = (cg - float(cv2.GaussianBlur(cg, (0, 0), 20.0).mean()))
    chans = [np.clip(lc / 35.0, -1.0, 1.0),
             np.clip(dg / 30.0, -1.0, 1.0),
             np.clip(cd_lc / 30.0, -1.0, 1.0),
             np.clip(center / 60.0, -1.0, 1.0)]
    out = []
    for ch in chans:
        small = cv2.resize(ch, (16, 16), interpolation=cv2.INTER_AREA)
        out.append(small.reshape(-1))
    return np.concatenate(out).astype(np.float32)


def load_landing_model(path):
    try:
        z = np.load(path)
        return {
            'W1': z['W1'].astype(np.float32),
            'b1': z['b1'].astype(np.float32),
            'W2': z['W2'].astype(np.float32),
            'b2': z['b2'].astype(np.float32),
            'mean': z['mean'].astype(np.float32),
            'std': z['std'].astype(np.float32),
            'path': str(path),
        }
    except Exception:
        return None


def _score_batch(model, feats):
    x = (np.asarray(feats, np.float32) - model['mean']) / model['std']
    a1 = np.maximum(0.0, x @ model['W1'] + model['b1'])
    lg = (a1 @ model['W2'] + model['b2']).reshape(-1)
    return 1.0 / (1.0 + np.exp(-np.clip(lg, -30, 30)))


def locate_landing(frame, ref, roi, model, step=8, refine_step=2):
    """Scan the active ROI for the landing patch; return (x, y, score)."""
    if model is None or frame is None or ref is None:
        return None
    h, w = frame.shape[:2]
    x0 = max(32, int(round(float(roi[0]) * w)))
    x1 = min(w - 32, int(round(float(roi[2]) * w)))
    y0 = max(32, int(round(float(roi[1]) * h)))
    y1 = min(h - 32, int(round(float(roi[3]) * h)))
    if x1 <= x0 or y1 <= y0:
        return None
    xs = list(range(x0, x1 + 1, step))
    ys = list(range(y0, y1 + 1, step))
    if xs[-1] != x1: xs.append(x1)
    if ys[-1] != y1: ys.append(y1)
    feats = []
    pts = []
    for yy in ys:
        for xx in xs:
            feats.append(extract_features(frame, ref, xx, yy))
            pts.append((xx, yy))
    probs = _score_batch(model, np.stack(feats))
    k = int(np.argmax(probs))
    bx, by = pts[k]; best = float(probs[k])
    # local refine around peak
    rxs = sorted(set(max(0, min(w - 1, bx + d)) for d in
                     range(-step, step + 1, refine_step)))
    rys = sorted(set(max(0, min(h - 1, by + d)) for d in
                     range(-step, step + 1, refine_step)))
    rf = []; rp = []
    for yy in rys:
        for xx in rxs:
            rf.append(extract_features(frame, ref, xx, yy))
            rp.append((xx, yy))
    rpr = _score_batch(model, np.stack(rf))
    kk = int(np.argmax(rpr))
    if float(rpr[kk]) >= best * 0.98:
        bx, by = rp[kk]; best = float(rpr[kk])
    return float(bx), float(by), best
