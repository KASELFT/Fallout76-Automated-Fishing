"""Record a long raw video session at the current fishing spot for hard-negative training.

Runs the normal autofish controller for input/casting/hooking while a parallel
capture loop writes the full 1280x720 game view plus wall-clock timestamps.
The matching autofish trace (local_artifacts/trace/<session>/trace.jsonl) gives
state, lock position, hook attempts and MINIGAME outcomes used as weak labels.
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import threading
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from f76win import find_game_window, is_foreground, WindowCapture  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--duration', type=float, default=180.0)
    ap.add_argument('--fps', type=float, default=12.0)
    ap.add_argument('--max-casts', type=int, default=0,
                    help='stop after this many BOBBERING cast starts (bait group count)')
    ap.add_argument('--out', default='')
    args = ap.parse_args()
    stamp = time.strftime('%Y%m%d_%H%M%S')
    outdir = args.out or os.path.join(ROOT, 'local_artifacts', 'hard_spot', 'session_' + stamp)
    os.makedirs(outdir, exist_ok=True)
    video_path = os.path.join(outdir, 'game.mp4')
    times = []
    log_path = os.path.join(outdir, 'autofish.log')
    logf = open(log_path, 'w', encoding='utf-8', errors='replace')
    p = subprocess.Popen(
        [sys.executable, '-u', os.path.join(ROOT, 'autofish.py'), '--no-preview'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding='utf-8', errors='replace', bufsize=1, cwd=ROOT)
    lines = []

    def reader():
        for ln in p.stdout:
            lines.append(ln.rstrip())
            logf.write(ln); logf.flush()
    threading.Thread(target=reader, daemon=True).start()

    hwnd = find_game_window()
    cap = WindowCapture(hwnd, 'auto')
    t0 = time.time()
    writer = None
    n = 0
    trace_path = None
    cast_seen = 0
    prev_state = None
    last_busy = time.time()
    try:
        while time.time() - t0 < args.duration:
            # Track casts from the newest autofish trace so we can stop after
            # exactly N baits/casts have been used.
            if args.max_casts > 0:
                if trace_path is None or not os.path.isfile(trace_path):
                    for cand in sorted(glob.glob(os.path.join(
                            ROOT, 'local_artifacts', 'trace', '*')),
                            key=os.path.getmtime, reverse=True):
                        tp = os.path.join(cand, 'trace.jsonl')
                        if os.path.isfile(tp):
                            try:
                                first = json.loads(open(tp, encoding='utf-8').readline())['ts']
                            except Exception:
                                continue
                            if first >= t0 - 1.0:
                                trace_path = tp
                                break
                if trace_path and os.path.isfile(trace_path):
                    st_now = None
                    try:
                        _cnt = 0; _prev = None
                        with open(trace_path, encoding='utf-8', errors='ignore') as tf:
                            for line in tf:
                                try:
                                    rr = json.loads(line)
                                except Exception:
                                    continue
                                stt = rr.get('state')
                                if stt == 'BOBBERING' and _prev != 'BOBBERING':
                                    _cnt += 1
                                _prev = stt
                                st_now = stt
                        cast_seen = _cnt
                        if cast_seen >= args.max_casts and st_now not in (
                                'BOBBERING', 'MINIGAME'):
                            if time.time() - last_busy > 2.0:
                                print('max casts reached:', cast_seen)
                                break
                        if st_now in ('BOBBERING', 'MINIGAME'):
                            last_busy = time.time()
                    except Exception:
                        pass
            fr = cap.capture()
            if fr is None:
                time.sleep(0.02)
                continue
            if fr.shape[1] != 1280 or fr.shape[0] != 720:
                fr = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
            if writer is None:
                writer = cv2.VideoWriter(video_path, cv2.VideoWriter_fourcc(*'mp4v'),
                                         args.fps, (1280, 720))
                if not writer.isOpened():
                    raise RuntimeError('VideoWriter failed')
            writer.write(fr)
            times.append(round(time.time(), 6))
            n += 1
            sleep = 1.0 / args.fps - (time.time() - times[-1])
            if sleep > 0:
                time.sleep(sleep)
            if p.poll() is not None:
                break
    finally:
        if writer is not None:
            writer.release()
        cap.close()
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=4)
            except Exception:
                p.kill()
        logf.close()
    with open(os.path.join(outdir, 'times.json'), 'w', encoding='utf-8') as fh:
        json.dump({'t0': t0, 'fps': args.fps, 'times': times,
               'frames': n, 'log': log_path, 'max_casts': args.max_casts}, fh)
    mins = sum(1 for x in lines if '进入抓鱼界面 →' in x and '未进入抓鱼界面' not in x)
    hooks = sum(1 for x in lines if '按 E 提竿' in x)
    print('recorded frames=%d duration=%.1fs minigames=%d hook_presses=%d out=%s' % (
        n, time.time() - t0, mins, hooks, outdir))


if __name__ == '__main__':
    main()
