"""Fine-tune the landing-position model on hard/night fishing-spot recordings.

Uses accepted casts from hard_spot session videos + traces (where the landing
model / hand-off lock was correct) and failed casts' wrong-lock locations are
avoided.  Mixes original capture scenes so other views do not regress.
"""
import argparse
import bisect
import glob
import json
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from landing_model import (  # noqa: E402
    extract_features, locate_landing, load_landing_model, FEATURE_DIM,
)
from train_bite_model import TinyMLP  # noqa: E402
from train_hard_spot import build_casts, load_trace, nearest_state  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sessions', default='local_artifacts/hard_spot/session_*')
    ap.add_argument('--base', default=os.path.join(HERE, 'weights', 'landing_model.npz'))
    ap.add_argument('--out', default='local_artifacts/hard_spot/landing_model_hard.npz')
    ap.add_argument('--epochs', type=int, default=80)
    ap.add_argument('--hidden', type=int, default=64)
    ap.add_argument('--seed', type=int, default=31)
    args = ap.parse_args()
    X, y = [], []
    validation = []  # (session, frame, ref, roi, true small xy)
    # original captured scenes for regression protection
    from train_landing import _get_capture_data, _make_samples
    captures = sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', '*', 'capture.npz')))
    water_bg, sprites, real = _get_capture_data(captures)
    rng = np.random.default_rng(args.seed)
    if water_bg and sprites:
        Xo, yo = _make_samples(water_bg, sprites, real, rng)
        X.extend(list(Xo)); y.extend(list(yo))
        print('original samples', len(Xo))
    for sess in sorted(glob.glob(os.path.join(ROOT, args.sessions))):
        if not os.path.isdir(sess):
            continue
        tp = None
        for c in reversed(sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', 'trace', '*')),
                                 key=os.path.getmtime)):
            tpath = os.path.join(c, 'trace.jsonl')
            if not os.path.isfile(tpath):
                continue
            try:
                first = json.loads(open(tpath, encoding='utf-8').readline())['ts']
            except Exception:
                continue
            ti = json.load(open(os.path.join(sess, 'times.json'), encoding='utf-8'))
            if abs(first - ti['t0']) < 5.0:
                tp = c; break
        if tp is None:
            print('skip no trace', sess); continue
        tinfo = json.load(open(os.path.join(sess, 'times.json'), encoding='utf-8'))
        t0 = tinfo['t0']; vtimes = tinfo['times']
        rows = load_trace(tp, t0)
        rt = [r['ts'] for r in rows]
        casts = build_casts(rows)
        accepted = [c for c in casts if c['accepted']]
        if not accepted:
            print('no accepted casts in', sess); continue
        # Pass 1: waiting refs per accepted cast
        refs = {c['id']: [] for c in accepted}
        cap = cv2.VideoCapture(os.path.join(sess, 'game.mp4'))
        fi = 0
        while True:
            ok, fr = cap.read()
            if not ok or fi >= len(vtimes):
                break
            ts = vtimes[fi]; fi += 1
            if fr.shape[1] != 1280 or fr.shape[0] != 720:
                fr = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
            r = nearest_state(rows, rt, ts)
            if r.get('state') == 'WAITING':
                for c in accepted:
                    if c['start'] - 12.0 <= r['_t'] <= c['start'] + 0.2:
                        roi = c['roi']
                        box = (max(0, int(roi[0] * 1280) - 60),
                               max(0, int(roi[1] * 720) - 60),
                               min(1280, int(roi[2] * 1280) + 60),
                               min(720, int(roi[3] * 720) + 60))
                        x0, y0, x1, y1 = box
                        refs[c['id']].append(fr[y0:y1, x0:x1].copy())
                        break
        cap.release()
        ref_small = {}
        for c in accepted:
            arr = refs[c['id']][-30:]
            if not arr:
                continue
            med = np.median(np.stack(arr, axis=0), axis=0).astype(np.uint8)
            roi = c['roi']
            x0, y0 = max(0, int(roi[0] * 1280) - 60), max(0, int(roi[1] * 720) - 60)
            ref = np.zeros((720, 1280, 3), np.uint8)
            ref[y0:y0 + med.shape[0], x0:x0 + med.shape[1]] = med
            ref_small[c['id']] = ref
        # Pass 2: extract positive/negative patches at floating frames
        cap = cv2.VideoCapture(os.path.join(sess, 'game.mp4'))
        fi = 0; per_cast_count = {c['id']: 0 for c in accepted}
        while True:
            ok, fr = cap.read()
            if not ok or fi >= len(vtimes):
                break
            ts = vtimes[fi]; fi += 1
            if fr.shape[1] != 1280 or fr.shape[0] != 720:
                fr = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
            t = ts - t0
            c_use = None
            for c in accepted:
                if (c['id'] in ref_small and c['lock_t'] + 0.1 <= t <=
                        (c['hook_t'] - 0.5 if c['hook_t'] is not None else c['end'])):
                    c_use = c; break
            if c_use is None:
                continue
            cnt = per_cast_count[c_use['id']]
            if cnt >= 10:
                continue
            per_cast_count[c_use['id']] = cnt + 1
            lx = float(c_use['lx']); ly = float(c_use['ly'])
            # trace x/y can be full-res; normalize to 1280 coords
            if lx > 1280 or ly > 720:
                lx /= 2.0; ly /= 2.0
            ref = ref_small[c_use['id']]
            X.append(extract_features(fr, ref, lx, ly)); y.append(1.0)
            roi = c_use['roi']
            for k in range(8):
                nx = float(rng.uniform(roi[0] * 1280, roi[2] * 1280))
                ny = float(rng.uniform(roi[1] * 720, roi[3] * 720))
                if abs(nx - lx) < 9 and abs(ny - ly) < 9:
                    continue
                X.append(extract_features(fr, ref, nx, ny)); y.append(0.0)
                # dark / brightness augmentation
                g = float(rng.uniform(0.75, 1.25))
                fr2 = np.clip(fr.astype(np.float32) * g + rng.normal(0, 2.0, fr.shape),
                              0, 255).astype(np.uint8)
                X.append(extract_features(fr2, ref, nx, ny)); y.append(0.0)
            validation.append((os.path.basename(sess), fr.copy(), ref.copy(),
                               roi, (lx, ly), c_use['id']))
        cap.release()
        print('session', os.path.basename(sess), 'accepted casts', len(accepted),
              'frames sampled', sum(per_cast_count.values()))
    X = np.stack(X).astype(np.float32); y = np.array(y, np.float32)
    print('total train samples', len(X), 'pos', int(y.sum()))
    old = np.load(args.base)
    mean = old['mean'].astype(np.float32); std = old['std'].astype(np.float32)
    hidden = int(old['W1'].shape[1])
    model = TinyMLP(FEATURE_DIM, hidden=hidden, seed=args.seed)
    model.W1 = old['W1'].astype(np.float32).copy(); model.b1 = old['b1'].astype(np.float32).copy()
    model.W2 = old['W2'].astype(np.float32).copy(); model.b2 = old['b2'].astype(np.float32).copy()
    Xn = (X - mean) / std
    rng2 = np.random.default_rng(args.seed)
    n = len(Xn)
    for ep in range(args.epochs):
        idx = rng2.permutation(n)
        for s in range(0, n, 64):
            sel = idx[s:s + 64]
            lr = 0.0012 * (0.25 + 0.75 * (1 - ep / max(1, args.epochs - 1)))
            model.train_step(Xn[sel], y[sel], lr=lr, wd=2e-4)
    p = model.predict_proba(X, mean, std)
    print('train acc', float(((p >= 0.5) == (y > 0.5)).mean()))
    lm = {'W1': model.W1, 'b1': model.b1, 'W2': model.W2, 'b2': model.b2,
          'mean': mean, 'std': std}
    # Validate localization on the held frames + original captures
    for name, fr, ref, roi, truth, cid in validation[:12]:
        res = locate_landing(fr, ref, roi, lm, step=10, refine_step=2)
        if res:
            err = ((res[0] - truth[0]) ** 2 + (res[1] - truth[1]) ** 2) ** 0.5
            print('  %s cast%d truth=(%.1f,%.1f) pred=(%.1f,%.1f) score=%.3f err=%.1f' % (
                name, cid, truth[0], truth[1], res[0], res[1], res[2], err))
    for ci, (fr, ref, lx, ly, roi) in enumerate(real[:2]):
        res = locate_landing(fr, ref, roi, lm, step=10, refine_step=2)
        if res:
            err = ((res[0] - lx) ** 2 + (res[1] - ly) ** 2) ** 0.5
            print('  capture%d truth=(%.1f,%.1f) pred=(%.1f,%.1f) err=%.1f' % (
                ci, lx, ly, res[0], res[1], err))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out, W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=FEATURE_DIM, hidden=hidden,
             version='landing_patch_hard_v1',
             notes='hard/night landing locator fine-tuned')
    print('saved ->', args.out)


if __name__ == '__main__':
    main()
