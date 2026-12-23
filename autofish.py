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
  MINIGAME  -> 屏幕右侧出现声呐圆盘         -> 视觉定位鱼图标，60Hz 相对移动鼠标
                                              沿圆心→鱼方向，让游戏生成的"球"
                                              贴在鱼线上并紧跟鱼的角度
  REWARD/失败 -> 圆盘消失                   -> 按 E 继续，回到 WAITING 循环

注意：本工具只读取屏幕像素并按物理键鼠事件，不修改游戏内存/不注入进程。
在《辐射76》中使用自动化脚本可能违反 Bethesda 服务条款，风险自负。
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import threading
import time

import cv2
import numpy as np

from f76_vision import Vision, BobberTracker
from f76win import (
    WindowCapture, find_game_window, get_client_geometry, is_foreground,
    key_pressed, key_down, key_up, tap_key, move_mouse_abs, move_mouse_to,
    move_mouse_rel, set_cursor_pos,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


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
    """Continuously grab frames in a background thread (PrintWindow ~38ms).

    Vision processing then always works on the newest frame, roughly doubling
    the effective detection rate compared with capture+processing in one loop.
    """

    def __init__(self, hwnd):
        super().__init__(daemon=True)
        self.hwnd = hwnd
        self._halt_flag = False
        self._cond = threading.Condition()
        self._frame = None
        self._seq = 0
        self._err = None
        self._cap = WindowCapture(hwnd)

    def run(self):
        while not self._halt_flag:
            if not is_foreground(self.hwnd):
                time.sleep(0.05)
                continue
            try:
                fr = self._cap.capture()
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

    With BetterFishing the minigame pointer/ball (Dot_mc) is driven by mouse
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
            time.sleep(0.004)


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
    return [base * f for f in (0.95, 1.0, 1.05)]


def _draw_record_overlay(frame, state, prompts, dial, fish, ball, binfo,
                         bait_name, now, frame_no):
    """Draw analysis indices onto a 1280x720 copy for the recorded video."""
    small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    if binfo and binfo.get('state') == 'locked':
        try:
            lx, ly = int(binfo.get('x', 0)), int(binfo.get('y', 0))
            cv2.circle(small, (lx, ly), 40, (0, 255, 0), 2)
            cv2.drawMarker(small, (lx, ly), (0, 255, 0), cv2.MARKER_CROSS, 24, 2)
        except Exception:
            pass
    elif dial is not None:
        cx, cy, r = int(dial['cx'] * 0.5), int(dial['cy'] * 0.5), int(dial['r'] * 0.5)
        cv2.circle(small, (cx, cy), r, (0, 255, 0), 2)
        cv2.drawMarker(small, (cx, cy), (0, 255, 0), cv2.MARKER_CROSS, 24, 2)
        if fish:
            fx, fy = int(fish['x'] * 0.5), int(fish['y'] * 0.5)
            cv2.circle(small, (fx, fy), 10, (255, 0, 255), 2)
            cv2.putText(small, 'fish %.0f p=%.2f' % (fish['angle_deg'], fish['progress']),
                        (fx + 12, fy - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 0, 255), 2)
        if ball:
            bx, by = int(ball['x'] * 0.5), int(ball['y'] * 0.5)
            cv2.circle(small, (bx, by), 9, (255, 255, 0), 2)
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
    if ball:
        lines.append('BALL ang=%.1f r=%.2f' % (
            ball['angle_deg'],
            ball['radius'] / max(1.0, dial['r']) if dial else 0.0))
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
                          (255, 0, 0) if val < 0.65 else (0, 200, 255), -1)
            cv2.putText(small, 'tx %.2f (bite<0.65 / <0.58)' % val, (bx0 + 252, y + 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return small


def _draw_model_view(bobber, state, now, frame_no):
    """Render ONLY what the bite model sees: grayscale center-disk patches."""
    canvas = np.full((720, 1280, 3), 16, dtype=np.uint8)
    cv2.putText(canvas, 'MODEL VIEW ONLY - grayscale center disk, 5-frame history',
                (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (0, 255, 255), 2, cv2.LINE_AA)
    cv2.putText(canvas, 'STATE %s  frame=%d  t=%.2f' % (state, frame_no, now),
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
    disk = ((xx - 32) ** 2 + (yy - 32) ** 2) <= (20 ** 2)
    ref_m = np.where(disk, ref_g, 0).astype(np.uint8)
    cur_m = np.where(disk, cur_g, 0).astype(np.uint8)
    diff = np.where(disk, np.abs(cur_g.astype(np.int16) - ref_g.astype(np.int16)), 0)
    diff = np.clip(diff * 4, 0, 255).astype(np.uint8)

    def enlarge(g, w=300):
        img = cv2.resize(g, (w, w), interpolation=cv2.INTER_NEAREST)
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        if w == 300:
            cv2.circle(bgr, (150, 150), 100, (0, 255, 0), 2)
        return bgr

    p_ref = enlarge(ref_m, 300)
    p_cur = enlarge(cur_m, 300)
    p_dif = enlarge(diff, 300)
    canvas[80:380, 20:320] = p_ref
    canvas[80:380, 340:640] = p_cur
    canvas[80:380, 660:960] = p_dif
    for x, txt in [(20, 'REF R (pre-cast water)'), (340, 'CURRENT C (center disk only)'),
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
        cv2.rectangle(canvas, (x, 465), (x + 117, 582), color, 2 if k == len(hist) - 1 else 1)
        cv2.putText(canvas, ('t' if k == len(hist) - 1 else 't-%d' % (len(hist) - 1 - k)),
                    (x + 4, 482), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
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
        cv2.putText(canvas, 'tx %.2f (<0.72 / <0.58)' % tx, (1000, y + 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.rectangle(canvas, (1000, y + 18), (1240, y + 32), (90, 90, 90), 1)
        cv2.rectangle(canvas, (1000, y + 18),
                      (1000 + int(240 * min(1.0, max(0.0, tx) / 1.5)), y + 32),
                      (255, 0, 0) if tx < 0.70 else (0, 200, 255), -1)
    return canvas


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
        ball = res.get('ball')
        if ball:
            bx, by = int(ball['x']), int(ball['y'])
            cv2.circle(img, (bx, by), 12, (255, 255, 0), 2)
            cv2.putText(img, 'ball %.0fdeg r=%.2f' % (ball['angle_deg'], ball['radius'] / max(1.0, dial['r'])),
                        (bx + 15, by - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2, cv2.LINE_AA)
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
    frame = cv2.imread(path, cv2.IMREAD_COLOR)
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
    cv2.imwrite(out, annotate(frame, res, 'offline'))
    print('  标注图已保存:', _display_path(out))
    return 0


def main():
    ap = argparse.ArgumentParser(description='Fallout 76 自动钓鱼（视觉识别 + 键鼠模拟）')
    ap.add_argument('--dry-run', action='store_true', help='只识别并打印状态，不发送键鼠输入')
    ap.add_argument('--debug', action='store_true', help='状态变化/定时保存标注截图到 debug_out/')
    ap.add_argument('--fps', type=float, default=30.0, help='循环频率上限，默认 30（小游戏内实际约 20）')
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
    ap.add_argument('--mouse-speed', type=float, default=1500.0,
                    help='小游戏内相对鼠标移动速度（像素/秒，沿圆心→鱼方向持续移动）。'
                         '速度越快球/收线转盘追得越急；默认 1500，可加到 2500~4000')
    ap.add_argument('--lead', type=float, default=0.06,
                    help='提前量(秒)：按鱼的角速度预测前方角度，默认 0.06')
    ap.add_argument('--pointer-gain', type=float, default=0.55,
                    help='闭合跟球增益；默认 0.55（小步平滑，避免光标大幅跳动/过冲）')
    ap.add_argument('--pointer-max-step', type=float, default=100.0,
                    help='单帧相对鼠标最大增量（像素），默认 100（保持精度）')
    ap.add_argument('--aim-radius', type=float, default=0.60,
                    help='鼠标目标点离圆盘中心的固定安全半径比例，默认 0.60（避免内外死区）')
    ap.add_argument('--ui-scale', type=float, default=1.0,
                    help='提示文字缩放修正（默认按 高度/1440 自动换算；识别不到时可试 0.9~1.1）')
    ap.add_argument('--prompt-threshold', type=float, default=0.78, help='按钮提示模板匹配阈值')
    ap.add_argument('--toggle-key', default='',
                    help='可选：自定义开/关键；默认留空 = 打开脚本即自动运行（不再需要启动热键）')
    ap.add_argument('--quit-key', default='win+f9', help='退出键，默认 win+f9')
    ap.add_argument('--shot-key', default='win+f10', help='保存截图键，默认 win+f10')
    ap.add_argument('--bobber-roi', default='auto',
                    help='浮漂搜索区域：默认 auto = 根据抛竿前学到的鱼饵位置/视角自动选固定落水区；'
                         '也可手动写 x0,y0,x1,y1（画面比例）')
    ap.add_argument('--bite-model', default='auto',
                    help='参考水面小咬钩模型路径；默认 auto = ml/weights/bite_model.npz，'
                         '不存在则自动回退到规则判定')
    ap.add_argument('--no-bite-model', action='store_true',
                    help='禁用小咬钩模型，仅使用水面参照规则判定')
    ap.add_argument('--no-auto-cast', action='store_true', help='只做提竿/控盘，不自动按 E 抛竿')
    ap.add_argument('--bait-mode', choices=('standard', 'auto'), default='standard',
                    help='鱼饵不足时的处理：standard=标准钓鱼，没饵就停止自动钓鱼（默认）；'
                         'auto=自动切换鱼饵继续钓')
    ap.add_argument('--bait-order', default='all',
                    help='auto 模式使用的鱼饵顺序：all=普通→改良→卓越依次尝试；'
                         '也可写逗号列表，如 improved 或 improved,superb（支持 common/普通、'
                         'improved/改良、superb/卓越）')
    ap.add_argument('--cast-cooldown', type=float, default=2.8, help='两次抛竿按键最小间隔秒')
    ap.add_argument('--hook-cooldown', type=float, default=0.75, help='两次提竿按键最小间隔秒')
    ap.add_argument('--self-test', action='store_true', help='用内置合成样本自检视觉算法')
    ap.add_argument('--analyze', metavar='IMAGE', help='离线分析一张截图并输出标注图')
    args = ap.parse_args()

    template_dir = os.path.join(BASE_DIR, 'templates')

    if args.analyze:
        return offline_analyze(args.analyze, template_dir, args.ui_scale)

    if args.self_test:
        return run_self_test(template_dir)

    hwnd = find_game_window()
    if not hwnd:
        print('找不到 Fallout76 窗口，请先启动游戏。')
        return 1

    v = Vision(template_dir)
    v.PROMPT_THRESHOLD = args.prompt_threshold
    bobber = BobberTracker()
    if args.no_bite_model:
        print(' 咬钩小模型: 已禁用，使用水面参照规则判定')
    else:
        model_path = args.bite_model
        if model_path.strip().lower() in ('', 'auto'):
            model_path = os.path.join(BASE_DIR, 'ml', 'weights', 'bite_model.npz')
        if os.path.isfile(model_path) and bobber.load_bite_model(model_path):
            print(' 咬钩小模型: 已加载 (%s)' % _display_path(model_path))
        else:
            print(' 咬钩小模型: 未找到/加载失败 (%s)，使用规则回退' % _display_path(model_path))
    mouse_driver = MouseDriver()
    mouse_driver.start()
    cap = AsyncCapture(hwnd)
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
        model_view_writer = cv2.VideoWriter(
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
        record_writer = cv2.VideoWriter(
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
    # bait management state
    bait_halted = False
    bait_exhausted = set()
    bait_last_name = None
    bait_msg_active = False
    last_bait_msg_time = 0.0
    bait_switch_target = None
    bait_switch_deadline = 0.0
    bait_switch_next_press = 0.0
    last_bait_log_time = 0.0
    bite_time = 0.0
    bite_presses = 0
    bait_cast_ready_at = 0.0
    frame_no = 0
    rot_held = set()
    last_fish_p = None
    ball_missing_streak = 0

    print('=' * 60)
    print(' Fallout 76 自动钓鱼')
    cw, ch, sx, sy = get_client_geometry(hwnd)
    print(' 客户区: %dx%d' % (cw, ch))
    if hk_start is not None:
        print(' %s = 钓鱼功能开/关    %s = 退出    %s = 保存截图' % (
            args.toggle_key.upper(), args.quit_key.upper(), args.shot_key.upper()))
    else:
        print(' 已自动启动（无需按快捷键）  %s = 退出    %s = 保存截图' % (
            args.quit_key.upper(), args.shot_key.upper()))
    print(' 逻辑: 未检测到 "E) 抛竿 / E) 开始卷线" 时完全待机(IDLE)，不碰鼠标；')
    print('       检测到钓鱼提示后才接管（抛竿 → 等浮漂下沉咬钩 → 小游戏跟球）。')
    if args.bait_mode == 'auto':
        print(' 鱼饵模式: 自动切换（顺序: %s）' % (
            '全部(普通→改良→卓越)' if bait_order_explicit is None else
            ' → '.join(BAIT_LABEL[b] for b in bait_order_explicit)))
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
            shot_manual = hk_shot.pressed()

            if not armed and not shot_manual:
                time.sleep(0.05)
                continue

            if armed and not shot_manual and not is_foreground(hwnd):
                mouse_driver.set_target(False)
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

            if shot_manual:
                os.makedirs(debug_dir, exist_ok=True)
                fn = os.path.join(debug_dir, time.strftime('manual_%Y%m%d_%H%M%S.png'))
                cv2.imwrite(fn, frame)
                print('%s：截图已保存 %s' % (args.shot_key.upper(), _display_path(fn)))

            if not armed:
                time.sleep(0.05)
                continue

            fg = is_foreground(hwnd)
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
            if state == 'MINIGAME' and cached_dial is not None:
                dial = cached_dial
                fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'])
                if fish is None:
                    # either fish momentarily missed or the minigame ended
                    d2 = v.detect_dial(frame)
                    if d2 is None:
                        dial = None
                        cached_dial = None
                    else:
                        dial = d2
                        cached_dial = d2
                        fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'])
                if dial is not None:
                    ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'])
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
                        fish = v.find_fish(frame, dial['cx'], dial['cy'], dial['r'])
                        ball = v.find_ball(frame, dial['cx'], dial['cy'], dial['r'])
            if prompts is None:
                prompts = {'cast': False, 'reel': False, 'cast_score': 0.0,
                           'reel_score': 0.0, 'cast_loc': (0, 0), 'reel_loc': (0, 0)}
            if dial is not None:
                last_fishing_activity = now

            res = {'prompts': prompts, 'dial': dial, 'fish': fish, 'ball': ball}
            state_before = state
            binfo = None

            if dial is not None and fish is not None:
                new_state = 'MINIGAME'
                last_minigame_seen = now
                a = math.radians(fish['angle_deg'])
                tx = dial['cx'] + dial['r'] * args.aim_radius * math.cos(a)
                ty = dial['cy'] + dial['r'] * args.aim_radius * math.sin(a)
                last_target = (tx, ty)
                last_target_time = now
            elif dial is not None and last_target is not None and now - last_target_time < 1.0:
                # fish icon temporarily missed (glow/occlusion): keep previous aim briefly
                new_state = 'MINIGAME'
                last_minigame_seen = now
            elif dial is not None:
                new_state = 'MINIGAME'
                last_minigame_seen = now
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

            if new_state != state:
                if state == 'WAITING' and new_state != 'WAITING':
                    # cast likely succeeded -> this bait still has stock
                    if bait_last_name:
                        bait_exhausted.discard(bait_last_name)
                    bait_switch_target = None
                if new_state == 'WAITING' and state != 'WAITING':
                    # new cast cycle: pre-cast water reference must be re-learned
                    bobber.clear_water_reference()
                if new_state == 'BOBBERING' or state == 'BOBBERING':
                    bobber.reset()
                    bite_presses = 0
                    bite_time = 0.0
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
                    last_fish_angle = None
                    prev_fish_angle = None
                    fish_ang_vel = 0.0
                    last_fish_angle_time = now
                    ball_seen = False
                    ball_init_sent = False
                    last_ball_pos = None
                    last_fish_p = None
                    ball_missing_streak = 0
                    minigame_started = now
                state = new_state
                last_state_change = now
            if state != 'OTHER':
                pending_continue = False

            # ---------- actions ----------
            if state == 'MINIGAME':
                if fish is not None:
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
                    last_ball_pos = (ball['x'], ball['y'])
                if fish is not None and dial is not None and last_fish_angle is not None and not args.dry_run:
                    # Low-gain closed-loop mouse tracking on the center->fish
                    # line at a fixed safe middle radius.  Low gain + small
                    # per-frame step avoids overshoot and cursor wind-up; the
                    # fixed radius avoids the game's centre/outer-edge dead
                    # zones where the in-game cursor loses speed or reverses.
                    cx_, cy_, r_ = dial['cx'], dial['cy'], dial['r']
                    ta = math.radians(last_fish_angle + fish_ang_vel * args.lead)
                    tr = args.aim_radius * r_
                    tx_ = cx_ + tr * math.cos(ta)
                    ty_ = cy_ + tr * math.sin(ta)
                    prog_drop = False
                    if fish is not None:
                        cp = float(fish.get('progress', 0.0))
                        if last_fish_p is not None and cp < last_fish_p - 0.005:
                            prog_drop = True
                        last_fish_p = cp
                    if ball is not None:
                        bx_, by_ = ball['x'], ball['y']
                        do_move = True
                        ball_missing_streak = 0
                    elif not ball_seen and not ball_init_sent:
                        bx_, by_ = cx_, cy_
                        do_move = True
                        ball_init_sent = True
                    elif last_ball_pos is not None and (prog_drop or ball_missing_streak >= 2):
                        # Ball hidden (overlapped/occluded) AND fishing progress
                        # is not advancing: keep gently steering from its last
                        # known position instead of freezing.
                        bx_, by_ = last_ball_pos
                        do_move = True
                        ball_missing_streak += 1
                    else:
                        do_move = False
                        if ball is None:
                            ball_missing_streak += 1
                    if do_move:
                        ddx = tx_ - bx_
                        ddy = ty_ - by_
                        dlen = math.hypot(ddx, ddy)
                        if dlen > 4.0:
                            rawx = ddx * args.pointer_gain
                            rawy = ddy * args.pointer_gain
                            m_ = max(abs(rawx), abs(rawy))
                            if m_ > args.pointer_max_step:
                                sc_ = args.pointer_max_step / m_
                                rawx *= sc_; rawy *= sc_
                            chunks = max(1, int(max(abs(rawx), abs(rawy)) // 80) + 1)
                            for _ in range(chunks):
                                move_mouse_rel(int(round(rawx / chunks)), int(round(rawy / chunks)))
                mouse_driver.set_target(False)
                last_ctrl_time = now
            else:
                mouse_driver.set_target(False)
            if state == 'BOBBERING':
                # NOTE: "E) 开始卷线" is shown as soon as the line is out and stays
                # until the bite is missed.  It is NOT a bite signal!  Watch the bobber.
                binfo = bobber.update(frame, now)
                if binfo.get('bite') and now - last_hook >= args.hook_cooldown:
                    last_hook = now
                    bite_time = now
                    bite_presses = 1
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
                                bait_switch_deadline = now + 2.6
                                bait_switch_next_press = now + 0.35
                                bobber.appearance = None
                                if bobber.auto_roi:
                                    bobber.roi = (0.06, 0.56, 0.99, 0.88)
                                lure_learned = False
                                lure_attempts = 0
                                last_lure_learn = 0.0
                                print('  → 自动切换鱼饵到: %s' % BAIT_LABEL[target])
                    elif bait_msg_active and (now - last_bait_msg_time > 0.25):
                        bait_msg_active = False

                    if bait_halted:
                        mouse_driver.set_target(False)
                    elif bait_switch_target is not None:
                        # switching bait: press D until the detected name matches
                        # (A/D still works while the warning message is on screen;
                        # we only delay the next cast until the popup fades).
                        if cur_bait == bait_switch_target:
                            print('[%.2f] 已切换到鱼饵: %s' % (now, BAIT_LABEL[bait_switch_target]))
                            bait_switch_target = None
                            bobber.appearance = None
                            bobber.clear_water_reference()
                            lure_learned = False
                            lure_attempts = 0
                            last_lure_learn = 0.0
                            last_cast = 0.0
                            bait_cast_ready_at = now + 0.6
                        elif now >= bait_switch_deadline:
                            print('[%.2f] 切换鱼饵超时（当前: %s），继续尝试' % (
                                now, BAIT_LABEL.get(cur_bait, '未知')))
                            bait_switch_target = None
                            bobber.appearance = None
                            bobber.clear_water_reference()
                            lure_learned = False
                            lure_attempts = 0
                            last_lure_learn = 0.0
                            last_cast = 0.0
                            bait_cast_ready_at = now + 0.6
                        elif now >= bait_switch_next_press:
                            if not args.dry_run:
                                tap_key('D')
                            bait_switch_next_press = now + 0.45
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
                                print('[%.2f] 抛竿前已识别鱼饵外观: 归一化位置(%.3f,%.3f) 尺寸%dx%dpx 彩度%.1f' % (
                                    now, la['x'] / frame.shape[1], la['y'] / frame.shape[0],
                                    la['w'], la['h'], la['chroma']))
                                if args.debug:
                                    os.makedirs(debug_dir, exist_ok=True)
                                    cv2.imwrite(os.path.join(debug_dir, 'lure_appearance.png'),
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
                            print('[%.2f] 检测到抛竿提示 → 按 E 抛竿（已记录抛竿前水面参照）' % now
                                  if bobber.water_ref is not None else
                                  '[%.2f] 检测到抛竿提示 → 按 E 抛竿' % now)
                            if not args.dry_run:
                                tap_key('E')
            elif state == 'OTHER':
                if state_before == 'MINIGAME':
                    # dial just disappeared -> reward / failure screen
                    pending_continue = True
                    continue_attempts = 0
                if pending_continue and continue_attempts < 3:
                    if now - last_minigame_seen < 0.45:
                        pass
                    elif now - last_continue > 1.2 and now - last_minigame_seen < 8.0:
                        last_continue = now
                        continue_attempts += 1
                        print('[%.2f] 小游戏结束（圆盘消失）→ 按 E 继续' % now)
                        if not args.dry_run:
                            tap_key('E')
                    elif now - last_minigame_seen >= 8.0:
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

            if args.debug:
                os.makedirs(debug_dir, exist_ok=True)
                if state != state_before or now - last_debug_save > 0.4:
                    last_debug_save = now
                    ann = annotate(frame, res, state)
                    cv2.imwrite(os.path.join(debug_dir, 'annotated.png'), ann)
                    cv2.imwrite(os.path.join(debug_dir, 'latest_raw.png'), frame)
                    if state == 'MINIGAME':
                        cv2.imwrite(os.path.join(debug_dir, 'minigame_last.png'), ann)
                if state != state_before:
                    cv2.imwrite(os.path.join(debug_dir, 'state_%s_%d.png' % (state, frame_no)), frame)

            # pace loop
            elapsed = time.time() - now
            sleep_s = max(0.0, 1.0 / max(1.0, args.fps) - elapsed)
            if sleep_s > 0:
                time.sleep(sleep_s)
    finally:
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
    cast = cv2.imread(os.path.join(s, 'bar_cast.png'))
    reel = cv2.imread(os.path.join(s, 'bar_reel.png'))
    mini = cv2.imread(os.path.join(s, 'minigame.png'))
    live = cv2.imread(os.path.join(s, 'game_challenges_2560x1440.png'))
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
    wait_img = cv2.imread(os.path.join(s, 'waiting_view0.png'))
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
        fr = cv2.imread(fp)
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
