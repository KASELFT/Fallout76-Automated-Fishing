"""Train a tiny A/D minigame policy (behavior cloning + simulator + real traces).

Actions: 0=release, 1=A (decrease wedge angle), 2=D (increase wedge angle).
The policy observes the same 16 features as ml/minigame_model.py and can be
used at runtime with a confidence threshold + hand-controller fallback.
"""
import argparse
import glob
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from minigame_model import (  # noqa: E402
    build_features, wrap_deg, FEATURE_DIM, ACTION_RELEASE, ACTION_A, ACTION_D,
)


def expert_action(fa, wa, fvel, wvel, half, held, fast, rate):
    lead = min(0.12, 0.045 + abs(fvel) * 0.0007)
    fa_pred = fa + fvel * lead
    err = wrap_deg(fa_pred - wa)
    tol = max(1.5, min(5.5, half * (0.20 if fast else 0.26)))
    pred = wrap_deg(err - wvel * 0.035)
    if abs(err) <= tol:
        return ACTION_RELEASE
    if held == 'A' or held == 'D':
        sign = 1 if held == 'D' else -1
        if err * sign < 0.0:
            return ACTION_RELEASE
        if abs(pred) <= tol * (0.35 if fast else 0.55):
            return ACTION_RELEASE
        return ACTION_D if sign > 0 else ACTION_A
    if abs(err) > tol + (0.5 if fast else 1.5):
        return ACTION_D if err > 0.0 else ACTION_A
    return ACTION_RELEASE


def make_obs(sim):
    lead = min(0.12, 0.045 + abs(sim.omega) * 0.0007)
    err = wrap_deg(sim.fish - sim.theta)
    err_pred = wrap_deg(sim.fish + sim.omega * lead - sim.theta)
    wvel = (sim.rate if sim.held == 'D' else
            (-sim.rate if sim.held == 'A' else 0.0))
    fast = abs(sim.omega) >= 55.0
    return dict(err=err, err_pred=err_pred, fvel=sim.omega, wvel=wvel,
                half=sim.half, progress=sim.p, held=sim.held, fast=fast,
                rate=sim.rate)


def feats_from_obs(o):
    return build_features(o['err'], o['err_pred'], o['fvel'], o['wvel'],
                          o['half'], o['progress'], o['held'], o['fast'],
                          o['rate'])


class Sim:
    def __init__(self, rng):
        self.rng = rng
        self.theta = float(rng.uniform(0, 360))
        self.fish = self.theta + float(rng.uniform(-70, 70))
        self.p = float(rng.uniform(0.22, 0.46))
        self.half = float(rng.uniform(18, 27))
        self.rate = float(rng.uniform(84, 108))
        self.held = ''
        self.steps = 0
        self.phase = float(rng.uniform(0, 2 * np.pi))
        self.base_amp = float(rng.uniform(18, 75))
        self.base_freq = float(rng.uniform(0.35, 1.3))
        self.omega = 0.0
        self.spurt = 0
        self.dt = 0.05

    def step(self, action):
        self.held = ('A' if action == ACTION_A else
                     ('D' if action == ACTION_D else ''))
        if self.held == 'D':
            self.theta += self.rate * self.dt
        elif self.held == 'A':
            self.theta -= self.rate * self.dt
        # smooth fish motion + occasional fast spurt / direction reversal
        self.phase += 2 * np.pi * self.base_freq * self.dt
        target_w = self.base_amp * math.sin(self.phase)
        if self.spurt > 0:
            self.spurt -= 1
            target_w += 60.0 * math.sin(self.phase * 2.1)
        elif self.rng.random() < 0.015:
            self.spurt = int(self.rng.integers(4, 12))
        self.omega = float(np.clip(0.86 * self.omega + 0.14 * target_w +
                                   self.rng.normal(0, 7.0), -145, 145))
        self.fish += self.omega * self.dt
        err_abs = abs(wrap_deg(self.fish - self.theta))
        covered = err_abs <= self.half * 0.95
        if covered:
            self.p += 0.0040
        else:
            self.p -= 0.0065
        self.p = float(np.clip(self.p, 0.0, 1.0))
        self.steps += 1
        done = self.p >= 0.995 or self.p <= 0.02 or self.steps >= 260
        return done, self.p >= 0.995


def collect_sim_data(rng, episodes=260, explore=0.14):
    X, y = [], []
    for _ in range(episodes):
        sim = Sim(rng)
        done = False
        while not done:
            o = make_obs(sim)
            lab = expert_action(o['err'] + 0.0, 0.0, 0.0, 0.0, 0, '', False, 0) if False else None
            # expert action on raw state using predicted angle
            hand = expert_action(sim.fish, sim.theta, o['fvel'], o['wvel'],
                                 o['half'], o['held'], o['fast'], o['rate'])
            X.append(feats_from_obs(o))
            y.append(hand)
            # Sensor-noise augmentation: the wedge detector/angle estimate
            # can jitter by a few degrees on bright water.
            if rng.random() < 0.12:
                o2 = dict(o)
                o2['err'] = o['err'] + float(rng.normal(0, 4.0))
                o2['err_pred'] = o['err_pred'] + float(rng.normal(0, 4.0))
                o2['fvel'] = o['fvel'] + float(rng.normal(0, 8.0))
                o2['wvel'] = o['wvel'] + float(rng.normal(0, 10.0))
                X.append(feats_from_obs(o2))
                y.append(hand)
            if rng.random() < explore:
                act = int(rng.integers(0, 3))
            else:
                act = hand
            done, ok = sim.step(act)
    return np.stack(X).astype(np.float32), np.array(y, np.int64)


def collect_trace_data(pattern):
    X, y = [], []
    files = sorted(glob.glob(pattern))
    for fp in files:
        prev_key = ''
        rows = []
        try:
            for line in open(fp, encoding='utf-8', errors='ignore'):
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
        except Exception:
            continue
        for r in rows:
            if r.get('state') != 'MINIGAME' or not r.get('fish') or not r.get('ctrl'):
                prev_key = ''
                continue
            c = r['ctrl']; fish = r['fish']
            mode = str(c.get('mode', ''))
            if 'sweep' in mode or 'recalib' in mode or c.get('vanilla_sweep') or c.get('vanilla_recalib'):
                prev_key = str(c.get('vanilla_key') or '')
                continue
            if c.get('vanilla_sector_deg') is None or not mode.startswith('vanilla_hold'):
                prev_key = str(c.get('vanilla_key') or '')
                continue
            fa = float(fish.get('angle_deg', 0.0))
            wa = float(c.get('vanilla_sector_deg', 0.0))
            fvel = float(c.get('vanilla_fish_vel') or 0.0)
            wvel = float(c.get('vanilla_vel') or 0.0)
            if c.get('vanilla_fish_pred_deg') is not None:
                fpred = float(c.get('vanilla_fish_pred_deg'))
            else:
                lead = min(0.12, 0.045 + abs(fvel) * 0.0007)
                fpred = fa + fvel * lead
            err = wrap_deg(fa - wa)
            err_pred = wrap_deg(fpred - wa)
            half = float(c.get('vanilla_half_deg') or 25.0)
            prog = float(fish.get('progress', 0.0))
            fast = bool(c.get('vanilla_fast_fish', abs(fvel) >= 55.0))
            rate = float(c.get('vanilla_rate') or 95.0)
            key = c.get('vanilla_key')
            lab = (ACTION_A if key == 'A' else
                   (ACTION_D if key == 'D' else ACTION_RELEASE))
            X.append(build_features(err, err_pred, fvel, wvel, half, prog,
                                    prev_key or None, fast, rate))
            y.append(lab)
            prev_key = str(key or '')
    return (np.stack(X).astype(np.float32) if X else np.zeros((0, FEATURE_DIM), np.float32),
            np.array(y, np.int64))


class PolicyMLP:
    def __init__(self, dim, hidden=48, classes=3, seed=3):
        rng = np.random.default_rng(seed)
        self.W1 = (rng.standard_normal((dim, hidden)) * np.sqrt(2.0 / dim)).astype(np.float32)
        self.b1 = np.zeros(hidden, dtype=np.float32)
        self.W2 = (rng.standard_normal((hidden, classes)) * np.sqrt(1.0 / hidden)).astype(np.float32)
        self.b2 = np.zeros(classes, dtype=np.float32)
        self.m = [np.zeros_like(p) for p in self.params()]
        self.v = [np.zeros_like(p) for p in self.params()]
        self.t = 0

    def params(self):
        return [self.W1, self.b1, self.W2, self.b2]

    def probs(self, x, mean, std):
        xn = (x - mean) / std
        a1 = np.maximum(0.0, xn @ self.W1 + self.b1)
        lg = a1 @ self.W2 + self.b2
        lg = lg - lg.max(axis=1, keepdims=True)
        e = np.exp(np.clip(lg, -30, 30))
        return e / e.sum(axis=1, keepdims=True), a1

    def train_step(self, xb, yb, lr=0.003, wd=2e-4):
        n = len(xb)
        prob, a1 = self.probs_prime(xb)
        classes = [0, 1, 2]
        cw = np.array([n / max(1.0, (yb == c).sum() * 3.0) for c in classes],
                      dtype=np.float32)
        oh = np.zeros((n, 3), dtype=np.float32); oh[np.arange(n), yb] = 1.0
        dlog = (prob - oh) * cw[None, :] / n
        gW2 = a1.T @ dlog
        gb2 = dlog.sum(axis=0)
        da1 = dlog @ self.W2.T
        dz1 = da1 * (a1 > 0).astype(np.float32)
        gW1 = xb.T @ dz1
        gb1 = dz1.sum(axis=0)
        grads = [gW1 + wd * self.W1, gb1, gW2 + wd * self.W2, gb2]
        self.t += 1
        for p, g, m, v in zip(self.params(), grads, self.m, self.v):
            m[:] = 0.9 * m + 0.1 * g
            v[:] = 0.999 * v + 0.001 * (g * g)
            p -= lr * (m / (1 - 0.9 ** self.t)) / (np.sqrt(v / (1 - 0.999 ** self.t)) + 1e-8)

    def probs_prime(self, xb):
        # assumes xb already standardized
        a1 = np.maximum(0.0, xb @ self.W1 + self.b1)
        lg = a1 @ self.W2 + self.b2
        lg = lg - lg.max(axis=1, keepdims=True)
        e = np.exp(np.clip(lg, -30, 30))
        return e / e.sum(axis=1, keepdims=True), a1


def train_policy(X, y, mean, std, epochs=60, hidden=48, seed=3):
    model = PolicyMLP(FEATURE_DIM, hidden=hidden, seed=seed)
    Xn = ((X - mean) / std).astype(np.float32)
    rng = np.random.default_rng(seed)
    n = len(Xn)
    for ep in range(epochs):
        idx = rng.permutation(n)
        for s in range(0, n, 64):
            sel = idx[s:s + 64]
            lr = 0.003 * (0.35 + 0.65 * (1 - ep / max(1, epochs - 1)))
            model.train_step(Xn[sel], y[sel], lr=lr)
    return model


def eval_closed_loop(mode, model, mean, std, seed=123, episodes=150):
    rng = np.random.default_rng(seed)
    succ = 0; total_steps = 0
    for _ in range(episodes):
        sim = Sim(rng)
        done = False
        while not done:
            o = make_obs(sim)
            hand = expert_action(sim.fish, sim.theta, o['fvel'], o['wvel'],
                                 o['half'], o['held'], o['fast'], o['rate'])
            act = hand
            if mode != 'expert':
                prob, _ = model.probs(feats_from_obs(o)[None, :], mean, std)
                pred = int(np.argmax(prob[0]))
                conf = float(prob[0, pred])
                if mode == 'pure':
                    act = pred
                else:
                    act = pred if conf >= 0.55 else hand
            done, ok = sim.step(act)
        succ += int(ok)
        total_steps += sim.steps
    return succ / max(1, episodes), total_steps / max(1, episodes)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.join(HERE, 'weights', 'minigame_policy.npz'))
    ap.add_argument('--epochs', type=int, default=60)
    ap.add_argument('--sim-episodes', type=int, default=300)
    ap.add_argument('--trace-glob', default='')
    ap.add_argument('--extra-trace-glob', default='')
    ap.add_argument('--seed', type=int, default=3)
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    Xs, ys = collect_sim_data(rng, episodes=args.sim_episodes)
    tglobs = [args.trace_glob] if args.trace_glob else [
        os.path.join(ROOT, 'local_artifacts', 'trace', '*', 'trace.jsonl')]
    Xr, yr = collect_trace_data(tglobs[0])
    if args.extra_trace_glob:
        Xr2, yr2 = collect_trace_data(args.extra_trace_glob)
        if len(Xr2):
            Xr = np.concatenate([Xr, Xr2]) if len(Xr) else Xr2
            yr = np.concatenate([yr, yr2]) if len(yr) else yr2
    if len(Xr):
        # give real traces 2x weight
        Xr2 = np.concatenate([Xr, Xr]); yr2 = np.concatenate([yr, yr])
        X = np.concatenate([Xs, Xr2]); y = np.concatenate([ys, yr2])
    else:
        X, y = Xs, ys
    print('samples: sim=%d real=%d total=%d classes=%s' % (
        len(Xs), len(Xr), len(X),
        np.bincount(y, minlength=3).tolist()))
    mean = X.mean(axis=0).astype(np.float32)
    std = X.std(axis=0).astype(np.float32); std[std < 1e-5] = 1.0
    model = train_policy(X, y, mean, std, epochs=args.epochs, seed=args.seed)
    prob, _ = model.probs(X, mean, std)
    pred = np.argmax(prob, axis=1)
    print('train acc=%.3f' % float((pred == y).mean()))
    if len(Xr):
        pr, _ = model.probs(Xr, mean, std)
        yp = np.argmax(pr, axis=1)
        for c, name in [(0, 'release'), (1, 'A'), (2, 'D')]:
            sel = yr == c
            if sel.any():
                print('  real %-7s recall=%.3f n=%d' % (
                    name, float((yp[sel] == c).mean()), int(sel.sum())))
    e0 = eval_closed_loop('expert', model, mean, std, seed=args.seed + 555, episodes=160)
    e1 = eval_closed_loop('fallback', model, mean, std, seed=args.seed + 555, episodes=160)
    e2 = eval_closed_loop('pure', model, mean, std, seed=args.seed + 555, episodes=160)
    print('sim closed-loop: expert=%.3f/%.1f | policy+fallback=%.3f/%.1f | pure policy=%.3f/%.1f' % (
        e0[0], e0[1], e1[0], e1[1], e2[0], e2[1]))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out,
             W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=FEATURE_DIM, hidden=48,
             version='minigame_policy_v1',
             notes='A/D wedge minigame policy: 0=release,1=A(decrease),2=D(increase)')
    print('saved ->', args.out)


if __name__ == '__main__':
    main()
