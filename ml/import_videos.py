"""Convert zoomed bobber videos into normalized grayscale-patch dataset sequences.

Each video frame is cropped around the bobber (256x256 at 1280x720 scale) and
resized to 64x64, placed at the center of a 1280x720 black canvas.  This makes
the bobber size match the runtime patch (64x64 on the full 1280x720 frame) and
keeps only the water/bobber area (no HUD/background).

Usage:
  python ml/import_videos.py
"""
import json
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.join(HERE, 'data')
SRC_LOCAL = os.path.join(HERE, 'source_videos')
SRC_ROOT = SRC_LOCAL if os.path.isdir(SRC_LOCAL) else os.path.dirname(os.path.dirname(HERE))


def save_patch_canvas(path, patch64):
    canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
    canvas[360 - 32:360 + 32, 640 - 32:640 + 32] = patch64
    cv2.imwrite(path, canvas, [cv2.IMWRITE_JPEG_QUALITY, 97,
                               cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                               cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444])


def crop64(frame, cx, cy, crop=256):
    half = crop // 2
    h, w = frame.shape[:2]
    x0 = int(round(cx)) - half; y0 = int(round(cy)) - half
    x1 = x0 + crop; y1 = y0 + crop
    pad_l = max(0, -x0); pad_t = max(0, -y0)
    pad_r = max(0, x1 - w); pad_b = max(0, y1 - h)
    crop_img = frame[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
    if pad_l or pad_t or pad_r or pad_b:
        crop_img = cv2.copyMakeBorder(crop_img, pad_t, pad_b, pad_l, pad_r,
                                      cv2.BORDER_REPLICATE)
    return cv2.resize(crop_img, (64, 64), interpolation=cv2.INTER_AREA)


def read_frames(path, target=(1280, 720)):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError('cannot open video: %s' % path)
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(cv2.resize(fr, target, interpolation=cv2.INTER_AREA))
    cap.release()
    return frames


def make_sequence(name, frames, cx, cy, ref_frame, label_ranges, extra=None):
    out = os.path.join(OUT_ROOT, name)
    os.makedirs(out, exist_ok=True)
    for fn in os.listdir(out):
        os.remove(os.path.join(out, fn))
    save_patch_canvas(os.path.join(out, 'ref_00.jpg'), crop64(ref_frame, cx, cy))
    for i, fr in enumerate(frames):
        save_patch_canvas(os.path.join(out, 'line_%04d.jpg' % i),
                          crop64(fr, cx, cy))
    meta = {
        'name': name,
        'center': [640, 360],
        'frames': len(frames),
        'label_ranges': label_ranges,
        'weak_labels': 'explicit',
        'source': extra or 'video',
    }
    with open(os.path.join(out, 'meta.json'), 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    print('imported %s: %d frames -> %s' % (name, len(frames), out))


def inpaint_reference(frame, cx, cy, rx=78, ry=68):
    mask = np.zeros(frame.shape[:2], dtype=np.uint8)
    cv2.ellipse(mask, (int(cx), int(cy)), (rx, ry), 0, 0, 360, 255, -1)
    # slightly widen mask to cover full bobber/rim/shadow
    mask = cv2.dilate(mask, np.ones((9, 9), np.uint8))
    return cv2.inpaint(frame, mask, 5, cv2.INPAINT_TELEA)


def export_bobber_templates(seq_name, frame_indices):
    """Export grayscale 64x64 bobber templates for runtime template matching."""
    wdir = os.path.join(HERE, 'weights')
    os.makedirs(wdir, exist_ok=True)
    # clear old templates for this sequence prefix
    for f in os.listdir(wdir):
        if f.startswith('bobber_tpl_') and f.endswith('.png'):
            os.remove(os.path.join(wdir, f))
    k = 0
    for idx in frame_indices:
        path = os.path.join(OUT_ROOT, seq_name, 'line_%04d.jpg' % idx)
        if not os.path.isfile(path):
            continue
        canvas = cv2.imread(path)
        patch = canvas[360 - 32:360 + 32, 640 - 32:640 + 32]
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        cv2.imwrite(os.path.join(wdir, 'bobber_tpl_%02d.png' % k), gray)
        k += 1
    print('exported %d bobber templates from %s' % (k, seq_name))


def main():
    src = SRC_ROOT
    # 1) True bite close-up: 38 frames. Bobber visible 0-19, fully pulled under 20-37.
    p_bite = os.path.join(src, '鱼咬钩.mp4')
    if os.path.isfile(p_bite):
        frames = read_frames(p_bite)
        cx, cy = 641, 475
        ref = np.median(np.stack(frames[32:36]), axis=0).astype(np.uint8)
        make_sequence('bite_01', frames, cx, cy, ref,
                      [[0, 19, 'alive'], [20, 37, 'gone']],
                      extra='bite_video')
    # 2) Fake bite close-up: 74 frames, bobber bobs but never disappears.
    p_fake = os.path.join(src, '鱼假咬钩.mp4')
    if os.path.isfile(p_fake):
        frames = read_frames(p_fake)
        cx, cy = 599, 473
        ref = inpaint_reference(frames[0], cx, cy)
        make_sequence('fake_01', frames, cx, cy, ref,
                      [[0, len(frames) - 1, 'alive']],
                      extra='fake_bite_video')
    # 3) Golden bright water environment - true bite: 41 frames.
    #    Bobber visible 0-10, transition 11, fully gone 12-40.
    p_bite2 = os.path.join(src, '鱼咬钩2.mp4')
    if os.path.isfile(p_bite2):
        frames = read_frames(p_bite2)
        cx, cy = 596, 393
        ref = np.median(np.stack(frames[28:37]), axis=0).astype(np.uint8)
        make_sequence('bite_02', frames, cx, cy, ref,
                      [[0, 10, 'alive'], [12, len(frames) - 1, 'gone']],
                      extra='bite_video_golden')
        export_bobber_templates('bite_02', [0])
    # 4) Golden environment - fake bite: 37 frames, bobber always visible.
    p_fake2 = os.path.join(src, '鱼假咬钩2.mp4')
    if os.path.isfile(p_fake2):
        frames = read_frames(p_fake2)
        cx, cy = 596, 393
        ref = inpaint_reference(frames[0], cx, cy, rx=68, ry=60)
        make_sequence('fake_02', frames, cx, cy, ref,
                      [[0, len(frames) - 1, 'alive']],
                      extra='fake_bite_video_golden')
        export_bobber_templates('fake_02', [0, 5, 15, 25])


if __name__ == '__main__':
    main()
