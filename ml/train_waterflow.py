"""Continue training the bite model on ordinary water currents and rapid bait jitter.

The goal: distinguish normal moving/rippled water and fast fake-bobber
fluctuations (label 0) from a real fish pulling the bait under (label 1).

Training data is synthesized from real captured water/bobber patches:
  * water-flow negatives: coherent current + sinusoidal waves + brightness/noise
  * floating-bobber-in-current negatives
  * rapid fake-bait jitter negatives (position/brightness oscillation, no removal)
  * real-disappearance positives (bobber fades/removed while water keeps flowing)

The existing 45-dim feature space, normalization and tiny MLP architecture are
preserved; weights are fine-tuned from the current model.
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

from features import (  # noqa: E402
    patch_stats, cache_centered_patch, features_from_cache, FEATURE_DIM,
    HISTORY, _rain_overlay,
)
from train_bite_model import TinyMLP, evaluate  # noqa: E402
from f76_vision import BobberTracker  # noqa: E402

PATCH = 64
HALF = PATCH // 2


def _flow_frame(seed, t, vx, vy, amp, freq, phase, rng, rain_p=0.08,
                bright=1.0):
    yy, xx = np.mgrid[0:PATCH, 0:PATCH].astype(np.float32)
    dx = (vx * t + amp * np.sin(2 * np.pi * (yy * freq + t * 0.17) + phase))
    dy = (vy * t + amp * np.cos(2 * np.pi * (xx * freq + t * 0.13) + phase * 1.7))
    out = cv2.remap(seed, xx + dx, yy + dy, cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REFLECT_101)
    # slow brightness drift + slight noise (water glints)
    g = bright + 0.05 * np.sin(t * 0.9 + phase)
    out = np.clip(out.astype(np.float32) * g +
                  rng.normal(0.0, 2.0, out.shape), 0, 255).astype(np.uint8)
    if rng.random() < rain_p:
        out = _rain_overlay(out, rng, prob=0.5)
    return out


def _overlay_bobber(bg, sprite, dx, dy, alpha=1.0, bright=1.0):
    """Composite the central bobber sprite onto a flowing background."""
    out = bg.copy()
    h, w = out.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx = w / 2.0 + dx
    cy = h / 2.0 + dy
    r2 = (xx - cx) ** 2 + (yy - cy) ** 2
    mask = np.clip((15.0 - np.sqrt(r2)) / 3.0, 0.0, 1.0) * alpha
    M = np.float32([[1, 0, dx], [0, 1, dy]])
    sp = cv2.warpAffine(sprite, M, (w, h), flags=cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_REPLICATE)
    sp = np.clip(sp.astype(np.float32) * bright, 0, 255)
    m = mask[..., None]
    out = np.clip(out.astype(np.float32) * (1.0 - m) + sp * m, 0, 255)
    return out.astype(np.uint8)


def _extract_water_patches(captures, video_paths, max_water=260):
    patches = []
    bobber_sprites = []
    for cp in captures:
        try:
            d = np.load(cp)
            pre = d['pre']; post = d['post']
        except Exception:
            continue
        rng = np.random.default_rng(1234 + len(patches))
        for fr in pre:
            h, w = fr.shape[:2]
            for _ in range(6):
                cx = int(rng.uniform(0.36, 0.86) * w)
                cy = int(rng.uniform(0.52, 0.90) * h)
                x0 = max(0, min(w - PATCH, cx - HALF))
                y0 = max(0, min(h - PATCH, cy - HALF))
                patches.append(fr[y0:y0 + PATCH, x0:x0 + PATCH].copy())
        # lock and extract bobber sprites
        try:
            bt = BobberTracker()
            bt.load_bite_model(os.path.join(HERE, 'weights', 'bite_model.npz'))
            bt.learn_appearance(pre[-1])
            for fr in pre:
                bt.add_precast_frame(fr)
            bt.reset(); t = 100.0
            for fr in post:
                bt.update(fr, t); t += 0.15
            if bt.locked is not None:
                lx, ly = bt.locked
                for fr in post[::3]:
                    x0 = int(round(lx)) - HALF; y0 = int(round(ly)) - HALF
                    if x0 >= 0 and y0 >= 0 and x0 + PATCH <= fr.shape[1] and y0 + PATCH <= fr.shape[0]:
                        bobber_sprites.append(fr[y0:y0 + PATCH, x0:x0 + PATCH].copy())
        except Exception:
            pass
    for vp in video_paths:
        cap = cv2.VideoCapture(vp)
        if not cap.isOpened():
            continue
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        picks = set(int(i * max(0, n - 1) / 60) for i in range(60)) if n > 0 else set()
        idx = 0
        kept = 0
        rng = np.random.default_rng(99 + len(patches))
        while kept < 40:
            ok, fr = cap.read()
            if not ok:
                break
            if picks and idx not in picks:
                idx += 1
                continue
            fr = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
            for _ in range(3):
                cx = int(rng.uniform(0.32, 0.88) * 1280)
                cy = int(rng.uniform(0.50, 0.88) * 720)
                x0 = max(0, min(1280 - PATCH, cx - HALF))
                y0 = max(0, min(720 - PATCH, cy - HALF))
                patches.append(fr[y0:y0 + PATCH, x0:x0 + PATCH].copy())
                kept += 1
            idx += 1
        cap.release()
    patches = patches[:max_water]
    return patches, bobber_sprites


def _make_sequence(kind, water_patches, sprites, rng, n_tail=10):
    """Return ref, frames(list), labels(list) and base stats."""
    if not water_patches:
        raise RuntimeError('no water patches')
    seed = water_patches[int(rng.integers(0, len(water_patches)))].copy()
    vx = float(rng.uniform(-3.2, 3.2)); vy = float(rng.uniform(-2.4, 2.4))
    amp = float(rng.uniform(0.4, 2.8))
    freq = float(rng.uniform(0.035, 0.12))
    phase = float(rng.uniform(0, 2 * np.pi))
    bright = float(rng.uniform(0.85, 1.15))
    n_stable = 6 if kind != 'flow' else 0
    total = n_stable + n_tail + 2
    frames = []
    for i in range(total):
        fr = _flow_frame(seed, i, vx, vy, amp, freq, phase, rng, bright=bright)
        if kind in ('bobber_flow', 'bobber_rapid', 'bob_dip', 'bob_sway', 'gone'):
            if sprites:
                sp = sprites[int(rng.integers(0, len(sprites)))]
                if i < n_stable:
                    dx = float(rng.normal(0, 0.35)); dy = float(rng.normal(0, 0.35))
                    br = 1.0
                elif kind == 'bobber_rapid':
                    # fast fake-bait jitter: position + brightness oscillation,
                    # but the bobber never disappears
                    t = i - n_stable
                    dx = float(3.2 * np.sin(t * 1.9 + phase))
                    dy = float(4.5 * np.sin(t * 2.7 + phase * 0.7))
                    br = float(1.0 + 0.22 * np.sin(t * 2.3 + phase))
                elif kind == 'bob_dip':
                    # brief shallow nibble dips: down 2-4 px + darken briefly,
                    # always comes back (never a full disappearance)
                    t = i - n_stable
                    cyc = t % 6
                    if cyc in (2, 3):
                        dx = float(0.8 * np.sin(phase))
                        dy = float(2.5 + (1.5 if cyc == 2 else 0.5))
                        br = 0.62 if cyc == 2 else 0.78
                    else:
                        dx = float(rng.normal(0, 0.4)); dy = float(rng.normal(0, 0.4))
                        br = 1.0
                elif kind == 'bob_sway':
                    # gentle side-to-side bait drift with slight wobble
                    t = i - n_stable
                    dx = float(4.0 * np.sin(t * 1.25 + phase))
                    dy = float(1.6 * np.cos(t * 1.7 + phase))
                    br = float(1.0 + 0.08 * np.sin(t * 1.8 + phase))
                elif kind == 'gone':
                    t = i - n_stable
                    if t >= 2:
                        frames.append(fr)
                        continue
                    dx = 0.0; dy = float(1.5 * t)
                    br = 1.0 - 0.55 * t
                else:
                    dx = float(rng.normal(0, 0.5)); dy = float(rng.normal(0, 0.5))
                    br = 1.0
                fr = _overlay_bobber(fr, sp, dx, dy, alpha=1.0, bright=br)
        frames.append(fr)
    labels = ['ignore'] * total
    if kind == 'gone':
        for i in range(n_stable + 2, total):
            labels[i] = 'gone'
        for i in range(n_stable + 1, n_stable + 2):
            # first disappearance frame is transitional
            labels[i] = 'ignore'
    elif kind == 'flow':
        for i in range(3, total):
            labels[i] = 'alive'
    else:
        for i in range(n_stable, total):
            labels[i] = 'alive'
    # baseline: statistics of the first 6 frames (warmup or flow start)
    stats = [patch_stats(seed, fr) for fr in frames]
    base_idx = list(range(0, min(6, total)))
    base = tuple(float(np.median([stats[k][j] for k in base_idx]))
                 for j in range(8))
    base = (base[0], base[1], base[2], base[4], base[5], base[6], base[7])
    labels[0:n_stable] = ['ignore'] * n_stable
    return seed, frames, labels, stats, base


def build_flow_dataset(water_patches, sprites, rng, n_each=100):
    """Create feature rows for water/current/rapid-jitter vs disappearance."""
    kinds = ['flow', 'bobber_flow', 'bobber_rapid', 'bob_dip',
             'bob_sway', 'gone']
    counts = {'flow': n_each, 'bobber_flow': n_each,
              'bobber_rapid': n_each, 'bob_dip': n_each,
              'bob_sway': max(20, n_each // 2),
              'gone': max(30, n_each // 2)}
    X, y, groups = [], [], []
    for kind in kinds:
        for si in range(counts[kind]):
            seed, frames, labels, stats, base = _make_sequence(
                kind, water_patches, sprites, rng)
            # cache centered vectors + stats
            cents = [cache_centered_patch(fr) for fr in frames]
            for i, lab in enumerate(labels):
                if lab == 'ignore' or i < HISTORY - 1:
                    continue
                hs = stats[max(0, i - HISTORY + 1):i + 1]
                hc = cents[max(0, i - HISTORY + 1):i + 1]
                while len(hs) < HISTORY:
                    hs.insert(0, hs[0]); hc.insert(0, hc[0])
                feat = features_from_cache(hs, hc, base)
                X.append(feat)
                y.append(1.0 if lab == 'gone' else 0.0)
                groups.append((kind, si))
    return (np.stack(X).astype(np.float32), np.array(y, np.float32), groups)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default=os.path.join(HERE, 'weights', 'bite_model.npz'),
                    help='existing weights to fine-tune from')
    ap.add_argument('--out', default=os.path.join(HERE, 'weights', 'bite_model.npz'))
    ap.add_argument('--epochs', type=int, default=35)
    ap.add_argument('--lr', type=float, default=0.0012)
    ap.add_argument('--hidden', type=int, default=32)
    ap.add_argument('--seed', type=int, default=11)
    ap.add_argument('--n-each', type=int, default=90,
                    help='generated sequences per flow/bobber/jitter class')
    ap.add_argument('--captures', default='')
    ap.add_argument('--videos', default='')
    args = ap.parse_args()

    cap_glob = args.captures or os.path.join(ROOT, 'local_artifacts', '*', 'capture.npz')
    captures = sorted(glob.glob(cap_glob))
    vid_glob = args.videos or os.path.join(ROOT, 'docs', 'media', '*full.mp4')
    videos = sorted(glob.glob(vid_glob))
    # also local test videos (not tracked)
    videos += sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', 'test_*.mp4')))
    water, sprites = _extract_water_patches(captures, videos)
    print('water patches=%d bobber sprites=%d captures=%d videos=%d' % (
        len(water), len(sprites), len(captures), len(videos)))
    if not water:
        raise SystemExit('no water texture sources found')

    rng = np.random.default_rng(args.seed)
    Xtr, ytr, gtr = build_flow_dataset(water, sprites, rng, n_each=args.n_each)
    rng_te = np.random.default_rng(args.seed + 1000)
    Xte, yte, gte = build_flow_dataset(water, sprites, rng_te,
                                       n_each=max(15, args.n_each // 5))
    print('train samples=%d (pos=%d) test=%d (pos=%d)' % (
        len(Xtr), int(ytr.sum()), len(Xte), int(yte.sum())))

    old = np.load(args.base)
    W1, b1, W2, b2 = (old['W1'].astype(np.float32), old['b1'].astype(np.float32),
                      old['W2'].astype(np.float32), old['b2'].astype(np.float32))
    mean, std = old['mean'].astype(np.float32), old['std'].astype(np.float32)
    old_model = TinyMLP(FEATURE_DIM, hidden=int(W1.shape[1]), seed=args.seed)
    old_model.W1, old_model.b1 = W1.copy(), b1.copy()
    old_model.W2, old_model.b2 = W2.copy(), b2.copy()
    hidden = int(W1.shape[1])
    model = TinyMLP(FEATURE_DIM, hidden=hidden, seed=args.seed)
    model.W1, model.b1 = W1.copy(), b1.copy()
    model.W2, model.b2 = W2.copy(), b2.copy()

    # cache standardized copies
    Xn = (Xtr - mean) / std
    n = len(Xn)
    lr0 = args.lr
    for ep in range(args.epochs):
        idx = rng.permutation(n)
        for s in range(0, n, 64):
            sel = idx[s:s + 64]
            lr = lr0 * (0.3 + 0.7 * (1.0 - ep / max(1, args.epochs - 1)))
            model.train_step(Xn[sel], ytr[sel], lr=lr, wd=2e-4)

    def report(tag, mdl):
        prob = mdl.predict_proba(Xte, mean, std)
        pred = prob >= 0.5
        out = {}
        for kind in ('flow', 'bobber_flow', 'bobber_rapid', 'bob_dip',
                     'bob_sway', 'gone'):
            sel = [i for i, (k, _) in enumerate(gte) if k == kind]
            if not sel:
                continue
            yk = yte[sel].astype(bool); pk = pred[sel]
            if kind == 'gone':
                out[kind] = 'recall=%.3f' % (pk.mean() if len(pk) else 0)
            else:
                out[kind] = 'fp=%.3f' % (pk.mean() if len(pk) else 0)
        print(tag, out)

    report('OLD', old_model)
    report('NEW', model)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out,
             W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=FEATURE_DIM,
             patch_size=PATCH, history=HISTORY,
             feature_version='gray_motion_v1',
             hidden=hidden, threshold=0.5,
             notes='water-flow/rapid-jitter fine-tuned bite model')
    print('saved ->', args.out)


if __name__ == '__main__':
    main()
