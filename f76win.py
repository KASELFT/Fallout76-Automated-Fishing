"""Win32 capture / input helpers for Fallout 76 (no dependency on game internals).

Tested against Fallout 76 windowed/borderless client on Windows 10/11.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
import numpy as np
import win32gui
import win32ui
import win32process
import win32api

# ---------- DPI awareness ----------
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor v2
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.WinDLL('user32', use_last_error=True)
SendInput = user32.SendInput

# ---------- constants ----------
PW_RENDERFULLCONTENT = 2
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
VK_F8, VK_F9, VK_F10 = 0x77, 0x78, 0x79

SCAN = {
    'E': 0x12, 'A': 0x1E, 'D': 0x20, 'TAB': 0x0F, 'SPACE': 0x39,
    'X': 0x2D, 'V': 0x2F, 'W': 0x11, 'S': 0x1F, 'R': 0x13, 'H': 0x23,
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wt.LONG), ('dy', wt.LONG), ('mouseData', wt.DWORD),
                ('dwFlags', wt.DWORD), ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wt.WORD), ('wScan', wt.WORD), ('dwFlags', wt.DWORD),
                ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', wt.DWORD), ('wParamL', wt.WORD), ('wParamH', wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wt.DWORD), ('u', _INPUTUNION)]


def find_game_window(title_substr: str = 'Fallout76'):
    """Find the visible top-level Fallout 76 game window. Returns hwnd or 0.

    IMPORTANT: do NOT match by title substring — a File Explorer folder named
    "Fallout76AutoFish" also contains the substring "Fallout76" and would be
    picked instead of the game (causing "not foreground" forever).  The game's
    window class and exact title are both "Fallout76"; process image name
    Fallout76.exe is the final fallback.
    """
    class_hits = []
    title_hits = []
    exe_hits = []

    def cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            cls = win32gui.GetClassName(h)
            title = win32gui.GetWindowText(h)
            l, t, r, b = win32gui.GetClientRect(h)
            if r - l <= 0 or b - t <= 0:
                return True
            if cls.lower() == 'fallout76':
                class_hits.append(h)
                return True
            if title == title_substr and (r - l) > 100 and (b - t) > 100:
                title_hits.append(h)
                return True
            _, pid = win32process.GetWindowThreadProcessId(h)
            handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            try:
                exe = win32process.GetModuleFileNameEx(handle, 0).lower()
            finally:
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
            if exe.endswith('\\fallout76.exe'):
                exe_hits.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    for group in (class_hits, title_hits, exe_hits):
        if group:
            return group[0]
    return 0


def get_client_geometry(hwnd):
    """Return (client_w, client_h, client_x_screen, client_y_screen)."""
    l, t, r, b = win32gui.GetClientRect(hwnd)
    sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
    return r - l, b - t, sx, sy


def is_foreground(hwnd) -> bool:
    return win32gui.GetForegroundWindow() == hwnd


class WindowCapture:
    """Captures the client area of a window using PrintWindow (works even when occluded)."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self._cache = None

    def capture(self):
        hwnd = self.hwnd
        cw, ch, _, _ = get_client_geometry(hwnd)
        wl, wt_, wr, wb = win32gui.GetWindowRect(hwnd)
        ww, wh = wr - wl, wb - wt_
        if cw <= 0 or ch <= 0:
            raise RuntimeError('game window has no client area (minimized?)')
        # offsets of client area inside the window bitmap
        cx_screen, cy_screen = win32gui.ClientToScreen(hwnd, (0, 0))
        off_x, off_y = cx_screen - wl, cy_screen - wt_
        # reuse bitmap DCs when size unchanged
        key = (ww, wh)
        if self._cache is None or self._cache[0] != key:
            win_dc = win32gui.GetWindowDC(hwnd)
            src_dc = win32ui.CreateDCFromHandle(win_dc)
            mem_dc = src_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(src_dc, ww, wh)
            mem_dc.SelectObject(bmp)
            self._cache = (key, win_dc, src_dc, mem_dc, bmp)
        _, win_dc, src_dc, mem_dc, bmp = self._cache
        ok = ctypes.windll.user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), PW_RENDERFULLCONTENT)
        if not ok:
            ctypes.windll.user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), 0)
        bits = bmp.GetBitmapBits(True)
        img = np.frombuffer(bits, dtype=np.uint8).reshape(wh, ww, 4)
        frame = img[off_y:off_y + ch, off_x:off_x + cw, :3].copy()  # BGR
        return frame

    def close(self):
        if self._cache:
            _, win_dc, src_dc, mem_dc, bmp = self._cache
            try:
                mem_dc.DeleteDC(); src_dc.DeleteDC()
                win32gui.DeleteObject(bmp.GetHandle())
                win32gui.ReleaseDC(self.hwnd, win_dc)
            except Exception:
                pass
            self._cache = None


def _send_input(inp: INPUT):
    n = SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if n != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def key_down(key: str):
    scan = SCAN[key.upper()]
    inp = INPUT(type=1)
    inp.u.ki = KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE, 0, 0)
    _send_input(inp)


def key_up(key: str):
    scan = SCAN[key.upper()]
    inp = INPUT(type=1)
    inp.u.ki = KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0)
    _send_input(inp)


def tap_key(key: str, hold_s: float = 0.05):
    key_down(key)
    time.sleep(hold_s)
    key_up(key)


def move_mouse_abs(x: int, y: int):
    """Move cursor to absolute desktop pixel coordinate."""
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    nx = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
    nx = max(0, min(65535, nx)); ny = max(0, min(65535, ny))
    inp = INPUT(type=0)
    inp.u.mi = MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, 0, 0)
    _send_input(inp)


def move_mouse_rel(dx: int, dy: int):
    """Send a relative mouse move (raw-input friendly; drives the fishing ball)."""
    inp = INPUT(type=0)
    inp.u.mi = MOUSEINPUT(int(dx), int(dy), 0, MOUSEEVENTF_MOVE, 0, 0)
    _send_input(inp)


def move_mouse_to(x: int, y: int, _max_step: int = 400):
    """Move cursor to (x,y) using relative steps, then correct with absolute.

    Some game UIs read raw mouse deltas (relative) rather than absolute cursor
    position; sending relative movement makes the fishing-mod "ball" (Dot_mc)
    appear and follow the cursor angle, while the absolute correction guarantees
    the OS cursor ends exactly on target.
    """
    x = int(round(x)); y = int(round(y))
    cx, cy = get_cursor_pos()
    dx, dy = x - cx, y - cy
    if dx == 0 and dy == 0:
        return
    steps = max(1, int(max(abs(dx), abs(dy)) // _max_step) + 1)
    for i in range(steps):
        move_mouse_rel(int(round(dx / steps)), int(round(dy / steps)))
    # exact final position (also generates WM_MOUSEMOVE for cursor-based UIs)
    cx2, cy2 = get_cursor_pos()
    if abs(cx2 - x) > 1 or abs(cy2 - y) > 1:
        move_mouse_abs(x, y)


def get_cursor_pos():
    return win32api.GetCursorPos()


def set_cursor_pos(x: int, y: int):
    """Warp OS cursor (no raw mouse delta) — used to recentre between relative moves."""
    try:
        win32api.SetCursorPos((int(x), int(y)))
    except Exception:
        pass


def key_pressed(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)
