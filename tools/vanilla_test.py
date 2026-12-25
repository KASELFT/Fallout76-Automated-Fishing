#!/usr/bin/env python3
"""Temporarily disable/enable the BetterFishing mod for vanilla-game testing.

Disabling renames BetterFishing*.ba2 -> *.ba2.disabled and removes those
entries from sResourceArchive2List in Fallout76Custom.ini (keeping other mods).
Enabling renames the files back and restores the archive-list entries.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import winreg
except Exception:
    winreg = None


def _console_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def _reg_value(root, subkey, name):
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(root, subkey) as k:
            val, _typ = winreg.QueryValueEx(k, name)
            return str(val)
    except Exception:
        return None


def find_game_dir(explicit=None):
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get('F76_DIR')
    if env and Path(env).is_dir():
        return Path(env)
    steam_dirs = []
    for root, key in ((winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam'),
                      (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam'),
                      (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Valve\Steam')):
        p = _reg_value(root, key, 'SteamPath') or _reg_value(root, key, 'InstallPath')
        if p:
            steam_dirs.append(Path(p))
    for base in (os.environ.get('ProgramFiles(x86)', ''),
                 os.environ.get('ProgramFiles', '')):
        if base:
            p = Path(base) / 'Steam'
            if p.is_dir():
                steam_dirs.append(p)
    libs = []
    for sd in list(steam_dirs):
        vdf = sd / 'steamapps' / 'libraryfolders.vdf'
        if vdf.is_file():
            try:
                text = vdf.read_text(encoding='utf-8', errors='ignore')
                for m in re.finditer(r'"path"\s+"([^"]+)"', text, re.I):
                    libs.append(Path(m.group(1).replace('\\\\', '\\')))
            except Exception:
                pass
    seen = set()
    for lib in list(steam_dirs) + libs:
        key = str(lib).lower()
        if key in seen:
            continue
        seen.add(key)
        for cand in (lib / 'steamapps' / 'common' / 'Fallout76',
                     lib / 'steamapps' / 'common' / 'Fallout 76'):
            if (cand / 'Data').is_dir():
                return cand
        if (lib / 'Data').is_dir():
            return lib
    try:
        entered = input('未自动找到 Fallout76 安装目录，请输入（包含 Data 文件夹的目录）: ').strip().strip('"')
    except EOFError:
        entered = ''
    if entered:
        return Path(entered).expanduser()
    return None


def default_ini():
    return Path(os.environ.get('USERPROFILE', str(Path.home()))) / 'Documents' / 'My Games' / 'Fallout 76' / 'Fallout76Custom.ini'


def _find_mod_files(data_dir):
    out = []
    if not data_dir or not data_dir.is_dir():
        return out
    for p in sorted(data_dir.iterdir()):
        low = p.name.lower()
        if low.startswith('betterfishing') and (low.endswith('.ba2') or low.endswith('.ba2.disabled')):
            out.append(p)
    return out


def _read_ini(path):
    raw = path.read_bytes()
    if raw.startswith(b'\xff\xfe'):
        return raw.decode('utf-16-le', 'replace'), 'utf-16-le'
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8-sig', 'replace'), 'utf-8-sig'
    try:
        return raw.decode('utf-8'), 'utf-8'
    except Exception:
        try:
            return raw.decode('mbcs'), 'mbcs'
        except Exception:
            return raw.decode('latin-1'), 'latin-1'


def _write_ini(path, text, enc):
    data = text.encode(enc, 'replace')
    path.write_bytes(data)


def _edit_ini(ini, disable):
    """Remove (disable=True) or add (disable=False) BetterFishing tokens."""
    if not ini.is_file():
        if disable:
            return False, 'INI 不存在（无需修改）'
        ini.parent.mkdir(parents=True, exist_ok=True)
        _write_ini(ini, '[Archive]\nsResourceArchive2List = BetterFishing.ba2\n', 'utf-8')
        return True, '已创建 INI 并写入 BetterFishing.ba2'
    text, enc = _read_ini(ini)
    if disable:
        try:
            bak = ini.with_name(ini.name + '.before_vanilla_test')
            if not bak.exists():
                shutil.copy2(ini, bak)
        except Exception:
            pass
    lines = text.splitlines()
    sec = None
    archive_idx = None
    list_idxs = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith('[') and s.endswith(']'):
            sec = s[1:-1].strip().lower()
            if sec == 'archive':
                archive_idx = i
            continue
        if sec == 'archive' and re.match(r'^sResourceArchive2List\s*=', s, re.I):
            list_idxs.append(i)
    token = 'betterfishing.ba2'
    if disable:
        changed = False
        for idx in list_idxs:
            ln = lines[idx]
            head, _, val = ln.partition('=')
            parts = [p.strip() for p in val.split(',')]
            keep = [p for p in parts if p and not p.lower().startswith('betterfishing')]
            newval = ', '.join(keep)
            newline = head + '= ' + newval if newval else head + '='
            if newline != ln:
                lines[idx] = newline
                changed = True
        if changed:
            _write_ini(ini, '\n'.join(lines) + ('\n' if text.endswith('\n') else ''), enc)
            return True, '已从 sResourceArchive2List 移除 BetterFishing 条目'
        return False, 'INI 中没有 BetterFishing 条目（无需修改）'
    # enable
    if list_idxs:
        idx = list_idxs[0]
        ln = lines[idx]
        head, _, val = ln.partition('=')
        parts = [p.strip() for p in val.split(',') if p.strip()]
        if any(p.lower() == token for p in parts):
            return False, 'INI 中已包含 BetterFishing.ba2'
        parts.append('BetterFishing.ba2')
        lines[idx] = head + '= ' + ', '.join(parts)
        _write_ini(ini, '\n'.join(lines) + ('\n' if text.endswith('\n') else ''), enc)
        return True, '已把 BetterFishing.ba2 追加到 sResourceArchive2List'
    if archive_idx is not None:
        lines.insert(archive_idx + 1, 'sResourceArchive2List = BetterFishing.ba2')
        _write_ini(ini, '\n'.join(lines) + ('\n' if text.endswith('\n') else ''), enc)
        return True, '已在 [Archive] 段添加 sResourceArchive2List = BetterFishing.ba2'
    lines.extend(['[Archive]', 'sResourceArchive2List = BetterFishing.ba2'])
    _write_ini(ini, '\n'.join(lines) + '\n', enc)
    return True, '已在 INI 末尾添加 [Archive] 和 BetterFishing.ba2'


def disable_mod(game_dir, ini):
    data = game_dir / 'Data'
    files = _find_mod_files(data)
    active = [p for p in files if p.name.lower().endswith('.ba2')]
    print('游戏目录:', game_dir)
    print('Data 目录:', data)
    if not active:
        print('没有发现启用的 BetterFishing*.ba2（可能已经禁用或未安装）')
    for p in active:
        dst = p.with_name(p.name + '.disabled')
        if dst.exists():
            dst = p.with_name(p.name + '.disabled.' + str(int(__import__('time').time())))
        p.rename(dst)
        print('已禁用文件: %s -> %s' % (p.name, dst.name))
    changed, msg = _edit_ini(ini, True)
    print('INI:', ini, '|', msg)
    return bool(active) or changed


def enable_mod(game_dir, ini):
    data = game_dir / 'Data'
    files = _find_mod_files(data)
    disabled = [p for p in files if p.name.lower().endswith('.disabled')]
    print('游戏目录:', game_dir)
    print('Data 目录:', data)
    if not disabled:
        print('没有发现被禁用的 BetterFishing*.ba2.disabled')
    for p in disabled:
        base = p.name
        while base.lower().endswith('.disabled'):
            base = base[:-len('.disabled')]
        dst = data / base
        if dst.exists():
            print('跳过，目标已存在:', dst.name)
            continue
        p.rename(dst)
        print('已恢复文件: %s -> %s' % (p.name, dst.name))
    changed, msg = _edit_ini(ini, False)
    print('INI:', ini, '|', msg)
    return bool(disabled) or changed


def show_status(game_dir, ini):
    data = game_dir / 'Data'
    files = _find_mod_files(data)
    active = [p.name for p in files if p.name.lower().endswith('.ba2')]
    disabled = [p.name for p in files if p.name.lower().endswith('.disabled')]
    print('游戏目录:', game_dir)
    print('Data 中 BetterFishing 文件:', active or '无启用')
    print('Data 中被禁用的文件:', disabled or '无')
    if ini.is_file():
        text, _ = _read_ini(ini)
        has = bool(re.search(r'sResourceArchive2List\s*=.*betterfishing', text, re.I))
        print('INI 中包含 BetterFishing:', '是' if has else '否')
    else:
        print('INI 不存在:', ini)
    state = '原版模式（已禁用）' if (not active and disabled) else ('模组模式（已启用）' if active else '未安装 BetterFishing')
    print('当前状态:', state)


def main():
    _console_utf8()
    args = sys.argv[1:]
    game_arg = None
    ini_arg = None
    action = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('--game-dir', '-g') and i + 1 < len(args):
            game_arg = args[i + 1]; i += 2; continue
        if a in ('--ini', '-i') and i + 1 < len(args):
            ini_arg = args[i + 1]; i += 2; continue
        if action is None and a.lower() in ('disable', 'enable', 'status', 'launch'):
            action = a.lower()
        i += 1
    if action is None:
        print('=== Fallout76 原版测试 / BetterFishing 模组开关 ===')
        print('  1. 禁用 BetterFishing 模组（重命名 .ba2 为 .ba2.disabled，并清理 INI）')
        print('  2. 恢复 BetterFishing 模组（改回 .ba2，并恢复 INI 条目）')
        print('  3. 查看当前状态')
        print('  4. 禁用模组并启动游戏（用于采集原版界面）')
        print('  5. 退出')
        try:
            c = input('请选择 [1/2/3/4/5]（回车=5）: ').strip() or '5'
        except EOFError:
            c = '5'
        action = {'1': 'disable', '2': 'enable', '3': 'status', '4': 'launch'}.get(c)
        if not action:
            return 0
    game_dir = find_game_dir(game_arg)
    if not game_dir or not (game_dir / 'Data').is_dir():
        print('未找到有效的 Fallout76 目录（需要存在 Data 子目录）。')
        if game_dir:
            print('当前路径:', game_dir)
        print('可设置环境变量 F76_DIR=<游戏目录>，或用 --game-dir 指定。')
        return 1
    ini = Path(ini_arg).expanduser() if ini_arg else default_ini()
    if action == 'disable':
        disable_mod(game_dir, ini)
        print('现在启动游戏即为原版无 BetterFishing 状态。')
    elif action == 'enable':
        enable_mod(game_dir, ini)
        print('BetterFishing 已恢复。')
    elif action == 'status':
        show_status(game_dir, ini)
    elif action == 'launch':
        disable_mod(game_dir, ini)
        exe = game_dir / 'Fallout76.exe'
        if not exe.is_file():
            print('未找到 Fallout76.exe:', exe)
            return 1
        print('正在启动游戏（原版无 BetterFishing 状态）:', exe)
        subprocess.Popen([str(exe)], cwd=str(game_dir))
    return 0


if __name__ == '__main__':
    sys.exit(main())
