"""Fine-tune the bite model on a recording from a hard fishing spot.

Uses a recording directory produced by ml/collect_hard_water.py plus the
matching autofish trace to extract:
  * hard negatives: every BOBBERING frame of casts that did NOT enter MINIGAME
    (ordinary water flow + fake bites/floating bobber) and pre-bite frames of
    the successful cast
  * real positives: disappearance frames right before an accepted hook
  * synthetic positives: hard-water histories with the center replaced by the
    water reference (same augment_sequence used by the original trainer)

All 35 blocks of the 7x5 ROI grid are sampled using the same feature/stat
pipeline as runtime.  Fine-tunes the existing weights in place of training from
scratch, preserving the 45-dim feature contract.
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

from features import (  # noqa: E402
    patch_stats, cache_centered_patch, features_from_cache,
    features_from_gray_sequence, augment_sequence, FEATURE_DIM, HISTORY,
)
from train_bite_model import TinyMLP  # noqa: E402

PATCH = 64
COLS, ROWS = 7, 5


def wrap(a):
    return ((a + 180.0) % 360.0) - 180.0


def load_trace(trace_dir, t0):
    rows = []
    for line in open(os.path.join(trace_dir, 'trace.jsonl'), encoding='utf-8', errors='ignore'):
        try:
            r = json.loads(line)
        except Exception:
            continue
        r['_t'] = r['ts'] - t0
        rows.append(r)
    rows.sort(key=lambda r: r['_t'])
    return rows


def build_casts(rows):
    segs = []
    cur = []
    for r in rows:
        if r.get('state') == 'BOBBERING':
            if cur and r['_t'] - cur[-1]['_t'] > 1.0:
                segs.append(cur); cur = []
            cur.append(r)
        elif cur:
            segs.append(cur); cur = []
    if cur:
        segs.append(cur)
    mg_times = [r['_t'] for r in rows if r.get('state') == 'MINIGAME']
    casts = []
    for si, seg in enumerate(segs):
        if len(seg) < 3:
            continue
        start, end = seg[0]['_t'], seg[-1]['_t']
        locked = [(r['bobber'].get('x'), r['bobber'].get('y'),
                   r['bobber'].get('roi'), r['_t'])
                  for r in seg
                  if (r.get('bobber') or {}).get('state') == 'locked'
                  and r['bobber'].get('x') is not None]
        if not locked:
            continue
        xs = sorted(x for x, y, roi, t in locked)
        ys = sorted(y for x, y, roi, t in locked)
        lx = float(xs[len(xs) // 2]); ly = float(ys[len(ys) // 2])
        roi = locked[len(locked) // 2][2] or (0.57, 0.68, 0.69, 0.85)
        lock_t = locked[0][3]
        # accepted cast: MINIGAME starts shortly after BOBBERING ends
        mg_after = [t for t in mg_times if end - 0.2 <= t <= end + 3.0]
        accepted = bool(mg_after)
        bite_rows = [r for r in seg if (r.get('bobber') or {}).get('bite')]
        hook_t = bite_rows[-1]['_t'] if bite_rows else (mg_after[0] if mg_after else None)
        pos_window = None
        if accepted and hook_t is not None:
            pos_window = (hook_t - 0.40, hook_t + 0.30)
        casts.append({
            'id': len(casts), 'start': start, 'end': end, 'lock_t': lock_t,
            'lx': lx, 'ly': ly, 'roi': tuple(roi), 'accepted': accepted,
            'hook_t': hook_t, 'pos_window': pos_window,
            'mg_t': mg_after[0] if mg_after else None,
        })
    return casts


def grid_centers(roi, w, h):
    rx0 = max(0.0, float(roi[0]) * w); rx1 = min(float(w), float(roi[2]) * w)
    ry0 = max(0.0, float(roi[1]) * h); ry1 = min(float(h), float(roi[3]) * h)
    bw = max(1.0, rx1 - rx0); bh = max(1.0, ry1 - ry0)
    half = PATCH / 2.0
    xlo = rx0 + min(half, bw / 2.0); xhi = rx1 - min(half, bw / 2.0)
    ylo = ry0 + min(half, bh / 2.0); yhi = ry1 - min(half, bh / 2.0)
    xs = [xlo + (xhi - xlo) * i / (COLS - 1) for i in range(COLS)]
    ys = [ylo + (yhi - ylo) * j / (ROWS - 1) for j in range(ROWS)]
    return [(x, y) for y in ys for x in xs]


def crop_region(frame, box):
    x0, y0, x1, y1 = box
    h, w = frame.shape[:2]
    ox0 = max(0, x0); oy0 = max(0, y0)
    ox1 = min(w, x1); oy1 = min(h, y1)
    out = frame[oy0:oy1, ox0:ox1]
    pl = ox0 - x0; pt = oy0 - y0
    pr = x1 - ox1; pb = y1 - oy1
    if pl or pt or pr or pb:
        out = cv2.copyMakeBorder(out, pt, pb, pl, pr, cv2.BORDER_REPLICATE)
    return out


def crop_patch(img, cx, cy):
    h, w = img.shape[:2]
    half = PATCH // 2
    x0 = int(round(cx)) - half; y0 = int(round(cy)) - half
    pl = max(0, -x0); pt = max(0, -y0)
    pr = max(0, x0 + PATCH - w); pb = max(0, y0 + PATCH - h)
    c = img[max(0, y0):min(h, y0 + PATCH), max(0, x0):min(w, x0 + PATCH)]
    if pl or pt or pr or pb:
        c = cv2.copyMakeBorder(c, pt, pb, pl, pr, cv2.BORDER_REPLICATE)
    return c


def nearest_state(rows, times, ts):
    i = bisect.bisect_left(times, ts)
    lo = max(0, i - 1); hi = min(len(rows) - 1, i)
    if lo == hi:
        return rows[lo]
    return rows[lo] if abs(rows[lo]['ts'] - ts) <= abs(rows[hi]['ts'] - ts) else rows[hi]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--session', required=True,
                    help='local_artifacts/hard_spot/session_XXXXXXXX_XXXXXX')
    ap.add_argument('--trace', default='')
    ap.add_argument('--base', default=os.path.join(HERE, 'weights', 'bite_model.npz'))
    ap.add_argument('--out', default='local_artifacts/hard_spot/bite_model_hard.npz')
    ap.add_argument('--epochs', type=int, default=70)
    ap.add_argument('--lr', type=float, default=0.0012)
    ap.add_argument('--seed', type=int, default=17)
    ap.add_argument('--synth-per-neg', type=float, default=0.25)
    ap.add_argument('--extra-captures', default='',
                    help='glob of capture.npz files to mix in (default local_artifacts/*/capture.npz)')
    ap.add_argument('--generic-n-each', type=int, default=5,
                    help='extra generic flow/action sequences per class (0=off)')
    ap.add_argument('--save-data', default='',
                    help='save extracted features/labels to this .npz')
    ap.add_argument('--extract-only', action='store_true',
                    help='only extract/save data, do not train')
    ap.add_argument('--combine-glob', default='',
                    help='append other saved hard-spot .npz datasets before training')
    args = ap.parse_args()
    sess = args.session
    times_info = json.load(open(os.path.join(sess, 'times.json'), encoding='utf-8'))
    t0 = times_info['t0']; vtimes = times_info['times']
    trace_dir = args.trace
    if not trace_dir:
        cands = sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', 'trace', '*')),
                       key=os.path.getmtime)
        # newest trace with rows overlapping the recording
        for c in reversed(cands):
            tp = os.path.join(c, 'trace.jsonl')
            if not os.path.isfile(tp):
                continue
            first = None
            for ln in open(tp, encoding='utf-8', errors='ignore'):
                try:
                    first = json.loads(ln)['ts']; break
                except Exception:
                    pass
            if first is not None and abs(first - t0) < 5.0:
                trace_dir = c; break
    print('trace', trace_dir)
    rows = load_trace(trace_dir, t0)
    rt = [r['ts'] for r in rows]
    casts = build_casts(rows)
    print('casts:', [(c['id'], round(c['start'], 1), round(c['end'], 1),
                       c['accepted'], c['pos_window']) for c in casts])

    video = os.path.join(sess, 'game.mp4')
    # Pass 1: collect WAITING ROI crops for pre-cast refs
    cap = cv2.VideoCapture(video)
    cast_by_time = []
    refs = {c['id']: [] for c in casts}
    fi = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if fi >= len(vtimes):
            break
        ts = vtimes[fi]; fi += 1
        r = nearest_state(rows, rt, ts)
        if r.get('state') == 'WAITING':
            # find next cast starting within 5 s
            nxt = None
            for c in casts:
                if c['start'] - 12.0 <= r['_t'] <= c['start'] + 0.2:
                    nxt = c; break
            if nxt is not None:
                w_, h_ = fr.shape[1], fr.shape[0]
                roi = nxt['roi']
                box = (max(0, int(roi[0] * w_) - 50), max(0, int(roi[1] * h_) - 50),
                       min(w_, int(roi[2] * w_) + 50), min(h_, int(roi[3] * h_) + 50))
                refs[nxt['id']].append(crop_region(fr, box))
    cap.release()
    ref_med = {}
    for c in casts:
        arr = refs[c['id']][-40:]
        if arr:
            m = np.median(np.stack(arr, axis=0), axis=0).astype(np.uint8)
            ref_med[c['id']] = m
            print('cast%d ref from %d waiting frames' % (c['id'], len(arr)))
        else:
            print('cast%d NO waiting ref' % c['id'])

    # Decide validation casts: last two casts that are not the accepted cast
    val_ids = set()
    for c in reversed(casts):
        if not c['accepted'] and len(val_ids) < 2:
            val_ids.add(c['id'])
    rng = np.random.default_rng(args.seed)

    # Pass 2: stream video and extract per-block 5-frame feature samples
    cap = cv2.VideoCapture(video)
    Xtr, ytr, gtr, Xva, yva, gva = [], [], [], [], [], []
    cast_states = {}
    for c in casts:
        if c['id'] in ref_med:
            w_, h_ = 1280, 720
            roi = c['roi']
            box = (max(0, int(roi[0] * w_) - 50), max(0, int(roi[1] * h_) - 50),
                   min(w_, int(roi[2] * w_) + 50), min(h_, int(roi[3] * h_) + 50))
            ref_reg = ref_med[c['id']]
            ctrs = grid_centers(roi, w_, h_)
            rel = [(x - box[0], y - box[1]) for x, y in ctrs]
            cast_states[c['id']] = {
                'box': box, 'ref': ref_reg, 'ctrs': rel,
                'blocks': [{'hist': [], 'stats': [], 'cent': [], 'base': None,
                            'bsamp': []} for _ in ctrs],
            }
    fi = 0
    stats_count = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if fi >= len(vtimes):
            break
        ts = vtimes[fi]; fi += 1
        if fr.shape[1] != 1280 or fr.shape[0] != 720:
            fr = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
        # find cast whose locked BOBBERING time overlaps
        cast = None
        for c in casts:
            if c['lock_t'] - 0.15 <= ts - t0 <= c['end'] + 0.1:
                cast = c; break
        if cast is None or cast['id'] not in cast_states:
            continue
        st = cast_states[cast['id']]
        reg = crop_region(fr, st['box'])
        pos = False
        if cast['pos_window'] is not None:
            t = ts - t0
            pos = cast['pos_window'][0] <= t <= cast['pos_window'][1]
        is_val = cast['id'] in val_ids
        for bi, blk in enumerate(st['blocks']):
            cx, cy = st['ctrs'][bi]
            cp = crop_patch(reg, cx, cy)
            rp = crop_patch(st['ref'], cx, cy)
            pst = patch_stats(rp, cp)
            cs = cache_centered_patch(cp)
            blk['hist'].append(cp)
            if len(blk['hist']) > HISTORY:
                blk['hist'] = blk['hist'][-HISTORY:]
            blk['stats'].append(pst)
            if len(blk['stats']) > HISTORY:
                blk['stats'] = blk['stats'][-HISTORY:]
            blk['cent'].append(cs)
            if len(blk['cent']) > HISTORY:
                blk['cent'] = blk['cent'][-HISTORY:]
            if blk['base'] is None:
                blk['bsamp'].append((pst[0], pst[1], pst[2], pst[4], pst[5], pst[6], pst[7]))
                if len(blk['bsamp']) >= 6:
                    arr = np.array(blk['bsamp'], dtype=np.float32)
                    blk['base'] = tuple(float(v) for v in np.median(arr, axis=0))
                    blk['bsamp'] = []
            if blk['base'] is None:
                continue
            feat = features_from_cache(blk['stats'], blk['cent'], blk['base'])
            y = 1.0 if pos else 0.0
            if is_val:
                Xva.append(feat); yva.append(y); gva.append((cast['id'], bi))
            else:
                Xtr.append(feat); ytr.append(y); gtr.append((cast['id'], bi))
            stats_count += 1
            # synthetic hard-water disappearance positives
            if (not pos) and rng.random() < args.synth_per_neg:
                mode = ('last', 'trail', 'all')[int(rng.integers(0, 3))]
                try:
                    ra, ha = augment_sequence(rp, blk['hist'], rng, gone_mode=mode)
                    f2 = features_from_gray_sequence(ra, ha, blk['base'])
                    if is_val:
                        Xva.append(f2); yva.append(1.0); gva.append((cast['id'], bi))
                    else:
                        Xtr.append(f2); ytr.append(1.0); gtr.append((cast['id'], bi))
                except Exception:
                    pass
    cap.release()

    # Mix in other real scenes (pre-cast water = disappearance positives,
    # post-cast floating frames = negatives) so the model does not overfit
    # only to the hard spot.
    cap_glob = args.extra_captures or os.path.join(ROOT, 'local_artifacts', '*', 'capture.npz')
    cap_files = sorted(glob.glob(cap_glob))
    if cap_files:
        try:
            from f76_vision import BobberTracker
        except Exception:
            BobberTracker = None
    for ci, cpfile in enumerate(cap_files if cap_files else []):
        try:
            d = np.load(cpfile)
            pre = d['pre']; post = d['post']
        except Exception:
            continue
        if BobberTracker is None:
            break
        try:
            bt = BobberTracker()
            bt.load_bite_model(args.base)
            bt.load_landing_model(os.path.join(HERE, 'weights', 'landing_model.npz'))
            bt.learn_appearance(pre[-1])
            for fr in pre:
                bt.add_precast_frame(fr)
            bt.reset(); tt = 100.0
            lock_i = None
            for _pi, fr in enumerate(post):
                bt.update(fr, tt); tt += 0.15
                if lock_i is None and bt.locked is not None:
                    lock_i = _pi
            lx, ly = bt.locked if bt.locked is not None else (None, None)
        except Exception:
            lx = ly = None
        if lx is None:
            continue
        ref = np.median(np.stack([cv2.resize(f, (1280, 720), interpolation=cv2.INTER_AREA)
                                  for f in pre], axis=0), axis=0).astype(np.uint8)
        roi = bt.roi
        ctrs = grid_centers(roi, 1280, 720)
        blocks = [{'hist': [], 'stats': [], 'cent': [], 'base': None,
                   'bsamp': []} for _ in ctrs]
        # Replicate runtime exactly: base = first 6 locked frames (from the
        # frame where lock was first acquired), history starts at lock.
        post_r = [cv2.resize(f, (1280, 720), interpolation=cv2.INTER_AREA) for f in post]
        pre_r = [cv2.resize(f, (1280, 720), interpolation=cv2.INTER_AREA) for f in pre]
        li = int(lock_i) if lock_i is not None else 0
        locked_post = post_r[li:]
        # learn base on first 6 locked frames
        for k, fr in enumerate(locked_post[:6]):
            for bi, blk in enumerate(blocks):
                cx, cy = ctrs[bi]
                cp = crop_patch(fr, cx, cy); rp = crop_patch(ref, cx, cy)
                pst = patch_stats(rp, cp)
                blk['bsamp'].append((pst[0], pst[1], pst[2], pst[4], pst[5], pst[6], pst[7]))
        for blk in blocks:
            if len(blk['bsamp']) >= 6:
                arr = np.array(blk['bsamp'], dtype=np.float32)
                blk['base'] = tuple(float(v) for v in np.median(arr, axis=0))
                blk['bsamp'] = []
        # runtime-aligned post negatives + synthetic positives
        for blk in blocks:
            blk['hist'] = []; blk['stats'] = []; blk['cent'] = []
        for fr in locked_post:
            for bi, blk in enumerate(blocks):
                if blk['base'] is None:
                    continue
                cx, cy = ctrs[bi]
                cp = crop_patch(fr, cx, cy); rp = crop_patch(ref, cx, cy)
                pst = patch_stats(rp, cp); cs = cache_centered_patch(cp)
                blk['hist'].append(cp); blk['stats'].append(pst); blk['cent'].append(cs)
                if len(blk['hist']) > HISTORY:
                    blk['hist'] = blk['hist'][-HISTORY:]
                    blk['stats'] = blk['stats'][-HISTORY:]
                    blk['cent'] = blk['cent'][-HISTORY:]
                if blk['base'] is None or len(blk['stats']) < HISTORY:
                    continue
                for _a in range(4):
                    if _a == 0:
                        feat = features_from_cache(blk['stats'], blk['cent'], blk['base'])
                    else:
                        try:
                            ra, ha = augment_sequence(rp, blk['hist'], rng, gone_mode=None)
                            feat = features_from_gray_sequence(ra, ha, blk['base'])
                        except Exception:
                            continue
                    Xtr.append(feat); ytr.append(0.0); gtr.append((100 + ci, bi))
                # synthetic disappearance from the same aligned patches
                for mode in ('last', 'trail', 'all'):
                    try:
                        ra, ha = augment_sequence(rp, blk['hist'], rng, gone_mode=mode)
                        feat = features_from_gray_sequence(ra, ha, blk['base'])
                        Xtr.append(feat); ytr.append(1.0); gtr.append((100 + ci, bi))
                    except Exception:
                        pass
        # pre-cast water frames = real disappearance positives at this center
        for blk in blocks:
            blk['hist'] = []; blk['stats'] = []; blk['cent'] = []
        for fr in pre_r:
            for bi, blk in enumerate(blocks):
                if blk['base'] is None:
                    continue
                cx, cy = ctrs[bi]
                cp = crop_patch(fr, cx, cy); rp = crop_patch(ref, cx, cy)
                pst = patch_stats(rp, cp); cs = cache_centered_patch(cp)
                blk['hist'].append(cp); blk['stats'].append(pst); blk['cent'].append(cs)
                if len(blk['hist']) > HISTORY:
                    blk['hist'] = blk['hist'][-HISTORY:]
                    blk['stats'] = blk['stats'][-HISTORY:]
                    blk['cent'] = blk['cent'][-HISTORY:]
                if len(blk['stats']) >= HISTORY:
                    feat = features_from_cache(blk['stats'], blk['cent'], blk['base'])
                    Xtr.append(feat); ytr.append(1.0); gtr.append((100 + ci, bi))

    # Optional generic water-flow / fake-bait / synthetic-bite data so the
    # hard-spot fine-tune does not forget other scenes.
    if args.generic_n_each > 0:
        try:
            from train_waterflow import _extract_water_patches, build_flow_dataset
            caps = sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', '*', 'capture.npz')))
            vids = sorted(glob.glob(os.path.join(ROOT, 'docs', 'media', '*full.mp4')))
            vids += sorted(glob.glob(os.path.join(ROOT, 'local_artifacts', 'test_*.mp4')))
            water, sprites = _extract_water_patches(caps, vids)
            if water and sprites:
                Xg, yg, _g = build_flow_dataset(water, sprites, rng, n_each=args.generic_n_each)
                Xtr.extend([row for row in Xg]); ytr.extend([float(v) for v in yg])
                gtr.extend([(200, i) for i in range(len(Xg))])
                print('generic added=%d pos=%d' % (len(Xg), int(yg.sum())))
        except Exception as ex:
            print('generic data skipped:', ex)

    Xtr = np.stack(Xtr).astype(np.float32); ytr = np.array(ytr, np.float32)
    Xva = np.stack(Xva).astype(np.float32) if Xva else np.zeros((0, FEATURE_DIM), np.float32)
    yva = np.array(yva, np.float32)
    if args.combine_glob:
        for f in sorted(glob.glob(args.combine_glob)):
            if os.path.abspath(f) == os.path.abspath(args.save_data or ''):
                continue
            try:
                z = np.load(f)
                Xtr = np.concatenate([Xtr, z['Xtr'].astype(np.float32)])
                ytr = np.concatenate([ytr, z['ytr'].astype(np.float32)])
                Xva = np.concatenate([Xva, z['Xva'].astype(np.float32)])
                yva = np.concatenate([yva, z['yva'].astype(np.float32)])
                print('combined', os.path.basename(f), len(z['Xtr']), len(z['Xva']))
            except Exception as ex:
                print('combine skip', f, ex)
    if args.save_data:
        os.makedirs(os.path.dirname(args.save_data) or '.', exist_ok=True)
        np.savez(args.save_data, Xtr=Xtr, ytr=ytr, Xva=Xva, yva=yva)
        print('saved dataset ->', args.save_data)
    if args.extract_only:
        return
    print('samples train=%d pos=%d | val=%d pos=%d | val_casts=%s' % (
        len(Xtr), int(ytr.sum()), len(Xva), int(yva.sum()), sorted(val_ids)))

    old = np.load(args.base)
    mean = old['mean'].astype(np.float32); std = old['std'].astype(np.float32)
    hidden = int(old['W1'].shape[1])
    model = TinyMLP(FEATURE_DIM, hidden=hidden, seed=args.seed)
    model.W1 = old['W1'].astype(np.float32).copy()
    model.b1 = old['b1'].astype(np.float32).copy()
    model.W2 = old['W2'].astype(np.float32).copy()
    model.b2 = old['b2'].astype(np.float32).copy()
    oldm = TinyMLP(FEATURE_DIM, hidden=hidden, seed=args.seed)
    oldm.W1 = old['W1'].astype(np.float32).copy(); oldm.b1 = old['b1'].astype(np.float32).copy()
    oldm.W2 = old['W2'].astype(np.float32).copy(); oldm.b2 = old['b2'].astype(np.float32).copy()

    def report(tag, mdl):
        ptr = mdl.predict_proba(Xtr, mean, std)
        ptr_pred = ptr >= 0.5
        ys = ytr > 0.5
        print('%s train: neg_mean=%.3f neg_p99=%.3f neg>=0.5=%.3f neg>=0.92=%.3f | pos_mean=%.3f pos>=0.5=%.3f' % (
            tag, float(ptr[~ys].mean()), float(np.percentile(ptr[~ys], 99)),
            float((ptr[~ys] >= 0.5).mean()), float((ptr[~ys] >= 0.92).mean()),
            float(ptr[ys].mean()), float((ptr[ys] >= 0.5).mean())))
        if len(Xva):
            pv = mdl.predict_proba(Xva, mean, std); ysv = yva > 0.5
            print('%s val  : neg_mean=%.3f neg_p99=%.3f neg>=0.5=%.3f neg>=0.92=%.3f | pos_mean=%.3f pos>=0.5=%.3f' % (
                tag, float(pv[~ysv].mean()), float(np.percentile(pv[~ysv], 99)),
                float((pv[~ysv] >= 0.5).mean()), float((pv[~ysv] >= 0.92).mean()),
                float(pv[ysv].mean()), float((pv[ysv] >= 0.5).mean())))

    report('OLD', oldm)
    Xn = (Xtr - mean) / std
    n = len(Xn)
    for ep in range(args.epochs):
        idx = rng.permutation(n)
        for s in range(0, n, 64):
            sel = idx[s:s + 64]
            lr = args.lr * (0.25 + 0.75 * (1 - ep / max(1, args.epochs - 1)))
            model.train_step(Xn[sel], ytr[sel], lr=lr, wd=2e-4)
    report('NEW', model)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    np.savez(args.out,
             W1=model.W1, b1=model.b1, W2=model.W2, b2=model.b2,
             mean=mean, std=std, feature_dim=FEATURE_DIM,
             patch_size=PATCH, history=HISTORY,
             feature_version='gray_motion_v1', hidden=hidden, threshold=0.5,
             notes='hard-spot water/fake negative fine-tuned bite model')
    print('saved ->', args.out)


if __name__ == '__main__':
    main()
