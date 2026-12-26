"""Win32 capture / input helpers for Fallout 76 (no dependency on game internals).

Tested against Fallout 76 windowed/borderless client on Windows 10/11.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
import numpy as np

# Portable/embedded Python: make pywin32's pywintypes DLLs discoverable even
# without running pywin32's post-install bootstrap.
try:
    _here = os.path.dirname(os.path.abspath(__file__))
    for _cand in (
            os.path.join(_here, 'python', 'Lib', 'site-packages', 'pywin32_system32'),
            os.path.join(sys.prefix, 'Lib', 'site-packages', 'pywin32_system32'),
            os.path.join(_here, 'pywin32_system32')):
        if os.path.isdir(_cand):
            os.add_dll_directory(_cand)
except Exception:
    pass

import win32con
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


_GAME_EXES = (
    'fallout76.exe',
    'project76_gamepass.exe',
    'project76.exe',
)
_GAME_CLASSES = ('fallout76', 'project76', 'project76gamepass')
_GAME_TITLES = (
    'fallout76', 'fallout76pc', '辐射76', '異塵餘生76',
    'project76', 'project76gamepass',
)


def _norm_win_title(t):
    t = (t or '').strip().lower()
    return ''.join(ch for ch in t if ch.isalnum())


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wt.DWORD),
        ('cntUsage', wt.DWORD),
        ('th32ProcessID', wt.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', wt.DWORD),
        ('cntThreads', wt.DWORD),
        ('th32ParentProcessID', wt.DWORD),
        ('pcPriClassBase', wt.LONG),
        ('dwFlags', wt.DWORD),
        ('szExeFile', wt.WCHAR * 260),
    ]


def _process_exe_map():
    """PID -> exe basename from a Toolhelp snapshot (no process open needed)."""
    out = {}
    try:
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        TH32CS_SNAPPROCESS = 0x2
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (0, -1, wt.HANDLE(-1).value):
            return out
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                out[int(pe.th32ProcessID)] = (pe.szExeFile or '').lower()
                ok = k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        pass
    return out


def _process_exe_basename(pid):
    """Best-effort exe basename for a PID (works for protected Game Pass procs)."""
    exe = ''
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    except Exception:
        handle = None
    if handle is not None:
        try:
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            fn = getattr(k32, 'QueryFullProcessImageNameW', None)
            if fn is not None:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(len(buf))
                fn.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
                fn.restype = wt.BOOL
                if fn(int(handle), 0, buf, ctypes.byref(size)):
                    exe = buf.value
        except Exception:
            pass
        if not exe:
            try:
                exe = win32process.GetModuleFileNameEx(handle, 0)
            except Exception:
                exe = ''
        try:
            win32api.CloseHandle(handle)
        except Exception:
            pass
    return os.path.basename(exe or '').lower()


def _window_info(h, exe_map=None):
    cls = win32gui.GetClassName(h)
    title = win32gui.GetWindowText(h)
    _, pid = win32process.GetWindowThreadProcessId(h)
    exe = (exe_map or {}).get(pid, '')
    if not exe:
        exe = _process_exe_basename(pid)
    l, t, r, b = win32gui.GetClientRect(h)
    has_area = (r - l) > 100 and (b - t) > 100
    return cls, title, pid, exe, has_area


def list_game_window_candidates(limit=15):
    """Visible top-level windows for troubleshooting 'game not found'."""
    out = []
    exe_map = _process_exe_map()
    def cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            cls, title, pid, exe, has_area = _window_info(h, exe_map)
            l, t, r, b = win32gui.GetClientRect(h)
            area = max(0, r - l) * max(0, b - t)
            out.append((area, h, cls, title, pid, exe, has_area))
        except Exception:
            pass
        return True
    win32gui.EnumWindows(cb, None)
    out.sort(reverse=True)
    return out[:limit]


def find_game_window(title_substr: str = 'Fallout76'):
    """Find the visible top-level Fallout 76 game window. Returns hwnd or 0.

    Supports Steam/Xbox app (Fallout76.exe) and Microsoft Store / Game Pass
    (Project76_GamePass.exe).  Also accepts "Fallout 76" (with a space) and
    localized titles, plus the ApplicationFrameWindow UWP fallback.
    """
    class_hits = []
    title_hits = []
    exe_hits = []
    uwp_hits = []
    want = _norm_win_title(title_substr or 'Fallout76')
    titles = set(_GAME_TITLES) | {want}
    exe_map = _process_exe_map()

    def cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            cls, title, pid, exe, has_area = _window_info(h, exe_map)
            cl = cls.lower()
            nt = _norm_win_title(title)
            # IMPORTANT: keep zero-area fullscreen windows (alt-tabbed out).
            if cl in _GAME_CLASSES:
                class_hits.append((0 if has_area else 1, h))
                return True
            if nt in titles or (nt == 'fallout76' and 'autofish' not in nt):
                title_hits.append((0 if has_area else 1, h))
                return True
            if exe in _GAME_EXES:
                exe_hits.append((0 if has_area else 1, h))
                return True
            # UWP wrapper: ApplicationFrameWindow whose child is the game's
            # CoreWindow.  Only used as a last-resort fallback.
            if cl == 'applicationframewindow' and nt in titles:
                uwp_hits.append((0 if has_area else 1, h))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    for group in (class_hits, title_hits, exe_hits, uwp_hits):
        if group:
            group.sort(key=lambda x: x[0])
            return group[0][1]
    return 0


def get_client_geometry(hwnd):
    """Return (client_w, client_h, client_x_screen, client_y_screen)."""
    l, t, r, b = win32gui.GetClientRect(hwnd)
    sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
    return r - l, b - t, sx, sy


def is_foreground(hwnd) -> bool:
    return win32gui.GetForegroundWindow() == hwnd


def is_fullscreen(hwnd) -> bool:
    """True when the client area covers its monitor (borderless/fullscreen)."""
    try:
        cw, ch, cx, cy = get_client_geometry(hwnd)
        mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(mon)
        ml, mt, mr, mb = info['Monitor']
        return (cw >= (mr - ml) - 2 and ch >= (mb - mt) - 2 and
                abs(cx - ml) <= 2 and abs(cy - mt) <= 2)
    except Exception:
        try:
            cw, ch, cx, cy = get_client_geometry(hwnd)
            sw = user32.GetSystemMetrics(0); sh = user32.GetSystemMetrics(1)
            return cw >= sw - 2 and ch >= sh - 2
        except Exception:
            return False


class WindowCapture:
    """Captures the game client area.

    Auto mode:
      * windowed / borderless fullscreen: desktop GDI BitBlt of the client rect
        (fast, no flicker, no PrintWindow black-frame glitches);
      * exclusive fullscreen (or any time the desktop BitBlt returns a black /
        uniform frame): fall back to PrintWindow(PW_RENDERFULLCONTENT), and crop
        the dial region from that frame for the minigame fast path.
    """

    def __init__(self, hwnd, mode='auto'):
        self.hwnd = hwnd
        self.mode = str(mode or 'auto').lower()
        self._cache = None
        self._pw_cache = None
        self._screen_fail = 0
        self._using_pw = False
        self._warned = False
        self._last_screen_try = 0.0
        self._screen_ok_time = 0.0

    def capture(self):
        return self.capture_region(0, 0, None, None)

    @staticmethod
    def _frame_valid(img):
        if img is None or getattr(img, 'size', 0) == 0:
            return False
        try:
            s = img[::8, ::8]
            mean = float(s.mean())
            mx = int(s.max())
            if mean < 0.8 and mx < 6:
                return False
            if float(s.std()) < 0.12 and mean < 4.0:
                return False
            return True
        except Exception:
            return False

    def _capture_screen_region(self, cw, ch, cx_screen, cy_screen,
                               rx, ry, rw, rh):
        key = (rw, rh)
        if self._cache is None or self._cache[0] != key:
            if self._cache is not None:
                _, screen_hdc, screen_dc, mem_dc, bmp = self._cache
                try:
                    mem_dc.DeleteDC(); screen_dc.DeleteDC()
                    win32gui.DeleteObject(bmp.GetHandle())
                    win32gui.ReleaseDC(0, screen_hdc)
                except Exception:
                    pass
                self._cache = None
            screen_hdc = win32gui.GetDC(0)
            screen_dc = win32ui.CreateDCFromHandle(screen_hdc)
            mem_dc = screen_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(screen_dc, rw, rh)
            mem_dc.SelectObject(bmp)
            self._cache = (key, screen_hdc, screen_dc, mem_dc, bmp)
        _, screen_hdc, screen_dc, mem_dc, bmp = self._cache
        mem_dc.BitBlt((0, 0), (rw, rh), screen_dc,
                      (cx_screen + rx, cy_screen + ry), win32con.SRCCOPY)
        bits = bmp.GetBitmapBits(True)
        img = np.frombuffer(bits, dtype=np.uint8).reshape(rh, rw, 4)
        return img[:, :, :3].copy()  # BGR

    def _capture_printwindow_full(self, cw, ch):
        key = (cw, ch)
        if self._pw_cache is None or self._pw_cache[0] != key:
            if self._pw_cache is not None:
                _, screen_hdc, screen_dc, mem_dc, bmp = self._pw_cache
                try:
                    mem_dc.DeleteDC(); screen_dc.DeleteDC()
                    win32gui.DeleteObject(bmp.GetHandle())
                    win32gui.ReleaseDC(0, screen_hdc)
                except Exception:
                    pass
                self._pw_cache = None
            screen_hdc = win32gui.GetDC(0)
            screen_dc = win32ui.CreateDCFromHandle(screen_hdc)
            mem_dc = screen_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(screen_dc, cw, ch)
            mem_dc.SelectObject(bmp)
            self._pw_cache = (key, screen_hdc, screen_dc, mem_dc, bmp)
        _, screen_hdc, screen_dc, mem_dc, bmp = self._pw_cache
        try:
            ok = user32.PrintWindow(ctypes.c_void_p(self.hwnd),
                                    ctypes.c_void_p(mem_dc.GetSafeHdc()),
                                    PW_RENDERFULLCONTENT)
        except Exception:
            ok = 0
        if not ok:
            return None
        bits = bmp.GetBitmapBits(True)
        img = np.frombuffer(bits, dtype=np.uint8).reshape(ch, cw, 4)
        return img[:, :, :3].copy()

    def capture_region(self, rx, ry, rw, rh):
        """Capture a client-area sub-rectangle (fast path for the dial)."""
        hwnd = self.hwnd
        cw, ch, cx_screen, cy_screen = get_client_geometry(hwnd)
        if cw <= 0 or ch <= 0:
            raise RuntimeError('game window has no client area (minimized?)')
        if rw is None or rh is None:
            rx, ry, rw, rh = 0, 0, cw, ch
        rx = max(0, min(cw - 1, int(rx)))
        ry = max(0, min(ch - 1, int(ry)))
        rw = max(1, min(cw - rx, int(rw)))
        rh = max(1, min(ch - ry, int(rh)))

        img = None
        now_t = time.time()
        try_screen = (self.mode == 'screen' or
                      (self.mode == 'auto' and
                       (not self._using_pw or now_t - self._last_screen_try > 1.5)))
        if try_screen:
            self._last_screen_try = now_t
            img_s = self._capture_screen_region(
                cw, ch, cx_screen, cy_screen, rx, ry, rw, rh)
            if self._frame_valid(img_s):
                img = img_s
                self._screen_fail = 0
                self._screen_ok_time = now_t
                if self._using_pw:
                    self._using_pw = False
                    print('[捕获] 桌面抓屏已恢复')
            else:
                self._screen_fail += 1
                if self.mode == 'screen':
                    img = img_s

        need_pw = (img is None and self.mode in ('auto', 'printwindow'))
        if need_pw:
            # Desktop BitBlt is black in exclusive fullscreen; try PrintWindow.
            # Use hysteresis: never fall back on a few transient dark frames
            # (e.g. cast fade/loading) if screen capture worked recently.
            recent_ok = (self._screen_ok_time > 0.0 and
                         now_t - self._screen_ok_time < 3.0)
            need_count = 8 if self._screen_ok_time > 0.0 else 3
            do_pw = (self.mode == 'printwindow' or self._using_pw or
                     (not recent_ok and self._screen_fail >= need_count))
            if do_pw:
                full = self._capture_printwindow_full(cw, ch)
                if self._frame_valid(full):
                    img = full[ry:ry + rh, rx:rx + rw].copy()
                    if not self._using_pw:
                        self._using_pw = True
                        self._screen_fail = 0
                        print('[捕获] 全屏画面抓屏受限：已启用窗口内容抓取 (PrintWindow)')
                elif self.mode == 'printwindow':
                    raise RuntimeError('PrintWindow 抓取为黑帧（游戏可能为独占全屏）')
        if img is None:
            if self.mode == 'auto' and self._screen_fail >= 30 and not self._warned:
                self._warned = True
                print('[捕获] 画面持续为黑帧：若游戏为“独占全屏”，请改为“无边框全屏”，'
                      '或使用 --capture-mode printwindow 重试')
            # return the screen frame (even black) so the main loop can keep waiting
            if self.mode in ('auto', 'screen'):
                return self._capture_screen_region(
                    cw, ch, cx_screen, cy_screen, rx, ry, rw, rh)
            raise RuntimeError('无法抓取游戏画面')
        return img

    def close(self):
        if self._cache:
            _, screen_hdc, screen_dc, mem_dc, bmp = self._cache
            try:
                mem_dc.DeleteDC(); screen_dc.DeleteDC()
                win32gui.DeleteObject(bmp.GetHandle())
                win32gui.ReleaseDC(0, screen_hdc)
            except Exception:
                pass
            self._cache = None
        if self._pw_cache:
            _, screen_hdc, screen_dc, mem_dc, bmp = self._pw_cache
            try:
                mem_dc.DeleteDC(); screen_dc.DeleteDC()
                win32gui.DeleteObject(bmp.GetHandle())
                win32gui.ReleaseDC(0, screen_hdc)
            except Exception:
                pass
            self._pw_cache = None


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
    position; sending relative movement in legacy pointer helpers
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
