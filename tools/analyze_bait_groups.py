"""Split a multi-cast bait session into groups of N casts and report per-cast data."""
import argparse
import glob
import json
import os


def load_trace(trace_dir, t0):
    rows = []
    tp = os.path.join(trace_dir, 'trace.jsonl')
    for line in open(tp, encoding='utf-8', errors='ignore'):
        try:
            r = json.loads(line)
        except Exception:
            continue
        r['_t'] = r['ts'] - t0
        rows.append(r)
    rows.sort(key=lambda r: r['_t'])
    return rows


def build_casts(rows):
    mg_times = [r['_t'] for r in rows if r.get('state') == 'MINIGAME']
    segs = []
    cur = []
    for r in rows:
        if r.get('state') == 'BOBBERING':
            cur.append(r)
        elif cur:
            segs.append(cur); cur = []
    if cur:
        segs.append(cur)
    casts = []
    for seg in segs:
        if len(seg) < 2:
            continue
        start, end = seg[0]['_t'], seg[-1]['_t']
        locked = []
        for r in seg:
            b = r.get('bobber') or {}
            if b.get('state') == 'locked' and b.get('x') is not None:
                locked.append((b.get('x'), b.get('y'), b.get('lock_method'), b.get('view')))
        bite_rows = [r for r in seg if (r.get('bobber') or {}).get('bite')]
        mg_after = [t for t in mg_times if end - 0.2 <= t <= end + 4.0]
        mg_start = mg_after[0] if mg_after else None
        prog = []
        if mg_start is not None:
            for r in rows:
                if mg_start - 0.1 <= r['_t'] <= mg_start + 15.0 and r.get('state') == 'MINIGAME':
                    f = r.get('fish') or {}
                    if f.get('progress') is not None:
                        prog.append(float(f['progress']))
        probs = []
        max_cluster = 0
        vis_events = 0
        for r in seg:
            b = r.get('bobber') or {}
            if b.get('prob') is not None:
                probs.append(float(b['prob']))
            max_cluster = max(max_cluster, int(b.get('cluster_size') or 0))
            if b.get('model_hit') or b.get('model_cluster') or b.get('model_sustained'):
                vis_events += 1
        lock_xy = None
        if locked:
            xs = sorted(x for x, y, m, v in locked)
            ys = sorted(y for x, y, m, v in locked)
            lock_xy = [round(xs[len(xs) // 2], 1), round(ys[len(ys) // 2], 1)]
        casts.append({
            'cast': len(casts) + 1,
            'start': round(start, 2), 'end': round(end, 2),
            'duration': round(end - start, 2),
            'lock': lock_xy,
            'lock_method': locked[-1][2] if locked else None,
            'view': locked[-1][3] if locked else None,
            'bites': len(bite_rows),
            'bite_times': [round(r['_t'] - start, 2) for r in bite_rows],
            'entered_minigame': mg_start is not None,
            'minigame_start': round(mg_start, 2) if mg_start is not None else None,
            'minigame_max_progress': round(max(prog), 3) if prog else None,
            'minigame_end_progress': round(prog[-1], 3) if prog else None,
            'max_prob': round(max(probs), 3) if probs else None,
            'max_cluster': max_cluster,
            'model_trigger_rows': vis_events,
            'no_catch': not (mg_start is not None and (max(prog) >= 0.95 if prog else False)),
        })
    return casts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--session', required=True)
    ap.add_argument('--group-size', type=int, default=5)
    ap.add_argument('--trace', default='')
    args = ap.parse_args()
    sess = args.session
    tinfo = json.load(open(os.path.join(sess, 'times.json'), encoding='utf-8'))
    t0 = tinfo['t0']
    trace_dir = args.trace
    if not trace_dir:
        for cand in sorted(glob.glob('local_artifacts/trace/*'),
                           key=os.path.getmtime, reverse=True):
            tp = os.path.join(cand, 'trace.jsonl')
            if not os.path.isfile(tp):
                continue
            try:
                first = json.loads(open(tp, encoding='utf-8').readline())['ts']
            except Exception:
                continue
            if abs(first - t0) < 5.0:
                trace_dir = cand; break
    print('trace', trace_dir)
    rows = load_trace(trace_dir, t0)
    casts = build_casts(rows)
    outdir = os.path.join(sess, 'analysis')
    os.makedirs(outdir, exist_ok=True)
    groups = []
    for gi in range(0, len(casts), args.group_size):
        groups.append({'group': len(groups) + 1, 'casts': casts[gi:gi + args.group_size]})
    for g in groups:
        with open(os.path.join(outdir, 'group_%d.json' % g['group']), 'w', encoding='utf-8') as fh:
            json.dump(g, fh, ensure_ascii=False, indent=2)
    lines = ['# Bait group report', '',
             'session: `%s`' % os.path.basename(sess),
             'casts: %d, groups: %d (size %d)' % (len(casts), len(groups), args.group_size), '']
    for g in groups:
        lines.append('## Group %d' % g['group'])
        lines.append('')
        lines.append('| cast | dur(s) | lock | bites | minigame | maxP | endP | result |')
        lines.append('|---:|---:|---|---:|---|---:|---:|---|')
        for c in g['casts']:
            res = 'CATCH' if not c['no_catch'] else ('no-minigame' if not c['entered_minigame'] else 'minigame-fail')
            lines.append('| %d | %.1f | %s | %d | %s | %s | %s | %s |' % (
                c['cast'], c['duration'], c['lock'], c['bites'],
                'yes' if c['entered_minigame'] else 'no',
                '-' if c['minigame_max_progress'] is None else ('%.3f' % c['minigame_max_progress']),
                '-' if c['minigame_end_progress'] is None else ('%.3f' % c['minigame_end_progress']),
                res))
        lines.append('')
    lines.append('## No-catch casts')
    lines.append('')
    for c in casts:
        if c['no_catch']:
            lines.append('- cast %d (group %d): dur %.1fs, bites %d at %s, minigame=%s, maxP=%s, maxProb=%s, maxCluster=%s, triggerRows=%s, lock=%s (%s)' % (
                c['cast'], (c['cast'] - 1) // args.group_size + 1, c['duration'],
                c['bites'], c['bite_times'], c['entered_minigame'],
                c['minigame_max_progress'], c['max_prob'], c['max_cluster'],
                c['model_trigger_rows'], c['lock'], c['lock_method']))
    open(os.path.join(outdir, 'report.md'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    print('casts', len(casts), 'groups', len(groups),
          'caught', sum(1 for c in casts if not c['no_catch']),
          'no-catch', sum(1 for c in casts if c['no_catch']))
    print('report ->', os.path.join(outdir, 'report.md'))


if __name__ == '__main__':
    main()
