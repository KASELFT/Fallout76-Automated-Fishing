"""Collect fishing bite training sequences from the live game or existing recordings.

Output layout (ml/data/seq_*/):
  ref_00.jpg ...   pre-cast WAITING water reference frames (1280x720)
  line_0000.jpg ... line-out / BOBBERING frames (1280x720)
  meta.json         bait name, source, frame count

Usage:
  python ml/collect_data.py --casts 3
  python ml/collect_data.py --import-dir path/to/seq --name rain_01
  python ml/collect_data.py --import-dir path/to/live_seq --name dry_01 \
      --ref-image path/to/precast_reference.png
"""
import argparse
import json
import os
import shutil
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TARGET = (1280, 720)


def resize_small(img):
    if img.shape[1] == TARGET[0] and img.shape[0] == TARGET[1]:
        return img
    return cv2.resize(img, TARGET, interpolation=cv2.INTER_AREA)


def save_jpg(path, img, quality=95):
    params = [cv2.IMWRITE_JPEG_QUALITY, quality]
    # 4:4:4 chroma keeps the small colorful bobber pixels intact
    if hasattr(cv2, 'IMWRITE_JPEG_SAMPLING_FACTOR'):
        params += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                   cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
    cv2.imwrite(path, resize_small(img), params)


def import_existing(src_dir, name, ref_image=None, out_root=None):
    out_root = out_root or os.path.join(HERE, 'data')
    out = os.path.join(out_root, name)
    os.makedirs(out, exist_ok=True)
    for fn in os.listdir(out):
        os.remove(os.path.join(out, fn))
    files = sorted(f for f in os.listdir(src_dir)
                   if f.lower().endswith(('.jpg', '.jpeg', '.png')))
    line_files = [f for f in files if f.startswith(('line_', 'f_'))]
    if ref_image:
        ref = cv2.imread(ref_image)
        if ref is None:
            raise SystemExit('cannot read ref image: %s' % ref_image)
        save_jpg(os.path.join(out, 'ref_00.jpg'), ref)
    else:
        ref_files = [f for f in files if f.startswith('ref_')]
        if not ref_files:
            raise SystemExit('no ref_*.jpg and no --ref-image supplied')
        for k, f in enumerate(ref_files):
            img = cv2.imread(os.path.join(src_dir, f))
            save_jpg(os.path.join(out, 'ref_%02d.jpg' % k), img)
    n = 0
    for f in line_files:
        img = cv2.imread(os.path.join(src_dir, f))
        if img is None:
            continue
        save_jpg(os.path.join(out, 'line_%04d.jpg' % n), img)
        n += 1
    meta = {'name': name, 'source': os.path.abspath(src_dir), 'frames': n,
            'imported': True}
    with open(os.path.join(out, 'meta.json'), 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    print('imported %s: %d line frames -> %s' % (name, n, out))
    return out


def focus_game(hwnd):
    """Best-effort ALT trick to bring the game window to foreground."""
    import win32gui
    import win32con
    import win32api
    from f76win import is_foreground
    if is_foreground(hwnd):
        return True
    for _ in range(3):
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        except Exception:
            pass
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        time.sleep(0.05)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.3)
        if is_foreground(hwnd):
            return True
    return False


def collect_live(casts=1, out_root=None, ref_frames=8, max_seconds=45.0):
    from f76win import find_game_window, WindowCapture, tap_key
    from f76_vision import Vision

    out_root = out_root or os.path.join(HERE, 'data')
    os.makedirs(out_root, exist_ok=True)
    hwnd = find_game_window()
    if not focus_game(hwnd):
        raise SystemExit('game window is not in foreground')
    cap = WindowCapture(hwnd)
    vision = Vision(os.path.join(ROOT, 'templates'))
    scales = [1.0]

    def grab():
        full = cap.capture()
        return full, resize_small(full)

    for ci in range(casts):
        stamp = time.strftime('%Y%m%d_%H%M%S')
        out = os.path.join(out_root, 'seq_%s_%d' % (stamp, ci))
        os.makedirs(out, exist_ok=True)
        # Wait for WAITING prompt
        t0 = time.time()
        fr = None
        while time.time() - t0 < 30:
            if not focus_game(hwnd):
                time.sleep(0.5); continue
            fr, _ = grab()
            p = vision.detect_prompts(fr, scales)
            if p['cast']:
                break
            time.sleep(0.1)
        else:
            print('cast %d: WAITING prompt not found, skip' % ci)
            continue
        bait = vision.detect_bait(fr, scales).get('name')
        # Pre-cast water reference frames
        for k in range(ref_frames):
            full, small = grab()
            save_jpg(os.path.join(out, 'ref_%02d.jpg' % k), small)
            time.sleep(0.07)
        print('cast %d: bait=%s, reference frames saved; casting...' % (ci, bait))
        tap_key('E')
        # Wait for BOBBERING prompt
        t0 = time.time()
        reel = False
        while time.time() - t0 < 8:
            full, small = grab()
            p = vision.detect_prompts(full, scales)
            if p['reel']:
                reel = True
                break
            if vision.detect_no_bait_message(full, scales)[0]:
                print('  insufficient bait, abort cast')
                break
            time.sleep(0.08)
        if not reel:
            with open(os.path.join(out, 'meta.json'), 'w', encoding='utf-8') as fh:
                json.dump({'name': os.path.basename(out), 'bait': bait,
                           'frames': 0, 'aborted': True}, fh, ensure_ascii=False, indent=2)
            continue
        # Record lineout frames without pressing E (captures real bite + recovery)
        n = 0
        t0 = time.time()
        extra = None
        while time.time() - t0 < max_seconds:
            full, small = grab()
            p = vision.detect_prompts(full, scales)
            save_jpg(os.path.join(out, 'line_%04d.jpg' % n), small)
            if not p['reel'] and p['cast']:
                print('  back to WAITING at frame %d (%.1fs)' % (n, time.time() - t0))
                break
            if not p['reel'] and not p['cast'] and extra is None:
                extra = time.time()
            if extra and time.time() - extra > 2.0:
                print('  reel prompt gone at frame %d (%.1fs)' % (n, time.time() - t0))
                break
            n += 1
            time.sleep(0.07)
        meta = {'name': os.path.basename(out), 'bait': bait, 'frames': n,
                'capture_seconds': round(time.time() - t0, 2),
                'source': 'live'}
        with open(os.path.join(out, 'meta.json'), 'w', encoding='utf-8') as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        print('cast %d saved: %d frames -> %s' % (ci, n, out))
    cap.close()


def main():
    ap = argparse.ArgumentParser(description='Collect reference-conditioned bite dataset')
    ap.add_argument('--casts', type=int, default=1, help='live casts to record')
    ap.add_argument('--out', default=os.path.join(HERE, 'data'))
    ap.add_argument('--ref-frames', type=int, default=8)
    ap.add_argument('--max-seconds', type=float, default=45.0)
    ap.add_argument('--import-dir', help='import an existing recorded sequence directory')
    ap.add_argument('--name', help='sequence name for --import-dir')
    ap.add_argument('--ref-image', help='separate pre-cast reference image for import')
    args = ap.parse_args()
    if args.import_dir:
        if not args.name:
            raise SystemExit('--name is required with --import-dir')
        import_existing(args.import_dir, args.name, args.ref_image, args.out)
    else:
        collect_live(args.casts, args.out, args.ref_frames, args.max_seconds)


if __name__ == '__main__':
    main()
