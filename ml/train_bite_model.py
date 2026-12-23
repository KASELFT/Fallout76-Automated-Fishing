"""Train a tiny grayscale motion-trajectory bite model (pure NumPy, ~6k params).

Input per frame:
  reference patch R (pre-cast water, grayscale) +
  last 3 current patches around the locked bobber (grayscale trajectory)
No color features are used.

Data layout: ml/data/<sequence>/ref_*.jpg + line_*.jpg
Labels: weak/auto from grayscale water-reference differences, or meta.json
`"weak_labels": "all_alive"` for sequences with no bite.

Usage:
  python ml/train_bite_model.py
  python ml/train_bite_model.py --data ml/data --out ml/weights/bite_model.npz
"""
import argparse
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

from features import (  # noqa: E402
    resize_small, extract_patches, features_from_gray_sequence,
    augment_sequence, patch_stats, FEATURE_DIM, HISTORY,
)
from f76_vision import BobberTracker  # noqa: E402


def load_sequence(seq_dir):
    ref_files = sorted(glob.glob(os.path.join(seq_dir, 'ref_*.jpg')))
    line_files = sorted(glob.glob(os.path.join(seq_dir, 'line_*.jpg')))
    if not ref_files or not line_files:
        raise RuntimeError('missing ref_*/line_* in %s' % seq_dir)
    meta = {}
    mp = os.path.join(seq_dir, 'meta.json')
    if os.path.isfile(mp):
        try:
            meta = json.load(open(mp, encoding='utf-8'))
        except Exception:
            meta = {}
    refs = [resize_small(cv2.imread(f)) for f in ref_files]
    ref_med = np.median(np.stack(refs), axis=0).astype(np.uint8)
    frames = [resize_small(cv2.imread(f)) for f in line_files]
    if meta.get('center'):
        cx, cy = float(meta['center'][0]), float(meta['center'][1])
        lock_idx = int(meta.get('lock_frame', 0))
    else:
        bt = BobberTracker()
        for r in refs:
            bt.add_precast_frame(r)
        bt.learn_appearance(ref_med)
        lock_idx = None
        for i, fr in enumerate(frames):
            bt.update(fr, i * 0.07)
            if bt.locked is not None:
                lock_idx = i
                break
        if bt.locked is None:
            raise RuntimeError('tracker did not lock in %s' % seq_dir)
        cx, cy = bt.locked
    patches = []
    stats = []
    for fr in frames:
        rp, cp = extract_patches(ref_med, fr, cx, cy)
        patches.append((rp, cp))
        stats.append(patch_stats(rp, cp))
    wd = np.array([s[0] for s in stats])
    corr = np.array([s[1] for s in stats])
    peak = np.array([s[2] for s in stats])
    # Match runtime: baseline is the median of the first 6 locked frames.
    base_idx = list(range(lock_idx + 1, min(len(frames), lock_idx + 7)))
    if not base_idx:
        base_idx = list(range(min(len(frames), 6)))
    base_wd = float(np.median(wd[base_idx]))
    base_corr = float(np.median(corr[base_idx]))
    base_peak = float(np.median(peak[base_idx]))
    base_lap = float(np.median([stats[i][4] for i in base_idx]))
    base_grad = float(np.median([stats[i][5] for i in base_idx]))
    base_std = float(np.median([stats[i][6] for i in base_idx]))
    base_mean = float(np.median([stats[i][7] for i in base_idx]))
    labels = ['ignore'] * len(frames)
    if meta.get('weak_labels') == 'explicit' and meta.get('label_ranges'):
        for start, end, lab in meta['label_ranges']:
            for i in range(max(0, int(start)), min(len(frames), int(end) + 1)):
                labels[i] = lab
    elif meta.get('weak_labels') == 'all_alive':
        for i in range(lock_idx + 2, len(frames)):
            labels[i] = 'alive'
    else:
        for idx in range(lock_idx + 2, len(frames)):
            gone = (wd[idx] < base_wd * 0.58 and
                    peak[idx] < base_peak * 0.58)
            alive = wd[idx] > base_wd * 0.45
            if gone:
                labels[idx] = 'gone'
            elif alive:
                labels[idx] = 'alive'
    return {
        'name': os.path.basename(seq_dir),
        'source': str(meta.get('source', '')),
        'cx': cx, 'cy': cy, 'ref': ref_med, 'frames': frames,
        'patches': patches, 'labels': labels,
        'base': (base_wd, base_corr, base_peak, base_lap, base_grad, base_std,
                 base_mean),
    }


def history_at(patches, i):
    start = max(0, i - HISTORY + 1)
    hist = [patches[j][1] for j in range(start, i + 1)]
    while len(hist) < HISTORY:
        hist.insert(0, hist[0])
    return hist


def build_samples(seqs, rng, syn_per_alive=3, aug_per_alive=2, aug_per_gone=2,
                  include_real_gone=True, include_synthetic=True,
                  video_repeat=1):
    X, y = [], []
    for sq in seqs:
        patches = sq['patches']
        base = sq['base']
        src = str(sq.get('source', '')).lower()
        is_video = (sq['name'].startswith(('bite_', 'fake_')) or
                    'video' in src)
        repeat = max(1, int(video_repeat)) if is_video else 1
        for idx, lab in enumerate(sq['labels']):
            if lab == 'ignore' or idx < max(2, HISTORY - 1):
                continue
            rp = patches[idx][0]
            hist = history_at(patches, idx)
            for _rep in range(repeat):
                if lab == 'alive':
                    for _ in range(aug_per_alive):
                        ra, ha = augment_sequence(rp, hist, rng, gone_mode=None)
                        X.append(features_from_gray_sequence(ra, ha, base)); y.append(0)
                    if include_synthetic:
                        for k in range(syn_per_alive):
                            mode = ('last', 'trail', 'all')[(k + _rep) % 3]
                            ra, ha = augment_sequence(rp, hist, rng, gone_mode=mode)
                            X.append(features_from_gray_sequence(ra, ha, base)); y.append(1)
                elif lab == 'gone' and include_real_gone:
                    for _ in range(aug_per_gone):
                        ra, ha = augment_sequence(rp, hist, rng, gone_mode=None)
                        X.append(features_from_gray_sequence(ra, ha, base)); y.append(1)
    return np.stack(X).astype(np.float32), np.array(y, dtype=np.float32)


class TinyMLP:
    def __init__(self, dim, hidden=16, seed=7):
        rng = np.random.default_rng(seed)
        self.W1 = (rng.standard_normal((dim, hidden)) * np.sqrt(2.0 / dim)).astype(np.float32)
        self.b1 = np.zeros(hidden, dtype=np.float32)
        self.W2 = (rng.standard_normal((hidden, 1)) * np.sqrt(1.0 / hidden)).astype(np.float32)
        self.b2 = np.zeros(1, dtype=np.float32)
        self.m = [np.zeros_like(p) for p in self.params()]
        self.v = [np.zeros_like(p) for p in self.params()]
        self.t = 0

    def params(self):
        return [self.W1, self.b1, self.W2, self.b2]

    def forward(self, x):
        z1 = x @ self.W1 + self.b1
        a1 = np.maximum(0, z1)
        logit = (a1 @ self.W2 + self.b2).reshape(-1)
        return logit, a1

    @staticmethod
    def sigmoid(x):
        x = np.clip(x, -30, 30)
        return 1.0 / (1.0 + np.exp(-x))

    def predict_proba(self, x, mean=None, std=None):
        if mean is not None:
            x = (x - mean) / std
        logit, _ = self.forward(x)
        return self.sigmoid(logit)

    def train_step(self, xb, yb, lr=0.005, wd=1e-4):
        n = len(xb)
        logit, a1 = self.forward(xb)
        prob = self.sigmoid(logit)
        pos = max(1.0, float(yb.sum()))
        neg = max(1.0, float((1 - yb).sum()))
        w = np.where(yb > 0.5, n / (2.0 * pos), n / (2.0 * neg)).astype(np.float32)
        dlogit = (prob - yb) * w / n
        gW2 = a1.T @ dlogit.reshape(-1, 1)
        gb2 = np.array([dlogit.sum()], dtype=np.float32)
        da1 = dlogit.reshape(-1, 1) @ self.W2.T
        dz1 = da1 * (a1 > 0).astype(np.float32)
        gW1 = xb.T @ dz1
        gb1 = dz1.sum(axis=0)
        grads = [gW1 + wd * self.W1, gb1, gW2 + wd * self.W2, gb2]
        self.t += 1
        b1, b2, eps = 0.9, 0.999, 1e-8
        for p, g, m, v in zip(self.params(), grads, self.m, self.v):
            m[:] = b1 * m + (1 - b1) * g
            v[:] = b2 * v + (1 - b2) * (g * g)
            m_hat = m / (1 - b1 ** self.t)
            v_hat = v / (1 - b2 ** self.t)
            p -= lr * m_hat / (np.sqrt(v_hat) + eps)
        return self


def train_model(X, y, epochs=100, batch=64, hidden=16, seed=7):
    rng = np.random.default_rng(seed)
    mean = X.mean(axis=0)
    std = X.std(axis=0)
    std[std < 1e-5] = 1.0
    Xn = (X - mean) / std
    model = TinyMLP(X.shape[1], hidden=hidden, seed=seed)
    n = len(Xn)
    for ep in range(epochs):
        idx = rng.permutation(n)
        for s in range(0, n, batch):
            sel = idx[s:s + batch]
            lr = 0.004 * (0.5 + 0.5 * (1.0 - ep / max(1, epochs - 1)))
            model.train_step(Xn[sel], y[sel], lr=lr)
    return model, mean, std


def evaluate(model, mean, std, X, y, threshold=0.5):
    prob = model.predict_proba(X, mean, std)
    pred = (prob >= threshold).astype(np.float32)
    tp = float(((pred == 1) & (y == 1)).sum())
    tn = float(((pred == 0) & (y == 0)).sum())
    fp = float(((pred == 1) & (y == 0)).sum())
    fn = float(((pred == 0) & (y == 1)).sum())
    acc = (tp + tn) / max(1.0, tp + tn + fp + fn)
    prec = tp / max(1.0, tp + fp)
    rec = tp / max(1.0, tp + fn)
    return dict(acc=acc, precision=prec, recall=rec,
                tp=int(tp), tn=int(tn), fp=int(fp), fn=int(fn),
                probs=prob)


def encode_sequence_for_eval(sq):
    X, y, idxs = [], [], []
    patches = sq['patches']
    for i, (rp, _) in enumerate(patches):
        if sq['labels'][i] == 'ignore':
            continue
        hist = history_at(patches, i)
        X.append(features_from_gray_sequence(rp, hist, sq['base']))
        y.append(1.0 if sq['labels'][i] == 'gone' else 0.0)
        idxs.append(i)
    if not X:
        return np.zeros((0, FEATURE_DIM), np.float32), np.zeros((0,), np.float32), []
    return np.stack(X).astype(np.float32), np.array(y, np.float32), idxs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=os.path.join(HERE, 'data'))
    ap.add_argument('--out', default=os.path.join(HERE, 'weights', 'bite_model.npz'))
    ap.add_argument('--epochs', type=int, default=100)
    ap.add_argument('--hidden', type=int, default=16)
    ap.add_argument('--video-repeat', type=int, default=1,
                    help='把视频训练序列（bite_/fake_）的样本重复/增强多少倍')
    ap.add_argument('--seed', type=int, default=7)
    args = ap.parse_args()

    seq_dirs = sorted(d for d in glob.glob(os.path.join(args.data, '*'))
                      if os.path.isdir(d) and glob.glob(os.path.join(d, 'line_*.jpg')))
    seqs = {}
    for d in seq_dirs:
        try:
            sq = load_sequence(d)
        except Exception as e:
            print('skip %s: %s' % (d, e)); continue
        seqs[sq['name']] = sq
        counts = {k: sq['labels'].count(k) for k in ('alive', 'gone', 'ignore')}
        print('seq %-12s center=(%.0f,%.0f) labels=%s' % (
            sq['name'], sq['cx'], sq['cy'], counts))
    if not seqs:
        raise SystemExit('no usable sequences')

    rng = np.random.default_rng(args.seed)
    dry_names = [n for n in seqs if n.startswith('dry')]
    eval_names = [n for n in seqs if not n.startswith('dry')]
    if dry_names and eval_names:
        Xtr, ytr = build_samples([seqs[n] for n in dry_names], rng,
                                 syn_per_alive=3, aug_per_alive=2)
        m_h, mean_h, std_h = train_model(Xtr, ytr, epochs=args.epochs,
                                         hidden=args.hidden, seed=args.seed)
        print('\n[HOLDOUT dry -> others] train=%d' % len(Xtr))
        for n in eval_names:
            Xe, ye, idxs = encode_sequence_for_eval(seqs[n])
            if not len(Xe):
                continue
            ev = evaluate(m_h, mean_h, std_h, Xe, ye)
            print('  %-12s acc=%.3f prec=%.3f rec=%.3f tp=%d tn=%d fp=%d fn=%d' % (
                n, ev['acc'], ev['precision'], ev['recall'],
                ev['tp'], ev['tn'], ev['fp'], ev['fn']))
            if n.startswith('rain'):
                pall = m_h.predict_proba(Xe, mean_h, std_h)
                line = []
                for j, fi in enumerate(idxs):
                    if fi in (73, 75, 76, 77, 78, 80, 83, 84):
                        line.append('%d:%s(%.2f)' % (
                            fi, seqs[n]['labels'][fi][0], pall[j]))
                print('    probs', ' '.join(line))

    Xall, yall = build_samples(list(seqs.values()), rng,
                               syn_per_alive=3, aug_per_alive=2,
                               aug_per_gone=2,
                               video_repeat=args.video_repeat)
    print('\n[FINAL] train samples=%d (pos=%d neg=%d) dim=%d' % (
        len(Xall), int(yall.sum()), int((1 - yall).sum()), Xall.shape[1]))
    model, mean, std = train_model(Xall, yall, epochs=args.epochs,
                                   hidden=args.hidden, seed=args.seed)
    ev = evaluate(model, mean, std, Xall, yall)
    print('  train acc=%.3f precision=%.3f recall=%.3f' % (
        ev['acc'], ev['precision'], ev['recall']))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out,
             W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=Xall.shape[1],
             patch_size=64, history=HISTORY,
             feature_version='gray_motion_v1',
             hidden=args.hidden, threshold=0.5,
             notes='grayscale reference+motion trajectory tiny bite model')
    print('saved model ->', args.out)


if __name__ == '__main__':
    main()
