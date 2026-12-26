"""Unicode-safe image/video IO helpers (Chinese folder names on Windows).

OpenCV's imread/imwrite/VideoWriter use narrow C paths on Windows and fail
when the project/artifact path contains non-ASCII characters (e.g. a Chinese
folder name).  These helpers use numpy/Python file IO together with imdecode/
imencode, and route non-ASCII video paths through an ASCII temporary file.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import uuid

import cv2
import numpy as np


def imread(path, flags=cv2.IMREAD_COLOR):
    """cv2.imread replacement that works with Chinese/Unicode paths."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, flags)
    except Exception:
        try:
            return cv2.imread(str(path), flags)
        except Exception:
            return None


def imwrite(path, img, params=None):
    """cv2.imwrite replacement that works with Chinese/Unicode paths."""
    p = str(path)
    try:
        ext = os.path.splitext(p)[1] or '.png'
        ok, buf = cv2.imencode(ext, img, params or [])
        if not ok:
            return False
        buf.tofile(p)
        return True
    except Exception:
        try:
            return bool(cv2.imwrite(p, img, params or []))
        except Exception:
            return False


def _ascii_video_temp():
    """Return an ASCII-only writable temp .mp4 path, or None."""
    candidates = [tempfile.gettempdir(),
                  os.environ.get('PUBLIC', ''),
                  os.path.join(os.environ.get('SystemDrive', 'C:') +
                               os.sep, 'Users', 'Public')]
    for d in candidates:
        if not d or not os.path.isdir(d):
            continue
        short = d
        if not short.isascii():
            try:
                import win32api
                short = win32api.GetShortPathName(d)
            except Exception:
                pass
        if short and short.isascii() and os.path.isdir(short):
            name = 'af_video_%d_%s.mp4' % (
                os.getpid(), uuid.uuid4().hex[:8])
            return os.path.join(short, name)
    return None


class SafeVideoWriter:
    """cv2.VideoWriter wrapper that supports Chinese target paths."""

    def __init__(self, path, fourcc, fps, frame_size):
        self.target = os.path.abspath(str(path))
        self._tmp = None
        actual = self.target
        if not self.target.isascii():
            tmp = _ascii_video_temp()
            if tmp:
                self._tmp = tmp
                actual = tmp
        self.writer = cv2.VideoWriter(actual, fourcc, fps, frame_size)

    def isOpened(self):
        return bool(self.writer is not None and self.writer.isOpened())

    def write(self, frame):
        if self.writer is not None:
            self.writer.write(frame)

    def release(self):
        try:
            if self.writer is not None:
                self.writer.release()
        except Exception:
            pass
        if self._tmp and os.path.isfile(self._tmp):
            try:
                d = os.path.dirname(self.target)
                if d:
                    os.makedirs(d, exist_ok=True)
                shutil.move(self._tmp, self.target)
            except Exception:
                try:
                    if os.path.exists(self._tmp):
                        os.remove(self._tmp)
                except Exception:
                    pass
        self._tmp = None
