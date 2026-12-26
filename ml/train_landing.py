"""Train a dedicated bait/bobber LANDING-LOCATION patch scorer.

Features: 4-channel 16x16 local-contrast + pre/post change patch signature.
Training data:
  * real captures (pre-cast water ref + post-cast locked landing point)
  * synthetic bobber sprites composited onto real water textures at random
    landing positions, with current/ripple/brightness/rain/noise variations.
"""
import argparse
import glob
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from landing_model import (  # noqa: E402
    extract_features, locate_landing, FEATURE_DIM, PATCH,
)
from train_bite_model import TinyMLP, evaluate  # noqa: E402
from f76_vision import BobberTracker  # noqa: E402

HALF = PATCH // 2


def _warp(bg, t, vx, vy, amp, freq, phase, rng, bright=1.0):
    h, w = bg.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = vx * t + amp * np.sin(2 * np.pi * (yy * freq + t * 0.13) + phase)
    dy = vy * t + amp * np.cos(2 * np.pi * (xx * freq + t * 0.11) + phase)
    out = cv2.remap(bg, xx + dx, yy + dy, cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REFLECT_101)
    out = np.clip(out.astype(np.float32) * bright +
                  rng.normal(0, 1.5, out.shape), 0, 255).astype(np.uint8)
    return out


def _paste_sprite(bg, sprite, tx, ty, rng, scale=1.0):
    sh = int(round(sprite.shape[0] * scale))
    sp = cv2.resize(sprite, (sh, sh), interpolation=cv2.INTER_LINEAR)
    h, w = bg.shape[:2]
    x0 = int(round(tx)) - sh // 2
    y0 = int(round(ty)) - sh // 2
    out = bg.copy()
    yy, xx = np.mgrid[0:sh, 0:sh].astype(np.float32)
    r = np.sqrt((xx - sh / 2.0 + 0.5) ** 2 + (yy - sh / 2.0 + 0.5) ** 2)
    alpha = np.clip((sh * 0.24 - r) / 3.5, 0.0, 1.0) * 0.92
    for dy in range(sh):
        for dx in range(sh):
            yy_ = y0 + dy; xx_ = x0 + dx
            if yy_ < 0 or yy_ >= h or xx_ < 0 or xx_ >= w:
                continue
            a = alpha[dy, dx]
            if a <= 0:
                continue
            out[yy_, xx_] = np.clip(
                out[yy_, xx_].astype(np.float32) * (1 - a) +
                sp[dy, dx].astype(np.float32) * a, 0, 255).astype(np.uint8)
    return out


def _get_capture_data(captures):
    water_bg = []
    sprites = []
    real = []  # (frame, ref, cx, cy, roi)
    for cp in captures:
        try:
            d = np.load(cp)
            pre = d['pre']; post = d['post']
        except Exception:
            continue
        ref = np.median(np.stack(pre, axis=0), axis=0).astype(np.uint8)
        bt = BobberTracker()
        bt.load_bite_model(os.path.join(HERE, 'weights', 'bite_model.npz'))
        try:
            bt.learn_appearance(pre[-1])
            for fr in pre:
                bt.add_precast_frame(fr)
            bt.reset(); t = 100.0
            for fr in post:
                bt.update(fr, t); t += 0.15
            lk = bt.locked
        except Exception:
            lk = None
        h, w = pre[0].shape[:2]
        rng = np.random.default_rng(5)
        for fr in pre:
            for _ in range(10):
                cx = int(rng.uniform(0.30, 0.86) * w)
                cy = int(rng.uniform(0.48, 0.90) * h)
                cx = max(80, min(w - 80, cx)); cy = max(80, min(h - 80, cy))
                crop = fr[cy - 80:cy + 80, cx - 80:cx + 80].copy()
                if crop.shape[:2] == (160, 160):
                    water_bg.append(crop)
        if lk is not None:
            lx, ly = float(lk[0]), float(lk[1])
            for fr in post:
                # actual bobber patch
                x0 = int(round(lx)) - HALF; y0 = int(round(ly)) - HALF
                if (x0 >= 0 and y0 >= 0 and x0 + PATCH <= w and
                        y0 + PATCH <= h):
                    sprites.append(fr[y0:y0 + PATCH, x0:x0 + PATCH].copy())
                real.append((fr, ref, lx, ly, tuple(bt.roi)))
    return water_bg, sprites, real


def _make_samples(water_bg, sprites, real, rng):
    X, y = [], []
    h_, w_ = 160, 160
    if sprites and water_bg:
        for si in range(90):
            bg = water_bg[int(rng.integers(0, len(water_bg)))].copy()
            sp = sprites[int(rng.integers(0, len(sprites)))]
            vx = float(rng.uniform(-1.8, 1.8)); vy = float(rng.uniform(-1.2, 1.2))
            amp = float(rng.uniform(0.2, 1.4)); freq = float(rng.uniform(0.04, 0.14))
            phase = float(rng.uniform(0, 2 * np.pi)); bright = float(rng.uniform(0.9, 1.1))
            ref = _warp(bg, 0.0, 0, 0, 0, freq, phase, rng, bright)
            # random landing point with 48px margin from canvas edges
            tx = float(rng.uniform(42, w_ - 42)); ty = float(rng.uniform(42, h_ - 42))
            frame = _warp(bg, 1.0, vx, vy, amp, freq, phase, rng, bright)
            frame = _paste_sprite(frame, sp, tx, ty, rng,
                                  scale=float(rng.uniform(0.88, 1.12)))
            # positives (2 nearby jitter) + negatives
            for dx, dy in ((0, 0),):
                X.append(extract_features(frame, ref, tx + dx, ty + dy)); y.append(1.0)
            for _ in range(5):
                nx = float(rng.uniform(38, w_ - 38)); ny = float(rng.uniform(38, h_ - 38))
                if abs(nx - tx) < 12 and abs(ny - ty) < 12:
                    nx += 18 if nx < tx else -18
                X.append(extract_features(frame, ref, nx, ny)); y.append(0.0)
    for fr, ref, lx, ly, roi in real:
        h, w = fr.shape[:2]
        X.append(extract_features(fr, ref, lx, ly)); y.append(1.0)
        for _ in range(4):
            nx = float(rng.uniform(roi[0] * w, roi[2] * w))
            ny = float(rng.uniform(roi[1] * h, roi[3] * h))
            if abs(nx - lx) < 14 and abs(ny - ly) < 14:
                continue
            X.append(extract_features(fr, ref, nx, ny)); y.append(0.0)
    return np.stack(X).astype(np.float32), np.array(y, np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.join(HERE, 'weights', 'landing_model.npz'))
    ap.add_argument('--epochs', type=int, default=90)
    ap.add_argument('--hidden', type=int, default=64)
    ap.add_argument('--seed', type=int, default=5)
    args = ap.parse_args()
    captures = sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', '*', 'capture.npz')))
    if not captures:
        raise SystemExit('no capture.npz sources')
    water_bg, sprites, real = _get_capture_data(captures)
    print('water_bg=%d sprites=%d real_frames=%d' % (
        len(water_bg), len(sprites), len(real)))
    if not water_bg or not sprites:
        raise SystemExit('need water backgrounds and bobber sprites from captures')
    rng = np.random.default_rng(args.seed)
    Xtr, ytr = _make_samples(water_bg, sprites, real, rng)
    rng2 = np.random.default_rng(args.seed + 1000)
    Xte, yte = _make_samples(water_bg, sprites, real, rng2)
    print('train=%d pos=%d | test=%d pos=%d' % (
        len(Xtr), int(ytr.sum()), len(Xte), int(yte.sum())))
    mean = Xtr.mean(axis=0).astype(np.float32)
    std = Xtr.std(axis=0).astype(np.float32); std[std < 1e-5] = 1.0
    model = TinyMLP(FEATURE_DIM, hidden=args.hidden, seed=args.seed)
    Xn = (Xtr - mean) / std
    n = len(Xn)
    for ep in range(args.epochs):
        idx = rng.permutation(n)
        for s in range(0, n, 64):
            sel = idx[s:s + 64]
            lr = 0.004 * (0.3 + 0.7 * (1 - ep / max(1, args.epochs - 1)))
            model.train_step(Xn[sel], ytr[sel], lr=lr, wd=2e-4)
    ev = evaluate(model, mean, std, Xte, yte)
    print('test acc=%.3f prec=%.3f rec=%.3f tp=%d tn=%d fp=%d fn=%d' % (
        ev['acc'], ev['precision'], ev['recall'],
        ev['tp'], ev['tn'], ev['fp'], ev['fn']))
    lm = {'W1': model.W1, 'b1': model.b1, 'W2': model.W2, 'b2': model.b2,
          'mean': mean, 'std': std}
    # Localization evaluation on real captures (post frames vs locked truth)
    for fr, ref, lx, ly, roi in real:
        pass
    # group by capture for one summary per capture
    by_cap = {}
    for fr, ref, lx, ly, roi in real:
        key = round(lx, 1), round(ly, 1)
        if key not in by_cap:
            by_cap[key] = (fr, ref, lx, ly, roi)
    for key, (fr, ref, lx, ly, roi) in by_cap.items():
        res = locate_landing(fr, ref, roi, lm, step=8, refine_step=2)
        if res:
            print('locate truth=(%.1f,%.1f) pred=(%.1f,%.1f) score=%.3f err=%.1f' % (
                lx, ly, res[0], res[1], res[2],
                ((res[0] - lx) ** 2 + (res[1] - ly) ** 2) ** 0.5))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out,
             W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=FEATURE_DIM, hidden=args.hidden,
             version='landing_patch_v1',
             notes='4-channel local contrast/change patch landing locator')
    print('saved ->', args.out)


if __name__ == '__main__':
    main()
