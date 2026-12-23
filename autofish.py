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
    key_pressed, tap_key, move_mouse_abs, move_mouse_to, move_mouse_rel, set_cursor_pos,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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
        self._stop = False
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
        self._stop = True

    def run(self):
        acc = 0.0
        last = time.perf_counter()
        last_recenter = 0.0
        while not self._stop:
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
        print('无法读取图片:', path)
        return 2
    v = Vision(template_dir)
    scales = scale_candidates(frame.shape[0], ui_scale)
    res = v.analyze(frame, scales)
    p = res['prompts']
    print('图片:', path, frame.shape)
    print('  cast prompt: score=%.3f hit=%s' % (p['cast_score'], p['cast']))
    print('  reel prompt: score=%.3f hit=%s' % (p['reel_score'], p['reel']))
    print('  dial:', res['dial'])
    print('  fish:', res['fish'])
    out = os.path.splitext(path)[0] + '_annotated.png'
    cv2.imwrite(out, annotate(frame, res, 'offline'))
    print('  标注图已保存:', out)
    return 0


def main():
    ap = argparse.ArgumentParser(description='Fallout 76 自动钓鱼（视觉识别 + 键鼠模拟）')
    ap.add_argument('--dry-run', action='store_true', help='只识别并打印状态，不发送键鼠输入')
    ap.add_argument('--debug', action='store_true', help='状态变化/定时保存标注截图到 debug_out/')
    ap.add_argument('--fps', type=float, default=30.0, help='循环频率上限，默认 30（小游戏内实际约 20）')
    ap.add_argument('--mouse-speed', type=float, default=1500.0,
                    help='小游戏内相对鼠标移动速度（像素/秒，沿圆心→鱼方向持续移动）。'
                         '速度越快球/收线转盘追得越急；默认 1500，可加到 2500~4000')
    ap.add_argument('--lead', type=float, default=0.06,
                    help='提前量(秒)：按鱼的角速度预测前方角度，默认 0.06')
    ap.add_argument('--pointer-gain', type=float, default=1.5,
                    help='闭合跟球：每 1 个圆盘像素位移对应的相对鼠标增量（默认 1.5；'
                         '球跟不上/偏慢可加到 2.2~3.0，过冲抖动可减到 1.0~1.2）')
    ap.add_argument('--pointer-max-step', type=float, default=600.0,
                    help='单帧相对鼠标最大增量（像素），默认 600')
    ap.add_argument('--aim-radius', type=float, default=0.68,
                    help='鼠标目标点离圆盘中心的半径比例（在 0.25R 内圈与 0.84R 中圈之间；'
                         '越靠外转得越快，太靠外会失速，默认 0.68）')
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
    ap.add_argument('--no-auto-cast', action='store_true', help='只做提竿/控盘，不自动按 E 抛竿')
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
    mouse_driver = MouseDriver()
    mouse_driver.start()
    cap = WindowCapture(hwnd)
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
    frame_no = 0

    print('=' * 60)
    print(' Fallout 76 自动钓鱼  |  窗口句柄:', hwnd)
    cw, ch, sx, sy = get_client_geometry(hwnd)
    print(' 客户区: %dx%d @ (%d,%d)' % (cw, ch, sx, sy))
    if hk_start is not None:
        print(' %s = 钓鱼功能开/关    %s = 退出    %s = 保存截图' % (
            args.toggle_key.upper(), args.quit_key.upper(), args.shot_key.upper()))
    else:
        print(' 已自动启动（无需按快捷键）  %s = 退出    %s = 保存截图' % (
            args.quit_key.upper(), args.shot_key.upper()))
    print(' 逻辑: 未检测到 "E) 抛竿 / E) 开始卷线" 时完全待机(IDLE)，不碰鼠标；')
    print('       检测到钓鱼提示后才接管（抛竿 → 等浮漂下沉咬钩 → 小游戏跟球）。')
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
                frame = cap.capture()
            except Exception as ex:
                if armed:
                    print('截图失败（游戏最小化？）:', ex)
                time.sleep(0.5)
                continue

            if shot_manual:
                os.makedirs(debug_dir, exist_ok=True)
                fn = os.path.join(debug_dir, time.strftime('manual_%Y%m%d_%H%M%S.png'))
                cv2.imwrite(fn, frame)
                print('%s：截图已保存 %s' % (args.shot_key.upper(), fn))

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
                prompts = v.detect_prompts(frame, scales)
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
                if new_state == 'BOBBERING' or state == 'BOBBERING':
                    bobber.reset()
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
                    # Closed-loop pointer tracking: the game turns RELATIVE mouse
                    # deltas into pointer-ball movement inside the dial starting from
                    # the centre.  Detect where the ball actually is and send the
                    # vector delta straight to the fish icon (with a small angular
                    # lead), so big angle changes rotate immediately instead of
                    # crawling around the rim.
                    cx_, cy_, r_ = dial['cx'], dial['cy'], dial['r']
                    ta = math.radians(last_fish_angle + fish_ang_vel * args.lead)
                    tr = min(max(fish['radius'], 0.22 * r_), 0.86 * r_)
                    tx_ = cx_ + tr * math.cos(ta)
                    ty_ = cy_ + tr * math.sin(ta)
                    if ball is not None:
                        bx_, by_ = ball['x'], ball['y']
                        do_move = True
                    elif not ball_seen and not ball_init_sent:
                        # pointer starts at the dial centre (hidden under the pivot):
                        # send one decisive shove straight to the fish icon
                        bx_, by_ = cx_, cy_
                        do_move = True
                        ball_init_sent = True
                    else:
                        # ball not visible: usually it overlaps the fish icon (aligned)
                        do_move = False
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
                    print('[%.2f] 检测到浮漂下沉（咬钩）→ 按 E 提竿' % now)
                    if not args.dry_run:
                        tap_key('E')
            elif state == 'WAITING':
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
                can_cast = lure_learned or lure_attempts >= 3 or (now - last_state_change > 1.5)
                if args.no_auto_cast:
                    pass
                elif can_cast and now - last_cast >= args.cast_cooldown:
                    last_cast = now
                    print('[%.2f] 检测到抛竿提示 → 按 E 抛竿' % now)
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
                        ('locked count=%d miss=%s' % (binfo.get('count', 0), binfo.get('miss_frames', 0)))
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
        cap.close()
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
