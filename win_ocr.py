"""Windows built-in OCR helper (Windows.Media.Ocr via PowerShell WinRT).

No third-party OCR package is required.  The OCR engine is only invoked on the
caught-fish label crop (once per catch), in a background thread, so it never
blocks the fishing control loop.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, '_MEIPASS', BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR
PS_SCRIPT = os.path.join(RES_DIR, 'tools', 'win_ocr.ps1')


def clean_fish_name(text: str) -> str:
    """Normalize OCR output like '女 女 女 石 斑 蝾 螈' -> '石斑蝾螈'."""
    if not text:
        return ''
    toks = [t.strip() for t in re.split(r'\s+', text.strip()) if t.strip()]
    star_tokens = set('★☆*✩✪✦✧女男●○◆◇■□▲△▼▽')
    out = []
    for tok in toks:
        if all(ch in star_tokens for ch in tok):
            continue
        tok = tok.strip('★☆*✩✪✦✧女男●○◆◇■□▲△▼▽:：|')
        if not tok:
            continue
        if re.search(r'[\u4e00-\u9fffA-Za-z0-9]', tok):
            out.append(tok)
    name = ''.join(out).strip()
    # if a line combined other HUD words, prefer the first contiguous CJK run
    m = re.search(r'[\u4e00-\u9fffA-Za-z0-9·]+', name)
    name = m.group(0) if m else name
    # common OCR confusion for the actual game fish name (newt/salamander)
    for bad in ('蝶螈', '蝶蚣', '蝶蚣', '蝶蜿'):
        name = name.replace(bad, '蝾螈')
    return name


def windows_ocr(image_path: str, timeout: float = 8.0) -> str:
    """Run Windows.Media.Ocr on an image and return plain UTF-8 text."""
    if not os.path.isfile(image_path) or not os.path.isfile(PS_SCRIPT):
        return ''
    exe = shutil.which('powershell.exe') or shutil.which('powershell')
    if not exe:
        default_ps = r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
        if os.path.isfile(default_ps):
            exe = default_ps
    if not exe:
        return ''
    try:
        cp = subprocess.run(
            [exe, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
             PS_SCRIPT, '-Path', os.path.abspath(image_path)],
            capture_output=True, timeout=timeout)
        if cp.returncode != 0:
            return ''
        return cp.stdout.decode('utf-8', 'replace').strip()
    except Exception:
        return ''
