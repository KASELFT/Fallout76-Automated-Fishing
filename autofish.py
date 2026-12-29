#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fallout 76 自动钓鱼助手 (外部视觉+输入自动化)

用法：
  1. 先把游戏窗口切换到前台（保持窗口模式或无边框 2560x1440 / 1920x1080 等）。
  2. 运行:  python autofish.py
  3. 切回游戏即可自动工作：打开脚本即启动，不需要按启动热键；
     只有出现钓鱼提示（E) 抛竿 / E) 开始卷线）时才接管，平时 IDLE 不碰键鼠。
     Win+F9 退出；Win+F10 保存截图。

工作流程（完全对应 interface/fishingmenu.swf 的状态机）：
  WAITING   -> 底部按钮提示 "E) 抛竿"       -> 按 E 抛竿
  BOBBERING -> 底部按钮提示 "E) 开始卷线"   -> 检测到鱼咬钩，按 E 提竿
  MINIGAME  -> 屏幕右侧出现声呐圆盘         -> 识别鱼与 A/D 扇形，按 A/D 旋转扇形覆盖鱼
  REWARD/失败 -> 圆盘消失                   -> 按 E 继续，回到 WAITING 循环

注意：本工具只读取屏幕像素并按物理键鼠事件，不修改游戏内存/不注入进程。
在《辐射76》中使用自动化脚本可能违反 Bethesda 服务条款，风险自负。
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import math
import os
import queue
import re
import shutil
import sys
import threading
import time

import cv2
import numpy as np

from f76_vision import Vision, BobberTracker
from f76_io import imread, imwrite, SafeVideoWriter
from win_ocr import ocr_fish_name, ocr_reward_label, calibrate_fish_name, KNOWN_FISH_NAMES
from f76win import (
    WindowCapture, find_game_window, get_client_geometry, is_foreground,
    key_pressed, key_down, key_up, tap_key, move_mouse_abs, move_mouse_to,
    move_mouse_rel, set_cursor_pos,
)

if getattr(sys, 'frozen', False):
    # PyInstaller portable exe: writable files/logs beside the exe; bundled
    # resources (templates, model weights, OCR script) in _MEIPASS/_internal.
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, '_MEIPASS', BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR

APP_VERSION = '1.4.6'


def _display_path(p):
    """Path safe to print/log: repo-relative when inside the project, else basename."""
    try:
        ap = os.path.abspath(p)
        if os.path.commonpath([ap, BASE_DIR]) == BASE_DIR:
            return os.path.relpath(ap, BASE_DIR)
    except Exception:
        pass
    return os.path.basename(str(p))
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


_MOD_VKS = {
    'win': (0x5B, 0x5C),          # LWIN / RWIN
    'shift': (0xA0, 0xA1, 0x10),
    'ctrl': (0xA2, 0xA3, 0x11),
    'alt': (0xA4, 0xA5, 0x12),
}
_KEY_VKS = {f'f{i}': 0x6F + i for i in range(1, 13)}   # F1=0x70 ... F12=0x7B
_KEY_VKS.update({str(i): 0x30 + i for i in range(10)})
_KEY_VKS.update({chr(c): c for c in range(ord('A'), ord('Z') + 1)})
_KEY_VKS.update({
    'insert': 0x2D, 'delete': 0x2E, 'home': 0x24, 'end': 0x23,
    'pageup': 0x21, 'pagedown': 0x22, 'scrolllock': 0x91, 'pause': 0x13,
    'multiply': 0x6A, 'add': 0x6B, 'subtract': 0x6D, 'decimal': 0x6E,
})


def parse_hotkey(spec: str):
    """Parse 'win+f8', 'win+shift+a', 'f8' ... into ([(vk,...)], key_vk)."""
    tokens = [t.strip().lower() for t in spec.replace('+', ' ').split() if t.strip()]
    if not tokens:
        raise ValueError('empty hotkey')
    key_tok = tokens[-1]
    mods = tokens[:-1]
    if key_tok not in _KEY_VKS:
        raise ValueError('unknown hotkey key: %s' % key_tok)
    mod_groups = []
    for m in mods:
        if m == 'lwin':
            mod_groups.append((0x5B,))
        elif m == 'rwin':
            mod_groups.append((0x5C,))
        elif m in _MOD_VKS:
            mod_groups.append(_MOD_VKS[m])
        else:
            raise ValueError('unknown hotkey modifier: %s' % m)
    return mod_groups, _KEY_VKS[key_tok]


class AsyncCapture(threading.Thread):
    """Continuously grab frames in a background thread (foreground BitBlt).

    Vision processing then always works on the newest frame, roughly doubling
    the effective detection rate compared with capture+processing in one loop.
    """

    def __init__(self, hwnd, capture_mode='auto'):
        super().__init__(daemon=True)
        self.hwnd = hwnd
        self._halt_flag = False
        self._cond = threading.Condition()
        self._frame = None
        self._seq = 0
        self._err = None
        self._cap = WindowCapture(hwnd, mode=capture_mode)
        self._region = None

    def set_region(self, rect):
        """None = full client frame; (x,y,w,h) = fast cropped client frame."""
        with self._cond:
            self._region = rect

    def run(self):
        while not self._halt_flag:
            if not is_foreground(self.hwnd):
                time.sleep(0.05)
                continue
            try:
                with self._cond:
                    reg = self._region
                if reg is None:
                    fr = self._cap.capture()
                else:
                    fr = self._cap.capture_region(*reg)
                with self._cond:
                    self._frame = fr
                    self._seq += 1
                    self._err = None
                    self._cond.notify_all()
            except Exception as ex:
                with self._cond:
                    self._err = ex
                    self._cond.notify_all()
                time.sleep(0.2)

    def latest(self, after_seq=0, timeout=0.5):
        with self._cond:
            if self._seq == after_seq:
                self._cond.wait(timeout)
            if self._seq > after_seq and self._frame is not None:
                return self._frame, self._seq, None
            if self._err is not None:
                return None, after_seq, self._err
            if self._frame is not None:
                return self._frame, self._seq, None
            return None, after_seq, None

    def stop(self):
        self._halt_flag = True
        try:
            self._cap.close()
        except Exception:
            pass


class MouseDriver(threading.Thread):
    """Sends small relative mouse moves at ~60 Hz along the latest fish angle.

    The optional legacy mouse-pointer helper (unused by vanilla wedge mode)
    movement relative to the dial centre; it sits at the centre by default and
    has to be kept on the centre->fish line.  A dedicated thread gives smooth,
    continuous movement even while the vision loop is busy capturing frames.
    """

    def __init__(self):
        super().__init__(daemon=True)
        self._lock = threading.Lock()
        self._halt_flag = False
        self._active = False
        self._angle = 0.0
        self._speed = 300.0
        self._center = None  # screen coords for recentring the OS cursor
        self._pending_x = 0.0
        self._pending_y = 0.0

    def queue_move(self, dx, dy):
        """Set the latest relative mouse delta (replaces older residual).

        Replacing instead of accumulating is important: at 60-80 Hz the next
        closed-loop command already corrects the current error.  Accumulating
        old commands caused a growing backlog, lag and eventually the pointer
        ball hitting the outer wall.
        """
        nx = float(dx)
        ny = float(dy)
        mag = math.hypot(nx, ny)
        if mag > 650.0:
            nx *= 650.0 / mag; ny *= 650.0 / mag
        with self._lock:
            self._pending_x = nx
            self._pending_y = ny

    def clear_pending(self):
        with self._lock:
            self._pending_x = 0.0
            self._pending_y = 0.0

    def set_target(self, active, angle=None, speed=None, center=None):
        with self._lock:
            self._active = bool(active)
            if angle is not None:
                self._angle = float(angle)
            if speed is not None:
                self._speed = float(speed)
            if center is not None:
                self._center = center

    def shutdown(self):
        self._halt_flag = True

    def run(self):
        acc = 0.0
        last = time.perf_counter()
        last_recenter = 0.0
        while not self._halt_flag:
            now = time.perf_counter()
            dt = now - last
            last = now
            if dt > 0.1:
                dt = 0.1
            with self._lock:
                active = self._active
                angle = self._angle
                speed = self._speed
                center = self._center
                px = self._pending_x
                py = self._pending_y
            if active and speed > 0:
                acc += speed * dt
                if acc >= 1.0:
                    step = acc
                    acc = 0.0
                    # split big steps so each raw delta stays small & smooth
                    while step >= 1.0:
                        s = min(step, 12.0)
                        step -= s
                        dx = int(round(s * math.cos(angle)))
                        dy = int(round(s * math.sin(angle)))
                        if dx or dy:
                            move_mouse_rel(dx, dy)
                # NOTE: do not warp/recentre the OS cursor here — the game maps the
                # relative movement onto its dial pointer; absolute warps interfere.
            else:
                acc = 0.0
                # Spread queued relative movement over ~12 ms at ~700 Hz so
                # optional helper smoothing.
                if abs(px) > 0.4 or abs(py) > 0.4:
                    frac = min(1.0, dt / 0.007)
                    sx = px * frac; sy = py * frac
                    with self._lock:
                        self._pending_x -= sx
                        self._pending_y -= sy
                    ix = int(round(sx)); iy = int(round(sy))
                    if ix or iy:
                        move_mouse_rel(ix, iy)
            time.sleep(0.0015)


class TraceRecorder:
    """Background recorder of coordinates + control logic + dial screenshots.

    Writes one JSONL row per minigame control frame (and throttled rows in other
    states) plus a 640px JPEG of the dial for every minigame frame.  Sessions
    live under local_artifacts/trace/<timestamp>/ and only the newest few are
    kept; old screenshots inside a session are rotated after max_frames so disk
    usage stays bounded without slowing the control loop.
    """

    def __init__(self, root_dir, keep_sessions=3, max_frames=1500, shot_size=640):
        self.root = os.path.abspath(root_dir)
        os.makedirs(self.root, exist_ok=True)
        pat = re.compile(r'^\d{8}_\d{6}(_\d+)?$')
        try:
            old = sorted([d for d in os.listdir(self.root)
                          if pat.match(d) and os.path.isdir(os.path.join(self.root, d))])
            while len(old) >= max(1, keep_sessions):
                shutil.rmtree(os.path.join(self.root, old.pop(0)), ignore_errors=True)
        except Exception:
            pass
        base = time.strftime('%Y%m%d_%H%M%S')
        name = base
        n = 1
        while os.path.exists(os.path.join(self.root, name)):
            name = '%s_%d' % (base, n)
            n += 1
        self.dir = os.path.join(self.root, name)
        os.makedirs(os.path.join(self.dir, 'frames'), exist_ok=True)
        self.jsonl_path = os.path.join(self.dir, 'trace.jsonl')
        self.meta_path = os.path.join(self.dir, 'meta.json')
        self.max_frames = max(50, int(max_frames))
        self.shot_size = max(160, int(shot_size))
        self._fh = open(self.jsonl_path, 'w', encoding='utf-8', buffering=1)
        self._q = queue.Queue(maxsize=1000)
        self._stop = threading.Event()
        self._frames = []
        self._count = 0
        self._dropped = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_meta(self, meta):
        try:
            with open(self.meta_path, 'w', encoding='utf-8') as f:
                json.dump(meta, f, ensure_ascii=False, indent=2, default=str)
        except Exception:
            pass

    def log(self, row, frame=None, shot_name=None):
        if self._stop.is_set():
            return
        r = dict(row)
        if shot_name:
            r['shot'] = shot_name
        try:
            self._q.put_nowait((r, frame, shot_name))
        except queue.Full:
            self._dropped += 1

    def _run(self):
        while True:
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                if self._stop.is_set():
                    break
                continue
            row, frame, shot = item
            try:
                if shot and frame is not None:
                    h, w = frame.shape[:2]
                    mx = max(h, w)
                    if mx > self.shot_size:
                        sc = self.shot_size / float(mx)
                        small = cv2.resize(
                            frame, (max(1, int(round(w * sc))),
                                    max(1, int(round(h * sc)))),
                            interpolation=cv2.INTER_AREA)
                    else:
                        small = frame
                    path = os.path.join(self.dir, shot)
                    imwrite(path, small, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    self._frames.append(path)
                    while len(self._frames) > self.max_frames:
                        old = self._frames.pop(0)
                        try:
                            os.remove(old)
                        except OSError:
                            pass
                self._fh.write(json.dumps(row, ensure_ascii=False, default=str) + '\n')
                self._count += 1
            except Exception:
                pass
            finally:
                self._q.task_done()
        try:
            self._fh.close()
        except Exception:
            pass

    def close(self):
        self._stop.set()
        try:
            self._thread.join(timeout=3.0)
        except Exception:
            pass
        try:
            if self._fh and not self._fh.closed:
                self._fh.flush()
                self._fh.close()
        except Exception:
            pass


class Hotkey:
    """Edge detector for a (possibly modified) hotkey, polled with GetAsyncKeyState."""

    def __init__(self, spec='f8'):
        self.spec = spec
        self.mod_groups, self.vk = parse_hotkey(spec)
        self.was_down = False
        self.last_mod_down = 0.0

    def pressed(self) -> bool:
        now = time.time()
        mods_down = all(any(key_pressed(v) for v in grp) for grp in self.mod_groups)
        if mods_down:
            self.last_mod_down = now
        key_down = key_pressed(self.vk)
        # The modifier must be held (or was held a moment ago for ordering).
        combo = key_down and (mods_down or (bool(self.mod_groups) and now - self.last_mod_down < 0.20))
        hit = combo and not self.was_down
        self.was_down = combo
        return hit


def scale_candidates(frame_h: int, ui_scale: float):
    base = frame_h / 1440.0 * ui_scale
    # Wider tolerance for arbitrary window/fullscreen resolutions and UI scale.
    return [base * f for f in (0.90, 0.95, 1.00, 1.05, 1.10)]


def _draw_record_overlay(frame, state, prompts, dial, fish, ball, binfo,
                         bait_name, now, frame_no):
    """Draw analysis indices onto a 1280x720 copy for the recorded video."""
    small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    sx = 1280.0 / max(1, frame.shape[1])
    sy = 720.0 / max(1, frame.shape[0])
    if binfo and binfo.get('state') == 'locked':
        try:
            lx, ly = int(binfo.get('x', 0)), int(binfo.get('y', 0))
            cv2.circle(small, (lx, ly), 40, (0, 255, 0), 2)
            cv2.drawMarker(small, (lx, ly), (0, 255, 0), cv2.MARKER_CROSS, 24, 2)
        except Exception:
            pass
    elif dial is not None:
        cx = int(round(dial['cx'] * sx))
        cy = int(round(dial['cy'] * sy))
        r = int(round(dial['r'] * sx))
        cv2.circle(small, (cx, cy), r, (0, 255, 0), 2)
        cv2.drawMarker(small, (cx, cy), (0, 255, 0), cv2.MARKER_CROSS, 24, 2)
        if fish:
            fx, fy = int(round(fish['x'] * sx)), int(round(fish['y'] * sy))
            cv2.circle(small, (fx, fy), 10, (255, 0, 255), 2)
            cv2.putText(small, 'fish %.0f p=%.2f' % (fish['angle_deg'], fish['progress']),
                        (fx + 12, fy - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 0, 255), 2)
    p = prompts or {}
    lines = []
    lines.append('STATE: %-9s  frame=%d  t=%.2f' % (state, frame_no, now))
    lines.append('BAIT: %-8s  cast=%.2f reel=%.2f' % (
        bait_name or '-', p.get('cast_score', 0.0), p.get('reel_score', 0.0)))
    if binfo:
        if binfo.get('state') == 'locked':
            def fmt(v):
                return ('%.2f' % v) if v is not None else '-'
            lines.append('LOCK (%d,%d)  color=%s corr=%.2f' % (
                binfo.get('x', 0), binfo.get('y', 0), binfo.get('count', '-'),
                binfo.get('corr', 0.0)))
            lines.append('WD=%s WC=%s DE=%s' % (
                fmt(binfo.get('water_diff')), fmt(binfo.get('water_corr')),
                fmt(binfo.get('color_diff'))))
            lines.append('PROB=%s  TX=%s' % (
                fmt(binfo.get('prob')), fmt(binfo.get('tex_avg'))))
        else:
            lines.append('LOCK: searching hits=%s' % binfo.get('hits', 0))
    if dial:
        lines.append('DIAL center=(%.0f,%.0f) r=%.0f' % (dial['cx'], dial['cy'], dial['r']))
    if fish:
        lines.append('FISH ang=%.1f p=%.2f' % (fish['angle_deg'], fish['progress']))
    ph = 26 * len(lines) + 16
    overlay = small.copy()
    cv2.rectangle(overlay, (12, 12), (650, 12 + ph), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.62, small, 0.38, 0, small)
    y = 36
    for ln in lines:
        color = (0, 255, 255)
        if 'PROB=' in ln and binfo:
            prob = binfo.get('prob')
            tx = binfo.get('tex_avg')
            if prob is not None and prob >= 0.55 and tx is not None and tx < 0.65:
                color = (0, 0, 255)
        cv2.putText(small, ln, (22, y), cv2.FONT_HERSHEY_SIMPLEX, 0.58, color, 1, cv2.LINE_AA)
        y += 26
    if binfo and binfo.get('prob') is not None:
        prob = float(binfo['prob'])
        bx0, by0 = 22, y + 2
        cv2.rectangle(small, (bx0, by0), (bx0 + 240, by0 + 12), (80, 80, 80), 1)
        cv2.rectangle(small, (bx0, by0),
                      (bx0 + int(240 * max(0.0, min(1.0, prob))), by0 + 12),
                      (0, 0, 255) if prob >= 0.55 else (0, 200, 255), -1)
        cv2.putText(small, 'prob %.2f (>=0.55/0.75)' % prob, (bx0 + 252, by0 + 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        y += 24
        tx = binfo.get('tex_avg')
        if tx is not None:
            val = max(0.0, min(1.5, float(tx)))
            cv2.rectangle(small, (bx0, y + 2), (bx0 + 240, y + 14), (80, 80, 80), 1)
            cv2.rectangle(small, (bx0, y + 2),
                          (bx0 + int(240 * min(1.0, val / 1.5)), y + 14),
                          (255, 0, 0) if val < 0.84 else (0, 200, 255), -1)
            cv2.putText(small, 'tx %.2f (bite<0.84 / <0.62)' % val, (bx0 + 252, y + 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return small


class VKeyReceiver:
    """Background receiver for the in-game V (switch view) key (200 Hz)."""
    def __init__(self, hwnd, vk=0x56, poll=0.005):
        self.hwnd = hwnd
        self.vk = vk
        self.poll = poll
        self._prev = False
        self._events = []
        self._lock = threading.Lock()
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop = True

    def _run(self):
        try:
            user32 = ctypes.windll.user32
        except Exception:
            return
        while not self._stop:
            try:
                down = bool(user32.GetAsyncKeyState(self.vk) & 0x8000)
                if down and not self._prev:
                    try:
                        fg = is_foreground(self.hwnd)
                    except Exception:
                        fg = False
                    if fg:
                        with self._lock:
                            self._events.append(time.time())
                            if len(self._events) > 16:
                                self._events = self._events[-16:]
                self._prev = down
            except Exception:
                pass
            time.sleep(self.poll)

    def take(self):
        with self._lock:
            ev = list(self._events)
            self._events = []
        return ev


def _draw_model_view(bobber, state, now, frame_no):
    """Render ONLY what the bite model sees: grayscale center-disk patches."""
    canvas = np.full((720, 1280, 3), 16, dtype=np.uint8)
    cv2.putText(canvas, 'MODEL VIEW ONLY - grayscale center disk, 5-frame history',
                (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.66, (0, 255, 255), 2, cv2.LINE_AA)
    _blk = getattr(bobber, 'last_model_block', None)
    _bdx = getattr(bobber, 'last_model_block_dx', 0)
    _bdy = getattr(bobber, 'last_model_block_dy', 0)
    _btot = len(getattr(bobber, 'model_blocks', None) or []) or 12
    _blk_txt = ('  block=%s/%d dx=%+d dy=%+d' % (
        (_blk + 1) if isinstance(_blk, int) else '?', _btot, _bdx, _bdy)
        if _blk is not None else '')
    cv2.putText(canvas, 'STATE %s  frame=%d  t=%.2f%s' % (
        state, frame_no, now, _blk_txt),
                (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (220, 220, 220), 1, cv2.LINE_AA)
    ref = bobber.last_model_ref
    cur = bobber.last_model_patch
    if ref is None or cur is None:
        cv2.putText(canvas, 'waiting for bobber lock...' if state != 'BOBBERING' else 'waiting for first patches...',
                    (40, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 200, 255), 2, cv2.LINE_AA)
        return canvas
    ref_g = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    cur_g = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
    # center disk mask (model attention only inside this disk)
    yy, xx = np.ogrid[:64, :64]
    disk = ((xx - 32) ** 2 + (yy - 32) ** 2) <= (26 ** 2)
    ref_m = np.where(disk, ref_g, 0).astype(np.uint8)
    cur_m = np.where(disk, cur_g, 0).astype(np.uint8)
    diff = np.where(disk, np.abs(cur_g.astype(np.int16) - ref_g.astype(np.int16)), 0)
    diff = np.clip(diff * 4, 0, 255).astype(np.uint8)

    def enlarge(g, w=300):
        img = cv2.resize(g, (w, w), interpolation=cv2.INTER_NEAREST)
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        if w == 300:
            cv2.circle(bgr, (150, 150),
                       int(round(26 * 300 / 64.0)), (0, 255, 0), 2)
        return bgr

    p_ref = enlarge(ref_m, 300)
    p_cur = enlarge(cur_m, 300)
    p_dif = enlarge(diff, 300)
    canvas[80:380, 20:320] = p_ref
    canvas[80:380, 340:640] = p_cur
    canvas[80:380, 660:960] = p_dif
    ref_lbl = ('REF R (post-cast water est.)'
               if getattr(bobber, 'water_ref_postcast', False)
               else 'REF R (pre-cast water)')
    for x, txt in [(20, ref_lbl), (340, 'CURRENT C (center disk only)'),
                   (660, '|C - R| x4 (model residual)')]:
        cv2.putText(canvas, txt, (x, 405), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (0, 255, 255), 1, cv2.LINE_AA)
    # 5-frame history strip (also center-disk-only grayscale)
    hist = list(bobber.patch_history)[-5:]
    cv2.putText(canvas, 'HISTORY (last 5 frames, oldest -> newest, center disk only)',
                (20, 445), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 255, 255), 1, cv2.LINE_AA)
    for k, hp in enumerate(hist):
        hg = cv2.cvtColor(hp, cv2.COLOR_BGR2GRAY)
        hm = np.where(disk, hg, 0).astype(np.uint8)
        thumb = cv2.resize(hm, (118, 118), interpolation=cv2.INTER_NEAREST)
        bgr = cv2.cvtColor(thumb, cv2.COLOR_GRAY2BGR)
        x = 20 + k * 128
        canvas[465:583, x:x + 118] = bgr
        color = (0, 255, 255) if k == len(hist) - 1 else (140, 140, 140)
        cv2.rectangle(canvas, (x, 465), (x + 117, 582), color,
                      2 if k == len(hist) - 1 else 1)
        cv2.putText(canvas, ('t' if k == len(hist) - 1 else
                             't-%d' % (len(hist) - 1 - k)),
                    (x + 4, 482), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1,
                    cv2.LINE_AA)
    # metrics panel
    st = bobber.last_model_stats
    base = bobber.last_model_base
    prob = bobber.last_model_prob
    tx = bobber.last_model_tex
    lines = []
    if prob is not None:
        lines.append('PROB = %.3f' % prob)
    if tx is not None:
        lines.append('TX   = %.3f' % tx)
    lines.append('HOLD = %.2fs  active=%s' % (
        bobber.last_model_hold, 'YES' if bobber.last_model_active else 'no'))
    if st is not None and base is not None:
        def rr(i, j):
            return st[i] / max(0.25, base[j])
        lines += [
            'wd_ratio  = %.2f' % rr(0, 0),
            'peak_ratio= %.2f' % rr(2, 2),
            'center lap : %.1f / %.1f = %.2f' % (st[4], base[3], rr(4, 3)),
            'center grad: %.1f / %.1f = %.2f' % (st[5], base[4], rr(5, 4)),
            'center std : %.1f / %.1f = %.2f' % (st[6], base[5], rr(6, 5)),
            'center mean: %.1f / %.1f' % (st[7], base[6]),
        ]
    y = 120
    for ln in lines:
        cv2.putText(canvas, ln, (1000, y), cv2.FONT_HERSHEY_SIMPLEX, 0.58,
                    (230, 230, 230), 1, cv2.LINE_AA)
        y += 30
    # prob / tx bars
    if prob is not None:
        cv2.putText(canvas, 'prob %.2f (>=0.55)' % prob, (1000, y + 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.rectangle(canvas, (1000, y + 18), (1240, y + 32), (90, 90, 90), 1)
        cv2.rectangle(canvas, (1000, y + 18),
                      (1000 + int(240 * max(0.0, min(1.0, prob))), y + 32),
                      (0, 0, 255) if prob >= 0.55 else (0, 200, 255), -1)
        y += 52
    if tx is not None:
        cv2.putText(canvas, 'tx %.2f (<0.84 / <0.62)' % tx, (1000, y + 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.rectangle(canvas, (1000, y + 18), (1240, y + 32), (90, 90, 90), 1)
        cv2.rectangle(canvas, (1000, y + 18),
                      (1000 + int(240 * min(1.0, max(0.0, tx) / 1.5)), y + 32),
                      (255, 0, 0) if tx < 0.70 else (0, 200, 255), -1)
    return canvas


def _draw_model_blocks_row(bobber, canvas, y0=390):
    """Draw all block-model visions (7x5 = 35 full-ROI regions, circular)."""
    blocks = getattr(bobber, 'last_model_blocks', None) or []
    _n = len(blocks) if blocks else 35
    _csz = int(getattr(bobber, 'last_model_cluster_size', 0) or 0)
    cv2.putText(canvas,
                'MODEL BLOCKS 7x5 = %d regions - full ROI (yellow active cluster=%d = BITE, green normal)' % (_n, _csz),
                (14, y0 + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
                (0, 255, 255), 1, cv2.LINE_AA)
    if not blocks:
        cv2.putText(canvas, 'waiting for block models...', (20, y0 + 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 1,
                    cv2.LINE_AA)
        return
    yy, xx = np.ogrid[:64, :64]
    disk = ((xx - 32) ** 2 + (yy - 32) ** 2) <= (26 ** 2)
    cols = 7
    cell = 150
    sz = 64
    row_h = 88
    for k, b in enumerate(blocks[:35]):
        col = k % cols
        row = k // cols
        x = 14 + col * cell
        y = y0 + 26 + row * row_h
        p = b.get('patch')
        if p is not None:
            g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
            g = np.where(disk, g, 0).astype(np.uint8)
            img = cv2.resize(g, (sz, sz), interpolation=cv2.INTER_NEAREST)
            bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            canvas[y:y + sz, x:x + sz] = bgr
        else:
            cv2.rectangle(canvas, (x, y), (x + sz - 1, y + sz - 1),
                          (60, 60, 60), -1)
        act = bool(b.get('active'))
        col_c = (0, 255, 255) if act else (0, 180, 0)
        cv2.circle(canvas, (x + sz // 2, y + sz // 2),
                   int(round(26 * sz / 64.0)), col_c, 2 if act else 1)
        pr = b.get('prob')
        txt = '#%d %s' % (
            int(b.get('idx', k)) + 1,
            ('%.2f' % pr) if pr is not None else '--')
        cv2.putText(canvas, txt, (x + 1, y + sz + 14),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.32, col_c, 1, cv2.LINE_AA)


def _dial_ring_coverage(frame, cx, cy, r, n=90):
    """Quick check that the outer gold dial ring is still present.

    Tolerant to slight dial centre/radius wobble (a few px) so transient HUD
    movement never triggers a full-frame verification / state reset.
    """
    h, w = frame.shape[:2]
    ok = 0
    valid = 0
    for i in range(n):
        a = 2.0 * math.pi * i / n
        found = False
        for rf in (0.97, 0.985, 1.0, 1.015, 1.03):
            x = int(round(cx + r * rf * math.cos(a)))
            y = int(round(cy + r * rf * math.sin(a)))
            if x < 3 or y < 3 or x >= w - 3 or y >= h - 3:
                continue
            patch = frame[y - 3:y + 4, x - 3:x + 4]
            b = patch[:, :, 0].astype(np.int16)
            g = patch[:, :, 1].astype(np.int16)
            rr = patch[:, :, 2].astype(np.int16)
            gold = ((rr > 165) & (g > 135) & (rr >= g - 12) &
                    ((rr - b) > 40) & ((g - b) > 22) & (b > 45))
            if gold.any():
                found = True
                break
        valid += 1
        if found:
            ok += 1
    return ok / float(max(1, valid))


def _draw_live_preview(frame, state, prompts, dial, fish, ball, binfo,
                       bobber, bait_name, now, frame_no, play_mode=None,
                       vanilla_sector=None, fast_rect=None):
    """Compact always-on live preview: recognition overlay + model view."""
    W, H = 1080, 870
    canvas = np.full((H, W, 3), 16, dtype=np.uint8)
    lx, ly, lw, lh = 10, 10, 640, 360
    sh, sw = frame.shape[:2]
    s = min(lw / float(max(1, sw)), lh / float(max(1, sh)))
    nw = max(1, int(round(sw * s)))
    nh = max(1, int(round(sh * s)))
    small = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
    ox = lx + (lw - nw) // 2
    oy = ly + (lh - nh) // 2
    canvas[oy:oy + nh, ox:ox + nw] = small
    regx, regy = (fast_rect[0], fast_rect[1]) if fast_rect else (0, 0)

    def mp(x, y):
        return (ox + int(round((float(x) - regx) * s)),
                oy + int(round((float(y) - regy) * s)))

    view_show = None
    if bobber is not None:
        view_show = (getattr(bobber, 'active_view', None) or
                     (bobber.appearance or {}).get('view') or
                     getattr(bobber, 'forced_view', None))

    if not fast_rect and bobber is not None and getattr(bobber, 'roi', None):
        try:
            r0, r1, r2, r3 = bobber.roi
            cv2.rectangle(canvas, mp(r0 * sw, r1 * sh), mp(r2 * sw, r3 * sh),
                          (0, 255, 0), 1)
        except Exception:
            pass
    # Real-time player character bounding box (player-position view check).
    if not fast_rect and bobber is not None:
        try:
            v_now = view_show or 'normal'
            lb = (getattr(bobber, 'last_view_boxes', None) or {}).get(v_now)
            src_txt = 'player'
            if lb is None:
                lb = getattr(bobber, 'PLAYER_PRIORS', {}).get(v_now)
                src_txt = 'player(est)'
            if lb is not None:
                p0 = mp(lb[0] * sw, lb[1] * sh)
                p1 = mp(lb[2] * sw, lb[3] * sh)
                cv2.rectangle(canvas, p0, p1, (0, 165, 255), 2)
                # corner ticks for clarity
                cv2.rectangle(canvas, p0, (min(p1[0], p0[0] + 14), p0[1]),
                              (0, 165, 255), 2)
                cv2.putText(canvas,
                            '%s %s' % (src_txt, v_now),
                            (p0[0] + 2, max(18, p0[1] - 5)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.40,
                            (0, 165, 255), 1, cv2.LINE_AA)
                cv2.circle(canvas, ((p0[0] + p1[0]) // 2,
                                    max(p0[1], min(p1[1], (p0[1] + p1[1]) // 2))),
                           3, (0, 165, 255), 1)
        except Exception:
            pass
    if binfo and binfo.get('state') == 'locked':
        try:
            bx_, by_ = binfo.get('x', 0), binfo.get('y', 0)
            show_lock = True
            if (not fast_rect and bobber is not None and
                    getattr(bobber, 'roi', None)):
                r_ = bobber.roi
                nx_ = float(bx_) / max(1.0, float(sw))
                ny_ = float(by_) / max(1.0, float(sh))
                show_lock = (r_[0] - 0.025 <= nx_ <= r_[2] + 0.025 and
                             r_[1] - 0.025 <= ny_ <= r_[3] + 0.025)
            if show_lock:
                lxp, lyp = mp(bx_, by_)
                cv2.circle(canvas, (lxp, lyp), 9, (0, 255, 0), 2)
                cv2.drawMarker(canvas, (lxp, lyp), (0, 255, 0),
                               cv2.MARKER_CROSS, 18, 2)
        except Exception:
            pass
    if dial is not None:
        try:
            c = mp(dial['cx'], dial['cy'])
            r = max(3, int(round(dial['r'] * s)))
            cv2.circle(canvas, c, r, (0, 255, 0), 2)
            cv2.drawMarker(canvas, c, (0, 255, 0), cv2.MARKER_CROSS, 14, 2)
            if fish is not None:
                fp = mp(fish['x'], fish['y'])
                cv2.circle(canvas, fp, 8, (255, 0, 255), 2)
                cv2.putText(canvas, 'fish %.0f p=%.2f' % (
                    fish.get('angle_deg', 0.0), fish.get('progress', 0.0)),
                    (fp[0] + 10, fp[1] - 6), cv2.FONT_HERSHEY_SIMPLEX,
                    0.40, (255, 0, 255), 1, cv2.LINE_AA)
            if vanilla_sector is not None:
                ang = math.radians(vanilla_sector.get('center_deg', 0.0))
                ep = (int(round(c[0] + r * math.cos(ang))),
                      int(round(c[1] + r * math.sin(ang))))
                cv2.line(canvas, c, ep, (0, 165, 255), 2)
                cv2.putText(canvas, 'vanilla wedge %.0f' %
                            vanilla_sector.get('center_deg', 0.0),
                            (c[0] + 8, c[1] + r + 16),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.40,
                            (0, 165, 255), 1, cv2.LINE_AA)
        except Exception:
            pass
    pr = prompts or {}
    dbg = getattr(bobber, 'last_diff_debug', None) or {}
    ssp = dbg.get('stable_spot') or {}
    cl = dbg.get('cluster') or {}
    pscore = ssp.get('patch', cl.get('patch', 0.0))
    lines = [
        'STATE: %s   frame=%d   mode=%s   VIEW=%s' % (
            state, frame_no, 'vanilla', view_show or '?'),
        'PROMPT cast=%.2f reel=%.2f   BAIT: %s' % (
            pr.get('cast_score', 0.0), pr.get('reel_score', 0.0),
            bait_name or '-'),
    ]
    if binfo:
        if binfo.get('state') == 'locked':
            lines.append('LOCK (%d,%d) color=%s corr=%.2f %s' % (
                binfo.get('x', 0), binfo.get('y', 0),
                binfo.get('count', 0), binfo.get('corr', 0.0),
                getattr(bobber, 'lock_method', '') or ''))
        else:
            lines.append('BOB: searching hits=%s' % binfo.get('hits', 0))
    if dial is not None:
        lines.append('DIAL r=%.0f  FISH %s  WEDGE %s' % (
            dial.get('r', 0.0),
            ('%.1f°/%.2f' % (fish.get('angle_deg', 0.0),
                             fish.get('progress', 0.0))) if fish else '-',
            ('%.1f°' % vanilla_sector.get('center_deg', 0.0))
            if vanilla_sector else '-'))
    overlay_h = 14 + 17 * len(lines)
    overlay = canvas.copy()
    cv2.rectangle(overlay, (lx + 4, ly + 4),
                  (lx + 4 + 625, ly + 4 + overlay_h), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.62, canvas, 0.38, 0, canvas)
    ytxt = ly + 20
    for i, ln in enumerate(lines):
        cv2.putText(canvas, ln, (lx + 10, ytxt), cv2.FONT_HERSHEY_SIMPLEX,
                    0.43, (0, 255, 255) if i == 0 else (230, 230, 230),
                    1, cv2.LINE_AA)
        ytxt += 17
    cv2.rectangle(canvas, (lx, ly), (lx + lw, ly + lh), (70, 70, 70), 1)
    # Right side: exact bite model view (center disk + history).
    mx, my, mw, mh = 660, 10, 410, 231
    try:
        mv = _draw_model_view(bobber, state, now, frame_no)
        canvas[my:my + mh, mx:mx + mw] = cv2.resize(
            mv, (mw, mh), interpolation=cv2.INTER_AREA)
    except Exception:
        cv2.putText(canvas, 'MODEL VIEW unavailable', (mx + 10, my + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 180, 255), 1)
    cv2.rectangle(canvas, (mx, my), (mx + mw, my + mh), (0, 180, 0), 1)
    ml = []
    if binfo and binfo.get('state') == 'locked':
        def _f(v):
            return ('%.2f' % v) if v is not None else '-'
        ml.append('MODEL  prob=%s  tx=%s  hold=%.2fs  hit=%s cluster=%s(%s)' % (
            _f(binfo.get('prob')), _f(binfo.get('tex_avg')),
            float(binfo.get('hold', 0.0) or 0.0),
            bool(binfo.get('model_hit')),
            bool(binfo.get('model_cluster')), binfo.get('cluster_size', 0)))
        ml.append('WD=%s  CD=%s  corr=%.2f  miss=%s' % (
            _f(binfo.get('water_diff')), _f(binfo.get('color_diff')),
            float(binfo.get('corr', 0.0) or 0.0),
            binfo.get('miss_frames', 0)))
    else:
        ml.append('MODEL  waiting for locked bobber...')
    vnames = '+'.join(cl.get('names') or []) or \
        ('stable_spot' if ssp else '-')
    if len(vnames) > 30:
        vnames = vnames[:27] + '...'
    ml.append('PATCH=%.1f  VOTE=%s  %s' % (
        float(pscore or 0.0), vnames,
        'combined' if ssp.get('combined') else
        ('stable_spot' if ssp else ('vote' if cl else '-'))))
    ml.append('LOCK METHOD: %s' % (
        getattr(bobber, 'lock_method', '') or '-'))
    yy = my + mh + 22
    for ln in ml:
        cv2.putText(canvas, ln, (mx + 2, yy), cv2.FONT_HERSHEY_SIMPLEX,
                    0.42, (235, 235, 235), 1, cv2.LINE_AA)
        yy += 22
    # Per-block model visions (3x3 multi-block ensemble).
    try:
        _draw_model_blocks_row(bobber, canvas, 376)
    except Exception:
        pass
    # Clickable SNAPSHOT tab button in the top-right corner.
    cv2.rectangle(canvas, (W - 152, 6), (W - 8, 32), (0, 120, 120), -1)
    cv2.putText(canvas, 'SNAPSHOT', (W - 141, 25),
                cv2.FONT_HERSHEY_SIMPLEX, 0.46, (255, 255, 255), 1,
                cv2.LINE_AA)
    return canvas


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', _BITMAPINFOHEADER),
                ('bmiColors', wintypes.DWORD * 3)]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND,
                              wintypes.UINT, ctypes.c_size_t,
                              ctypes.c_ssize_t)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.UINT), ('style', wintypes.UINT),
        ('lpfnWndProc', _WNDPROC), ('cbClsExtra', ctypes.c_int),
        ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE),
        ('hIcon', wintypes.HICON), ('hCursor', wintypes.HANDLE),
        ('hbrBackground', wintypes.HBRUSH),
        ('lpszMenuName', wintypes.LPCWSTR),
        ('lpszClassName', wintypes.LPCWSTR), ('hIconSm', wintypes.HICON)]


class _RECT(ctypes.Structure):
    _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG),
                ('right', wintypes.LONG), ('bottom', wintypes.LONG)]


class _MSG(ctypes.Structure):
    _fields_ = [('hwnd', wintypes.HWND), ('message', wintypes.UINT),
                ('wParam', ctypes.c_size_t), ('lParam', ctypes.c_ssize_t),
                ('time', wintypes.DWORD),
                ('pt', wintypes.POINT)]


class LivePreview:
    """Always-on-top, non-activating live preview window.

    Uses a native Win32 window (GDI StretchDIBits) instead of OpenCV highgui,
    because the bundled/opencv-python-headless builds may not implement
    cv2.namedWindow/imshow.
    """

    def __init__(self, game_hwnd=None, enabled=True,
                 title='Automated Fishing v%s - Live Preview' % APP_VERSION, mode='live'):
        self.title = title
        self.game_hwnd = game_hwnd
        self.enabled = bool(enabled)
        self.mode = mode if mode in ('live', 'snapshot') else 'live'
        self._img = None
        self._hwnd = None
        self._wndproc = None
        self._clean_bg = None
        self._excluded_from_capture = False
        self._class_name = 'AutomatedFishingPreview_%d' % os.getpid()
        self._thread = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._dirty = False
        self._img_lock = threading.Lock()
        self._mem_dc = None
        self._mem_bmp = None
        self._mem_old = None
        self._mem_w = 0
        self._mem_h = 0
        try:
            self.user32 = ctypes.WinDLL('user32', use_last_error=True)
            self.gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
            self.kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            self.user32.DefWindowProcW.restype = ctypes.c_ssize_t
            self.user32.DefWindowProcW.argtypes = [
                wintypes.HWND, wintypes.UINT, ctypes.c_size_t,
                ctypes.c_ssize_t]
            self.user32.CreateWindowExW.restype = wintypes.HWND
            self.user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                wintypes.HINSTANCE, ctypes.c_void_p]
            self.user32.RegisterClassExW.restype = wintypes.ATOM
            self.user32.RegisterClassExW.argtypes = [
                ctypes.POINTER(_WNDCLASSEXW)]
            self.kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
            self.user32.LoadCursorW.restype = wintypes.HANDLE
            self.gdi32.GetStockObject.restype = wintypes.HANDLE
            self.gdi32.StretchDIBits.restype = ctypes.c_int
            self.gdi32.StretchDIBits.argtypes = [
                wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_void_p,
                ctypes.POINTER(_BITMAPINFO), wintypes.UINT, wintypes.DWORD]
            self.user32.GetDC.restype = wintypes.HDC
            self.user32.GetDC.argtypes = [wintypes.HWND]
            self.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            self.user32.GetClientRect.argtypes = [
                wintypes.HWND, ctypes.POINTER(_RECT)]
            self.user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            self.user32.GetWindowRect.argtypes = [
                wintypes.HWND, ctypes.POINTER(_RECT)]
            self.user32.DestroyWindow.argtypes = [wintypes.HWND]
            self.user32.DestroyWindow.restype = wintypes.BOOL
            self.user32.PostMessageW.argtypes = [
                wintypes.HWND, wintypes.UINT, ctypes.c_size_t,
                ctypes.c_ssize_t]
            self.user32.PostMessageW.restype = wintypes.BOOL
            self.user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            self.user32.SetForegroundWindow.restype = wintypes.BOOL
            self.user32.GetForegroundWindow.restype = wintypes.HWND
            self.user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            self.user32.GetAsyncKeyState.restype = ctypes.c_short
            self.gdi32.PatBlt.argtypes = [
                wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.DWORD]
            self.gdi32.PatBlt.restype = wintypes.BOOL
            self.gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
            self.gdi32.CreateCompatibleDC.restype = wintypes.HDC
            self.gdi32.CreateCompatibleBitmap.argtypes = [
                wintypes.HDC, ctypes.c_int, ctypes.c_int]
            self.gdi32.CreateCompatibleBitmap.restype = wintypes.HANDLE
            self.gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
            self.gdi32.SelectObject.restype = wintypes.HANDLE
            self.gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
            self.gdi32.DeleteObject.restype = wintypes.BOOL
            self.gdi32.DeleteDC.argtypes = [wintypes.HDC]
            self.gdi32.DeleteDC.restype = wintypes.BOOL
            self.gdi32.BitBlt.argtypes = [
                wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                wintypes.DWORD]
            self.gdi32.BitBlt.restype = wintypes.BOOL
            self.user32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT]
            self.user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            self.user32.GetSystemMetrics.restype = ctypes.c_int
            self.user32.PeekMessageW.argtypes = [
                ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT,
                wintypes.UINT, wintypes.UINT]
            self.user32.TranslateMessage.argtypes = [
                ctypes.POINTER(_MSG)]
            self.user32.DispatchMessageW.argtypes = [
                ctypes.POINTER(_MSG)]
            self.user32.ValidateRect.argtypes = [
                wintypes.HWND, ctypes.c_void_p]
        except Exception as ex:
            print('实时预览初始化失败:', ex)
            self.enabled = False

    def _release_backbuffer(self):
        try:
            if self._mem_dc and self._mem_old:
                self.gdi32.SelectObject(self._mem_dc, self._mem_old)
            if self._mem_bmp:
                self.gdi32.DeleteObject(self._mem_bmp)
            if self._mem_dc:
                self.gdi32.DeleteDC(self._mem_dc)
        except Exception:
            pass
        self._mem_dc = None
        self._mem_bmp = None
        self._mem_old = None
        self._mem_w = 0
        self._mem_h = 0

    def _draw(self, hwnd):
        if not hwnd or self._img is None:
            return
        img = self._img
        try:
            rc = _RECT()
            if not self.user32.GetClientRect(hwnd, ctypes.byref(rc)):
                return
            cw = max(1, rc.right - rc.left)
            ch = max(1, rc.bottom - rc.top)
            hdc = self.user32.GetDC(hwnd)
            if not hdc:
                return
            # GDI double buffering: compose the complete frame in an off-screen
            # memory bitmap and BitBlt it in one operation.  The old code
            # PatBlt(WHITENESS)'d the window first, which caused occasional
            # all-white flashes between the white fill and StretchDIBits.
            if (self._mem_dc is None or self._mem_w != cw or
                    self._mem_h != ch):
                self._release_backbuffer()
                mdc = self.gdi32.CreateCompatibleDC(hdc)
                bmp = self.gdi32.CreateCompatibleBitmap(hdc, cw, ch)
                if mdc and bmp:
                    old = self.gdi32.SelectObject(mdc, bmp)
                    self._mem_dc = mdc
                    self._mem_bmp = bmp
                    self._mem_old = old
                    self._mem_w = cw
                    self._mem_h = ch
                else:
                    if bmp:
                        self.gdi32.DeleteObject(bmp)
                    if mdc:
                        self.gdi32.DeleteDC(mdc)
            arr = np.ascontiguousarray(img)
            ah, aw = arr.shape[:2]
            stride = (aw * 3 + 3) & ~3
            if stride == aw * 3:
                buf = arr
            else:
                buf = np.zeros((ah, stride), dtype=np.uint8)
                buf[:, :aw * 3] = arr.reshape(ah, aw * 3)
                buf = np.ascontiguousarray(buf)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = aw
            bmi.bmiHeader.biHeight = -ah
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 24
            bmi.bmiHeader.biCompression = 0
            bmi.bmiHeader.biSizeImage = stride * ah
            target = self._mem_dc if self._mem_dc else hdc
            if not self._mem_dc:
                self.gdi32.PatBlt(hdc, 0, 0, cw, ch, 0x00000042)
            self.gdi32.StretchDIBits(
                target, 0, 0, cw, ch, 0, 0, aw, ah,
                ctypes.cast(buf.ctypes.data, ctypes.c_void_p),
                ctypes.byref(bmi), 0, 0x00CC0020)
            if self._mem_dc:
                self.gdi32.BitBlt(hdc, 0, 0, cw, ch, self._mem_dc, 0, 0,
                                  0x00CC0020)
            self.user32.ReleaseDC(hwnd, hdc)
        except Exception:
            pass

    def _geometry(self):
        """Pick a window rectangle: outside game client if possible, else
        top-right of a fullscreen game (safe non-HUD corner)."""
        sw = max(640, self.user32.GetSystemMetrics(0))
        sh = max(480, self.user32.GetSystemMetrics(1))
        snap = (self.mode == 'snapshot')
        cw = ch = cx = cy = 0
        if self.game_hwnd:
            try:
                cw, ch, cx, cy = get_client_geometry(self.game_hwnd)
            except Exception:
                cw = ch = cx = cy = 0
        aspect = (1080.0 / 1188.0) if snap else (1080.0 / 870.0)
        max_inner_w = 900 if snap else 1080
        if cw > 0 and ch > 0 and (sw - (cx + cw) >= 720 or cx >= 720):
            right = sw - (cx + cw)
            side_left = cx >= 720 and right < 720
            avail = (cx - 8) if side_left else (right - 8)
            inner_w = min(max_inner_w, max(160, avail - 16))
            inner_h = max(120, int(round(inner_w / aspect)))
            if inner_h + 39 > sh - 20:
                inner_h = max(120, sh - 60)
                inner_w = max(160, int(round(inner_h * aspect)))
            outer_w, outer_h = inner_w + 16, inner_h + 39
            x = max(0, cx - outer_w - 8) if side_left else \
                min(sw - outer_w, cx + cw + 8)
            y = min(max(0, cy), max(0, sh - outer_h))
            return x, y, outer_w, outer_h
        if snap:
            # Keep the overlay above the dial/bobber/prompt bands: at most
            # ~43% of the game client height, right of the top-left reward ROI.
            max_h = max(160, int(sh * 0.50))
            if cw > 0 and ch > 0:
                # Leave the lower 60% (dial/bobber/prompt bands) untouched.
                max_h = min(max_h, max(160, int(ch * 0.40)))
            inner_w = min(900, max(160, int(round(max_h * aspect))))
            if cw > 0:
                # Stay right of the top-left reward-label ROI (55% width).
                inner_w = min(inner_w, max(160, int(cw * 0.38)))
            inner_h = max(120, int(round(inner_w / aspect)))
            outer_w, outer_h = inner_w + 16, inner_h + 39
            x = max(0, sw - outer_w - 12)
            y = 12
            if cw > 0 and ch > 0:
                x = max(0, cx + cw - outer_w - 12)
                y = max(0, cy + 12)
            return x, y, outer_w, outer_h
        aspect = 1080.0 / 870.0
        max_inner_h = 870
        max_inner_w = 1080
        if cw > 0 and ch > 0:
            max_inner_h = min(max_inner_h, max(140, int(ch * 0.42)))
            max_inner_w = min(max_inner_w, max(220, int(cw * 0.30)))
        else:
            max_inner_w = 1080 if sw >= 2560 else (800 if sw >= 1920 else 560)
            max_inner_h = int(round(max_inner_w / aspect))
        w = max(220, min(max_inner_w, int(round(max_inner_h * aspect))))
        h = max(110, int(round(w / aspect)))
        outer_w, outer_h = w + 16, h + 39
        x = max(0, sw - outer_w - 16)
        y = 24
        if cw > 0 and ch > 0:
            x = max(0, cx + cw - outer_w - 12)
            y = max(0, cy + 12)
        return x, y, outer_w, outer_h

    def _create(self):
        try:
            hinst = self.kernel32.GetModuleHandleW(None)
            self._wndproc = _WNDPROC(self._proc)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.style = 0x0002 | 0x0020  # CS_HREDRAW | CS_VREDRAW
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.hCursor = self.user32.LoadCursorW(None, 32512)
            wc.hbrBackground = self.gdi32.GetStockObject(4)
            wc.lpszClassName = self._class_name
            self.user32.RegisterClassExW(ctypes.byref(wc))
            x, y, ww, wh = self._geometry()
            exstyle = 0x00000080 | 0x08000000 | 0x00000008  # TOOL|NOACTIVATE|TOPMOST
            style = (0x80000000 | 0x00C00000 | 0x10000000 | 0x00080000 |
                     0x00040000)  # POPUP|CAPTION|VISIBLE|SYSMENU|THICKFRAME
            hwnd = self.user32.CreateWindowExW(
                exstyle, self._class_name, self.title, style,
                x, y, ww, wh, None, None, hinst, None)
            if not hwnd:
                return False
            self._hwnd = hwnd
            self.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
            self.user32.SetWindowPos(hwnd, -1, x, y, ww, wh,
                                     0x0010 | 0x0040)  # NOACTIVATE|SHOWWINDOW
            # Exclude the preview overlay from desktop capture (Win10 2004+).
            # Without this, StretchDIBits/BitBlt of the game client includes
            # preview pixels; the old fallback pasted a stale startup frame
            # over the dial region, breaking auto A/D whenever the preview
            # overlapped the right-side minigame dial.
            try:
                self.user32.SetWindowDisplayAffinity.argtypes = [
                    wintypes.HWND, wintypes.DWORD]
                self.user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
                self._excluded_from_capture = bool(
                    self.user32.SetWindowDisplayAffinity(hwnd, 0x11))
            except Exception:
                self._excluded_from_capture = False
            self._draw(hwnd)
            return True
        except Exception as ex:
            print('实时预览创建失败:', ex)
            return False

    def _apply_geometry(self):
        if not self._hwnd:
            return
        try:
            x, y, ww, wh = self._geometry()
            self.user32.SetWindowPos(
                self._hwnd, 0, x, y, ww, wh,
                0x0010 | 0x0004 | 0x0020)  # NOACTIVATE|NOZORDER|FRAMECHANGED
        except Exception:
            pass

    def _toggle_mode(self):
        self.mode = 'snapshot' if self.mode == 'live' else 'live'
        self._apply_geometry()
        self._dirty = True

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == 0x000F:  # WM_PAINT
                self._draw(hwnd)
                self.user32.ValidateRect(hwnd, None)
                return 0
            if msg == 0x0201:  # WM_LBUTTONDOWN: clickable LIVE/SNAPSHOT tab
                try:
                    lx = int(lparam) & 0xFFFF
                    ly = (int(lparam) >> 16) & 0xFFFF
                    if lx >= 32768:
                        lx -= 65536
                    if ly >= 32768:
                        ly -= 65536
                    rc = _RECT()
                    self.user32.GetClientRect(hwnd, ctypes.byref(rc))
                    cw = max(1, rc.right - rc.left)
                    ch = max(1, rc.bottom - rc.top)
                    img = self._img
                    if img is not None:
                        ih, iw = img.shape[:2]
                        ix = lx * iw / float(cw)
                        iy = ly * ih / float(ch)
                        if self.mode == 'live':
                            if ix >= iw - 170 and iy <= 40:
                                self._toggle_mode()
                        else:
                            if ix <= 170 and iy <= 46:
                                self._toggle_mode()
                except Exception:
                    pass
                return 0
            if msg == 0x0014:  # WM_ERASEBKGND
                return 1
            if msg == 0x0002:  # WM_DESTROY
                self._release_backbuffer()
                self._hwnd = None
                self.enabled = False
                return 0
        except Exception:
            pass
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _pump(self):
        try:
            msg = _MSG()
            while self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                self.user32.TranslateMessage(ctypes.byref(msg))
                self.user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass

    def _thread_main(self):
        """Dedicated GUI thread: owns the window and continuously pumps
        messages, so the preview never freezes even if vision work stalls."""
        try:
            if not self._create():
                self.enabled = False
                self._ready.set()
                return
        except Exception:
            self.enabled = False
            self._ready.set()
            return
        self._ready.set()
        while not self._stop.is_set() and self.enabled and self._hwnd:
            self._pump()
            if self._dirty and self._hwnd and self._img is not None:
                self._dirty = False
                self._draw(self._hwnd)
            time.sleep(0.01)
        try:
            if self._hwnd:
                self.user32.DestroyWindow(self._hwnd)
        except Exception:
            pass
        self._hwnd = None
        self._release_backbuffer()

    def show(self, img, clean_frame=None):
        if not self.enabled or img is None:
            return
        if self._thread is None:
            self._img = img
            if self._clean_bg is None and clean_frame is not None:
                try:
                    self._clean_bg = clean_frame.copy()
                except Exception:
                    self._clean_bg = None
            self._stop.clear()
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._thread_main, daemon=True,
                name='FishingPreviewWindow')
            self._thread.start()
            self._ready.wait(timeout=1.0)
            if self.game_hwnd:
                try:
                    self.user32.SetForegroundWindow(self.game_hwnd)
                except Exception:
                    pass
            if not self.enabled or not self._hwnd:
                self.enabled = False
                return
        with self._img_lock:
            self._img = img
        self._dirty = True

    def restore_game_focus(self):
        """If clicking/moving the preview window made it foreground, hand
        focus back to the game after the mouse button is released."""
        if not self.enabled or not self._hwnd or not self.game_hwnd:
            return False
        try:
            if self.user32.GetForegroundWindow() != self._hwnd:
                return False
            if self.user32.GetAsyncKeyState(1) & 0x8000:
                return False  # still dragging/resizing
            self.user32.SetForegroundWindow(self.game_hwnd)
            return True
        except Exception:
            return False

    def clean_frame(self, frame, is_fast=False):
        """Remove the preview window from a captured game frame.

        Desktop BitBlt captures topmost windows, so when the preview overlaps
        the game client (fullscreen) its pixels are replaced from the clean
        pre-preview game frame before any vision processing.
        """
        if (not self.enabled or frame is None or self._hwnd is None or
                is_fast or self._excluded_from_capture or
                self._clean_bg is None or
                self._clean_bg.shape[:2] != frame.shape[:2]):
            return frame
        try:
            if not self.game_hwnd:
                return frame
            cw, ch, cx, cy = get_client_geometry(self.game_hwnd)
            if cw <= 0 or ch <= 0:
                return frame
            rc = _RECT()
            if not self.user32.GetWindowRect(self._hwnd, ctypes.byref(rc)):
                return frame
            # Quick reject when the preview is completely outside game client
            if (rc.right <= cx or rc.left >= cx + cw or
                    rc.bottom <= cy or rc.top >= cy + ch):
                return frame
            fh, fw = frame.shape[:2]
            sx = fw / float(cw)
            sy = fh / float(ch)
            x0 = max(0, int(math.floor((rc.left - cx) * sx)) - 2)
            x1 = min(fw, int(math.ceil((rc.right - cx) * sx)) + 2)
            y0 = max(0, int(math.floor((rc.top - cy) * sy)) - 2)
            y1 = min(fh, int(math.ceil((rc.bottom - cy) * sy)) + 2)
            if x1 > x0 and y1 > y0:
                frame[y0:y1, x0:x1] = self._clean_bg[y0:y1, x0:x1]
        except Exception:
            pass
        return frame

    def close(self):
        self._stop.set()
        hwnd = self._hwnd
        if hwnd:
            try:
                self.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=1.0)
        self._hwnd = None
        self._img = None
        self._clean_bg = None
        self._thread = None


def _draw_bobber_diff_view(bobber, state, now, frame_no):
    """Render pre-cast vs post-cast landing checks for black/white, exposure
    and negative representations, including each peak position."""
    W, H = 1200, 675
    canvas = np.full((H, W, 3), 14, np.uint8)
    cv2.putText(canvas, 'BOBBER LANDING CHECK (pre-cast vs post-cast)',
                (18, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.64,
                (0, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(canvas, 'state=%s frame=%d  green box = fixed ROI  cross = peak' % (
        state, frame_no), (18, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
        (210, 210, 210), 1, cv2.LINE_AA)
    dbg = getattr(bobber, 'last_diff_debug', None)
    if not dbg or not dbg.get('reps'):
        cv2.putText(canvas, 'waiting for 6-frame pre/post comparison...',
                    (70, 180), cv2.FONT_HERSHEY_SIMPLEX, 0.75,
                    (0, 200, 255), 2, cv2.LINE_AA)
        if getattr(bobber, 'water_ref', None) is None:
            cv2.putText(canvas, 'NO pre-cast water reference (water_ref=None)',
                        (70, 230), cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                        (80, 80, 255), 2, cv2.LINE_AA)
        return canvas
    reps = dbg.get('reps') or {}
    fw = float(dbg.get('frame_w') or 1280)
    fh = float(dbg.get('frame_h') or 720)
    roi = dbg.get('roi') or [0.58, 0.75, 0.68, 0.90]
    items = [('black_white', 'BLACK / WHITE', (255, 255, 0)),
             ('exposure', 'EXPOSURE', (0, 220, 255)),
             ('negative', 'NEGATIVE', (255, 0, 255)),
             ('color_chroma', 'COLOR / CHROMA', (0, 255, 120)),
             ('local_contrast', 'LOCAL CONTRAST', (255, 150, 0)),
             ('stable_black_white', 'STABLE (25% TEMPORAL)', (180, 120, 255))]
    cw = 376
    ch = int(round(cw * fh / fw))
    for idx, (key, label, col) in enumerate(items):
        row, col_i = divmod(idx, 3)
        x0 = 18 + col_i * (cw + 14)
        ry_ = 58 + row * 296
        info = reps.get(key)
        cv2.putText(canvas, label, (x0, ry_ + 16), cv2.FONT_HERSHEY_SIMPLEX,
                    0.52, col, 2, cv2.LINE_AA)
        if not info:
            cv2.putText(canvas, 'no data', (x0 + 10, ry_ + 90),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (120, 120, 120), 1)
            continue
        mp = info['map']
        mh, mw = mp.shape[:2]
        color = cv2.applyColorMap(mp, cv2.COLORMAP_JET)
        full = cv2.resize(color, (cw, ch), interpolation=cv2.INTER_AREA)
        y1 = ry_ + 24
        canvas[y1:y1 + ch, x0:x0 + cw] = full
        # fixed ROI rectangle
        cv2.rectangle(canvas,
                      (x0 + int(roi[0] * cw), y1 + int(roi[1] * ch)),
                      (x0 + int(roi[2] * cw), y1 + int(roi[3] * ch)),
                      (0, 255, 0), 1)
        px, py = info['xy']
        mkx = x0 + int(round(px / fw * cw))
        mky = y1 + int(round(py / fh * ch))
        cv2.drawMarker(canvas, (mkx, mky), (255, 255, 255),
                       cv2.MARKER_CROSS, 18, 2)
        ok = bool(info.get('ok'))
        st = 'OK' if ok else 'FAIL'
        stcol = (0, 255, 0) if ok else (0, 80, 255)
        cv2.putText(canvas, '%s (%d,%d) pk=%.1f pr=%.1f cmp=%.2f' % (
            st, px, py, info.get('peak', 0.0),
            info.get('prominence', 0.0), info.get('compact', 0.0)),
            (x0, y1 + ch + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.38,
            stcol, 1, cv2.LINE_AA)
    chosen = dbg.get('chosen')
    cl = dbg.get('cluster')
    nrep = max(1, len(dbg.get('reps') or {}))
    if cl:
        cv2.putText(canvas, 'CHOSEN VOTE: %s  (%d/%d%s)  @ (%d,%d)  PATCH=%.1f' % (
            chosen, cl.get('votes', 0), nrep,
            ' strong single' if cl.get('single_strong') else '',
            int(round(cl['xy'][0])), int(round(cl['xy'][1])),
            float(cl.get('patch', 0.0))),
            (18, H - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.40,
            (0, 255, 0), 1, cv2.LINE_AA)
        pi = cl.get('patch_info') or {}
        if pi:
            cv2.putText(canvas,
                        'PATCH %.1f  center=%.1f ring=%.1f compact=%.2f stability=%.2f main=(%s)' % (
                            float(cl.get('patch', 0.0)),
                            pi.get('center', 0.0), pi.get('ring', 0.0),
                            pi.get('compact', 0.0), pi.get('stability', 0.0),
                            ','.join(str(v) for v in pi.get('main_xy', []))),
                        (18, H - 32), cv2.FONT_HERSHEY_SIMPLEX, 0.36,
                        (220, 220, 120), 1, cv2.LINE_AA)
        ssp = dbg.get('stable_spot')
        if ssp:
            cv2.putText(canvas,
                        '%s @ (%d,%d)  score=%.1f peak=%.1f prom=%.1f compact=%.2f  [E-prompt baseline]' % (
                            'STABLE-SPOT+CLOSEST' if ssp.get('combined') else 'STABLE-SPOT',
                            int(round(ssp.get('x', 0))), int(round(ssp.get('y', 0))),
                            float(ssp.get('score', 0.0)), float(ssp.get('peak', 0.0)),
                            float(ssp.get('prominence', 0.0)), float(ssp.get('compact', 0.0))),
                        (18, H - 48), cv2.FONT_HERSHEY_SIMPLEX, 0.34,
                        (0, 255, 180), 1, cv2.LINE_AA)
    else:
        cv2.putText(canvas, 'no majority cluster (need >=2 votes)' +
                    ('  chosen single: %s' % chosen if chosen else ''),
                    (18, H - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.48,
                    (0, 180, 255), 1, cv2.LINE_AA)
    return canvas


def _render_fishing_snapshot(state, bobber, frame, frame_no, now,
                             snap_lure, snap_lock_frame, snap_lock_xy,
                             bite_info, binfo):
    """Render the combined fishing snapshot canvas (in memory).

    Left: recognized hanging lure/bait crop + lock-location thumbnail.
    Right: landing checks, before/after patch comparison and model view.
    """
    W, TOP_H, H = 1570, 980, 1678
    canvas = np.full((H, W, 3), 16, dtype=np.uint8)
    title = 'FISHING SNAPSHOT  state=%s  frame=%d  time=%.2f' % (state, frame_no, now)
    cv2.putText(canvas, title, (18, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.62,
                (0, 255, 255), 1, cv2.LINE_AA)
    # ---- left: recognized hanging lure ----
    cv2.putText(canvas, 'RECOGNIZED LURE / BAIT ON ROD', (20, 55),
                cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 0), 1, cv2.LINE_AA)
    box_x, box_y, box_w = 20, 66, 320
    cv2.rectangle(canvas, (box_x, box_y), (box_x + box_w, box_y + box_w),
                  (70, 70, 70), 1)
    if snap_lure is not None:
        crop = snap_lure['crop']
        ch, cw = crop.shape[:2]
        sc = box_w / float(max(cw, ch))
        nw, nh = max(1, int(round(cw * sc))), max(1, int(round(ch * sc)))
        rimg = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_NEAREST)
        ox = box_x + (box_w - nw) // 2
        oy = box_y + (box_w - nh) // 2
        canvas[oy:oy + nh, ox:ox + nw] = rimg
        cx = ox + int(round(snap_lure['cx'] * sc))
        cy = oy + int(round(snap_lure['cy'] * sc))
        side = int(round(snap_lure.get('side', 56) * sc))
        cv2.rectangle(canvas, (cx - side // 2, cy - side // 2),
                      (cx + side // 2, cy + side // 2), (0, 255, 0), 2)
        cv2.drawMarker(canvas, (cx, cy), (0, 0, 255), cv2.MARKER_CROSS, 24, 2)
        info = snap_lure.get('info', {})
        lure_lines = [
            'view=%s  fallback=%s  polarity=%s' % (
                info.get('view', '?'), info.get('fallback', False),
                info.get('polarity', '?')),
            'pos=(%.3f,%.3f)  chroma=%.1f' % (
                info.get('nx', 0.0), info.get('ny', 0.0), info.get('chroma', 0.0)),
        ]
    else:
        cv2.putText(canvas, 'no lure learned yet', (40, 230),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2, cv2.LINE_AA)
        lure_lines = []
    yy = box_y + box_w + 24
    for ln in lure_lines:
        cv2.putText(canvas, ln, (20, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.48,
                    (230, 230, 230), 1, cv2.LINE_AA)
        yy += 23
    # ---- left lower: lock position on game frame ----
    cv2.putText(canvas, 'GAME VIEW / LOCK POSITION (1280x720)', (20, 476),
                cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 0), 1, cv2.LINE_AA)
    gx, gy, gw, gh = 20, 486, 320, 180
    cv2.rectangle(canvas, (gx, gy), (gx + gw, gy + gh), (70, 70, 70), 1)
    thumb_src = snap_lock_frame
    if thumb_src is None:
        thumb_src = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    gthumb = cv2.resize(thumb_src, (gw, gh), interpolation=cv2.INTER_AREA)
    if snap_lock_xy is not None:
        lx = gx + int(round(snap_lock_xy[0] * gw / 1280.0))
        ly = gy + int(round(snap_lock_xy[1] * gh / 720.0))
        hw = int(round(32 * gw / 1280.0)); hh = int(round(32 * gh / 720.0))
        cv2.rectangle(canvas, (lx - hw, ly - hh), (lx + hw, ly + hh), (0, 255, 0), 2)
        cv2.circle(canvas, (lx, ly), max(6, int(round(20 * gw / 1280.0))),
                   (255, 255, 0), 2)
        cv2.drawMarker(canvas, (lx, ly), (0, 0, 255), cv2.MARKER_CROSS, 18, 2)
    canvas[gy:gy + gh, gx:gx + gw] = gthumb
    # Draw fixed search ROI even before lock.
    try:
        rr = bobber.roi
        cv2.rectangle(canvas,
                      (gx + int(round(rr[0] * gw)), gy + int(round(rr[1] * gh))),
                      (gx + int(round(rr[2] * gw)), gy + int(round(rr[3] * gh))),
                      (0, 255, 0), 1)
    except Exception:
        pass
    # Draw the three representation peak positions (B/W, exposure, negative).
    dbg = getattr(bobber, 'last_diff_debug', None)
    if dbg and dbg.get('reps'):
        rep_cols = {'black_white': (255, 255, 0),
                    'exposure': (0, 220, 255),
                    'negative': (255, 0, 255),
                    'color_chroma': (0, 255, 120),
                    'local_contrast': (255, 150, 0),
                    'stable_black_white': (180, 120, 255)}
        rep_short = {'black_white': 'BW', 'exposure': 'EXP',
                     'negative': 'NEG', 'color_chroma': 'CLR',
                     'local_contrast': 'HP', 'stable_black_white': 'STB'}
        for key, col in rep_cols.items():
            info = dbg['reps'].get(key)
            if not info:
                continue
            px, py = info['xy']
            mx_ = gx + int(round(px * gw / 1280.0))
            my_ = gy + int(round(py * gh / 720.0))
            if gx <= mx_ < gx + gw and gy <= my_ < gy + gh:
                cv2.drawMarker(canvas, (mx_, my_), col,
                               cv2.MARKER_TILTED_CROSS, 12, 1)
                cv2.putText(canvas, rep_short[key], (mx_ + 4, my_ - 4),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.32, col, 1, cv2.LINE_AA)
    if snap_lock_xy is not None:
        # redraw markers after pasting thumbnail
        lx = gx + int(round(snap_lock_xy[0] * gw / 1280.0))
        ly = gy + int(round(snap_lock_xy[1] * gh / 720.0))
        hw = int(round(32 * gw / 1280.0)); hh = int(round(32 * gh / 720.0))
        cv2.rectangle(canvas, (lx - hw, ly - hh), (lx + hw, ly + hh), (0, 255, 0), 2)
        cv2.circle(canvas, (lx, ly), max(6, int(round(20 * gw / 1280.0))),
                   (255, 255, 0), 2)
        cv2.drawMarker(canvas, (lx, ly), (0, 0, 255), cv2.MARKER_CROSS, 18, 2)
    yy = gy + gh + 24
    if snap_lock_xy is not None:
        cv2.putText(canvas, 'LOCK @ (%.0f, %.0f)  [small 1280 coords]' % snap_lock_xy,
                    (20, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (230, 230, 230), 1, cv2.LINE_AA)
        yy += 22
    else:
        cv2.putText(canvas, 'waiting for bobber lock...', (20, yy),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 255), 1, cv2.LINE_AA)
        yy += 22
    try:
        rr = bobber.roi
        cv2.putText(canvas, 'ROI=(%.2f,%.2f,%.2f,%.2f)  view=%s  fallback=%s' % (
            rr[0], rr[1], rr[2], rr[3],
            (bobber.appearance or {}).get('view', '?'),
            (bobber.appearance or {}).get('fallback', '?')), (20, yy),
            cv2.FONT_HERSHEY_SIMPLEX, 0.40, (180, 220, 180), 1, cv2.LINE_AA)
        yy += 19
    except Exception:
        pass
    if dbg and dbg.get('reps'):
        rep_rows = [('black_white', 'BW', (255, 255, 0)),
                    ('exposure', 'EXP', (0, 220, 255)),
                    ('negative', 'NEG', (255, 0, 255)),
                    ('color_chroma', 'CLR', (0, 255, 120)),
                    ('local_contrast', 'HP', (255, 150, 0)),
                    ('stable_black_white', 'STB', (180, 120, 255))]
        for idx, (key, short, col) in enumerate(rep_rows):
            info = dbg['reps'].get(key)
            if not info:
                continue
            cx_ = 20 + (idx % 2) * 155
            cy_ = yy + (idx // 2) * 15
            cv2.putText(canvas, '%s(%d,%d)%s' % (
                short, info['xy'][0], info['xy'][1],
                'OK' if info.get('ok') else 'X'),
                (cx_, cy_), cv2.FONT_HERSHEY_SIMPLEX, 0.34, col, 1, cv2.LINE_AA)
        yy += 3 * 15 + 2
        cl = dbg.get('cluster')
        if cl:
            nrep_ = max(1, len(dbg.get('reps') or {}))
            vtxt = '+'.join(cl['names'])
            if len(vtxt) > 34:
                vtxt = '%s+...' % '+' .join(cl['names'][:2])
            cv2.putText(canvas, 'VOTE %d/%d%s @(%d,%d) PATCH=%.1f' % (
                cl['votes'], nrep_, ' STRONG' if cl.get('single_strong') else '',
                int(round(cl['xy'][0])), int(round(cl['xy'][1])),
                float(cl.get('patch', 0.0))),
                (20, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.34,
                (0, 255, 0), 1, cv2.LINE_AA)
            yy += 14
            # draw majority cluster location on the small game view
            vx = gx + int(round(cl['xy'][0] * gw / 1280.0))
            vy = gy + int(round(cl['xy'][1] * gh / 720.0))
            if gx <= vx < gx + gw and gy <= vy < gy + gh:
                cv2.circle(canvas, (vx, vy), 8, (255, 255, 255), 2)
                cv2.drawMarker(canvas, (vx, vy), (255, 255, 255),
                               cv2.MARKER_CROSS, 16, 2)
        ssp_l = dbg.get('stable_spot')
        if ssp_l:
            cv2.putText(canvas, '%s(%d,%d) sc=%.1f' % (
                'SSP+NEAR' if ssp_l.get('combined') else 'STABLE-SPOT',
                int(round(ssp_l.get('x', 0))), int(round(ssp_l.get('y', 0))),
                float(ssp_l.get('score', 0.0))),
                (20, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.34,
                (0, 255, 180), 1, cv2.LINE_AA)
            yy += 14
    if bite_info is not None:
        def _f(v):
            return ('%.2f' % v) if v is not None else '-'
        cv2.putText(canvas, 'BITE TRIGGERED: hold=%.2fs prob=%s tx=%s' % (
            bite_info.get('hold', 0.0), _f(bite_info.get('prob')),
            _f(bite_info.get('tex_avg'))), (20, yy),
            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 2, cv2.LINE_AA)
        yy += 24
    elif binfo is not None and binfo.get('state') == 'locked':
        cv2.putText(canvas, 'locked: color=%s corr=%.2f miss=%s' % (
            binfo.get('count', '-'), binfo.get('corr', 0.0),
            binfo.get('miss_frames', 0)), (20, yy),
            cv2.FONT_HERSHEY_SIMPLEX, 0.48, (200, 200, 200), 1, cv2.LINE_AA)
        yy += 24
    # ---- right: pre/post landing checks (B/W, exposure, negative); fall back
    # to the bite-model view when no diff debug exists yet.
    dbg_r = getattr(bobber, 'last_diff_debug', None)
    if dbg_r and dbg_r.get('reps'):
        rv = _draw_bobber_diff_view(bobber, state, now, frame_no)
    else:
        rv = _draw_model_view(bobber, state, now, frame_no)
    mv_small = cv2.resize(rv, (1200, 675), interpolation=cv2.INTER_AREA)
    canvas[60:60 + 675, 350:350 + 1200] = mv_small
    cv2.rectangle(canvas, (350, 60), (350 + 1199, 60 + 674), (0, 180, 0), 2)
    # ---- bottom: high-score before/after patch comparison ----
    pinfo = None
    plabel = ''
    ssp_b = dbg_r.get('stable_spot') if dbg_r else None
    if ssp_b and (ssp_b.get('patch_info') or {}).get('pre') is not None:
        pinfo = ssp_b.get('patch_info') or {}
        plabel = ('STABLE-SPOT + CLOSEST @ (%d,%d)' if ssp_b.get('combined')
                  else 'STABLE-SPOT @ E-prompt (%d,%d)') % (
            int(round(ssp_b.get('x', 0))), int(round(ssp_b.get('y', 0))))
    elif (dbg_r and dbg_r.get('cluster') and
          (dbg_r['cluster'].get('patch_info') or {}).get('pre') is not None):
        cl_b = dbg_r['cluster']
        pinfo = cl_b.get('patch_info') or {}
        plabel = 'LANDING VOTE @ (%d,%d)' % (
            int(round(cl_b['xy'][0])), int(round(cl_b['xy'][1])))
    y0p = 744
    cv2.rectangle(canvas, (350, y0p), (W - 14, TOP_H - 8), (40, 80, 40), 1)
    cv2.putText(canvas, 'HIGH-SCORE BEFORE / AFTER PATCH COMPARISON', (360, y0p + 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.56, (0, 255, 255), 1, cv2.LINE_AA)
    if pinfo is None:
        cv2.putText(canvas, 'waiting for before/after patch comparison...',
                    (370, y0p + 85), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (0, 200, 255), 1, cv2.LINE_AA)
    else:
        psize = 150
        xs = [365, 530, 695]
        labels = ['BEFORE (pre-cast)', 'AFTER (landing median)',
                  'DIFF (cross=main)']
        for i, (lab, xs_) in enumerate(zip(labels, xs)):
            cv2.putText(canvas, lab, (xs_, y0p + 43), cv2.FONT_HERSHEY_SIMPLEX,
                        0.35, (230, 230, 230), 1, cv2.LINE_AA)
            if i == 0:
                imgp = pinfo.get('pre')
            elif i == 1:
                imgp = pinfo.get('post')
            else:
                dm = pinfo.get('diff')
                imgp = cv2.applyColorMap(dm, cv2.COLORMAP_JET) if dm is not None else None
            if imgp is not None and getattr(imgp, 'size', 0):
                canvas[y0p + 50:y0p + 50 + psize, xs_:xs_ + psize] = cv2.resize(
                    imgp, (psize, psize), interpolation=cv2.INTER_NEAREST)
                cv2.rectangle(canvas, (xs_, y0p + 50),
                              (xs_ + psize, y0p + 50 + psize), (90, 90, 90), 1)
        ml = pinfo.get('main_local')
        dm = pinfo.get('diff')
        if ml and dm is not None and getattr(dm, 'size', 0):
            dh, dw = dm.shape[:2]
            mxp = xs[2] + int(round(ml[0] * psize / max(1, dw)))
            myp = y0p + 50 + int(round(ml[1] * psize / max(1, dh)))
            cv2.drawMarker(canvas, (mxp, myp), (255, 255, 255),
                           cv2.MARKER_CROSS, 22, 2)
        sx_ = 870
        ly = y0p + 55
        pos_xy = pinfo.get('xy') or [0, 0]
        lines = [
            ('PATCH SCORE = %.2f   %s' % (float(pinfo.get('score', 0.0)), plabel),
             (0, 255, 0)),
            ('locked position = (%d,%d)   main change = (%s)   offset = %.2f' % (
                int(round(pos_xy[0])), int(round(pos_xy[1])),
                ','.join(str(v) for v in pinfo.get('main_xy', [])),
                float(pinfo.get('offset', 0.0))), (230, 230, 230)),
            ('center = %.2f   ring = %.2f   peak = %.2f' % (
                float(pinfo.get('center', 0.0)), float(pinfo.get('ring', 0.0)),
                float(pinfo.get('peak', 0.0))), (230, 230, 230)),
            ('compact = %.2f   temporal stability = %.2f' % (
                float(pinfo.get('compact', 0.0)),
                float(pinfo.get('stability', 0.0))), (230, 230, 230)),
            ('left = BEFORE   middle = AFTER   right = DIFF   cross = main changed pixel',
             (180, 220, 180)),
        ]
        for txt_, col_ in lines:
            cv2.putText(canvas, txt_, (sx_, ly), cv2.FONT_HERSHEY_SIMPLEX,
                        0.38, col_, 1, cv2.LINE_AA)
            ly += 26
    # ---- bottom: bite model view (grayscale center disk + history) ----
    ym = 992
    try:
        mview = _draw_model_view(bobber, state, now, frame_no)
    except Exception:
        mview = None
    if mview is not None:
        mv2 = cv2.resize(mview, (1200, 675), interpolation=cv2.INTER_AREA)
        canvas[ym:ym + 675, 350:350 + 1200] = mv2
        cv2.rectangle(canvas, (350, ym), (350 + 1199, ym + 674),
                      (0, 180, 0), 2)
    else:
        cv2.putText(canvas, 'MODEL VIEW unavailable', (360, ym + 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 180, 255), 1, cv2.LINE_AA)
    return canvas


def _write_fishing_snapshot(path, state, bobber, frame, frame_no, now,
                            snap_lure, snap_lock_frame, snap_lock_xy,
                            bite_info, binfo):
    """Write the combined snapshot PNG (overwrite in place)."""
    canvas = _render_fishing_snapshot(
        state, bobber, frame, frame_no, now, snap_lure,
        snap_lock_frame, snap_lock_xy, bite_info, binfo)
    tmp = path + '.tmp.png'
    imwrite(tmp, canvas)
    os.replace(tmp, path)


def _compose_snapshot_preview(snap):
    """Frame the live snapshot canvas for the preview window with a LIVE tab."""
    W = 1080
    bh = max(1, int(round(snap.shape[0] * W / float(max(1, snap.shape[1])))))
    body = cv2.resize(snap, (W, bh), interpolation=cv2.INTER_AREA)
    bar = np.full((34, W, 3), 22, dtype=np.uint8)
    cv2.rectangle(bar, (4, 3), (132, 31), (0, 130, 130), -1)
    cv2.putText(bar, 'LIVE', (36, 25), cv2.FONT_HERSHEY_SIMPLEX,
                0.62, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(bar, 'LIVE SNAPSHOT CONTENT (same as fishing_snapshot.png; click LIVE to switch)',
                (146, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                (0, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([bar, body])


def annotate(frame, res, extra_text=''):
    img = frame.copy()
    p = res['prompts']
    dial = res['dial']
    fish = res['fish']
    txt = f"cast={p['cast_score']:.2f} reel={p['reel_score']:.2f} {extra_text}"
    cv2.putText(img, txt, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2, cv2.LINE_AA)
    if dial:
        cx, cy, r = int(dial['cx']), int(dial['cy']), int(dial['r'])
        cv2.circle(img, (cx, cy), r, (0, 255, 0), 2)
        cv2.circle(img, (cx, cy), int(r * 0.25), (0, 200, 0), 1)
        cv2.circle(img, (cx, cy), int(r * 0.84), (0, 200, 0), 1)
        cv2.drawMarker(img, (cx, cy), (0, 255, 0), cv2.MARKER_CROSS, 20, 2)
        if fish:
            fx, fy = int(fish['x']), int(fish['y'])
            cv2.circle(img, (fx, fy), 10, (255, 0, 255), 2)
            cv2.line(img, (cx, cy), (fx, fy), (255, 0, 255), 2)
            cv2.putText(img, f"fish {fish['angle_deg']:.1f}deg p={fish['progress']:.2f}",
                        (fx + 15, fy), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 0, 255), 2, cv2.LINE_AA)
            # aim point at 0.68R
            tx = int(cx + r * 0.68 * math.cos(math.radians(fish['angle_deg'])))
            ty = int(cy + r * 0.68 * math.sin(math.radians(fish['angle_deg'])))
            cv2.circle(img, (tx, ty), 7, (255, 255, 0), 2)
    return img


def offline_analyze(path, template_dir, ui_scale):
    frame = imread(path, cv2.IMREAD_COLOR)
    if frame is None:
        print('无法读取图片:', _display_path(path))
        return 2
    v = Vision(template_dir)
    scales = scale_candidates(frame.shape[0], ui_scale)
    res = v.analyze(frame, scales)
    p = res['prompts']
    print('图片:', _display_path(path), frame.shape)
    print('  cast prompt: score=%.3f hit=%s' % (p['cast_score'], p['cast']))
    print('  reel prompt: score=%.3f hit=%s' % (p['reel_score'], p['reel']))
    print('  dial:', res['dial'])
    print('  fish:', res['fish'])
    out = os.path.splitext(path)[0] + '_annotated.png'
    imwrite(out, annotate(frame, res, 'offline'))
    print('  标注图已保存:', _display_path(out))
    return 0


def main():
    ap = argparse.ArgumentParser(description='Fallout 76 自动钓鱼（视觉识别 + 键鼠模拟）')
    ap.add_argument('--version', action='version',
                    version='Automated-Fishing v%s' % APP_VERSION)
    ap.add_argument('--dry-run', action='store_true', help='只识别并打印状态，不发送键鼠输入')
    ap.add_argument('--debug', action='store_true', help='状态变化/定时保存标注截图到 debug_out/')
    ap.add_argument('--fps', type=float, default=120.0,
                    help='主循环频率上限，默认 120（小游戏内使用局部高速抓屏）')
    ap.add_argument('--record-video', default='',
                    help='把带检测指数叠加的完整钓鱼过程录成 mp4（如 fishing_analysis.mp4）')
    ap.add_argument('--record-model-view', default='',
                    help='只录模型看到的灰度中心小块/5帧历史/指数，输出 mp4（如 model_view.mp4）')
    ap.add_argument('--record-fps', type=float, default=15.0, help='录像帧率（默认 15）')
    ap.add_argument('--record-max-seconds', type=float, default=0.0,
                    help='录像最长秒数，0=不限（配合 --record-stop-cycle 使用）')
    ap.add_argument('--record-stop-cycle', action='store_true',
                    help='录完一次完整流程（抛竿→咬钩→小游戏→回到等待）后自动退出')
    ap.add_argument('--record-cycles', type=int, default=0,
                    help='连续录制 N 次完整钓鱼流程后自动退出（0=不限）')
    ap.add_argument('--record-log', default='',
                    help='逐帧记录所有检测指数的 CSV 文件路径（可与录像同时使用）')
    ap.add_argument('--snapshot-dir', default=os.path.join(BASE_DIR, 'snapshots'),
                    help='每次钓鱼覆盖输出 fishing_snapshot.png 的目录（默认 snapshots）')
    ap.add_argument('--vanilla-invert', action='store_true',
                    help='原版 A/D 方向映射取反（默认假设 D=角度增大、A=角度减小，运行中会自动纠正）')
    ap.add_argument('--ui-scale', type=float, default=1.0,
                    help='提示文字缩放修正（默认按 高度/1440 自动换算；识别不到时可试 0.9~1.1）')
    ap.add_argument('--prompt-threshold', type=float, default=0.78, help='按钮提示模板匹配阈值')
    ap.add_argument('--preview', dest='preview', action='store_true',
                    default=True,
                    help='运行时显示实时识别与模型视野小窗口（默认开启）')
    ap.add_argument('--no-preview', dest='preview', action='store_false',
                    help='关闭实时预览小窗口（无界面/录屏时使用）')
    ap.add_argument('--preview-mode', choices=('live', 'snapshot'),
                    default='live',
                    help='预览窗口初始视图：live=实时识别+模型；snapshot=fishing_snapshot.png 同内容实时更新（窗口内可点击 SNAPSHOT/LIVE 切换）')
    ap.add_argument('--no-trace', action='store_true',
                    help='关闭调试轨迹记录（默认开启：每次运行记录小游戏坐标/控制逻辑与轮盘截图）')
    ap.add_argument('--trace-dir', default='',
                    help='调试轨迹目录，默认 local_artifacts/trace（只保留最近 3 个会话）')
    ap.add_argument('--trace-max-frames', type=int, default=1500,
                    help='每个会话最多保留的轮盘截图数量，默认 1500（超出轮转删除最旧）')
    ap.add_argument('--capture-mode', choices=('auto', 'screen', 'printwindow'),
                    default='auto',
                    help='画面抓取方式：auto=自动（窗口/无边框用桌面抓屏，黑帧时回退 '
                         'PrintWindow）；screen=只用桌面抓屏；printwindow=只用窗口内容抓取')
    ap.add_argument('--toggle-key', default='',
                    help='可选：自定义开/关键；默认留空 = 打开脚本即自动运行（不再需要启动热键）')
    ap.add_argument('--quit-key', default='win+f9', help='退出键，默认 win+f9')
    ap.add_argument('--shot-key', default='win+f10', help='保存截图键，默认 win+f10')
    ap.add_argument('--view', choices=('auto', 'normal', 'reverse', 'facing'),
                    default='auto',
                    help='钓鱼视角：auto=按玩家屏幕位置自动识别（推荐）；'
                         'normal=正常视角（玩家左侧近景）；reverse=反向视角（玩家右侧近景）；'
                         'facing=对面/广角视角（玩家左上较远）')
    ap.add_argument('--bobber-roi', default='auto',
                    help='浮漂搜索区域：默认 auto = 根据抛竿前学到的鱼饵位置/视角自动选固定落水区；'
                         '也可手动写 x0,y0,x1,y1（画面比例）')
    ap.add_argument('--bobber-settle', type=float, default=0.0,
                    help='进入 BOBBERING（显示 E) 开始卷线）后额外等待的秒数，默认 0：'
                         '此时浮漂已稳定在水面，立即记录稳定参照位置；仅在抛竿延迟异常时才调大')
    ap.add_argument('--bite-model', default='auto',
                    help='参考水面小咬钩模型路径；默认 auto = ml/weights/bite_model.npz，'
                         '不存在则自动回退到规则判定')
    ap.add_argument('--no-bite-model', action='store_true',
                    help='禁用小咬钩模型，仅使用水面参照规则判定')
    ap.add_argument('--no-auto-cast', action='store_true', help='只做提竿/控盘，不自动按 E 抛竿')
    ap.add_argument('--landing-model', default='auto',
                    help='鱼饵落水位置定位模型：auto=自动加载 '
                         'ml/weights/landing_model.npz；off=只用规则检测；也可填写模型路径')
    ap.add_argument('--minigame-model', default='auto',
                    help='抓鱼小游戏 A/D 控制模型：auto=自动加载 '
                         'ml/weights/minigame_policy.npz（默认，低置信度时回退规则）；'
                         'off=只用规则控制；也可填写模型路径')
    ap.add_argument('--bait-mode', choices=('standard', 'auto'), default='standard',
                    help='鱼饵不足时的处理：standard=标准钓鱼，没饵就停止自动钓鱼（默认）；'
                         'auto=自动切换鱼饵继续钓')
    ap.add_argument('--bait-order', default='all',
                    help='auto 模式的鱼饵选择：单种如 common（只用普通，当前不对会自动切换，用完停止）；'
                         '组合如 common,improved（不在组合内会自动切换，用完后按顺序切换）；'
                         'all=普通→改良→卓越。支持 common/普通、improved/改良、superb/卓越')
    ap.add_argument('--cast-cooldown', type=float, default=2.8, help='两次抛竿按键最小间隔秒')
    ap.add_argument('--hook-cooldown', type=float, default=0.75, help='两次提竿按键最小间隔秒')
    ap.add_argument('--menu', action='store_true',
                    help='启动时交互选择鱼饵模式（run.bat 调用；在 Python 内显示中文菜单）')
    ap.add_argument('--check', action='store_true',
                    help='检查运行环境与内置资源（模板/咬钩模型/OCR脚本）后退出')
    ap.add_argument('--self-test', action='store_true', help='用内置合成样本自检视觉算法')
    ap.add_argument('--analyze', metavar='IMAGE', help='离线分析一张截图并输出标注图')
    args = ap.parse_args()

    if (getattr(sys, 'frozen', False) and len(sys.argv) == 1 and
            not args.analyze and not args.self_test):
        args.menu = True

    if args.menu:
        # Chinese interactive menu + disclaimer kept in Python (batch files are
        # ASCII-only so Windows codepage / line-ending issues cannot corrupt it).
        def _menu_ask(prompt, default):
            try:
                val = input(prompt).strip()
            except EOFError:
                val = ''
            return val or default

        _font5 = {
            'A': ('01110', '10001', '10001', '11111', '10001', '10001', '10001'),
            'U': ('10001', '10001', '10001', '10001', '10001', '10001', '01110'),
            'T': ('11111', '00100', '00100', '00100', '00100', '00100', '00100'),
            'O': ('01110', '10001', '10001', '10001', '10001', '10001', '01110'),
            'M': ('10001', '11011', '10101', '10101', '10001', '10001', '10001'),
            'E': ('11111', '10000', '10000', '11110', '10000', '10000', '11111'),
            'D': ('11110', '10001', '10001', '10001', '10001', '10001', '11110'),
            '-': ('00000', '00000', '00000', '11111', '00000', '00000', '00000'),
            'F': ('11111', '10000', '10000', '11110', '10000', '10000', '10000'),
            'I': ('11111', '00100', '00100', '00100', '00100', '00100', '11111'),
            'S': ('01111', '10000', '10000', '01110', '00001', '00001', '11110'),
            'H': ('10001', '10001', '10001', '11111', '10001', '10001', '10001'),
            'N': ('10001', '11001', '10101', '10011', '10001', '10001', '10001'),
            'G': ('01110', '10001', '10000', '10111', '10001', '10001', '01110'),
        }
        def _render_3d(text):
            cols = 0
            for ch in text:
                cols += 5 + (1 if ch != ' ' else 2)
            w = cols + 1
            grid = [[0] * w for _ in range(9)]
            x = 0
            for ch in text:
                g = _font5.get(ch.upper())
                if g is None:
                    x += 6
                    continue
                for r in range(7):
                    for c in range(5):
                        if g[r][c] == '1':
                            grid[r][x + c] = 1
                x += 6
            out = []
            for r in range(8):
                line = []
                for c in range(w - 1):
                    if grid[r][c]:
                        line.append('█')
                    elif r > 0 and c > 0 and grid[r - 1][c - 1]:
                        line.append('░')
                    else:
                        line.append(' ')
                out.append(''.join(line).rstrip())
            return '\n'.join(out)

        print(_render_3d('Automated-Fishing'))
        print('  Automated-Fishing v%s  /  Fallout 76 自动钓鱼辅助' % APP_VERSION)
        print('=' * 72)
        print(' 注意事项:')
        print('  1. 尽量选择水面干净、开阔、没有漂浮物/水草/浮木/岩石倒影的钓点')
        print('  2. 鱼漂/鱼饵请使用与钓点水面和背景颜色完全不同的颜色')
        print('=' * 72)
        print(' 免责声明 / DISCLAIMER')
        print(' 本项目仅供学习、研究与个人游戏辅助测试，不隶属于 Bethesda、Fallout 76、')
        print(' 或其作者，也不代表官方。禁止用于商业用途、恶意破坏游戏')
        print(' 平衡、影响其他玩家或违反游戏服务条款的行为。')
        print(' 使用本工具可能导致账号警告、封禁、数据异常或其他损失，所有风险由使用者')
        print(' 自行承担，作者不承担任何直接或间接责任。')
        print(' 完成许可协议确认后，下一步才可选择钓鱼功能。')
        print('=' * 72)
        print(' 许可协议确认（必须明确选择同意或不同意）：')
        print('   1. 我已阅读、理解并同意以上免责声明')
        print('   2. 不同意并退出')
        while True:
            try:
                ans = input('请选择 [1/2]（直接回车不会继续，必须输入）: ').strip()
            except EOFError:
                ans = '2'
            if ans in ('1', '2'):
                break
            print('  请输入 1 或 2。')
        if ans == '2':
            print('你选择了不同意免责声明，程序退出。')
            return 0

        def _show_fish_records():
            path = os.path.join(BASE_DIR, 'caught_fish.txt')
            print('')
            print('=' * 72)
            print(' 钓鱼记录（caught_fish.txt）')
            print('=' * 72)
            if not os.path.isfile(path):
                print(' 暂无钓鱼记录。')
                return
            try:
                lines = open(path, encoding='utf-8').read().splitlines()
                if not lines:
                    print(' 暂无记录。')
                    return
                if len(lines) > 102:
                    print(' ...仅显示最近 100 条（共 %d 行）...' % len(lines))
                    lines = lines[:1] + lines[-100:]
                for ln in lines:
                    print(' ' + ln)
            except Exception as ex:
                print(' 读取钓鱼记录失败:', ex)

        while True:
            print('')
            print(' 请选择功能：')
            print('    1. 只使用一种鱼饵（当前不是该鱼饵会自动切换；用完停止）')
            print('    2. 多种鱼饵组合（当前不在组合内会自动切换；用完切换下一种）')
            print('    3. 查看钓鱼记录')
            print('    4. 退出')
            m = _menu_ask('请选择 [1/2/3/4]（直接回车=1）: ', '1')
            if m == '3':
                _show_fish_records()
                try:
                    input('按回车返回功能菜单...')
                except EOFError:
                    pass
                continue
            if m in ('4', '退出', 'exit', 'quit', 'q'):
                print('程序退出。')
                return 0
            if m in ('1', '2'):
                break
            print('  请输入 1、2、3 或 4。')

        if m == '2':
            print('')
            print('  请选择鱼饵组合：')
            print('    1. 普通 + 改良')
            print('    2. 普通 + 卓越')
            print('    3. 改良 + 卓越')
            print('    4. 普通 + 改良 + 卓越')
            cmap = {'1': 'common,improved',
                    '2': 'common,superb',
                    '3': 'improved,superb',
                    '4': 'common,improved,superb'}
            c = _menu_ask('请选择 [1/2/3/4]（直接回车=4）: ', '4')
            if c not in cmap:
                c = '4'
            args.bait_mode = 'auto'
            args.bait_order = cmap[c]
            print('组合模式已选择: %s' % ' → '.join(
                {'common': '普通鱼饵', 'improved': '改良鱼饵', 'superb': '卓越鱼饵'}[x]
                for x in args.bait_order.split(',')))
        else:
            print('')
            print('  只使用哪一种鱼饵？')
            print('    1. 普通鱼饵')
            print('    2. 改良鱼饵')
            print('    3. 卓越鱼饵')
            smap = {'1': 'common', '2': 'improved', '3': 'superb'}
            s = _menu_ask('请选择 [1/2/3]（直接回车=1）: ', '1')
            if s not in smap:
                s = '1'
            args.bait_mode = 'auto'
            args.bait_order = smap[s]
            print('单鱼饵模式已选择: %s' % {
                'common': '普通鱼饵', 'improved': '改良鱼饵',
                'superb': '卓越鱼饵'}[args.bait_order])

        print('')
        print('  游戏画面模式（窗口 / 无边框全屏 / 全屏均可自动识别）：')
        print('    1. 自动抓屏（推荐，窗口与全屏通用）')
        print('    2. 独占全屏兼容（强制 PrintWindow 窗口内容抓取）')
        print('    3. 仅桌面抓屏（强制 screen）')
        dmap = {'1': 'auto', '2': 'printwindow', '3': 'screen'}
        d = _menu_ask('请选择 [1/2/3]（直接回车=1）: ', '1')
        if d not in dmap:
            d = '1'
        args.capture_mode = dmap[d]
        print('画面模式已选择: %s' % {
            'auto': '自动（支持窗口/无边框全屏/全屏）',
            'printwindow': '独占全屏兼容（PrintWindow）',
            'screen': '仅桌面抓屏'}[args.capture_mode])
        print('')
        print('  钓鱼视角识别（三个视角玩家位置不同；自动识别，识别错可手动指定）：')
        print('    1. 自动识别（推荐，按玩家位置判断）')
        print('    2. 正常视角（玩家在左侧近景）')
        print('    3. 反向视角（玩家在右侧近景）')
        print('    4. 对面/广角视角（玩家在左上较远）')
        vmap = {'1': 'auto', '2': 'normal', '3': 'reverse', '4': 'facing'}
        vv = _menu_ask('请选择 [1/2/3/4]（直接回车=1）: ', '1')
        if vv not in vmap:
            vv = '1'
        args.view = vmap[vv]
        print('视角设置: %s' % {
            'auto': '自动识别（按玩家位置）',
            'normal': '固定正常视角',
            'reverse': '固定反向视角',
            'facing': '固定对面/广角视角'}[args.view])
        print('')

    template_dir = os.path.join(RES_DIR, 'templates')

    if args.check:
        try:
            vv = Vision(template_dir)
            bb = BobberTracker()
            mp = os.path.join(RES_DIR, 'ml', 'weights', 'bite_model.npz')
            model_ok = bool(os.path.isfile(mp) and bb.load_bite_model(mp))
            ps_ok = os.path.isfile(os.path.join(RES_DIR, 'tools', 'win_ocr.ps1'))
            print('CHECK: version=v%s templates=%d model=%s ocr_script=%s' % (
                APP_VERSION, len(vv.templates), model_ok, ps_ok))
            print('CHECK', 'PASS' if (model_ok and ps_ok) else 'FAIL')
            return 0 if (model_ok and ps_ok) else 1
        except Exception as ex:
            print('CHECK FAIL:', ex)
            return 1

    if args.analyze:
        return offline_analyze(args.analyze, template_dir, args.ui_scale)

    if args.self_test:
        return run_self_test(template_dir)

    hwnd = find_game_window()
    if not hwnd:
        print('找不到 Fallout76 窗口，请先启动游戏。')
        try:
            from f76win import list_game_window_candidates
            print('检测到的可见窗口（用于排查 Microsoft Store / Game Pass 版本）：')
            for area, hh, cls, title, pid, exe, _ha in list_game_window_candidates(12):
                print('  hwnd=%s class=%s title=%r pid=%s exe=%s area=%s' % (
                    hh, cls, title, pid, exe or '?', area))
        except Exception:
            pass
        print('支持的可执行文件: Fallout76.exe / Project76_GamePass.exe')
        return 1

    fish_log_path = os.path.join(BASE_DIR, 'caught_fish.txt')
    print('钓获 OCR: 多遍识别 + 官方鱼类名称校对（已内置 %d 个名称）' %
          len(KNOWN_FISH_NAMES))

    FISH_LOG_HEADER = '时间\t收获\t校准名字\t第几次钓鱼\t第几次收杆'

    def _calibrated_columns(raw):
        raw = (raw or '').strip()
        if not raw:
            return '未识别', '未识别'
        cal, kind, _conf = calibrate_fish_name(raw)
        if kind == 'fish' and cal:
            return raw, cal
        if kind == 'junk':
            return raw, '非鱼类'
        return raw, '未识别'

    def _migrate_fish_log():
        """Upgrade old two-column log to the 5-column format."""
        if not os.path.isfile(fish_log_path):
            return
        try:
            lines = open(fish_log_path, encoding='utf-8',
                         errors='ignore').read().splitlines()
            if lines and lines[0].strip() == FISH_LOG_HEADER:
                return
            rows = []
            for ln in lines:
                if not ln.strip():
                    continue
                if ln.strip() == FISH_LOG_HEADER or ln.startswith('时间\t鱼'):
                    continue
                parts = ln.split('\t')
                t = parts[0].strip()
                if len(parts) >= 5:
                    rows.append(parts[:5])
                    continue
                raw = parts[1].strip() if len(parts) > 1 else ''
                r, c = _calibrated_columns(raw)
                rows.append([t, r, c, '', ''])
            tmp = fish_log_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(FISH_LOG_HEADER + '\n')
                for row in rows:
                    f.write('\t'.join(row) + '\n')
            os.replace(tmp, fish_log_path)
            print('钓鱼记录格式已升级: 时间 / 收获 / 校准名字 / 第几次钓鱼 / 第几次收杆')
        except Exception as ex:
            print('钓鱼记录格式升级失败:', ex)

    _migrate_fish_log()

    def _record_caught_fish(crop, stamp, cast_no=0, hook_no=0):
        """Background OCR of the reward label + append to root log file."""
        try:
            od = os.path.join(BASE_DIR, 'local_artifacts', 'ocr_tmp')
            os.makedirs(od, exist_ok=True)
            fn = os.path.join(od, 'fish_%s.png' % time.strftime('%Y%m%d_%H%M%S'))
            # Save an enlarged debug copy; OCR runs on the native-resolution
            # crop with multi-pass voting + known-species correction.
            if crop.shape[0] > 0 and abs(crop.shape[0] - 160) > 12:
                sc = 160.0 / crop.shape[0]
                ocr_img = cv2.resize(crop, None, fx=sc, fy=sc,
                                     interpolation=cv2.INTER_CUBIC)
            else:
                ocr_img = crop
            imwrite(fn, ocr_img)
            info = ocr_reward_label(crop, work_dir=od)
            raw = (info.get('raw') or '').strip() or '未识别'
            kind = info.get('kind') or 'unknown'
            cal = (info.get('calibrated') or '').strip()
            if kind == 'fish' and cal:
                calib = cal
            elif kind == 'junk':
                calib = '非鱼类'
            else:
                calib = '未识别'
            new_file = not os.path.exists(fish_log_path)
            with open(fish_log_path, 'a', encoding='utf-8') as f:
                if new_file:
                    f.write(FISH_LOG_HEADER + '\n')
                f.write('%s\t%s\t%s\t%s\t%s\n' % (
                    stamp, raw.replace('\t', ' '), calib,
                    cast_no if cast_no else '', hook_no if hook_no else ''))
            print('[%s] 钓获记录: 收获=%s → 校准=%s (钓鱼#%s 收杆#%s) → caught_fish.txt' % (
                stamp[11:], raw, calib, cast_no or '-', hook_no or '-'))
            try:
                files = sorted(os.listdir(od))
                for old in files[:-40]:
                    if old.startswith('fish_') and old.endswith('.png'):
                        os.remove(os.path.join(od, old))
            except Exception:
                pass
        except Exception as ex:
            print('钓获记录失败:', ex)

    v = Vision(template_dir)
    v.PROMPT_THRESHOLD = args.prompt_threshold
    bobber = BobberTracker()
    bobber.lock_settle = max(0.0, float(args.bobber_settle))
    bobber.forced_view = None if args.view == 'auto' else args.view
    if args.no_bite_model:
        print(' 咬钩小模型: 已禁用，使用水面参照规则判定')
    else:
        model_path = args.bite_model
        if model_path.strip().lower() in ('', 'auto'):
            model_path = os.path.join(RES_DIR, 'ml', 'weights', 'bite_model.npz')
        if os.path.isfile(model_path) and bobber.load_bite_model(model_path):
            print(' 咬钩小模型: 已加载 (%s)' % _display_path(model_path))
        else:
            print(' 咬钩小模型: 未找到/加载失败 (%s)，使用规则回退' % _display_path(model_path))
    # Dedicated bait-landing-position model (ml/train_landing.py).
    _lm = str(getattr(args, 'landing_model', 'auto') or 'auto').strip()
    if _lm.lower() != 'off':
        _lmp = _lm
        if _lm.lower() in ('auto', 'on', 'true', '1', ''):
            _lmp = os.path.join(RES_DIR, 'ml', 'weights', 'landing_model.npz')
        if os.path.isfile(_lmp) and bobber.load_landing_model(_lmp):
            print(' 落水定位模型: 已加载 (%s)' % _display_path(_lmp))
        else:
            print(' 落水定位模型: 未找到/加载失败 (%s)，使用规则回退' % _display_path(_lmp))
    # Optional learned A/D minigame policy (trained by ml/train_minigame.py).
    minigame_policy = None
    _mgm = str(getattr(args, 'minigame_model', 'auto') or 'auto').strip()
    if _mgm.lower() != 'off':
        _mp = _mgm
        if _mgm.lower() in ('auto', 'on', 'true', '1', ''):
            _mp = os.path.join(RES_DIR, 'ml', 'weights', 'minigame_policy.npz')
        if os.path.isfile(_mp):
            try:
                from ml.minigame_model import load_policy
                minigame_policy = load_policy(_mp)
                if minigame_policy is not None:
                    print('抓鱼控制模型: 已加载 %s' % os.path.basename(_mp))
                else:
                    print('抓鱼控制模型: 加载失败，回退规则控制')
            except Exception as ex:
                print('抓鱼控制模型加载异常，回退规则控制:', ex)
        else:
            print('抓鱼控制模型: 未找到 %s，使用规则控制器' % _mp)

    mouse_driver = MouseDriver()
    mouse_driver.start()
    cap = AsyncCapture(hwnd, capture_mode=args.capture_mode)
    cap.start()
    cap_seq = 0
    last_prompts = None
    record_writer = None
    model_view_writer = None
    record_last_t = 0.0
    record_started = 0.0
    record_minigame_seen = False
    record_minigame_end = 0.0
    record_stop_flag = False
    record_cycles_done = 0
    snap_path = None
    snap_lure = None
    snap_lock_frame = None
    snap_lock_xy = None
    snap_lock_view = ''
    snap_lock_prob_saved = False
    snap_bite = None
    if args.snapshot_dir and args.snapshot_dir.strip().lower() not in ('', 'off', 'none'):
        sd = os.path.abspath(args.snapshot_dir)
        os.makedirs(sd, exist_ok=True)
        snap_path = os.path.join(sd, 'fishing_snapshot.png')
        print('实时钓鱼快照: %s（每次钓鱼覆盖）' % _display_path(snap_path))
    trace = None
    if not args.no_trace:
        td = (args.trace_dir or '').strip()
        if not td:
            td = os.path.join(BASE_DIR, 'local_artifacts', 'trace')
        elif not os.path.isabs(td):
            td = os.path.join(BASE_DIR, td)
        try:
            trace = TraceRecorder(td, max_frames=args.trace_max_frames)
            gcw, gch, gsx, gsy = get_client_geometry(hwnd)
            trace.set_meta({
                'created': time.strftime('%Y-%m-%d %H:%M:%S'),
                'version': APP_VERSION,
                'client': [gcw, gch],
                'capture_mode': args.capture_mode,
                'bait_mode': args.bait_mode,
                'bait_order': args.bait_order,
                'note': 'trace.jsonl = per-frame coordinates/control logic; '
                        'frames/*.jpg = corresponding dial screenshot',
            })
            print('调试轨迹记录: %s（坐标/控制逻辑 JSONL + 轮盘截图）' %
                  _display_path(trace.dir))
        except Exception as ex:
            print('调试轨迹初始化失败:', ex)
            trace = None
    record_log_fh = None
    if args.record_log:
        lp = os.path.abspath(args.record_log)
        ld = os.path.dirname(lp)
        if ld:
            os.makedirs(ld, exist_ok=True)
        record_log_fh = open(lp, 'w', encoding='utf-8', buffering=1)
        record_log_fh.write('time,state,frame,bait,locked,lock_x,lock_y,color,corr,'
                            'water_diff,water_corr,color_diff,prob,tx,hold,bite,'
                            'dial_ok,fish_ang,fish_p,ball_ang,ball_r\n')
        print('指数日志输出:', _display_path(lp))
    if args.record_model_view:
        mvp = os.path.abspath(args.record_model_view)
        md = os.path.dirname(mvp)
        if md:
            os.makedirs(md, exist_ok=True)
        model_view_writer = SafeVideoWriter(
            mvp, cv2.VideoWriter_fourcc(*'mp4v'),
            max(1.0, float(args.record_fps)), (1280, 720))
        if not model_view_writer.isOpened():
            print('无法创建模型视野录像:', _display_path(mvp))
            return 2
        print('模型视野录像输出:', _display_path(mvp))
    if args.record_video:
        rp = os.path.abspath(args.record_video)
        rd = os.path.dirname(rp)
        if rd:
            os.makedirs(rd, exist_ok=True)
        record_writer = SafeVideoWriter(
            rp, cv2.VideoWriter_fourcc(*'mp4v'),
            max(1.0, float(args.record_fps)), (1280, 720))
        if not record_writer.isOpened():
            print('无法创建录像文件:', _display_path(rp))
            return 2
        print('录像输出:', _display_path(rp))
    debug_dir = os.path.join(BASE_DIR, 'debug_out')
    if args.debug:
        os.makedirs(debug_dir, exist_ok=True)

    try:
        hk_start = Hotkey(args.toggle_key) if args.toggle_key.strip() else None
        hk_quit = Hotkey(args.quit_key)
        hk_shot = Hotkey(args.shot_key)
    except ValueError as ex:
        print('热键格式错误:', ex)
        return 2
    # Parse bait options
    BAIT_NAMES = ('common', 'improved', 'superb')
    BAIT_LABEL = {'common': '普通鱼饵', 'improved': '改良鱼饵', 'superb': '卓越鱼饵'}
    _bait_alias = {
        'common': 'common', '普通': 'common', '普通鱼饵': 'common', '0': 'common',
        'improved': 'improved', '改良': 'improved', '改良鱼饵': 'improved', '1': 'improved',
        'superb': 'superb', '卓越': 'superb', '卓越鱼饵': 'superb', '2': 'superb',
    }
    bait_order_arg = (args.bait_order or 'all').strip().lower()
    bait_order_explicit = None
    if bait_order_arg not in ('', 'all'):
        bait_order_explicit = []
        for tok in args.bait_order.replace('，', ',').split(','):
            t = tok.strip().lower()
            if not t:
                continue
            if t not in _bait_alias:
                print('--bait-order 无法识别的鱼饵: %s（可用 common/improved/superb、普通/改良/卓越 或 all）' % tok)
                return 2
            nm = _bait_alias[t]
            if nm not in bait_order_explicit:
                bait_order_explicit.append(nm)
        if not bait_order_explicit:
            bait_order_explicit = None

    if args.bobber_roi.strip().lower() == 'auto':
        bobber.auto_roi = True
    else:
        try:
            roi = tuple(float(v) for v in args.bobber_roi.split(','))
            if len(roi) != 4:
                raise ValueError
            bobber.auto_roi = False
            bobber.roi = roi
        except ValueError:
            print('--bobber-roi 格式应为 auto 或 x0,y0,x1,y1，例如 0.42,0.56,0.82,0.88')
            return 2

    armed = True   # 打开脚本即自动运行；不在钓鱼界面时保持 IDLE，不碰键鼠
    state = 'INIT'
    last_state_change = time.time()
    last_cast = 0.0
    last_hook = 0.0
    cast_no = 0
    hook_no = 0
    current_cast_no = 0
    current_hook_no = 0
    last_continue = 0.0
    last_minigame_seen = 0.0
    last_target = None
    last_target_time = 0.0
    last_log_time = 0.0
    last_debug_save = 0.0
    pending_continue = False
    continue_attempts = 0
    cached_dial = None
    last_ctrl_time = 0.0
    last_ctrl_recenter = 0.0
    last_fish_angle = None
    prev_fish_angle = None
    last_fish_angle_time = 0.0
    fish_ang_vel = 0.0
    ball_seen = False
    ball_init_sent = False
    last_ball_pos = None
    minigame_started = 0.0
    last_fishing_activity = 0.0
    lure_learned = False
    last_lure_learn = 0.0
    lure_attempts = 0
    v_last_event = 0.0
    force_detect_at = 0.0
    force_detect_reason = ''
    last_fishing_seen = time.time()
    cast_pending = False
    cast_minigame = False
    cast_started_at = 0.0
    tab_last_event = 0.0
    v_receiver = VKeyReceiver(hwnd)
    v_receiver.start()
    tab_receiver = VKeyReceiver(hwnd, vk=0x09)
    tab_receiver.start()
    # bait management state
    bait_halted = False
    bait_exhausted = set()
    bait_last_name = None
    last_logged_view = ''
    bait_msg_active = False
    last_bait_msg_time = 0.0
    bait_switch_target = None
    bait_switch_deadline = 0.0
    bait_switch_next_press = 0.0
    bait_switch_retries = 0
    bait_switch_press_count = 0
    bait_switch_last_press = 0.0
    # If bait-name recognition is unreliable (e.g. a translation/tag mod),
    # stop trying to auto-switch after one full W-A-S-D bait cycle and simply
    # continue with the current bait instead of looping forever.
    bait_auto_switch_disabled = False
    reward_ocr_done = False
    mg_success = False
    bobber_fail_saved = False
    last_bobber_view = ''
    last_view_relock_time = 0.0
    last_snap_time = 0.0
    last_bait_log_time = 0.0
    bite_time = 0.0
    bite_presses = 0
    bait_cast_ready_at = 0.0
    frame_no = 0
    rot_held = set()
    last_fish_p = None
    ball_missing_streak = 0
    ball_expected = None
    ball_prev_pos = None
    ball_vel = (0.0, 0.0)
    ball_delta_raw = (0.0, 0.0)
    ball_resp = 0.22       # conservative start; auto-calibrated once ball moves
    last_cmd_mag = 0.0
    last_cmd_vec = (0.0, 0.0)
    init_cmd_total = 0.0
    ball_resp_estimated = False
    track_frames = 0
    prev_target_pos = None
    prev_target_time = 0.0
    target_vel = (0.0, 0.0)
    last_init_shove = 0.0
    last_dial_verify = 0.0
    mg_verify_until = 0.0
    full_shape = None
    fast_rect = None
    last_fish_hint = None
    mg_dial_miss_streak = 0
    fast_ring_miss = 0
    fast_fish_miss_since = 0.0
    fast_verify_reason = ''
    last_fast_full_check = 0.0
    mg_full_miss_streak = 0
    last_trace_time = 0.0
    last_trace_state = ''
    live_preview = LivePreview(hwnd, enabled=bool(args.preview),
                               mode=args.preview_mode)
    last_preview_time = 0.0
    last_player_box_time = 0.0
    prev_preview_mode = live_preview.mode
    last_full_frame = None
    # Vanilla minigame: A/D rotate the wedge.
    play_mode = 'vanilla'
    vanilla_sector = None
    vanilla_sector_hint = None
    vanilla_sector_half = 25.0
    vanilla_sector_hint_time = 0.0
    mod_wedge_hits = 0
    vst = {
        'held': None, 'angle': None, 'time': 0.0, 'vel': 0.0,
        'flip': bool(args.vanilla_invert), 'wrong': 0,
        'last_flip': 0.0, 'press_time': 0.0, 'last_log': 0.0,
        'virt_active': False, 'virt_angle': 0.0, 'virt_time': 0.0,
        'virt_anchor': 0.0, 'virt_half': 25.0, 'rate': 60.0,
        'p_ref': None, 'p_ref_time': 0.0, 'last_calib': 0.0,
        'p_hist': [], 'sweep_active': False, 'sweep_since': 0.0,
        'last_drift': 0.0, 'last_rise_time': 0.0,
        'recalib_active': False, 'recalib_since': 0.0,
        'fish_ang': None, 'fish_time': 0.0, 'fish_vel': 0.0,
    }

    def vanilla_release():
        k = vst.get('held')
        if k:
            try:
                key_up(k)
            except Exception:
                pass
            vst['held'] = None

    print('=' * 60)
    print(' 注意事项:')
    print('  1. 尽量选择水面干净、开阔、没有漂浮物/水草/浮木/岩石倒影的钓点')
    print('  2. 鱼漂/鱼饵请使用与钓点水面和背景颜色完全不同的颜色')
    print('')
    print(' Fallout 76 自动钓鱼  v%s' % APP_VERSION)
    cw, ch, sx, sy = get_client_geometry(hwnd)
    print(' 客户区: %dx%d' % (cw, ch))
    if hk_start is not None:
        print(' %s = 钓鱼功能开/关    %s = 退出    %s = 保存截图' % (
            args.toggle_key.upper(), args.quit_key.upper(), args.shot_key.upper()))
    else:
        print(' 已自动启动（无需按快捷键）  %s = 退出    %s = 保存截图' % (
            args.quit_key.upper(), args.shot_key.upper()))
    print(' 逻辑: 未检测到 "E) 抛竿 / E) 开始卷线" 时完全待机(IDLE)，不碰鼠标；')
    print('       检测到钓鱼提示后才接管（抛竿 → 等浮漂下沉咬钩 → 小游戏 A/D 扇形）。')
    if args.bait_mode == 'auto':
        if bait_order_explicit is None:
            print(' 鱼饵模式: 自动切换（全部: 普通 → 改良 → 卓越）')
        elif len(bait_order_explicit) == 1:
            print(' 鱼饵模式: 单鱼饵（只使用 %s；当前不是该鱼饵会自动切换，用完停止）' %
                  BAIT_LABEL[bait_order_explicit[0]])
        else:
            print(' 鱼饵模式: 组合自动切换（%s；当前不在组合内会自动切换，用完后按顺序切换）' %
                  ' → '.join(BAIT_LABEL[b] for b in bait_order_explicit))
    else:
        print(' 鱼饵模式: 标准（鱼饵数量不足时停止自动钓鱼）')
    print('=' * 60)

    try:
        while True:
            now = time.time()
            if hk_quit.pressed():
                print('%s：退出程序' % args.quit_key.upper())
                break
            if hk_start is not None and hk_start.pressed():
                armed = not armed
                print('[钓鱼开关] %s：%s' % (
                    args.toggle_key.upper(),
                    '已开启（自动抛竿/提竿/控盘）' if armed else '已关闭（暂停发送键鼠）'))
                last_target = None
                pending_continue = False
                if not armed:
                    mouse_driver.set_target(False)
                    vanilla_release()
            if live_preview.enabled:
                try:
                    if live_preview.restore_game_focus():
                        if now - last_log_time > 2.0:
                            last_log_time = now
                            print('提示：已从预览窗口切回游戏前台，继续自动钓鱼')
                except Exception:
                    pass
            shot_manual = hk_shot.pressed()

            if not armed and not shot_manual:
                vanilla_release()
                time.sleep(0.05)
                continue

            if armed and not shot_manual and not is_foreground(hwnd):
                mouse_driver.set_target(False)
                vanilla_release()
                if now - last_log_time > 2.0:
                    last_log_time = now
                    print('提示：游戏窗口不在前台，已暂停（请点回游戏窗口）')
                time.sleep(0.2)
                continue

            try:
                frame, cap_seq, cap_err = cap.latest(cap_seq, timeout=0.5)
                if frame is None:
                    if cap_err is not None and armed:
                        print('截图失败（游戏最小化？）:', cap_err)
                        time.sleep(0.5)
                    continue
            except Exception as ex:
                if armed:
                    print('截图失败（游戏最小化？）:', ex)
                time.sleep(0.5)
                continue

            is_fast_frame = bool(
                fast_rect is not None and
                frame.shape[1] == fast_rect[2] and frame.shape[0] == fast_rect[3] and
                (full_shape is None or (frame.shape[0], frame.shape[1]) != full_shape))
            if not is_fast_frame:
                full_shape = frame.shape[:2]
            if live_preview.enabled:
                # Overlay preview window pixels are removed from the capture
                # before any recognition/snapshot/recording uses the frame.
                frame = live_preview.clean_frame(
                    frame, is_fast=is_fast_frame)
            if not is_fast_frame:
                last_full_frame = frame

            if shot_manual:
                os.makedirs(debug_dir, exist_ok=True)
                fn = os.path.join(debug_dir, time.strftime('manual_%Y%m%d_%H%M%S.png'))
                imwrite(fn, frame)
                print('%s：截图已保存 %s' % (args.shot_key.upper(), _display_path(fn)))

            if not armed:
                time.sleep(0.05)
                continue

            fg = is_foreground(hwnd)
            tab_events = tab_receiver.take()
            tab_hit = any(now - _ts <= 0.8 for _ts in tab_events)
            if (fg and tab_hit and now - tab_last_event >= 0.25 and
                    bobber.success_memory is not None):
                tab_last_event = now
                try:
                    bobber.clear_success_memory('TAB离开')
                except Exception:
                    pass
                print('[%.2f] TAB 离开钓鱼界面 → 清除成功钓鱼位置记忆' % now)
            v_events = v_receiver.take()
            v_hit = any(now - _ts <= 0.8 for _ts in v_events)
            if (fg and v_hit and now - v_last_event >= 0.15 and
                    state in ('WAITING', 'BOBBERING', 'OTHER')):
                v_last_event = now
                try:
                    bobber.on_view_key(now)
                except Exception:
                    pass
                if bobber.success_memory is not None:
                    bobber.clear_success_memory('V切换视角')
                    print('[%.2f] V 键切换视角 → 清除成功钓鱼位置记忆' % now)
                force_detect_at = now + 0.25
                force_detect_reason = 'V键'
                print('[%.2f] 接收到 V 键 → 触发一次位置检测' % now)
            if (force_detect_at > 0.0 and now >= force_detect_at and fg and
                    state != 'MINIGAME' and not is_fast_frame):
                _reason = force_detect_reason
                force_detect_at = 0.0
                force_detect_reason = ''
                try:
                    _old_v, _new_v, _changed = bobber.force_detect_view(frame, now)
                    print('[%.2f] %s → 位置检测: 视角 %s → %s  ROI=%s' % (
                        now, _reason, _old_v, _new_v,
                        [round(float(v), 3) for v in bobber.roi]))
                except Exception:
                    pass
            frame_no += 1
            frame_h = frame.shape[0]
            scales = scale_candidates(frame_h, args.ui_scale)

            # 1) During MINIGAME the dial is static: reuse its centre/radius and
            #    only track the fish icon (much faster -> better control loop).
            #    Otherwise match the bottom prompts first (cheap); the dial is
            #    hidden in WAITING/BOBBERING.
            prompts = None
            dial = None
            fish = None
            ball = None
            vanilla_sector = None
            if state == 'MINIGAME' and cached_dial is not None and is_fast_frame:
                # Periodic full-frame verification: the gold-ring check can
                # false-positive on bright orange/golden water, and a water
                # blob can be mistaken for the fish icon, which previously
                # kept the state stuck in MINIGAME forever after the minigame
                # actually ended.  Verify the real dial on the full frame at
                # least every ~0.45 s.
                if now - last_fast_full_check >= 2.0:
                    last_fast_full_check = now
                    fast_verify_reason = 'periodic'
                    cap.set_region(None)
                    fast_rect = None
                    continue
                # High-rate path: frame is only the cropped dial region.
                ox, oy = fast_rect[0], fast_rect[1]
                dcx = cached_dial['cx'] - ox
                dcy = cached_dial['cy'] - oy
                dr = cached_dial['r']
                # Detection can run on a slightly downscaled dial crop at high
                # resolutions (4K/1800p) — 2-3x faster vision with sub-pixel
                # equivalent accuracy, while keeping 1440p unchanged.
                det_s = 1.0
                if dr > 340.0:
                    det_s = max(0.5, 300.0 / float(dr))
                if det_s < 0.99:
                    dframe = cv2.resize(frame, None, fx=det_s, fy=det_s,
                                        interpolation=cv2.INTER_AREA)
                    dcx_d, dcy_d, dr_d = dcx * det_s, dcy * det_s, dr * det_s
                else:
                    dframe = frame
                    dcx_d, dcy_d, dr_d = dcx, dcy, dr
                hint = None
                if last_fish_hint is not None:
                    hint = ((last_fish_hint[0] - ox) * det_s,
                            (last_fish_hint[1] - oy) * det_s)
                fish = v.find_fish(dframe, dcx_d, dcy_d, dr_d, hint=hint)
                if fish is not None:
                    fish['x'] = fish['x'] / det_s + ox
                    fish['y'] = fish['y'] / det_s + oy
                    if 'radius' in fish:
                        fish['radius'] = fish['radius'] / det_s
                    if 'area' in fish:
                        fish['area'] = int(round(fish['area'] / (det_s * det_s)))
                    last_fish_hint = (fish['x'], fish['y'])
                    fast_fish_miss_since = 0.0
                else:
                    if fast_fish_miss_since == 0.0:
                        fast_fish_miss_since = now
                # Verify the dial using the cheap gold-ring check on the local
                # frame; only return to a full frame if the ring really vanished
                # (avoids periodic control pauses during the minigame).
                cov = _dial_ring_coverage(frame, dcx, dcy, dr)
                if cov < 0.65:
                    fast_ring_miss += 1
                else:
                    fast_ring_miss = 0
                if (fast_ring_miss >= 2 or
                        (fast_fish_miss_since > 0.0 and
                         now - fast_fish_miss_since > 0.80)):
                    fast_verify_reason = (
                        'ring_miss' if fast_ring_miss >= 4 else 'fish_miss')
                    cap.set_region(None)
                    fast_rect = None
                    continue
                dial = cached_dial
                prompts = last_prompts
                if not vst.get('virt_active'):
                    sec = v.find_vanilla_sector(
                        dframe, dcx_d, dcy_d, dr_d,
                        hint=vanilla_sector_hint,
                        hint_half=vanilla_sector_half,
                        hint_age=(now - vanilla_sector_hint_time))
                    if sec is not None:
                        play_mode = 'vanilla'
                        vanilla_sector = sec
                        vanilla_sector_hint = sec['center_deg']
                        vanilla_sector_half = sec.get('half_deg', vanilla_sector_half)
                        if not sec.get('held'):
                            vanilla_sector_hint_time = now
                if play_mode != 'vanilla':
                    if not ball_init_sent:
                        ball = None
                    elif ball_seen and last_ball_pos is not None:
                        near_reg = ((last_ball_pos[0] - ox) * det_s,
                                    (last_ball_pos[1] - oy) * det_s)
                        ball = v.find_ball(
                            dframe, dcx_d, dcy_d, dr_d, near=near_reg,
                            max_jump=max(200.0, dr * 0.55) * det_s)
                        if ball is None:
                            # Fast ball can jump outside the local window after a
                            # direction change; reacquire with a full-dial search
                            # instead of steering from a stale position.
                            ball = v.find_ball(dframe, dcx_d, dcy_d, dr_d)
                    elif ball_expected is not None:
                        near_reg = ((ball_expected[0] - ox) * det_s,
                                    (ball_expected[1] - oy) * det_s)
                        ball = v.find_ball(
                            dframe, dcx_d, dcy_d, dr_d, near=near_reg,
                            max_jump=max(120.0, dr * 0.90) * det_s)
                        if ball is None:
                            ball = v.find_ball(dframe, dcx_d, dcy_d, dr_d)
                    else:
                        ball = None
                else:
                    ball = None
                if ball is not None:
                    ball['x'] = ball['x'] / det_s + ox
                    ball['y'] = ball['y'] / det_s + oy
                    if 'radius' in ball:
                        ball['radius'] = ball['radius'] / det_s
                    if 'area' in ball:
                        ball['area'] = int(round(ball['area'] / (det_s * det_s)))
            elif state == 'MINIGAME' and cached_dial is not None:
                dial = cached_dial
                fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'],
                                   hint=last_fish_hint)
                if fish is not None:
                    last_fish_hint = (fish['x'], fish['y'])
                if fish is not None and fish.get('progress', 0.0) >= 0.95:
                    # near success / just caught: verify the dial on every frame
                    mg_verify_until = now + 1.5
                need_verify = (fish is None or now < mg_verify_until or
                               now - last_dial_verify >= 0.5)
                if need_verify:
                    # The red-outline fish detector can latch onto red scenery
                    # after a successful catch while the dial is gone; always
                    # re-check the dial periodically and near success so the
                    # script leaves MINIGAME and presses E to continue.
                    d2 = v.detect_dial(frame)
                    last_dial_verify = now
                    if d2 is None:
                        mg_dial_miss_streak += 1
                        if mg_dial_miss_streak >= 3:
                            dial = None
                            cached_dial = None
                            fish = None
                        else:
                            # one missed Hough frame: keep state, retry next frame
                            dial = cached_dial
                            fish = None
                    else:
                        mg_dial_miss_streak = 0
                        dial = d2
                        cached_dial = d2
                        if fish is None:
                            fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'],
                                               hint=last_fish_hint)
                            if fish is not None:
                                last_fish_hint = (fish['x'], fish['y'])
                if dial is not None:
                    if not vst.get('virt_active'):
                        sec = v.find_vanilla_sector(
                            frame, dial['cx'], dial['cy'], dial['r'],
                            hint=vanilla_sector_hint,
                            hint_half=vanilla_sector_half,
                            hint_age=(now - vanilla_sector_hint_time))
                        if sec is not None:
                            play_mode = 'vanilla'
                            vanilla_sector = sec
                            vanilla_sector_hint = sec['center_deg']
                            vanilla_sector_half = sec.get('half_deg', vanilla_sector_half)
                            if not sec.get('held'):
                                vanilla_sector_hint_time = now
                    if play_mode != 'vanilla':
                        if not ball_init_sent:
                            ball = None  # ignore background gold blobs before the first shove
                        elif ball_seen and last_ball_pos is not None:
                            ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'],
                                               near=last_ball_pos,
                                               max_jump=max(200.0, dial['r'] * 0.55))
                            if ball is None:
                                ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'])
                        elif ball_expected is not None:
                            ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'],
                                               near=ball_expected,
                                               max_jump=max(120.0, dial['r'] * 0.90))
                            if ball is None:
                                ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'])
                        else:
                            ball = None
                    else:
                        ball = None
            if dial is None:
                # In BOBBERING the HUD is stable for seconds; checking prompt
                # templates every other frame halves that cost while still
                # noticing line-end/minigame transitions quickly.
                skip_prompt = (state == 'BOBBERING' and (frame_no & 1) == 1 and
                               last_prompts is not None and
                               time.time() - bite_time > 0.5 and
                               not shot_manual)
                if skip_prompt:
                    prompts = last_prompts
                else:
                    prompts = v.detect_prompts(frame, scales)
                    last_prompts = prompts
                fishing_prompt = prompts['cast'] or prompts['reel']
                if fishing_prompt:
                    cached_dial = None
                    last_fishing_activity = now
                # Only look for the minigame dial during a short window after the
                # fishing HUD was last seen.  Outside fishing mode we stay IDLE
                # and never inspect/move the mouse or press keys.
                elif now - last_fishing_activity < 2.5 or state == 'MINIGAME':
                    d2 = v.detect_dial(frame)
                    if d2 is not None:
                        dial = d2
                        cached_dial = d2
                        last_fishing_activity = now
                        fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'],
                                           hint=last_fish_hint)
                        if not vst.get('virt_active'):
                            sec = v.find_vanilla_sector(
                                frame, dial['cx'], dial['cy'], dial['r'],
                                hint=vanilla_sector_hint,
                                hint_half=vanilla_sector_half,
                                hint_age=(now - vanilla_sector_hint_time))
                            if sec is not None:
                                play_mode = 'vanilla'
                                vanilla_sector = sec
                                vanilla_sector_hint = sec['center_deg']
                                vanilla_sector_half = sec.get('half_deg', vanilla_sector_half)
                                if not sec.get('held'):
                                    vanilla_sector_hint_time = now
                        if play_mode != 'vanilla':
                            if not ball_init_sent:
                                ball = None
                            elif ball_seen and last_ball_pos is not None:
                                ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'],
                                                   near=last_ball_pos)
                            elif ball_expected is not None:
                                ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'],
                                                   near=ball_expected,
                                                   max_jump=max(115.0, dial['r'] * 0.90))
                            else:
                                ball = None
                        else:
                            ball = None
            if prompts is None:
                prompts = {'cast': False, 'reel': False, 'cast_score': 0.0,
                           'reel_score': 0.0, 'cast_loc': (0, 0), 'reel_loc': (0, 0)}
            if dial is not None:
                last_fishing_activity = now

            # Reward screen: top-left dark fish-name strip ("★★★ 石斑蝾螈").
            # Detect it for immediate E-continue and OCR logging.
            reward_crop = None
            if (mg_success and dial is None and
                    (state in ('MINIGAME', 'OTHER') or
                     pending_continue or now - last_minigame_seen < 15.0)):
                reward_crop = v.find_reward_fish_label(frame)

            res = {'prompts': prompts, 'dial': dial, 'fish': fish, 'ball': ball}
            state_before = state
            binfo = None
            trace_ctrl = {}

            was_mg_recent = bool(last_minigame_seen > 0.0 and
                                 (now - last_minigame_seen) < 1.5)
            if dial is not None:
                mg_full_miss_streak = 0
            if dial is not None and fish is not None:
                new_state = 'MINIGAME'
                last_minigame_seen = now
                last_target = (dial['cx'], dial['cy'])
                last_target_time = now
            elif dial is not None and last_target is not None and now - last_target_time < 1.0:
                # fish icon temporarily missed (glow/occlusion): keep previous aim briefly
                new_state = 'MINIGAME'
                last_minigame_seen = now
            elif dial is not None:
                new_state = 'MINIGAME'
                last_minigame_seen = now
            elif reward_crop is not None:
                # Reward screen (caught-fish label detected)
                new_state = 'OTHER'
            elif prompts['reel']:
                new_state = 'BOBBERING'
            elif prompts['cast']:
                new_state = 'WAITING'
            elif now - last_fishing_activity < 2.5:
                # cast animation / reward screen / minigame-end transition
                new_state = 'OTHER'
            else:
                # not in fishing UI at all -> completely dormant, no input at all
                new_state = 'IDLE'

            # Full-frame dial verification can miss a real dial for a single
            # frame (Hough phase, fish occlusion).  Require 3 consecutive
            # full-frame misses before leaving an active MINIGAME so the
            # periodic anti-stuck verification never flickers the state or
            # drops A/D controls mid-minigame.
            if (state == 'MINIGAME' and new_state in ('OTHER', 'IDLE') and
                    dial is None and reward_crop is None and not is_fast_frame):
                mg_full_miss_streak += 1
                if mg_full_miss_streak <= 2:
                    new_state = 'MINIGAME'
            elif new_state == 'MINIGAME':
                mg_full_miss_streak = 0

            if new_state != state:
                if state == 'WAITING' and new_state != 'WAITING':
                    # cast likely succeeded -> this bait still has stock
                    if bait_last_name:
                        bait_exhausted.discard(bait_last_name)
                    bait_switch_target = None
                if new_state == 'WAITING' and state != 'WAITING':
                    # fishing start: trigger one position detection
                    force_detect_at = now + 0.03
                    force_detect_reason = '开始钓鱼'
                    # new cast cycle: pre-cast water reference must be re-learned
                    bobber.clear_water_reference()
                    snap_lure = None
                    snap_lock_frame = None
                    snap_lock_xy = None
                    snap_lock_view = ''
                    snap_lock_prob_saved = False
                    snap_bite = None
                if new_state == 'WAITING' and state != 'WAITING':
                    # Returned to the start-fishing prompt without ever
                    # entering the minigame: this cast is a failure.  Do not
                    # keep/record its position; clear any remembered spot.
                    if cast_pending and not cast_minigame:
                        had = bobber.clear_success_memory('抛竿失败')
                        cast_pending = False
                        if had:
                            print('[%.2f] 本次抛竿未进入抓鱼界面就回到抛竿界面 → 视为失败，清除成功位置记忆' % now)
                        else:
                            print('[%.2f] 本次抛竿未进入抓鱼界面就回到抛竿界面 → 视为失败（不记录位置）' % now)
                if new_state == 'MINIGAME' and state != 'MINIGAME':
                    # Successfully reached the fishing minigame: remember the
                    # locked bobber landing position for this view/session.
                    cast_pending = False
                    cast_minigame = True
                    try:
                        _mem = bobber.remember_success_spot()
                        if _mem is not None:
                            print('[%.2f] 进入抓鱼界面 → 记住成功钓鱼位置: 视角=%s 归一化=(%.3f,%.3f)' % (
                                now, _mem.get('view'), _mem.get('xn', 0.0), _mem.get('yn', 0.0)))
                    except Exception:
                        pass
                if new_state == 'BOBBERING' or state == 'BOBBERING':
                    bobber.reset()
                    bite_presses = 0
                    bite_time = 0.0
                    if new_state == 'BOBBERING' and state != 'BOBBERING':
                        bobber_fail_saved = False
                if new_state == 'WAITING' and state != 'WAITING':
                    # before each cast: learn the lure hanging on the rod
                    # (drop stale appearance from a previous cast / camera view)
                    bobber.appearance = None
                    if bobber.auto_roi:
                        bobber.roi = (0.06, 0.56, 0.99, 0.88)  # broad fallback until learned
                    lure_learned = False
                    lure_attempts = 0
                    last_lure_learn = 0.0
                if new_state == 'MINIGAME':
                    last_ctrl_time = now
                    if not (was_mg_recent and state != 'MINIGAME'):
                        # Only a genuinely NEW minigame resets the controller.
                        # A brief state flicker (OTHER -> MINIGAME within 1.5s)
                        # must keep the ball position / response calibration;
                        # resetting here used to re-shove the ball every second
                        # and push it onto the outer rim permanently.
                        last_fish_angle = None
                        prev_fish_angle = None
                        fish_ang_vel = 0.0
                        last_fish_angle_time = now
                        # Discard any ball detected on the transition frame
                        # (e.g. BOBBERING -> MINIGAME): it can belong to the
                        # previous game / old state.  Otherwise ball_seen=True
                        # while ball_init_sent=False creates a deadlock where
                        # detection suppresses the ball forever and the stale
                        # predicted position drives the real ball to the rim.
                        ball = None
                        ball_seen = False
                        ball_init_sent = False
                        last_ball_pos = None
                        ball_expected = None
                        ball_prev_pos = None
                        ball_vel = (0.0, 0.0)
                        ball_delta_raw = (0.0, 0.0)
                        ball_resp = 0.22
                        last_cmd_mag = 0.0
                        last_cmd_vec = (0.0, 0.0)
                        init_cmd_total = 0.0
                        ball_resp_estimated = False
                        track_frames = 0
                        prev_target_pos = None
                        prev_target_time = 0.0
                        target_vel = (0.0, 0.0)
                        last_fish_hint = None
                        mg_dial_miss_streak = 0
                        fast_ring_miss = 0
                        fast_fish_miss_since = 0.0
                        # At minigame start bias the wedge search toward the
                        # fish direction: on bright orange water, red water
                        # reflections can otherwise win the initial global
                        # detection and turn the wedge the wrong way.
                        if fish is not None:
                            vanilla_sector_hint = float(fish.get('angle_deg', 0.0))
                            vanilla_sector_hint_time = now - 0.35
                        else:
                            vanilla_sector_hint = None
                            vanilla_sector_hint_time = 0.0
                        vanilla_sector_half = 25.0
                        mod_wedge_hits = 0
                        mouse_driver.clear_pending()
                        last_init_shove = now
                        last_fish_p = None
                        ball_missing_streak = 0
                        last_dial_verify = now
                        mg_verify_until = 0.0
                        minigame_started = now
                        reward_ocr_done = False
                        mg_success = False
                        vanilla_release()
                        vst['angle'] = None
                        vst['vel'] = 0.0
                        vst['wrong'] = 0
                        vst['virt_active'] = False
                        vst['virt_angle'] = 0.0
                        vst['virt_time'] = 0.0
                        vst['virt_anchor'] = 0.0
                        vst['virt_half'] = 25.0
                        vst['p_ref'] = None
                        vst['p_ref_time'] = 0.0
                        vst['last_calib'] = 0.0
                        vst['p_hist'] = []
                        vst['sweep_active'] = False
                        vst['sweep_since'] = 0.0
                        vst['last_drift'] = 0.0
                        vst['last_rise_time'] = 0.0
                        vst['recalib_active'] = False
                        vst['recalib_since'] = 0.0
                        vst['fish_ang'] = None
                        vst['fish_time'] = 0.0
                        vst['fish_vel'] = 0.0
                        play_mode = 'vanilla'
                    else:
                        mg_dial_miss_streak = 0
                        fast_ring_miss = 0
                        fast_fish_miss_since = 0.0
                        prev_target_time = now
                state = new_state
                last_state_change = now
                if state != 'MINIGAME':
                    vanilla_release()
            if state != 'OTHER':
                pending_continue = False

            # Fishing-session memory lifetime: keep memory while fishing UI
            # is detected; clear after 15 s with no fishing activity.
            if (state in ('WAITING', 'BOBBERING', 'MINIGAME') or
                    (prompts and (prompts.get('cast') or prompts.get('reel'))) or
                    dial is not None):
                last_fishing_seen = now
            elif (bobber.success_memory is not None and
                  now - last_fishing_seen > 15.0):
                try:
                    bobber.clear_success_memory('15秒无钓鱼')
                    print('[%.2f] 15 秒未检测到钓鱼 → 清除成功钓鱼位置记忆' % now)
                except Exception:
                    pass

            # --- fast high-rate cropped capture while the dial is active ---
            if is_fast_frame and state != 'MINIGAME':
                cap.set_region(None)
                fast_rect = None
                continue
            recording_now = bool(args.record_video or args.record_model_view)
            if (state == 'MINIGAME' and cached_dial is not None and
                    fast_rect is None and not is_fast_frame and
                    not recording_now and
                    fish is not None and full_shape is not None):
                r_ = float(cached_dial['r'])
                cxf = float(cached_dial['cx'])
                cyf = float(cached_dial['cy'])
                # generous margin so a ball near/outside the outer ring stays
                # inside the fast capture region and can be recovered
                rw = min(full_shape[1], int(round(r_ * 2.42)) + 24)
                rh = min(full_shape[0], int(round(r_ * 2.42)) + 24)
                rx = max(0, min(int(round(cxf - rw / 2.0)), full_shape[1] - rw))
                ry = max(0, min(int(round(cyf - rh / 2.0)), full_shape[0] - rh))
                fast_rect = (rx, ry, rw, rh)
                cap.set_region(fast_rect)
            elif state != 'MINIGAME' and fast_rect is not None:
                fast_rect = None
                cap.set_region(None)

            # ---------- actions ----------
            if state == 'MINIGAME':
                if fish is not None:
                    if float(fish.get('progress', 0.0)) >= 0.95:
                        mg_success = True
                    ang_now = fish['angle_deg']
                    if last_fish_angle is not None:
                        dt_a = now - last_fish_angle_time
                        if 0.01 < dt_a < 0.5:
                            da = (ang_now - last_fish_angle + 180.0) % 360.0 - 180.0
                            vel = da / dt_a  # deg/s
                            # low-pass a bit, clamp to sane range
                            fish_ang_vel = 0.5 * fish_ang_vel + 0.5 * max(-720.0, min(720.0, vel))
                    last_fish_angle = ang_now
                    last_fish_angle_time = now
                if ball is not None:
                    ball_seen = True
                    # A visible ball already proves initialization/shove is
                    # done; never leave ball_seen=True + init_sent=False.
                    ball_init_sent = True
                    if (not ball_resp_estimated and init_cmd_total > 3.0 and
                            dial is not None):
                        # The ball starts at the exact dial centre; the first
                        # visible displacement divided by the initial shove
                        # commands gives the true mouse→ball sensitivity
                        # (often > 1, e.g. ~3.7 px per mouse px at 4K).
                        d0 = math.hypot(ball['x'] - dial['cx'],
                                        ball['y'] - dial['cy'])
                        est = d0 / init_cmd_total
                        if 0.03 < est < 6.0:
                            ball_resp = est
                            ball_resp_estimated = True
                    if ball_prev_pos is not None:
                        bvx = ball['x'] - ball_prev_pos[0]
                        bvy = ball['y'] - ball_prev_pos[1]
                        ball_delta_raw = (bvx, bvy)
                        ball_vel = (0.5 * ball_vel[0] + 0.5 * bvx,
                                    0.5 * ball_vel[1] + 0.5 * bvy)
                    ball_prev_pos = (ball['x'], ball['y'])
                    last_ball_pos = (ball['x'], ball['y'])
                if play_mode == 'vanilla':
                    # Vanilla minigame: A/D rotates the wedge around the dial centre; keep it
                    # the fish and always turn the shortest angular direction.
                    mouse_driver.clear_pending()
                    # Progress-confirmed wedge calibration: when the fish is
                    # moving toward the dial centre, the wedge must currently
                    # cover it.  Record that angle as the wedge reference, then
                    # keep a virtual wedge angle (updated from A/D key motion)
                    # so red-water reflections cannot pin the controller to a
                    # false red blob when the real wedge turns pale/highlight.
                    if fish is not None and not args.dry_run:
                        try:
                            _pv = float(fish.get('progress', 0.0))
                            _fa = float(fish.get('angle_deg', 0.0))
                            # Sliding progress history for drift detection.
                            _ph = vst.setdefault('p_hist', [])
                            _ph.append((now, _pv))
                            _ph[:] = [(t_, p_) for (t_, p_) in _ph
                                      if now - t_ <= 0.9]
                            if vst.get('virt_active') and len(_ph) >= 3:
                                _pmax = max(p_ for (_t, p_) in _ph)
                                _slow_stall = bool(
                                    now - vst.get('last_rise_time', 0.0) >= 1.0 and
                                    vst.get('p_ref') is not None and
                                    _pv <= float(vst['p_ref']) + 0.015)
                                if ((_pmax - _pv >= 0.045 or _slow_stall) and
                                        now - vst.get('last_drift', 0.0) >= 0.9 and
                                        now - vst.get('last_rise_time', 0.0) >= 0.30):
                                    # Fish is running outward while virtual
                                    # wedge thought it was aligned: the
                                    # virtual angle has drifted from the real
                                    # wedge.  Drop the anchor and re-walk /
                                    # recalibrate instead of standing still.
                                    vst['virt_active'] = False
                                    vst['virt_angle'] = 0.0
                                    vst['p_ref'] = None
                                    vst['p_ref_time'] = now
                                    vst['last_calib'] = 0.0
                                    vst['p_hist'] = [(now, _pv)]
                                    # First let the radial wedge detector find
                                    # the real wedge again; only fall back to
                                    # blind sweep if detection stays invalid.
                                    vst['sweep_active'] = False
                                    vst['sweep_since'] = now
                                    vst['recalib_active'] = True
                                    vst['recalib_since'] = now
                                    vst['last_drift'] = now
                                    vst['virt_anchor'] = 0.0
                                    vanilla_sector_hint = None
                                    vanilla_sector_hint_time = 0.0
                                    print('[%.2f] 进度持续下降（鱼向外跑）→ 判定扇区位置漂移，重新走位校准' % now)
                        except Exception:
                            pass
                    if (fish is not None and not args.dry_run and
                            not vst.get('virt_active')):
                        try:
                            _pv = float(fish.get('progress', 0.0))
                            _fa = float(fish.get('angle_deg', 0.0))
                            if vst['p_ref'] is None:
                                vst['p_ref'] = _pv
                                vst['p_ref_time'] = now
                            else:
                                _dtp = now - vst['p_ref_time']
                                if (_pv >= vst['p_ref'] + 0.05 and
                                        0.08 <= _dtp <= 0.8):
                                    # ONE-TIME anchor: once the fish is moving
                                    # toward the centre, lock to virtual wedge
                                    # tracking and keep using this baseline;
                                    # DO NOT alternate back to red detection.
                                    _cal_ang = _fa
                                    if (vanilla_sector is not None and
                                            not vanilla_sector.get('held')):
                                        _ws = float(vanilla_sector['center_deg'])
                                        if abs(((_ws - _fa + 180.0) % 360.0) - 180.0) <= 60.0:
                                            _cal_ang = _ws
                                            vst['virt_half'] = vanilla_sector.get(
                                                'half_deg', vst['virt_half'])
                                    vst['virt_active'] = True
                                    vst['virt_angle'] = _cal_ang % 360.0
                                    vst['virt_time'] = now
                                    vst['virt_anchor'] = _cal_ang % 360.0
                                    vst['sweep_active'] = False
                                    vst['recalib_active'] = False
                                    vst['last_rise_time'] = now
                                    print('[%.2f] 检测到鱼向中心移动 → 锁定扇区基准角度 %.1f°（后续持续使用）' % (
                                        now, _cal_ang % 360.0))
                                    vst['last_calib'] = now
                                    vst['p_ref'] = _pv
                                    vst['p_ref_time'] = now
                                elif _pv < vst['p_ref'] or _dtp > 0.8:
                                    vst['p_ref'] = _pv
                                    vst['p_ref_time'] = now
                        except Exception:
                            pass
                    sec = vanilla_sector
                    if vst.get('virt_active') and not args.dry_run:
                        # integrate virtual wedge angle from the currently held
                        # A/D key since the previous frame
                        _dtv = max(0.0, min(0.25, now - vst.get('virt_time', now)))
                        _hk = vst.get('held')
                        _va = float(vst.get('virt_angle', 0.0))
                        if _hk == 'A':
                            _va -= vst.get('rate', 60.0) * _dtv
                        elif _hk == 'D':
                            _va += vst.get('rate', 60.0) * _dtv
                        _va %= 360.0
                        vst['virt_angle'] = _va
                        vst['virt_time'] = now
                        # Once locked, ALWAYS use the recorded virtual wedge;
                        # never alternate back to red-water detection.
                        sec = {'center_deg': vst['virt_angle'],
                               'half_deg': vst.get('virt_half', 25.0),
                               'width_deg': 2.0 * vst.get('virt_half', 25.0),
                               'score': 0.0, 'held': False,
                               'virtual': True}
                    if (vst.get('recalib_active') and
                            not vst.get('virt_active') and not args.dry_run):
                        _recalib_ok = (sec is not None and
                                       not sec.get('held') and
                                       not sec.get('sweep'))
                        if _recalib_ok:
                            vst['recalib_active'] = False
                            vst['sweep_active'] = False
                        elif now - vst.get('recalib_since', 0.0) > 0.25:
                            vst['sweep_active'] = True
                    if (vst.get('sweep_active') and
                            not vst.get('virt_active') and
                            fish is not None and not args.dry_run):
                        # Re-walk calibration: keep rotating in one direction
                        # until progress rises (wedge touches fish), then the
                        # progress-rise anchor above locks the new reference.
                        _fa_s = float(fish.get('angle_deg', 0.0))
                        sec = {'center_deg': (_fa_s - 90.0) % 360.0,
                               'half_deg': 18.0, 'width_deg': 36.0,
                               'score': 1.0, 'held': False,
                               'sweep': True}
                    if fish is None or sec is None or args.dry_run:
                        hold_ok = (fish is None and not args.dry_run and
                                   vst.get('held') is not None and
                                   now - vst.get('last_fish_time', 0.0) <= 0.35)
                        if hold_ok:
                            trace_ctrl['mode'] = 'vanilla_hold_occlusion'
                            if sec is not None:
                                trace_ctrl['vanilla_sector_deg'] = sec['center_deg']
                                trace_ctrl['vanilla_half_deg'] = sec['half_deg']
                            trace_ctrl['vanilla_key'] = vst.get('held')
                        else:
                            vanilla_release()
                            trace_ctrl['mode'] = 'vanilla_wait'
                            if sec is not None:
                                trace_ctrl.update({
                                    'vanilla_sector_deg': sec['center_deg'],
                                    'vanilla_half_deg': sec['half_deg'],
                                })
                    else:
                        mg_success = True
                        vst['last_fish_time'] = now
                        fa = float(fish['angle_deg'])
                        wa = float(sec['center_deg'])
                        half = max(3.0, float(sec.get('half_deg', 17.0)))
                        err = ((fa - wa + 180.0) % 360.0) - 180.0
                        # Measure wedge angular velocity (deg/s) to release
                        # early enough to avoid overshoot.
                        if vst['angle'] is not None:
                            dtv = now - vst['time']
                            if 0.008 < dtv < 0.25:
                                da = ((wa - vst['angle'] + 180.0) % 360.0) - 180.0
                                inst = da / dtv
                                if abs(inst) < 900.0:
                                    vst['vel'] = 0.65 * vst['vel'] + 0.35 * inst
                            elif dtv >= 0.25:
                                vst['vel'] = 0.0
                        vst['angle'] = wa
                        vst['time'] = now
                        if (not vst.get('virt_active') and vst.get('held') and
                                sec is not None and not sec.get('held') and
                                10.0 < abs(vst['vel']) < 250.0):
                            vst['rate'] = max(25.0, min(120.0,
                                0.90 * vst.get('rate', 60.0) +
                                0.10 * abs(vst['vel'])))
                        flip = bool(vst['flip'])
                        plus_key = 'A' if flip else 'D'
                        minus_key = 'D' if flip else 'A'
                        # Fish angular velocity feed-forward: fast-moving
                        # fish are common at some spots; aim at a predicted
                        # fish angle instead of the stale current angle.
                        _fdt = now - vst.get('fish_time', 0.0)
                        if (vst.get('fish_ang') is not None and
                                0.005 < _fdt < 0.35):
                            _inst = ((fa - vst['fish_ang'] + 180.0) % 360.0) - 180.0
                            _inst /= _fdt
                            _inst = max(-360.0, min(360.0, _inst))
                            _a_ema = (0.75 if (_inst * vst.get('fish_vel', 0.0)) < 0.0
                                      else 0.45)
                            vst['fish_vel'] = ((1.0 - _a_ema) * vst.get('fish_vel', 0.0) +
                                               _a_ema * _inst)
                        else:
                            vst['fish_vel'] = 0.0
                        vst['fish_ang'] = fa
                        vst['fish_time'] = now
                        _fvel = float(vst.get('fish_vel', 0.0))
                        _flead = min(0.12, 0.045 + abs(_fvel) * 0.0007)
                        _fa_pred = (fa + _fvel * _flead + 180.0) % 360.0 - 180.0
                        err_f = ((_fa_pred - wa + 180.0) % 360.0) - 180.0
                        _fast_fish = abs(_fvel) >= 55.0
                        tol = max(1.5, min(5.5, half * (0.20 if _fast_fish else 0.26)))
                        # Predicted residual after remaining wedge motion
                        # (smaller wedge lead because fish movement is already
                        # compensated by err_f).
                        pred = ((err_f - vst['vel'] * 0.035 + 180.0) % 360.0) - 180.0
                        held = vst['held']
                        want = 0
                        if abs(err_f) <= tol:
                            want = 0
                        elif held is not None:
                            held_sign = 1 if held == plus_key else -1
                            if err_f * held_sign < 0.0:
                                want = 0  # wrong direction: release/switch
                            elif abs(pred) <= tol * (0.35 if _fast_fish else 0.55):
                                want = 0  # brake early to avoid overshoot
                            else:
                                want = held_sign
                        else:
                            if abs(err_f) > tol + (0.5 if _fast_fish else 1.5):
                                want = 1 if err_f > 0.0 else -1
                        # Learned minigame policy (optional).  Trust it only
                        # when confident; otherwise keep the hand controller.
                        _ai_used = False
                        _ai_conf = 0.0
                        _ai_act = -1
                        if (minigame_policy is not None and
                                not vst.get('sweep_active') and
                                not vst.get('recalib_active') and
                                not args.dry_run):
                            try:
                                from ml.minigame_model import (
                                    build_features, predict_policy)
                                _mf = build_features(
                                    err, err_f, _fvel, vst.get('vel', 0.0),
                                    half, float(fish.get('progress', 0.0)),
                                    vst.get('held'), _fast_fish,
                                    float(vst.get('rate', 60.0)))
                                _ai_act, _ai_conf, _ = predict_policy(
                                    minigame_policy, _mf)
                                if _ai_conf >= 0.55:
                                    want = (-1 if _ai_act == 1 else
                                            (1 if _ai_act == 2 else 0))
                                    _ai_used = True
                            except Exception:
                                pass
                        want_key = (plus_key if want > 0 else
                                    (minus_key if want < 0 else None))
                        if want_key != vst['held']:
                            vanilla_release()
                            if want_key:
                                try:
                                    key_down(want_key)
                                    vst['held'] = want_key
                                    vst['press_time'] = now
                                except Exception:
                                    pass
                        trace_ctrl.update({
                            'mode': 'vanilla_hold_' + (vst['held'] or 'none'),
                            'vanilla_err_deg': err,
                            'vanilla_pred_deg': pred,
                            'vanilla_sector_deg': wa,
                            'vanilla_half_deg': half,
                            'vanilla_vel': vst['vel'],
                            'vanilla_key': vst['held'],
                            'vanilla_flip': bool(vst['flip']),
                            'vanilla_tol': tol,
                            'vanilla_virtual_deg': (round(vst['virt_angle'], 1)
                                                    if vst.get('virt_active') else None),
                            'vanilla_calibrated': bool(vst.get('virt_active')),
                            'vanilla_rate': round(vst.get('rate', 60.0), 1),
                            'vanilla_sweep': bool(vst.get('sweep_active')),
                            'vanilla_recalib': bool(vst.get('recalib_active')),
                            'vanilla_fish_vel': round(float(vst.get('fish_vel', 0.0)), 1),
                            'vanilla_fish_pred_deg': round(_fa_pred, 1),
                            'vanilla_fast_fish': bool(_fast_fish),
                            'minigame_model': bool(_ai_used),
                            'minigame_model_conf': round(float(_ai_conf), 3),
                            'minigame_model_act': int(_ai_act),
                        })
                elif fish is not None and dial is not None and last_fish_angle is not None and not args.dry_run:
                    # Closed-loop mouse tracking on the center->fish line.
                    # The ball must sit slightly OUTSIDE the fish radially
                    # (a hair toward the outer rim); sitting inside the fish
                    # gives no progress, which made extreme outer-orbit fish
                    # fail and drift.  Follow the fish's actual radius with a
                    # small outward offset; only use the centre/outer rim as
                    # hard clamps.
                    cx_, cy_, r_ = dial['cx'], dial['cy'], dial['r']
                    ta = math.radians(last_fish_angle + fish_ang_vel * args.lead)
                    fr_ = float(fish.get('radius', 0.6 * r_))
                    lo_r = 0.30 * r_
                    hi_r = 0.985 * r_
                    # Slightly outside the fish; leave a bit more room when
                    # the fish itself is already very close to the rim.
                    out_off = (0.05 if fr_ < 0.94 * r_ else 0.035) * r_
                    tr = min(max(fr_ + out_off, lo_r), hi_r)
                    if fr_ > hi_r:
                        tr = min(0.995 * r_, fr_ + 0.01 * r_)
                    # Recovery hint only when the ball is way beyond the
                    # target radius or over the outer rim; never pull the
                    # target back to the middle when the fish is at the rim.
                    wall_ball = False
                    if ball is not None:
                        br_ = float(ball.get('radius', 0.0))
                        if br_ > 1.02 * r_ or br_ > tr + 0.12 * r_:
                            wall_ball = True
                    elif last_ball_pos is not None:
                        br_ = math.hypot(last_ball_pos[0] - cx_,
                                         last_ball_pos[1] - cy_)
                        if br_ > 1.02 * r_ or br_ > tr + 0.12 * r_:
                            wall_ball = True
                    tx_ = cx_ + tr * math.cos(ta)
                    ty_ = cy_ + tr * math.sin(ta)
                    # Feed-forward target velocity: the fish target moves along
                    # its orbit; without feed-forward the damping term creates a
                    # permanent lag (ball trails further and further behind the
                    # fish, especially on long circular runs).  Use the target
                    # displacement directly and damp only the RELATIVE velocity.
                    dt_t = now - prev_target_time
                    if prev_target_pos is not None and 0.005 < dt_t < 0.20:
                        ivx = (tx_ - prev_target_pos[0]) / dt_t
                        ivy = (ty_ - prev_target_pos[1]) / dt_t
                        ivm = math.hypot(ivx, ivy)
                        vcap = 4.5 * r_
                        if ivm > vcap:
                            ivx *= vcap / ivm; ivy *= vcap / ivm
                        target_vel = (0.65 * target_vel[0] + 0.35 * ivx,
                                      0.65 * target_vel[1] + 0.35 * ivy)
                    elif dt_t >= 0.20 or prev_target_pos is None:
                        target_vel = (0.0, 0.0)
                    prev_target_pos = (tx_, ty_)
                    prev_target_time = now
                    trace_ctrl.update({
                        'ta_deg': math.degrees(ta) % 360.0,
                        'target': [tx_, ty_],
                        'target_r': tr,
                        'target_offset_r': tr - fr_,
                        'fish_radius': fr_,
                        'fish_ang_vel': fish_ang_vel,
                        'target_vel': [target_vel[0], target_vel[1]],
                        'wall_ball': wall_ball,
                    })
                    prog_drop = False
                    prog_rising = False
                    if fish is not None:
                        cp = float(fish.get('progress', 0.0))
                        if last_fish_p is not None:
                            if cp < last_fish_p - 0.005:
                                prog_drop = True
                            if cp >= last_fish_p + 0.002:
                                prog_rising = True
                        last_fish_p = cp
                    is_init_shove = False
                    if ball is not None:
                        bx_, by_ = ball['x'], ball['y']
                        do_move = True
                        ball_missing_streak = 0
                    elif not ball_init_sent:
                        bx_, by_ = cx_, cy_
                        do_move = True
                        is_init_shove = True
                        ball_init_sent = True
                        ball_seen = False
                        ball_expected = (tx_, ty_)
                        last_init_shove = now
                    elif (not ball_seen and ball_init_sent and
                          now - last_init_shove >= 0.08 and
                          now - minigame_started < 1.2):
                        # First shove may occur during the transition or be too
                        # small for the current sensitivity: retry slowly with a
                        # fixed small delta so it cannot fling the ball to wall.
                        bx_, by_ = cx_, cy_
                        do_move = True
                        is_init_shove = True
                        ball_expected = (tx_, ty_)
                        last_init_shove = now
                    elif (last_ball_pos is not None and
                          (prog_drop or not prog_rising) and
                          ball_missing_streak < 15):
                        # Ball briefly not detected (e.g. merged with the
                        # line/fish): steer from its predicted last position
                        # for at most ~15 frames.  Steering from a stale fixed
                        # prediction indefinitely used to send the same large
                        # command over and over and push the real ball to the
                        # rim, so after the limit we stop and wait for full
                        # reacquisition instead.
                        bx_ = last_ball_pos[0] + ball_vel[0] * 0.5
                        by_ = last_ball_pos[1] + ball_vel[1] * 0.5
                        do_move = True
                        ball_missing_streak += 1
                        trace_ctrl['steer_predicted'] = True
                    else:
                        do_move = False
                        if ball is None:
                            ball_missing_streak += 1
                    trace_ctrl['ball_missing_streak'] = ball_missing_streak
                    trace_ctrl['do_move'] = bool(do_move)
                    if do_move:
                        ddx = tx_ - bx_
                        ddy = ty_ - by_
                        dlen = math.hypot(ddx, ddy)
                        if is_init_shove:
                            # Small fixed initial push along the target angle;
                            # with real sensitivity (~3.7 ball px per mouse px)
                            # 25 mouse px moves the ball ~0.2R, safely out of
                            # the centre pivot and never straight to the rim.
                            rawx = 25.0 * math.cos(ta)
                            rawy = 25.0 * math.sin(ta)
                            init_cmd_total += math.hypot(rawx, rawy)
                            last_cmd_mag = math.hypot(rawx, rawy)
                            last_cmd_vec = (rawx, rawy)
                            trace_ctrl.update({
                                'mode': 'init_shove',
                                'raw': [rawx, rawy],
                                'ball_resp': ball_resp,
                                'init_cmd_total': init_cmd_total,
                                'ball_resp_estimated': ball_resp_estimated,
                            })
                            mouse_driver.queue_move(rawx, rawy)
                        elif dlen > 4.0:
                            # Time-scaled PD control in ball space + online
                            # sensitivity calibration.  At 60-80 Hz the per-step
                            # position gain is small, which prevents the
                            # oscillations/overshoot that a fixed per-frame gain
                            # caused at lower loop rates.
                            bd_mag = math.hypot(ball_delta_raw[0], ball_delta_raw[1])
                            if (ball_seen and last_cmd_mag > 10.0 and bd_mag > 0.5):
                                dot_ = (ball_delta_raw[0] * last_cmd_vec[0] +
                                        ball_delta_raw[1] * last_cmd_vec[1])
                                # only calibrate when the ball actually moved in
                                # the commanded direction (avoid lag/jitter noise)
                                if dot_ > 0.35 * bd_mag * last_cmd_mag:
                                    ri = bd_mag / last_cmd_mag
                                    if 0.025 < ri < 6.0:
                                        ball_resp = min(6.0, max(0.03,
                                            0.85 * ball_resp + 0.15 * ri))
                            dtc = max(0.008, min(0.08, now - last_ctrl_time))
                            gain_scale = max(0.5, min(2.0, args.pointer_gain / 0.55))
                            # 2x faster closed loop, but ramp in over the first
                            # few tracked frames so the very first command after
                            # the centre shove can never launch the ball to the
                            # rim (the ball has noticeable inertia in-game).
                            track_frames += 1
                            ramp = 0.55 if track_frames <= 8 else 1.0
                            alpha = max(0.085, min(0.30, 4.4 * dtc)) * gain_scale
                            alpha *= ramp
                            beta = max(0.18, min(0.58,
                                    0.85 * (1.0 - math.sqrt(min(0.32, alpha)))))
                            tvx = target_vel[0] * dtc
                            tvy = target_vel[1] * dtc
                            # Reacquisition boost: if the ball is already on the
                            # rim or lags the fish by >55 degrees, stop ramping,
                            # damp less and push harder toward the target so the
                            # error cannot accumulate/plateau.
                            lag_deg = 0.0
                            if ball is not None and last_fish_angle is not None:
                                ba = math.degrees(math.atan2(ball['y'] - cy_,
                                                             ball['x'] - cx_)) % 360.0
                                lag_deg = abs(((ba - last_fish_angle + 180.0) % 360.0) - 180.0)
                            recover = bool(wall_ball or lag_deg > 55.0)
                            if recover:
                                ramp = 1.0
                                alpha *= 1.5
                                beta = min(beta, 0.32)
                            # feed-forward + error correction + damping of the
                            # ball velocity RELATIVE to the moving target
                            des_x = tvx + ddx * alpha - (ball_vel[0] - tvx) * beta
                            des_y = tvy + ddy * alpha - (ball_vel[1] - tvy) * beta
                            # Per-frame displacement cap scaled by dial radius;
                            # after the ramp-up this is ~2x the old speed while
                            # still well below one full diameter per frame.
                            spd_r = min(0.11, max(0.04, 4.5 * dtc))
                            spd_r *= ramp * (1.25 if recover else 1.0)
                            max_ball_step = max(8.0, r_ * spd_r)
                            if not ball_seen:
                                # push ball off the centre toward the target;
                                # capped so it cannot be flung to the rim
                                des_x = ddx * 0.5; des_y = ddy * 0.5
                                max_ball_step = max(8.0, max_ball_step * 0.8)
                            dl_ = math.hypot(des_x, des_y)
                            if dl_ > max_ball_step:
                                des_x *= max_ball_step / dl_
                                des_y *= max_ball_step / dl_
                            rawx = des_x / max(0.03, ball_resp)
                            rawy = des_y / max(0.03, ball_resp)
                            lim = 420.0
                            if not ball_seen:
                                lim = 360.0
                            m_ = max(abs(rawx), abs(rawy))
                            if m_ > lim:
                                sc_ = lim / m_
                                rawx *= sc_; rawy *= sc_
                            last_cmd_mag = math.hypot(rawx, rawy)
                            last_cmd_vec = (rawx, rawy)
                            trace_ctrl.update({
                                'mode': 'track',
                                'dlen': dlen,
                                'dtc': dtc,
                                'alpha': alpha,
                                'beta': beta,
                                'des': [des_x, des_y],
                                'feed': [tvx, tvy],
                                'max_ball_step': max_ball_step,
                                'raw': [rawx, rawy],
                                'ball_resp': ball_resp,
                                'ball_resp_estimated': ball_resp_estimated,
                                'init_cmd_total': init_cmd_total,
                                'ball_seen': bool(ball_seen),
                                'ball_init_sent': bool(ball_init_sent),
                                'lag_deg': lag_deg,
                                'recover': recover,
                                'ball_vel': [ball_vel[0], ball_vel[1]],
                                'ball_delta_raw': [ball_delta_raw[0], ball_delta_raw[1]],
                                'last_cmd_mag': last_cmd_mag,
                            })
                            # Queue for the high-rate smooth mouse thread.
                            mouse_driver.queue_move(rawx, rawy)
                        else:
                            trace_ctrl['mode'] = 'hold_inside_deadzone'
                            mouse_driver.clear_pending()
                    else:
                        trace_ctrl['mode'] = 'clear_pending'
                        mouse_driver.clear_pending()
                else:
                    mouse_driver.clear_pending()
                mouse_driver.set_target(False)
                last_ctrl_time = now
            else:
                mouse_driver.set_target(False)
                mouse_driver.clear_pending()
            if state == 'BOBBERING':
                # NOTE: "E) 开始卷线" is shown as soon as the line is out and stays
                # until the bite is missed.  It is NOT a bite signal!  Watch the bobber.
                binfo = bobber.update(frame, now)
                binfo['roi'] = [round(float(x), 3) for x in bobber.roi]
                binfo['stage'] = int(bobber.roi_expand_stage)
                binfo['view'] = (getattr(bobber, 'active_view', None) or
                                 (bobber.appearance or {}).get('view') or
                                 getattr(bobber, 'forced_view', None) or
                                 'normal')
                binfo['lock_method'] = getattr(bobber, 'lock_method', '')
                binfo['diff_info'] = getattr(bobber, 'last_diff_info', None)
                if (snap_path and binfo.get('state') == 'locked' and
                        bobber_fail_saved):
                    # A later lock succeeded after the diagnostic was saved.
                    bobber_fail_saved = False
                if (binfo.get('view_switch') or binfo.get('view_relocked') or
                        binfo.get('view') != last_bobber_view):
                    last_bobber_view = binfo.get('view')
                    last_view_relock_time = now
                    bobber_fail_saved = False
                fail_wait = max(2.0, bobber.lock_settle + 1.5)
                if (bobber.locked is None and not bobber_fail_saved and
                        now - max(last_state_change, last_view_relock_time) > fail_wait):
                    bobber_fail_saved = True
                    try:
                        out_dir = os.path.dirname(snap_path) if snap_path else debug_dir
                        os.makedirs(out_dir, exist_ok=True)
                        fn = os.path.join(out_dir, 'bobber_lock_fail.png')
                        vis = cv2.resize(frame, (1280, max(1, int(round(1280 * frame.shape[0] / frame.shape[1])))))
                        vh, vw = vis.shape[:2]
                        rr = bobber.roi
                        cv2.rectangle(vis, (int(rr[0] * vw), int(rr[1] * vh)),
                                      (int(rr[2] * vw), int(rr[3] * vh)), (0, 255, 0), 2)
                        cv2.putText(vis, 'bobber lock FAILED 2s  view=%s stage=%d fallback=%s' % (
                            binfo.get('view'), bobber.roi_expand_stage,
                            (bobber.appearance or {}).get('fallback')), (16, 28),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2, cv2.LINE_AA)
                        imwrite(fn, vis)
                        print('[%.2f] 浮漂 2 秒未锁定（view=%s stage=%d ROI=%s）→ 诊断图 %s' % (
                            now, binfo.get('view'), bobber.roi_expand_stage,
                            tuple(round(float(x), 3) for x in rr),
                            _display_path(fn)))
                    except Exception:
                        pass
                # While still searching, keep fishing_snapshot.png fresh with
                # the B/W / exposure / negative pre-vs-post position checks.
                if (snap_path and binfo.get('state') == 'searching' and
                        ((binfo.get('hits') or 0) >= 6 or binfo.get('settling')) and
                        now - last_snap_time >= 0.5):
                    last_snap_time = now
                    try:
                        _write_fishing_snapshot(
                            snap_path, state, bobber, frame, frame_no, now,
                            snap_lure, snap_lock_frame, snap_lock_xy,
                            snap_bite, binfo)
                    except Exception as ex:
                        print('快照写入失败:', ex)
                if snap_path and binfo.get('state') == 'locked':
                    need_snap = False
                    cur_locked = tuple(bobber.locked) if bobber.locked else None
                    cur_snap_view = binfo.get('view')
                    moved = bool(
                        cur_locked is not None and snap_lock_xy is not None and
                        (abs(cur_locked[0] - snap_lock_xy[0]) > 8 or
                         abs(cur_locked[1] - snap_lock_xy[1]) > 8))
                    if (snap_lock_frame is None or moved or
                            snap_lock_view != cur_snap_view):
                        snap_lock_frame = cv2.resize(frame, (1280, 720),
                                                     interpolation=cv2.INTER_AREA)
                        snap_lock_xy = cur_locked
                        snap_lock_view = cur_snap_view
                        snap_lock_prob_saved = False
                        need_snap = True
                    if (not snap_lock_prob_saved and
                            binfo.get('prob') is not None and
                            bobber.last_model_patch is not None):
                        snap_lock_prob_saved = True
                        need_snap = True
                    if need_snap:
                        try:
                            _write_fishing_snapshot(
                                snap_path, state, bobber, frame, frame_no, now,
                                snap_lure, snap_lock_frame, snap_lock_xy,
                                snap_bite, binfo)
                        except Exception as ex:
                            print('快照写入失败:', ex)
                if binfo.get('bite') and now - last_hook >= args.hook_cooldown:
                    last_hook = now
                    hook_no += 1
                    current_hook_no = hook_no
                    bite_time = now
                    bite_presses = 1
                    snap_bite = dict(binfo)
                    if snap_path:
                        try:
                            _write_fishing_snapshot(
                                snap_path, state, bobber, frame, frame_no, now,
                                snap_lure, snap_lock_frame, snap_lock_xy,
                                snap_bite, binfo)
                        except Exception as ex:
                            print('快照写入失败:', ex)
                    print('[%.2f] 检测到浮漂持续完整消失（咬钩 %.2fs, prob=%s, tx=%s）→ 按 E 提竿' % (
                        now, binfo.get('hold', 0.0),
                        ('%.2f' % binfo['prob']) if binfo.get('prob') is not None else '-',
                        ('%.2f' % binfo['tex_avg']) if binfo.get('tex_avg') is not None else '-'))
                    if not args.dry_run:
                        tap_key('E')
                elif (bobber.triggered and bite_presses < 2 and
                      0.70 < now - bite_time < 1.35):
                    # First E did not turn into MINIGAME (press missed/late);
                    # retry once while the bite window may still be open.
                    bite_presses += 1
                    last_hook = now
                    print('[%.2f] 提竿后未进入小游戏，补按一次 E' % now)
                    if not args.dry_run:
                        tap_key('E')
            elif state == 'WAITING':
                if bait_halted:
                    mouse_driver.set_target(False)
                else:
                    # --- bait recognition & "not enough bait" handling ---
                    bd = v.detect_bait(frame, scales)
                    if bd['name'] is not None:
                        if bd['name'] != bait_last_name and now - last_bait_log_time > 0.8:
                            print('[%.2f] 当前鱼饵: %s (匹配 %.2f)' % (
                                now, BAIT_LABEL[bd['name']], bd['score']))
                            last_bait_log_time = now
                        bait_last_name = bd['name']
                    cur_bait = bd['name'] or bait_last_name
                    msg_hit, msg_score, _ = v.detect_no_bait_message(frame, scales)
                    if msg_hit:
                        last_bait_msg_time = now

                    if msg_hit and not bait_msg_active:
                        bait_msg_active = True
                        if cur_bait:
                            bait_exhausted.add(cur_bait)
                        print('[%.2f] 检测到提示: 此鱼饵数量不足。' % now)
                        if args.bait_mode == 'standard':
                            bait_halted = True
                            mouse_driver.set_target(False)
                            print('  → 标准模式: 已停止自动钓鱼（补充鱼饵后请重启脚本）')
                        else:
                            if bait_order_explicit is not None:
                                candidates = list(bait_order_explicit)
                                if cur_bait in candidates:
                                    idx_ = candidates.index(cur_bait)
                                    candidates = candidates[idx_ + 1:] + candidates[:idx_]
                            else:
                                start_idx = (BAIT_NAMES.index(cur_bait) + 1) % 3 if cur_bait in BAIT_NAMES else 0
                                candidates = [BAIT_NAMES[(start_idx + k) % 3] for k in range(3)]
                            target = next((b for b in candidates if b not in bait_exhausted), None)
                            if target is None:
                                bait_halted = True
                                mouse_driver.set_target(False)
                                print('  → 所有配置的鱼饵均数量不足，已停止自动钓鱼')
                            elif cur_bait == target:
                                print('  → 当前已是目标鱼饵但数量不足，停止自动钓鱼')
                                bait_halted = True
                                mouse_driver.set_target(False)
                            else:
                                bait_switch_target = target
                                bait_switch_retries = 0
                                bait_switch_press_count = 0
                                bait_switch_last_press = 0.0
                                bait_switch_deadline = now + 5.0
                                bait_switch_next_press = now + 0.30
                                bobber.appearance = None
                                if bobber.auto_roi:
                                    bobber.roi = (0.06, 0.56, 0.99, 0.88)
                                lure_learned = False
                                lure_attempts = 0
                                last_lure_learn = 0.0
                                print('  → 自动切换鱼饵到: %s' % BAIT_LABEL[target])
                    elif bait_msg_active and (now - last_bait_msg_time > 0.25):
                        bait_msg_active = False

                    # Enforce an explicit single-bait / combo selection even
                    # before any "not enough bait" popup appears.  Previously a
                    # single-bait choice (e.g. 普通) merely picked a fallback
                    # after exhaustion, so casting with 改良 was wrongly allowed.
                    if (not bait_halted and bait_switch_target is None and
                            not bait_auto_switch_disabled and
                            not msg_hit and not bait_msg_active and
                            args.bait_mode == 'auto' and
                            bait_order_explicit is not None and
                            cur_bait is not None):
                        allowed = list(bait_order_explicit)
                        want_ = None
                        if len(allowed) == 1:
                            if cur_bait != allowed[0]:
                                want_ = allowed[0]
                        else:
                            if cur_bait not in allowed:
                                want_ = next((b for b in allowed
                                              if b not in bait_exhausted), None)
                                if want_ is None:
                                    print('[%.2f] 当前鱼饵 %s 不在组合内，且配置的鱼饵均已数量不足，已停止自动钓鱼' % (
                                        now, BAIT_LABEL.get(cur_bait, cur_bait)))
                                    bait_halted = True
                                    mouse_driver.set_target(False)
                        if want_ is not None:
                            if want_ in bait_exhausted:
                                print('[%.2f] 目标鱼饵 %s 数量不足，单鱼饵模式已停止自动钓鱼' % (
                                    now, BAIT_LABEL[want_]))
                                bait_halted = True
                                mouse_driver.set_target(False)
                            else:
                                print('[%.2f] 当前是 %s，不符合设置 → 自动切换到: %s' % (
                                    now, BAIT_LABEL.get(cur_bait, cur_bait),
                                    BAIT_LABEL[want_]))
                                bait_switch_target = want_
                                bait_switch_retries = 0
                                bait_switch_press_count = 0
                                bait_switch_last_press = 0.0
                                bait_switch_deadline = now + 5.0
                                bait_switch_next_press = now + 0.30
                                bobber.appearance = None
                                if bobber.auto_roi:
                                    bobber.roi = (0.06, 0.56, 0.99, 0.88)
                                lure_learned = False
                                lure_attempts = 0
                                last_lure_learn = 0.0

                    if bait_halted:
                        mouse_driver.set_target(False)
                    elif bait_switch_target is not None:
                        # switching bait: press D until the detected name matches
                        # (A/D still works while the warning message is on screen;
                        # we only delay the next cast until the popup fades).
                        if cur_bait == bait_switch_target:
                            print('[%.2f] 已切换到鱼饵: %s' % (now, BAIT_LABEL[bait_switch_target]))
                            bait_switch_target = None
                            bait_switch_retries = 0
                            bait_switch_press_count = 0
                            bobber.appearance = None
                            bobber.clear_water_reference()
                            lure_learned = False
                            lure_attempts = 0
                            last_lure_learn = 0.0
                            last_cast = 0.0
                            bait_cast_ready_at = now + 0.8
                        elif now >= bait_switch_next_press:
                            # One press, then wait long enough for the game UI
                            # and bait-name recognition to settle before the next
                            # press.  Pressing every 0.45s caused double presses
                            # (overshooting the target and looping forever).
                            if bait_switch_press_count >= 3:
                                # Three D presses cycle through all bait types.
                                # If the detected name never matched the target,
                                # name recognition is unreliable (translation/tag
                                # mods, unusual HUD) -- do not loop forever or
                                # halt: continue fishing with the current bait.
                                print('[%.2f] 无法确认鱼饵已切到 %s（当前识别: %s，匹配分数 %s）；'
                                      '停止自动切换，按当前鱼饵继续钓鱼' % (
                                          now,
                                          BAIT_LABEL.get(bait_switch_target, '未知'),
                                          BAIT_LABEL.get(cur_bait, '未知'),
                                          ','.join('%s=%.2f' % (k, v) for k, v in
                                                   sorted((bd.get('scores') or {}).items()))))
                                bait_auto_switch_disabled = True
                                bait_switch_target = None
                                bait_switch_retries = 0
                                bait_switch_press_count = 0
                                bobber.appearance = None
                                bobber.clear_water_reference()
                                lure_learned = False
                                lure_attempts = 0
                                last_lure_learn = 0.0
                                last_cast = 0.0
                                bait_cast_ready_at = now + 0.8
                            else:
                                print('[%.2f] 按 D 切换鱼饵（第%d次）: 当前 %s → 目标 %s' % (
                                    now, bait_switch_press_count + 1,
                                    BAIT_LABEL.get(cur_bait, '未知'),
                                    BAIT_LABEL.get(bait_switch_target, '未知')))
                                if not args.dry_run:
                                    tap_key('D')
                                bait_switch_press_count += 1
                                bait_switch_last_press = now
                                # wait for UI + recognition to settle (>=1.0s)
                                bait_switch_next_press = now + 1.0
                    elif msg_hit or bait_msg_active:
                        # popup still visible; wait for it to fade before casting
                        pass
                    else:
                        # Collect clean pre-cast water frames: this is the
                        # reference for "bobber fully under water" detection.
                        bobber.add_precast_frame(frame)
                        # Learn the lure/bobber appearance while it hangs on the rod.
                        # Re-learn every 1.5s in case the player switches camera (V) or
                        # the lighting changes.  This is the colour/shape reference used
                        # after casting to pick the real bobber in water.
                        if (not lure_learned) or (now - last_lure_learn > 1.5):
                            last_lure_learn = now
                            ok_learn = bobber.learn_appearance(frame)
                            if ok_learn:
                                lure_learned = True
                                la = bobber.appearance
                                print('[%.2f] 抛竿前已识别鱼饵外观: 归一化位置(%.3f,%.3f) 尺寸%dx%dpx 彩度%.1f  视角=%s%s' % (
                                    now, la['x'] / frame.shape[1], la['y'] / frame.shape[0],
                                    la['w'], la['h'], la['chroma'],
                                    la.get('view', '?'),
                                    ' (手动指定)' if bobber.forced_view else ''))
                                if la.get('view') != last_logged_view:
                                    last_logged_view = la.get('view')
                                    print('[%.2f] 视角识别: %s  scores=%s' % (
                                        now, la.get('view'),
                                        getattr(bobber, 'last_view_scores', {})))
                                if args.debug:
                                    os.makedirs(debug_dir, exist_ok=True)
                                    imwrite(os.path.join(debug_dir, 'lure_appearance.png'),
                                                cv2.resize(la['patch'], None, fx=4, fy=4,
                                                           interpolation=cv2.INTER_NEAREST))
                            else:
                                lure_attempts += 1
                        # Water reference is mandatory: it is the "bobber fully
                        # under water" baseline for this cast.
                        precast_ready = bobber.water_ref is not None
                        can_cast = precast_ready and (
                            lure_learned or lure_attempts >= 3 or
                            (now - last_state_change > 1.5))
                        if args.no_auto_cast:
                            pass
                        elif (can_cast and now >= bait_cast_ready_at and
                              now - last_cast >= args.cast_cooldown):
                            last_cast = now
                            cast_no += 1
                            current_cast_no = cast_no
                            current_hook_no = 0
                            if snap_path:
                                snap_lure = None
                                la = bobber.appearance
                                if la is not None:
                                    try:
                                        sframe = cv2.resize(frame, (1280, 720),
                                                            interpolation=cv2.INTER_AREA)
                                        lcx = int(round(la.get('cx_ds', la['x'] * 0.5)))
                                        lcy = int(round(la.get('cy_ds', la['y'] * 0.5)))
                                        half = 70
                                        x0 = max(0, lcx - half); y0 = max(0, lcy - half)
                                        x1 = min(1280, lcx + half); y1 = min(720, lcy + half)
                                        crop = sframe[y0:y1, x0:x1].copy()
                                        snap_lure = {
                                            'crop': crop,
                                            'cx': lcx - x0, 'cy': lcy - y0, 'side': 56,
                                            'info': {
                                                'view': la.get('view', 'fallback' if la.get('fallback') else '?'),
                                                'fallback': bool(la.get('fallback', False)),
                                                'polarity': la.get('polarity', '?'),
                                                'chroma': float(la.get('chroma', 0.0)),
                                                'nx': float(la['x']) / max(1.0, frame.shape[1]),
                                                'ny': float(la['y']) / max(1.0, frame.shape[0]),
                                            },
                                        }
                                    except Exception:
                                        snap_lure = None
                                snap_lock_frame = None
                                snap_lock_xy = None
                                snap_lock_prob_saved = False
                                snap_bite = None
                                try:
                                    _write_fishing_snapshot(
                                        snap_path, state, bobber, frame, frame_no, now,
                                        snap_lure, snap_lock_frame, snap_lock_xy,
                                        snap_bite, None)
                                except Exception as ex:
                                    print('快照写入失败:', ex)
                            print('[%.2f] 检测到抛竿提示 → 按 E 抛竿（已记录抛竿前水面参照）' % now
                                  if bobber.water_ref is not None else
                                  '[%.2f] 检测到抛竿提示 → 按 E 抛竿' % now)
                            cast_pending = True
                            cast_minigame = False
                            cast_started_at = now
                            if not args.dry_run:
                                tap_key('E')
            elif state == 'OTHER':
                if state_before == 'MINIGAME':
                    # dial just disappeared -> reward / failure screen
                    pending_continue = True
                    continue_attempts = 0
                if reward_crop is not None:
                    # Fish caught: label bar visible -> record fish name/time
                    # asynchronously and press E immediately instead of waiting
                    # for the slow dial-close/continue fallback.
                    if not reward_ocr_done:
                        reward_ocr_done = True
                        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
                        try:
                            threading.Thread(
                                target=_record_caught_fish,
                                args=(reward_crop.copy(), stamp,
                                      current_cast_no, current_hook_no),
                                daemon=True).start()
                        except Exception as ex:
                            print('启动钓获记录线程失败:', ex)
                        print('[%.2f] 检测到钓获鱼名标签 → 记录鱼种/时间并立即按 E 继续' % now)
                    if continue_attempts < 2 and now - last_continue > 0.7:
                        last_continue = now
                        continue_attempts += 1
                        print('[%.2f] 钓获后立即按 E 继续' % now)
                        if not args.dry_run:
                            tap_key('E')
                        pending_continue = False
                elif pending_continue and continue_attempts < 2:
                    if now - last_minigame_seen < 0.45:
                        pass
                    elif now - last_continue > 2.5 and now - last_minigame_seen < 10.0:
                        last_continue = now
                        continue_attempts += 1
                        print('[%.2f] 小游戏结束（圆盘消失）→ 按 E 继续' % now)
                        if not args.dry_run:
                            tap_key('E')
                    elif now - last_minigame_seen >= 10.0:
                        pending_continue = False

            # ---------- debug / logging ----------
            significant = (state != state_before) or \
                          (state not in ('IDLE',) and now - last_log_time > 2.0) or \
                          (state == 'MINIGAME' and now - last_log_time > 0.45)
            if significant:
                d = res['dial']; f = res['fish']
                extra = ''
                if binfo is not None:
                    extra = ' bob=%s' % (
                        ('locked(%.0f,%.0f) color=%d corr=%.2f wd=%s wc=%s de=%s prob=%s tx=%s%s miss=%s' % (
                            binfo.get('x', 0), binfo.get('y', 0),
                            binfo.get('count', 0), binfo.get('corr', 0.0),
                            ('%.2f' % binfo['water_diff']) if binfo.get('water_diff') is not None else '-',
                            ('%.2f' % binfo['water_corr']) if binfo.get('water_corr') is not None else '-',
                            ('%.2f' % binfo['color_diff']) if binfo.get('color_diff') is not None else '-',
                            ('%.2f' % binfo['prob']) if binfo.get('prob') is not None else '-',
                            ('%.2f' % binfo['tex_avg']) if binfo.get('tex_avg') is not None else '-',
                            '*' if binfo.get('model_hit') else '',
                            binfo.get('miss_frames', 0)))
                        if binfo.get('state') == 'locked' else
                        ('searching hits=%s' % binfo.get('hits', 0) if binfo.get('state') == 'searching'
                         else binfo.get('state')))
                if binfo is not None and binfo.get('view'):
                    extra += ' view=%s' % binfo.get('view')
                b_ = res.get('ball')
                if b_ and d:
                    extra += ' ball=%.0fdeg(%.2fR)' % (b_['angle_deg'], b_['radius'] / max(1.0, d['r']))
                print('[%.2f] %s | cast=%.2f reel=%.2f dial=%s fish=%s%s fg=%s' % (
                    now, state, prompts['cast_score'], prompts['reel_score'],
                    ('(%.0f,%.0f r=%.0f)' % (d['cx'], d['cy'], d['r'])) if d else '-',
                    ('ang=%.1f p=%.2f' % (f['angle_deg'], f['progress'])) if f else '-',
                    extra, fg))
                last_log_time = now
            if record_log_fh is not None:
                dlog = dial or {}
                flog = fish or {}
                blog = ball or {}
                record_log_fh.write(','.join(str(v) for v in [
                    '%.3f' % now, state, frame_no, bait_last_name or '',
                    int(binfo is not None and binfo.get('state') == 'locked'),
                    int(binfo.get('x', -1)) if binfo else -1,
                    int(binfo.get('y', -1)) if binfo else -1,
                    binfo.get('count', -1) if binfo else -1,
                    '%.4f' % binfo.get('corr', 0.0) if binfo else '',
                    '%.4f' % binfo['water_diff'] if binfo and binfo.get('water_diff') is not None else '',
                    '%.4f' % binfo['water_corr'] if binfo and binfo.get('water_corr') is not None else '',
                    '%.4f' % binfo['color_diff'] if binfo and binfo.get('color_diff') is not None else '',
                    '%.4f' % binfo['prob'] if binfo and binfo.get('prob') is not None else '',
                    '%.4f' % binfo['tex_avg'] if binfo and binfo.get('tex_avg') is not None else '',
                    '%.3f' % binfo.get('hold', 0.0) if binfo else '',
                    int(bool(binfo.get('bite'))) if binfo else 0,
                    int(dial is not None),
                    '%.1f' % flog.get('angle_deg', -1) if flog else '',
                    '%.3f' % flog.get('progress', -1) if flog else '',
                    '%.1f' % blog.get('angle_deg', -1) if blog else '',
                    '%.3f' % (blog.get('radius', 0) / max(1.0, dlog.get('r', 1))) if blog else '',
                ]) + '\n')

            if trace is not None:
                t_tr = time.time()
                if (state == 'MINIGAME' or state != last_trace_state or
                        t_tr - last_trace_time >= 0.10):
                    trace_frame = None
                    shot_name = None
                    if state == 'MINIGAME':
                        shot_name = 'frames/frame_%07d.jpg' % frame_no
                        if is_fast_frame:
                            trace_frame = frame
                        elif dial is not None:
                            pad = int(dial['r'] * 1.15) + 10
                            x0 = max(0, int(dial['cx']) - pad)
                            y0 = max(0, int(dial['cy']) - pad)
                            x1 = min(frame.shape[1], int(dial['cx']) + pad)
                            y1 = min(frame.shape[0], int(dial['cy']) + pad)
                            trace_frame = frame[y0:y1, x0:x1].copy()
                        else:
                            trace_frame = frame
                    trace_row = {
                        'ts': round(now, 4),
                        'frame': frame_no,
                        'state': state,
                        'fg': bool(fg),
                        'fast_frame': bool(is_fast_frame),
                        'capture_mode': args.capture_mode,
                        'client': list(full_shape) if full_shape else None,
                        'fast_verify_reason': fast_verify_reason,
                        'prompts': prompts,
                        'dial': dial,
                        'fish': fish,
                        'ball': ball,
                        'bobber': binfo,
                        'bait': bait_last_name,
                        'ctrl': trace_ctrl,
                    }
                    trace.log(trace_row, trace_frame, shot_name)
                    fast_verify_reason = ''
                    last_trace_time = t_tr
                    last_trace_state = state

            if record_writer is not None or model_view_writer is not None:
                t_now = time.time()
                if record_started == 0.0:
                    record_started = t_now
                if t_now - record_last_t >= 1.0 / max(1.0, float(args.record_fps)):
                    if record_writer is not None:
                        rec = _draw_record_overlay(
                            frame, state, prompts, dial, fish, ball, binfo,
                            bait_last_name, t_now, frame_no)
                        record_writer.write(rec)
                    if model_view_writer is not None:
                        mrec = _draw_model_view(bobber, state, t_now, frame_no)
                        model_view_writer.write(mrec)
                    record_last_t = t_now
                if state == 'MINIGAME':
                    record_minigame_seen = True
                if record_minigame_seen and state == 'WAITING':
                    if record_minigame_end == 0.0:
                        record_minigame_end = t_now
                    if t_now - record_minigame_end >= 1.2:
                        record_cycles_done += 1
                        print('已完成钓鱼流程 %d' % record_cycles_done)
                        record_minigame_seen = False
                        record_minigame_end = 0.0
                        if args.record_stop_cycle and record_cycles_done >= 1:
                            record_stop_flag = True
                        if args.record_cycles > 0 and record_cycles_done >= args.record_cycles:
                            record_stop_flag = True
                if args.record_max_seconds > 0:
                    if t_now - record_started >= args.record_max_seconds:
                        record_stop_flag = True
                if record_stop_flag:
                    print('录像完成')
                    break

            if live_preview.enabled:
                t_pv = time.time()
                # In WAITING/IDLE the tracker update is not called every frame;
                # refresh player-position boxes for the preview at ~5 Hz.
                if (state not in ('BOBBERING',) and
                        t_pv - last_player_box_time >= 0.20):
                    last_player_box_time = t_pv
                    try:
                        _sm = cv2.resize(frame, (1280, 720),
                                         interpolation=cv2.INTER_AREA)
                        bobber._classify_waiting_view(_sm)
                    except Exception:
                        pass
                if live_preview.mode != prev_preview_mode:
                    prev_preview_mode = live_preview.mode
                    last_preview_time = 0.0
                if live_preview.mode == 'snapshot':
                    # Live fishing_snapshot.png content (all panels).  Skip
                    # heavy full-canvas rendering during BOBBERING/MINIGAME:
                    # it runs in the control loop and stalled bite detection
                    # (the hook was missed when SNAPSHOT mode was active).
                    if state in ('BOBBERING', 'MINIGAME'):
                        pass
                    elif t_pv - last_preview_time >= 0.50:
                        last_preview_time = t_pv
                        try:
                            sframe = frame if not is_fast_frame else (
                                last_full_frame if last_full_frame is not None
                                else frame)
                            snap_canvas = _render_fishing_snapshot(
                                state, bobber, sframe, frame_no, now,
                                snap_lure, snap_lock_frame, snap_lock_xy,
                                snap_bite, binfo)
                            if snap_path:
                                try:
                                    tmp_s = snap_path + '.tmp.png'
                                    imwrite(tmp_s, snap_canvas)
                                    os.replace(tmp_s, snap_path)
                                except Exception:
                                    pass
                            live_preview.show(
                                _compose_snapshot_preview(snap_canvas),
                                clean_frame=frame)
                        except Exception as ex:
                            print('实时快照预览失败，已关闭:', ex)
                            live_preview.enabled = False
                            live_preview.close()
                elif t_pv - last_preview_time >= 0.08:
                    last_preview_time = t_pv
                    try:
                        pv = _draw_live_preview(
                            frame, state, prompts, dial, fish, ball, binfo,
                            bobber, bait_last_name, now, frame_no,
                            play_mode=play_mode, vanilla_sector=vanilla_sector,
                            fast_rect=fast_rect if is_fast_frame else None)
                        live_preview.show(pv, clean_frame=frame)
                    except Exception as ex:
                        print('实时预览绘制失败，已关闭:', ex)
                        live_preview.enabled = False
                        live_preview.close()

            if args.debug:
                os.makedirs(debug_dir, exist_ok=True)
                if state != state_before or now - last_debug_save > 0.4:
                    last_debug_save = now
                    ann = annotate(frame, res, state)
                    imwrite(os.path.join(debug_dir, 'annotated.png'), ann)
                    imwrite(os.path.join(debug_dir, 'latest_raw.png'), frame)
                    if state == 'MINIGAME':
                        imwrite(os.path.join(debug_dir, 'minigame_last.png'), ann)
                        imwrite(os.path.join(debug_dir, 'mg_%03d.png' % frame_no), frame)
                if state != state_before:
                    imwrite(os.path.join(debug_dir, 'state_%s_%d.png' % (state, frame_no)), frame)

            # pace loop
            elapsed = time.time() - now
            sleep_s = max(0.0, 1.0 / max(1.0, args.fps) - elapsed)
            if sleep_s > 0:
                time.sleep(sleep_s)
    finally:
        try:
            vanilla_release()
        except Exception:
            pass
        try:
            live_preview.close()
        except Exception:
            pass
        try:
            mouse_driver.set_target(False)
            mouse_driver.shutdown()
            mouse_driver.join(timeout=1.0)
        except Exception:
            pass
        if record_writer is not None:
            try:
                record_writer.release()
            except Exception:
                pass
        if model_view_writer is not None:
            try:
                model_view_writer.release()
            except Exception:
                pass
        if record_log_fh is not None:
            try:
                record_log_fh.close()
            except Exception:
                pass
        if trace is not None:
            try:
                trace.close()
            except Exception:
                pass
        for k in list(rot_held):
            try:
                key_up(k)
            except Exception:
                pass
        rot_held.clear()
        cap.stop()
        try:
            cap.join(timeout=1.0)
        except Exception:
            pass
    return 0


def run_self_test(template_dir):
    """Synthetic validation using bundled sample screenshots."""
    s = os.path.join(BASE_DIR, 'tests', 'assets')
    if not os.path.isdir(s):
        s = os.path.join(BASE_DIR, 'samples')  # optional local assets
    if not os.path.isdir(s):
        print('SELF-TEST SKIPPED: 未提供本地测试素材')
        return 0
    v = Vision(template_dir)
    cast = imread(os.path.join(s, 'bar_cast.png'))
    reel = imread(os.path.join(s, 'bar_reel.png'))
    mini = imread(os.path.join(s, 'minigame.png'))
    live = imread(os.path.join(s, 'game_challenges_2560x1440.png'))
    ok = True
    if live is None:
        print('缺少 tests/assets/game_challenges_2560x1440.png（自检素材）')
        return 2
    h, w = live.shape[:2]
    # prompt synthetic tests
    for kind, img, want in (('cast', cast, 'cast'), ('reel', reel, 'reel')):
        c = live.copy()
        y = h - img.shape[0] - 6; x = (w - img.shape[1]) // 2
        c[y:y + img.shape[0], x:x + img.shape[1]] = img[:, :, :3]
        p = v.detect_prompts(c, scale_candidates(h, 1.0))
        got = 'cast' if p['cast'] else ('reel' if p['reel'] else 'none')
        print('prompt %s -> %s (cast %.2f reel %.2f)' % (kind, got, p['cast_score'], p['reel_score']))
        ok &= (got == want)
    # dial synthetic test
    scale = 200.0 / 323.8
    small = cv2.resize(mini, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    x0 = int(1280 - 516.6 * scale); y0 = int(720 - 472.2 * scale)
    c = live.copy()
    c[y0:y0 + small.shape[0], x0:x0 + small.shape[1]] = small[:, :, :3]
    res = v.analyze(c, scale_candidates(h, 1.0))
    d, f = res['dial'], res['fish']
    if d:
        print('dial: center=(%.1f,%.1f) r=%.1f score=%.2f' % (d['cx'], d['cy'], d['r'], d['score']))
    else:
        print('dial: NOT FOUND')
    if f:
        print('fish: ang=%.1f deg progress=%.2f' % (f['angle_deg'], f['progress']))
    ok &= d is not None and f is not None
    ok &= d is not None and abs(d['cx'] - 1280) < 20 and abs(d['cy'] - 720) < 20
    ok &= f is not None and abs(f['angle_deg'] - 57.3) < 8
    # 1) learn the hanging lure from a real WAITING screenshot
    bt = BobberTracker()
    wait_img = imread(os.path.join(s, 'waiting_view0.png'))
    learned = wait_img is not None and bt.learn_appearance(wait_img)
    if learned:
        a = bt.appearance
        nx = a['x'] / wait_img.shape[1]; ny = a['y'] / wait_img.shape[0]
        print('lure learned: norm=(%.3f,%.3f) chroma=%.1f' % (nx, ny, a['chroma']))
        ok &= 0.44 < nx < 0.57 and 0.28 < ny < 0.43
    else:
        print('lure learned: FAILED')
        ok = False
    # 2) bobber bite sequence (real recorded frames: float ... submerge)
    import glob
    seq = sorted(glob.glob(os.path.join(s, 'bobber_seq', '*.jpg')))
    bt.reset()
    locked = False
    bite_at = None
    for i, fp in enumerate(seq):
        fr = imread(fp)
        info = bt.update(fr, 0)
        if info['state'] == 'locked':
            locked = True
        if info.get('bite') and bite_at is None:
            bite_at = os.path.basename(fp)
    print('bobber: locked=%s bite_at=%s' % (locked, bite_at))
    ok &= locked and bite_at is not None and '0101' in bite_at
    print('SELF-TEST', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
