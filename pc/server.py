# -*- coding: utf-8 -*-
"""手机遥控电脑：一个极简 HTTP 服务 + 网页界面。
动作在 ACTIONS 里定义，想加/改直接动那张表。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32

VK = {
    "playpause": 0xB3,
    "next": 0xB0,
    "prev": 0xB1,
    "stop": 0xB2,
    "mute": 0xAD,
    "volup": 0xAF,
    "voldown": 0xAE,
}


def tap_vk(vk, hold=0.03):
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(hold)
    user32.keybd_event(vk, 0, 2, 0)


VK_EXTRA = {
    "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "enter": 0x0D, "return": 0x0D, "backspace": 0x08,
    "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28,
    "printscreen": 0x2C, "capslock": 0x14,
}
for _fi in range(1, 13):
    VK_EXTRA["f%d" % _fi] = 0x6F + _fi


# ---------------- 模拟按键：走 SendInput ----------------
# keybd_event 对 Win 组合键不可靠（系统会忽略），SendInput 才稳。
_ULONG_PTR = (ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8
              else ctypes.c_ulong)


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.wintypes.WORD),
        ("wScan", ctypes.wintypes.WORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.wintypes.LONG),
        ("dy", ctypes.wintypes.LONG),
        ("mouseData", ctypes.wintypes.DWORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.wintypes.DWORD),
        ("wParamL", ctypes.wintypes.WORD),
        ("wParamH", ctypes.wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.wintypes.DWORD), ("u", _INPUT_UNION)]


KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002


def _send_key(vk, up=False, extended=False):
    inp = _INPUT()
    inp.type = 1  # INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = 0
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if up:
        flags |= KEYEVENTF_KEYUP
    inp.u.ki.dwFlags = flags
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def hotkey(keys):
    """keys: ['ctrl','alt','z'] 这样的列表
    用 SendInput 发送；Win 键不是扩展键，不能带 EXTENDEDKEY。"""
    mods = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
    codes = []
    for k in keys:
        k = k.lower()
        if k in mods:
            codes.append(mods[k])
        elif k in VK_EXTRA:
            codes.append(VK_EXTRA[k])
        elif len(k) == 1:
            codes.append(ord(k.upper()))
        else:
            raise ValueError("不认识的键：" + k)
    for c in codes:
        _send_key(c, False)
    time.sleep(0.05)
    for c in reversed(codes):
        _send_key(c, True)


# ---------------- 按钮表 ----------------
# kind: media / hotkey / run
ACTIONS = {
    "play":   {"label": "播放/暂停", "kind": "media", "vk": "playpause", "icon": "play"},
    "next":   {"label": "下一首",   "kind": "media", "vk": "next", "icon": "next"},
    "prev":   {"label": "上一首",   "kind": "media", "vk": "prev", "icon": "prev"},
    "mute":   {"label": "静音",     "kind": "media", "vk": "mute", "icon": "mute_on"},
    "volup":  {"label": "音量 +",   "kind": "media", "vk": "volup"},
    "voldown": {"label": "音量 −",  "kind": "media", "vk": "voldown"},
    "lock":   {"label": "锁屏",     "kind": "run", "cmd": "rundll32.exe user32.dll,LockWorkStation"},
}

PORT = int(os.environ.get("PORT", "8760"))
_FROZEN = getattr(sys, "frozen", False)
_APP_DIR = os.path.dirname(sys.executable) if _FROZEN else os.path.dirname(os.path.abspath(__file__))
_RES_DIR = getattr(sys, "_MEIPASS", _APP_DIR)
ICON_DIR = os.path.join(_RES_DIR, "icons")
WALL_DIR = os.path.join(_RES_DIR, "wallpapers")

# ---- 读系统媒体播放状态（Windows SMTC）----
# 一个常驻的 PowerShell 每 0.5 秒把播放状态写进文件，Python 这边只读文件。
# 这样不用每 0.5 秒起一个新进程，开销小得多。
BASE_DIR = _APP_DIR
MEDIA_FILE = os.path.join(BASE_DIR, "media-state.txt")
CMD_FILE = os.path.join(BASE_DIR, "media-cmd.txt")
RESULT_FILE = os.path.join(BASE_DIR, "media-cmd-result.txt")

# ---------------- 自定义快捷键 ----------------
# 存在 exe/脚本同目录的 shortcuts.json 里。谁用谁配，换台电脑就是另一份。
SHORTCUT_FILE = os.path.join(BASE_DIR, "shortcuts.json")
DEFAULT_SHORTCUTS = [
    {"name": "复制", "key": "ctrl+c"},
    {"name": "粘贴", "key": "ctrl+v"},
    {"name": "剪切", "key": "ctrl+x"},
    {"name": "撤销", "key": "ctrl+z"},
    {"name": "重做", "key": "ctrl+y"},
    {"name": "全选", "key": "ctrl+a"},
    {"name": "保存", "key": "ctrl+s"},
    {"name": "截图", "key": "win+shift+s"},
    {"name": "切窗口", "key": "alt+tab"},
    {"name": "关窗口", "key": "alt+f4"},
    {"name": "刷新", "key": "f5"},
    {"name": "搜索", "key": "ctrl+f"},
    {"name": "新建", "key": "ctrl+n"},
    {"name": "打开", "key": "ctrl+o"},
    {"name": "打印", "key": "ctrl+p"},
    {"name": "退格", "key": "backspace"},
    {"name": "删除", "key": "delete"},
    {"name": "回车", "key": "enter"},
    {"name": "上翻页", "key": "pageup"},
    {"name": "下翻页", "key": "pagedown"},
]
MAX_SHORTCUTS = 32


def load_shortcuts():
    """读 shortcuts.json。文件存在且是数组就照用（空数组就是空的），
    只有文件不存在或者坏了才回落到默认表。"""
    try:
        with open(SHORTCUT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            out = []
            for it in data:
                if isinstance(it, dict) and it.get("key"):
                    out.append({
                        "name": str(it.get("name") or "快捷键")[:12],
                        "key": str(it["key"]).strip().lower(),
                    })
            return out
    except Exception:
        pass
    return [dict(x) for x in DEFAULT_SHORTCUTS]


def save_shortcuts(items):
    tmp = SHORTCUT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SHORTCUT_FILE)


def run_shortcut(key):
    """'ctrl+shift+s' -> 按顺序按压、反序松开。"""
    parts = [p.strip().lower() for p in str(key).split("+") if p.strip()]
    if not parts:
        raise ValueError("快捷键为空")
    if len(parts) > 4:
        raise ValueError("组合键太多")
    hotkey(parts)


API_LOG = os.path.join(BASE_DIR, "api.log")


# ---------------- 系统音量：直接调 Core Audio（毫秒级） ----------------
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _mk_guid(s):
    u = __import__("uuid").UUID(s)
    g = _GUID()
    g.Data1 = u.time_low
    g.Data2 = u.time_mid
    g.Data3 = u.time_hi_version
    b = u.bytes
    for i in range(8):
        g.Data4[i] = b[8 + i]
    return g


_CLSID_MMDE = _mk_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_MMDE = _mk_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_AEV = _mk_guid("5CDF2C82-841E-4546-9722-0CF74078229A")


def _com_vt(ptr, index, restype, argtypes):
    tbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(tbl[index])


def _audio_vol():
    """拿默认输出设备的 IAudioEndpointVolume，失败返回 None。"""
    ole32 = ctypes.oledll.ole32
    try:
        ole32.CoInitialize(None)
    except Exception:
        pass
    p = ctypes.c_void_p()
    if ole32.CoCreateInstance(ctypes.byref(_CLSID_MMDE), None, 1,
                              ctypes.byref(_IID_MMDE), ctypes.byref(p)) != 0 or not p:
        return None
    dev = ctypes.c_void_p()
    try:
        _com_vt(p, 1, ctypes.c_long,
                [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)])(p, 0, 1, ctypes.byref(dev))
    except Exception:
        return None
    if not dev:
        return None
    v = ctypes.c_void_p()
    try:
        _com_vt(dev, 0, ctypes.c_long,
                [ctypes.POINTER(_GUID), ctypes.c_ulong, ctypes.c_void_p,
                 ctypes.POINTER(ctypes.c_void_p)])(
            dev, ctypes.byref(_IID_AEV), 1, None, ctypes.byref(v))
    except Exception:
        return None
    return v if v else None


_VOL_PROC = None
_VOL_LOCK = threading.Lock()


def _vol_proc():
    """常驻的 PowerShell，C# 只编译一次，之后每次问答几毫秒。"""
    global _VOL_PROC
    if _VOL_PROC is not None and _VOL_PROC.poll() is None:
        return _VOL_PROC
    script = os.path.join(_RES_DIR, "vol.ps1")
    if not os.path.isfile(script):
        return None
    try:
        _VOL_PROC = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1,
            creationflags=0x08000000)
    except Exception:
        _VOL_PROC = None
    return _VOL_PROC


def _vol_cmd(cmd):
    p = _vol_proc()
    if not p:
        return -1
    try:
        p.stdin.write(cmd + "\n")
        p.stdin.flush()
        line = p.stdout.readline().strip()
        return int(line) if line else -1
    except Exception:
        return -1


def vol_get():
    with _VOL_LOCK:
        return _vol_cmd("get")


def vol_set(pct):
    pct = max(0, min(100, int(pct)))
    with _VOL_LOCK:
        return _vol_cmd("set %d" % pct)


def _vol_ps(pct=None):
    """退路：读/设走 PowerShell（一次约 0.35 秒）。"""
    script = os.path.join(_RES_DIR, "vol.ps1")
    if not os.path.isfile(script):
        return -1
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]
    if pct is not None:
        cmd += ["-Set", str(int(pct))]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                           creationflags=0x08000000)
        txt = (r.stdout or "").strip()
        return int(txt) if txt else -1
    except Exception:
        return -1


# ---------------- 键盘录制（全局低级钩子） ----------------
# 只是在"学习快捷键"那一下开，学完就卸掉，不常驻。
class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", ctypes.wintypes.DWORD),
        ("scanCode", ctypes.wintypes.DWORD),
        ("flags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_int, ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM)
try:
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
except Exception:
    pass


def _vk_to_name():
    m = {}
    for n, v in VK_EXTRA.items():
        m.setdefault(v, n)
    m.update({0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
              0x12: "alt", 0xA4: "alt", 0xA5: "alt",
              0x10: "shift", 0xA0: "shift", 0xA1: "shift",
              0x5B: "win", 0x5C: "win"})
    for c in range(ord("A"), ord("Z") + 1):
        m[c] = chr(c).lower()
    for d in range(10):
        m[0x30 + d] = str(d)
    return m


VK_TO_NAME = _vk_to_name()

REC = {"on": False, "keys": [], "hookOk": False, "last": 0.0, "auto": False}
REC_REST = 1.5  # 停手多久算录完
_rec_proc_ref = None
MOD_ORDER = ["ctrl", "alt", "shift", "win"]


def _rec_proc(nCode, wParam, lParam):
    try:
        if nCode == 0 and REC["on"] and wParam in (0x0100, 0x0104):
            kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
            name = VK_TO_NAME.get(kb.vkCode)
            if name and name not in REC["keys"]:
                REC["keys"].append(name)
                REC["last"] = time.time()
    except Exception:
        pass
    try:
        return user32.CallNextHookEx(0, nCode, wParam, lParam)
    except Exception:
        return 0


def _rec_loop():
    global _rec_proc_ref
    _rec_proc_ref = _HOOKPROC(_rec_proc)
    hk = user32.SetWindowsHookExW(13, _rec_proc_ref, 0, 0)
    REC["hookOk"] = bool(hk)
    msg = ctypes.wintypes.MSG()
    while REC["on"]:
        got = False
        while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
            got = True
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if not got:
            time.sleep(0.008)
        # 停手一会儿就当录完了，手机上不用再点停止
        if REC["keys"] and (time.time() - REC["last"]) > REC_REST:
            REC["auto"] = True
            REC["on"] = False
            break
    if hk:
        user32.UnhookWindowsHookEx(hk)
        REC["hookOk"] = False


def rec_start():
    if REC["on"]:
        return True
    REC["keys"] = []
    REC["hookOk"] = False
    REC["auto"] = False
    REC["last"] = time.time()
    REC["on"] = True
    threading.Thread(target=_rec_loop, daemon=True).start()
    time.sleep(0.15)
    return REC["hookOk"]


def rec_stop():
    REC["on"] = False
    time.sleep(0.15)
    seen = list(REC["keys"])
    head = [m for m in MOD_ORDER if m in seen]
    tail = [k for k in seen if k not in MOD_ORDER]
    keys = head + tail
    REC["keys"] = []
    return keys



def api_log(msg):
    try:
        with open(API_LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


LOOP_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, $type) {
  $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
  $t.Wait(3000) | Out-Null
  if ($t.IsCompleted) { return $t.Result } else { return $null }
}
$mgrType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$mgr = $null
while ($mgr -eq $null) {
  $mgr = Await ($mgrType::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
  if ($mgr -eq $null) { Start-Sleep -Milliseconds 500 }
}

# 系统静音状态
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int RegisterControlChangeNotify(IntPtr pNotify);
  int UnregisterControlChangeNotify(IntPtr pNotify);
  int GetChannelCount(out uint pnChannelCount);
  int SetMasterVolumeLevel(float fLevelDB, Guid pguidEventContext);
  int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext);
  int GetMasterVolumeLevel(out float pfLevelDB);
  int GetMasterVolumeLevelScalar(out float pfLevel);
  int SetChannelVolumeLevel(uint nChannel, float fLevelDB, Guid pguidEventContext);
  int SetChannelVolumeLevelScalar(uint nChannel, float fLevel, Guid pguidEventContext);
  int GetChannelVolumeLevel(uint nChannel, out float pfLevelDB);
  int GetChannelVolumeLevelScalar(uint nChannel, out float pfLevel);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid pguidEventContext);
  int GetMute([MarshalAs(UnmanagedType.Bool)] out bool pbMute);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
  int Activate(ref Guid id, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object interfacePointer);
}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
  int EnumAudioEndpoints(int dataFlow, int stateMask, IntPtr ppDevices);
  int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
}
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class MMDeviceEnumeratorComObject { }
public class Audio {
  static IAudioEndpointVolume Vol() {
    var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
    IMMDevice dev = null;
    enumerator.GetDefaultAudioEndpoint(0, 1, out dev);
    IAudioEndpointVolume vol = null;
    var iid = typeof(IAudioEndpointVolume).GUID;
    object o = null;
    dev.Activate(ref iid, 23, IntPtr.Zero, out o);
    vol = (IAudioEndpointVolume)o;
    return vol;
  }
  public static bool GetMute() { bool m; Vol().GetMute(out m); return m; }
}
'@

$out = '__MEDIA_FILE__'
$cmdFile = '__CMD_FILE__'
$resFile = '__RESULT_FILE__'
while ($true) {
  $s = 0
  $session = $null
  try {
    $session = $mgr.GetCurrentSession()
    if ($session -ne $null) {
      $info = $session.GetPlaybackInfo()
      $s = [int]$info.PlaybackStatus
    }
  } catch { $s = 0; $session = $null }

  # 手机发来的媒体控制：直接对媒体会话下指令，不看前台后台
  $cmd = ''
  try {
    if (Test-Path $cmdFile) {
      $cmd = [System.IO.File]::ReadAllText($cmdFile).Trim()
      if ($cmd) { [System.IO.File]::WriteAllText($cmdFile, '') }
    }
  } catch { }
  if ($cmd) {
    $did = '0'
    if ($session -ne $null) {
      try {
        if ($cmd -eq 'play') { $session.TryTogglePlayPauseAsync() | Out-Null; $did = '1' }
        elseif ($cmd -eq 'next') { $session.TrySkipNextAsync() | Out-Null; $did = '1' }
        elseif ($cmd -eq 'prev') { $session.TrySkipPreviousAsync() | Out-Null; $did = '1' }
      } catch { $did = '0' }
    }
    try { [System.IO.File]::WriteAllText($resFile, $did) } catch { }
  }

  $m = 'False'
  try { if ([Audio]::GetMute()) { $m = 'True' } } catch { }
  try { [System.IO.File]::WriteAllText($out, [string]$s + '|' + $m) } catch { }
  Start-Sleep -Milliseconds 150
}
"""

MEDIA = {"playing": False, "muted": False}


def _ps_loop():
    """常驻 PowerShell，写状态文件；挂了就重开，重开前先把上一个弄死。"""
    pid_file = os.path.join(BASE_DIR, "media-poller.pid")
    while True:
        try:
            if os.path.isfile(pid_file):
                try:
                    with open(pid_file, "r", encoding="utf-8") as f:
                        old = int(f.read().strip())
                    subprocess.run(["taskkill", "/F", "/PID", str(old)],
                                   capture_output=True, creationflags=0x08000000)
                except Exception:
                    pass
            p = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", LOOP_PS],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
            )
            try:
                with open(pid_file, "w", encoding="utf-8") as f:
                    f.write(str(p.pid))
            except Exception:
                pass
            p.wait()
        except Exception:
            pass
        time.sleep(1)


def _read_state():
    while True:
        try:
            with open(MEDIA_FILE, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if raw:
                parts = raw.split("|")
                try:
                    MEDIA["playing"] = (int(parts[0]) == 4)  # 4 = Playing
                except ValueError:
                    pass
                if len(parts) > 1:
                    MEDIA["muted"] = (parts[1].strip() == "True")
        except Exception:
            pass
        time.sleep(0.2)


def start_media_pollers():
    global LOOP_PS
    LOOP_PS = LOOP_PS.replace("__MEDIA_FILE__", MEDIA_FILE)
    LOOP_PS = LOOP_PS.replace("__CMD_FILE__", CMD_FILE)
    LOOP_PS = LOOP_PS.replace("__RESULT_FILE__", RESULT_FILE)
    threading.Thread(target=_ps_loop, daemon=True).start()
    threading.Thread(target=_read_state, daemon=True).start()


def smtc_cmd(name, timeout=0.7):
    """通过常驻 PowerShell 对媒体会话下指令，不看前台后台。
    返回 True = 已处理；False = 当前没有媒体会话或没接上，调用方要退回模拟按键。"""
    try:
        if os.path.isfile(RESULT_FILE):
            os.remove(RESULT_FILE)
    except Exception:
        pass
    try:
        with open(CMD_FILE, "w", encoding="utf-8") as f:
            f.write(name)
    except Exception:
        return False
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if os.path.isfile(RESULT_FILE):
                with open(RESULT_FILE, "r", encoding="utf-8") as f:
                    return f.read().strip() == "1"
        except Exception:
            pass
        time.sleep(0.03)
    return False


SMTC_MAP = {"playpause": "play", "next": "next", "prev": "prev"}

PAGE = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>Remote</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { margin:0; color:var(--txt, #5c3737); height:100vh; position:relative;
         background:#ffffff url('/bg') 50% top/cover no-repeat;
         display:flex; flex-direction:column;
         font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }
  header { padding:18px 62px 10px 20px; font-size:.88em; color:var(--txt,#8b96a0); opacity:.62; letter-spacing:.5px; flex:none; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; padding:0 16px 24px;
          flex:1; align-content:center; }
  button { position:relative; overflow:hidden;
           border:1px solid rgba(0,0,0,0.07); color:var(--txt, #1a1d22);
           background:#ffffff;
           box-shadow:0 2px 10px rgba(0,0,0,0.06),
                      0 1px 2px rgba(0,0,0,0.05);
           border-radius:16px; padding:26px 10px; font-size:1em;
           font-weight:var(--fw, 500); transition:transform .06s, background .12s; }
  button::after { content:none; }
  button:active { transform:scale(.93);
                  background:#f2f3f5;
                  box-shadow:inset 0 2px 6px rgba(0,0,0,0.10); }
  /* 图标压在按钮下层，由按钮的磨砂玻璃把它糊掉 */
  .btn-icon { position:relative; z-index:0; height:38px; width:38px; display:block;
              margin:0 auto; pointer-events:none; background:none;
              background-color:var(--icoColor,var(--txt,#5c3737));
              -webkit-mask:var(--ico) center / contain no-repeat;
                      mask:var(--ico) center / contain no-repeat; }
  .grid > button > span { position:relative; z-index:3; }
  .wide { grid-column:1 / -1; }
  /* 控制页按钮里的字稍微小一点（主页的不动） */
  .grid > button { font-size:.87em; }
  /* 控制页按钮改成和主页卡片同一块玻璃 */
  .grid > button {
    border:1px solid rgba(255,255,255,0.42);
    background:rgba(255,255,255,var(--navA,0));
    -webkit-backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
            backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
    box-shadow:inset 0 1px 0 rgba(255,255,255,0.60),
               inset 0 -1px 0 rgba(255,255,255,0.12),
               0 8px 24px rgba(0,0,0,0.12);
  }
  .grid > button:active {
    background:rgba(255,255,255,0.14);
    box-shadow:inset 0 2px 8px rgba(0,0,0,0.18),
               0 8px 24px rgba(0,0,0,0.12);
  }
  /* 上一首/播放/下一首：三个键共用一块大玻璃 */
  .transport { grid-column:1 / -1; display:flex; align-items:center; gap:4px;
               padding:8px 10px;
               border:1px solid rgba(255,255,255,0.42);
               border-radius:18px;
               background:rgba(255,255,255,var(--navA,0));
               -webkit-backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
                       backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
               box-shadow:inset 0 1px 0 rgba(255,255,255,0.60),
                          inset 0 -1px 0 rgba(255,255,255,0.12),
                          0 8px 24px rgba(0,0,0,0.12); }
  .transport > button { flex:1; background:transparent; border:none; box-shadow:none;
                        -webkit-backdrop-filter:none; backdrop-filter:none;
                        border-radius:12px; padding:16px 0; }
  .transport > button:active { background:rgba(92,55,55,0.10); transform:none;
                               box-shadow:none; }
  /* 音量：静音 + 一条滑块，左减右加 */
  .vol-bar { gap:8px; padding:8px 14px; }
  .vol-bar > button { flex:none; width:54px; padding:12px 0; }
  .vol-sign { flex:none; width:12px; text-align:center; font-size:1.05em;
              color:var(--txt,#5c3737); opacity:.7; }
  .vol-track { flex:1; position:relative; height:34px; border-radius:17px;
               overflow:hidden; touch-action:none;
               background:
                 repeating-linear-gradient(90deg, rgba(92,55,55,0.30) 0 1px, transparent 1px 10%),
                 rgba(92,55,55,0.10); }
  .vol-fill { position:absolute; left:0; top:0; bottom:0; width:0;
              border-radius:17px;
              background:rgba(92,55,55,0.17); transition:width .12s linear; }
  .vol-knob { position:absolute; top:4px; left:0;
              width:26px; height:26px; border-radius:50%; background:#fff;
              box-shadow:0 1px 4px rgba(0,0,0,0.22); }
  /* 横屏：按钮改成一排四个，矮一点，把竖向空间让出来 */
  @media (orientation: landscape) {
    header { padding:10px 62px 8px 24px; font-size:.76em; }
    .grid { grid-template-columns:repeat(4, 1fr); gap:10px; padding:0 24px 20px; }
    button { padding:20px 10px; font-size:.88em; border-radius:12px; }
    .wide { grid-column:auto; }
    /* 横屏里把上一首/下一首对调：上一首在左，下一首在右 */
    button[data-id="play"]      { order:1; }
    button[data-id="prev"]      { order:2; }
    button[data-id="next"]      { order:3; }
    button[data-id="mute"]      { order:4; }
    button[data-id="volup"]     { order:5; }
    button[data-id="voldown"]   { order:6; }
    button[data-id="lock"]      { order:7; }
  }
  .view { position:absolute; top:0; right:0; bottom:0; left:0;
          display:flex; flex-direction:column; min-height:0;
          z-index:1; will-change:transform; }
  /* 设置页不压背景，自己一块磨砂白；背景编辑页例外，那里要看原图 */
  #view-settings, #view-font, #view-conn, #view-sc {
                   background:rgba(255,255,255,0.56);
                   -webkit-backdrop-filter:blur(8px) saturate(150%);
                           backdrop-filter:blur(8px) saturate(150%); }
  /* 切页：旧页划出去、新页从另一边划进来 */
  @keyframes vInR { from { transform:translateX(100%); } to { transform:translateX(0); } }
  @keyframes vInL { from { transform:translateX(-100%); } to { transform:translateX(0); } }
  @keyframes vOutL { from { transform:translateX(0); } to { transform:translateX(-100%); } }
  @keyframes vOutR { from { transform:translateX(0); } to { transform:translateX(100%); } }
  .view.anim-in-r  { animation:vInR .26s cubic-bezier(.22,.61,.36,1) both; }
  .view.anim-in-l  { animation:vInL .26s cubic-bezier(.22,.61,.36,1) both; }
  .view.anim-out-l { animation:vOutL .26s cubic-bezier(.22,.61,.36,1) both; pointer-events:none; }
  .view.anim-out-r { animation:vOutR .26s cubic-bezier(.22,.61,.36,1) both; pointer-events:none; }
  /* 控制页：原生横向滚动，最稳 */
  .pager { flex:1; min-height:0; display:flex; overflow-x:auto; overflow-y:hidden;
           scroll-snap-type:x mandatory; -webkit-overflow-scrolling:touch;
           scrollbar-width:none; }
  .pager::-webkit-scrollbar { display:none; }
  .page { flex:0 0 100%; width:100%; scroll-snap-align:start;
          position:relative;
          display:flex; flex-direction:column; min-height:0; }
  .page > .grid { flex:1; }
  .sc-grid { flex:1; display:grid; grid-template-columns:repeat(4, 1fr);
             grid-auto-rows:58px; gap:10px; padding:112px 16px 96px;
             align-content:start; }
  .sc-grid > button { padding:8px 4px; font-size:.8em; border-radius:14px;
                      background:rgba(255,255,255,var(--navA,0));
                      -webkit-backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
                              backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
                      border:1px solid rgba(255,255,255,0.42);
                      box-shadow:inset 0 1px 0 rgba(255,255,255,0.60),
                                 inset 0 -1px 0 rgba(255,255,255,0.12),
                                 0 8px 24px rgba(0,0,0,0.12);
                      white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .sc-grid > button.sc-empty { color:var(--txt, #5c3737); opacity:.32; font-size:1.3em; }
  .sc-edit { position:absolute; top:48px; right:18px; z-index:5;
             padding:8px 18px; font-size:13px; border-radius:12px;
             background:rgba(255,255,255,0.55);
             -webkit-backdrop-filter:blur(10px) saturate(160%);
                     backdrop-filter:blur(10px) saturate(160%);
             border:1px solid rgba(255,255,255,0.55); }
  .sc-edit.on { background:rgba(122,170,255,0.62);
                border-color:rgba(255,255,255,0.75); }
  .page-dots { position:absolute; left:0; right:0; bottom:8px; z-index:6;
               display:flex; justify-content:center; gap:9px; }
  .page-dots .dot { width:8px; height:8px; border-radius:50%;
                    background:rgba(255,255,255,0.30);
                    transition:background .2s, transform .2s; }
  .page-dots .dot.on { background:rgba(255,255,255,0.92); transform:scale(1.25); }
  .page-arrow { position:absolute; top:46%; transform:translateY(-50%);
                width:32px; height:32px; border-radius:50%; z-index:7; padding:0;
                display:flex; align-items:center; justify-content:center;
                font-size:17px; line-height:1;
                background:rgba(255,255,255,0.14);
                border:1px solid rgba(255,255,255,0.28);
                color:var(--txt, #5c3737); opacity:.75; }
  .page-arrow[data-side="l"] { left:5px; }
  .page-arrow[data-side="r"] { right:5px; }
  .page-arrow[hidden] { display:none; }
  /* 快捷键编辑页 */
  .sc-row { padding:14px 0 16px; border-bottom:1px solid rgba(255,255,255,.08); }
  .sc-row-head { display:flex; gap:8px; align-items:center; margin-bottom:10px; }
  .sc-row-head .font-input { flex:1; }
  .sc-del { flex:none; padding:9px 14px; font-size:.78em; border-radius:10px;
            color:#ffb4b4; border-color:rgba(255,120,120,.45); }
  .sc-mods { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-bottom:8px; }
  .sc-mod { padding:11px 4px; font-size:.76em; border-radius:10px; }
  .sc-mod.on { background:rgba(130,180,255,.30); border-color:rgba(130,180,255,.65); }
  .sc-pick { width:100%; padding:11px 10px; border-radius:10px; font-size:.85em;
             color:var(--txt,#5c3737); border:1px solid rgba(255,255,255,.22);
             background:rgba(20,24,32,.72); }
  .sc-actions { flex:none; display:grid; gap:10px; padding:12px 16px 96px; }
  .sc-actions > button { padding:16px; font-size:.9em; }
  .sc-hint { padding:14px 4px 0; font-size:.78em; line-height:1.7; opacity:.55; }
  .settings-body { flex:1; display:grid; grid-template-columns:1fr 1fr; gap:12px;
                   padding:0 16px 16px; align-content:start; overflow:auto; }
  .empty { grid-column:1 / -1; text-align:center; color:var(--txt,#5a646d); opacity:.7; font-size:14px; padding:40px 0; }
  .back-btn { margin:0 16px 88px; flex:none; }
  .set-item { grid-column:1 / -1; padding:22px 18px; font-size:16px; text-align:left;
              background:rgba(255,255,255,0.30);
              -webkit-backdrop-filter:blur(10px) saturate(170%);
                      backdrop-filter:blur(10px) saturate(170%);
              border:1px solid rgba(255,255,255,0.55); }
  /* 字体设置页 */
  .font-body { flex:1; padding:6px 18px 0; overflow:auto; }
  .font-row { display:flex; align-items:center; gap:12px; padding:18px 4px;
              font-size:.88em; color:var(--txt,#5c3737); }
  .font-row input[type=range] { flex:1; accent-color:#8fd0ff; }
  .font-val { min-width:52px; text-align:right; color:var(--txt,#5c3737); opacity:.72; }
  .font-seg { display:flex; gap:10px; padding:4px 0 18px; }
  .font-seg button { flex:1; padding:14px 6px; font-size:.88em; border-radius:12px; }
  .font-seg button.on { background:rgba(255,255,255,0.30); border-color:rgba(255,255,255,0.78); }
  .font-label { min-width:64px; }
  .font-input { flex:1; height:46px; padding:0 14px; border-radius:12px;
                border:1px solid rgba(255,255,255,0.35);
                background:rgba(255,255,255,0.10); color:var(--txt,#5c3737);
                font-size:.88em; outline:none; }
  .font-input::placeholder { color:rgba(255,255,255,0.45); }
  .font-input:focus { border-color:rgba(255,255,255,0.75);
                      background:rgba(255,255,255,0.16); }
  .bg-stage { flex:1; margin:0 16px; border-radius:16px; background:transparent;
              border:1px dashed rgba(255,255,255,0.30);
              display:flex; align-items:center; justify-content:center;
              font-size:13px; color:var(--txt,#5c3737); opacity:.65;
              text-shadow:0 1px 3px rgba(0,0,0,0.7);
              touch-action:none; user-select:none; -webkit-user-select:none;
              transition:border-color .15s, box-shadow .15s; }
  .bg-stage.dragging { border-color:rgba(140,190,255,0.85);
                       box-shadow:inset 0 0 0 1px rgba(140,190,255,0.35); }
  .bg-ctrl { margin:12px 16px 0; display:flex; flex-direction:column; gap:10px; }
  .bg-row { display:flex; align-items:center; gap:10px; font-size:13px; color:var(--txt,#a9b4c1); opacity:.82; }
  .bg-row input[type=range] { flex:1; accent-color:#6d9ee8; height:26px; }
  .bg-row span:last-child { min-width:44px; text-align:right; color:var(--txt,#cfd8e3); }
  .bg-btns { display:flex; gap:10px; }
  .bg-btns button { flex:1; padding:12px 6px; font-size:14px; border-radius:12px; }
  .apply-btn { margin:12px 16px 88px; padding:15px; font-size:15px; font-weight:600;
               border-radius:13px; }
  .wall-mask { position:fixed; inset:0; z-index:50; padding:18px;
               background:rgba(0,0,0,0.55);
               display:flex; align-items:center; justify-content:center; }
  .wall-panel { width:100%; max-height:82vh; border-radius:18px; padding:16px;
                background:rgba(22,28,36,0.97);
                border:1px solid rgba(255,255,255,0.14);
                display:flex; flex-direction:column; gap:12px; }
  .wall-head { font-size:15px; font-weight:600; color:var(--txt,#dfe6ee); }
  .wall-grid { flex:1; overflow:auto; display:grid;
               grid-template-columns:1fr 1fr; gap:10px; align-content:start; }
  .wall-item { aspect-ratio:3 / 4; border-radius:12px;
               background:center/cover no-repeat;
               border:1px solid rgba(255,255,255,0.12); }
  .wall-empty { grid-column:1 / -1; text-align:center; color:var(--txt,#8b97a5); opacity:.7;
                font-size:13px; padding:26px 0; }
  .wall-close { padding:13px; border-radius:12px; font-size:14px; }
  body { position:relative; }
  .corner-btn { position:absolute; top:66px; right:18px; width:44px; height:44px;
                border-radius:50%; padding:0; font-size:12px; line-height:1;
                border:1px solid rgba(0,0,0,0.07); color:var(--txt,#1a1d22);
                background:#ffffff;
                box-shadow:0 2px 10px rgba(0,0,0,0.06),
                           0 1px 2px rgba(0,0,0,0.05);
                display:flex; align-items:center; justify-content:center; }
  .corner-btn img { width:22px; height:22px; display:block; pointer-events:none; }
  /* 底部四档滑块导航 */
  .nav { position:fixed; left:14px; right:14px; bottom:16px; height:56px;
         display:flex; align-items:center; z-index:999;
         touch-action:none;
         -webkit-user-select:none; user-select:none;
         -webkit-tap-highlight-color:transparent;
         transition:height .12s ease-out, transform .09s ease-out;
         border:1px solid rgba(255,255,255,0.42);
         border-radius:28px; background:rgba(255,255,255,var(--navA,0));
         -webkit-backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
         backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
         box-shadow:inset 0 1px 0 rgba(255,255,255,0.60),
                    inset 0 -1px 0 rgba(255,255,255,0.12),
                    0 8px 24px rgba(0,0,0,0.12); }
  .nav-knob { position:absolute; top:5px; left:5px; height:46px; width:calc((100% - 10px) / 4);
              border-radius:23px; pointer-events:none; z-index:3;
              background:rgb(var(--knobRGB,255 255 255) / var(--knobA,0.09));
              border:1px solid rgba(255,255,255,0.30);
              box-shadow:0 4px 12px rgba(0,0,0,0.10),
                         inset 0 1px 0 rgba(255,255,255,0.42),
                         inset 0 -1px 0 rgba(255,255,255,0.08);
              transition:left .22s cubic-bezier(.3,.9,.3,1),
                         transform .12s ease-out,
                         background .12s,
                         box-shadow .12s; }
  .nav-ico { height:23px; width:23px; display:block; pointer-events:none;
             background-color:currentColor;
             filter:blur(1.8px);
             -webkit-mask:var(--ico) center / contain no-repeat;
                     mask:var(--ico) center / contain no-repeat; }
  .nav-knob.press { z-index:4;
                    background:rgb(var(--knobRGB,255 255 255) / calc(var(--knobA,0.09) * 2.6));
                    box-shadow:0 10px 26px rgba(0,0,0,0.20),
                               inset 0 1px 0 rgba(255,255,255,0.65),
                               inset 0 -1px 0 rgba(255,255,255,0.14); }
  /* 按下时整条导航压扁一点，滑块放大后不会顶出栏外 */
  .nav.press-nav { height:52px; }
  .nav.press-nav .nav-item { height:52px; }
  .nav-item { flex:1; height:56px; padding:0; border:0; background:none; box-shadow:none;
              color:var(--navIco, var(--txt, #5c3737)); font-size:.82em; font-weight:var(--fw, 500); z-index:1;
              touch-action:none;
              -webkit-user-select:none; user-select:none;
              -webkit-tap-highlight-color:transparent;
              display:flex; align-items:center; justify-content:center;
              overflow:visible; }
  .nav-item::after { display:none; }
  /* 导航条的文字按钮不要吃全局按下样式，否则会出现一块白色 */
  .nav-item:active { transform:none; background:none; box-shadow:none; }
  .nav-item.on { font-weight:700; }
  /* 蓝色副本层：直接克隆下层的按钮，确保一模一样，只改颜色 */
  .nav-blue { position:absolute; inset:0; display:flex; align-items:center;
              pointer-events:none; z-index:2;
              -webkit-clip-path:inset(5px 75% 5px 0 round 23px);
                      clip-path:inset(5px 75% 5px 0 round 23px); }
  .nav-blue .nav-item { color:#3A6BFF; }
  .nav-blue .nav-item::after { display:none; }
  /* 被滑块罩住的那一格换成蓝色，罩不住的保持原色 */
  .nav-item.knob-hit { color:#3A6BFF; }
  html, body { overflow:hidden; height:100%; }
  body { padding-bottom:88px; font-size:var(--fs, 17px);
         font-family:var(--ff, system-ui, -apple-system, "PingFang SC", "Noto Sans CJK SC", sans-serif); }
  .about-body { padding:10px 22px 96px; flex:1; min-height:0; overflow-y:auto;
                touch-action:pan-y;
                -webkit-overflow-scrolling:touch; scrollbar-width:none; }
  .about-body::-webkit-scrollbar { display:none; }
  /* 关于页：壁纸钉死不动，内容往上滚；中间夹一层固定的玻璃，随滚动加深模糊 */
  #view-about { --aboutP:0; background:none; }
  #view-about::before {
    content:''; position:fixed; inset:0; pointer-events:none; z-index:0;
    -webkit-backdrop-filter:blur(calc(var(--aboutP) * 24px));
            backdrop-filter:blur(calc(var(--aboutP) * 24px));
  }
  #view-about > header, #view-about > .about-body { position:relative; z-index:1; }
  .about-name { font-size:26px; font-weight:700; color:var(--txt,#5c3737); margin-bottom:6px; }
  .about-logo { display:block; height:130px; width:auto; margin:0 auto 14px;
                filter:drop-shadow(0 4px 14px rgba(0,0,0,0.35)); }
  .about-ver { font-size:14px; color:var(--txt,#5c3737); opacity:.80; margin-bottom:18px; }
  .about-text { font-size:15px; line-height:1.7; color:var(--txt,#5c3737); opacity:.92; }
  .about-fine { margin-top:26px; font-size:11px; line-height:1.7; text-align:left;
                color:var(--txt,#5c3737); opacity:.55; }
  .about-fine p { margin:0 0 10px; }
  .about-fine b { font-weight:600; opacity:.9; }
  /* 使用说明（关于页底部） */
  .about-guide { margin-top:26px; }
  .about-guide .guide-h { font-size:13px; font-weight:600; margin:0 0 8px;
                          color:var(--txt,#5c3737); opacity:.92; }
  .about-guide .guide-t { font-size:11px; font-weight:600; margin:12px 0 4px;
                          color:var(--txt,#5c3737); opacity:.9; }
  .about-guide p { margin:0 0 10px; font-size:11px; line-height:1.7;
                   color:var(--txt,#5c3737); opacity:.55; }
  .about-guide code { font-family:'Courier New',Consolas,monospace; font-size:10px;
                      padding:0 3px; border-radius:3px;
                      background:rgba(92,55,55,0.10); }
  .about-fine .fine-h { font-size:13px; font-weight:600; opacity:.92; margin:0 0 8px; }
  /* 首次启动的免责声明确认窗 */
  .disc-mask { position:fixed; inset:0; z-index:9999; display:flex;
               align-items:center; justify-content:center; padding:22px;
               background:rgba(0,0,0,0.30); }
  .disc-card { width:100%; max-width:362px; max-height:82vh; display:flex;
               flex-direction:column; border-radius:20px; padding:20px 20px 16px;
               background:rgba(255,255,255,0.94);
               -webkit-backdrop-filter:blur(22px); backdrop-filter:blur(22px);
               box-shadow:0 18px 50px rgba(0,0,0,0.30); color:var(--txt,#5c3737); }
  .disc-title { font-size:17px; font-weight:700; margin-bottom:10px; }
  .disc-body { overflow-y:auto; font-size:12px; line-height:1.7; opacity:.86;
               -webkit-overflow-scrolling:touch; }
  .disc-body p { margin:0 0 10px; }
  .disc-body b { font-weight:600; }
  .disc-warn { display:none; margin:8px 0 0; font-size:12px; color:#c0392b; }
  .disc-btns { display:flex; gap:10px; margin-top:14px; }
  .disc-btns button { flex:1; height:44px; border:none; border-radius:12px;
                      font-size:15px; font-family:inherit; }
  .disc-no { background:rgba(0,0,0,0.07); color:var(--txt,#5c3737); }
  .disc-yes { background:#3A6BFF; color:#fff; font-weight:600; }
  .about-gap { height:220vh; }
  .about-arrows { margin:26px 0 0; text-align:center; white-space:pre;
                  font-size:22px; line-height:1.55; font-family:inherit;
                  color:var(--txt,#5c3737); opacity:.5; }

  .about-dino { font-family:'Courier New',Consolas,monospace; font-size:10px; line-height:1.0; letter-spacing:0; color:var(--txt,#5c3737); opacity:.85; margin:18px 0 0 0; white-space:pre; text-align:left; }
  .home-body { padding:64px 18px 10px; }
  .home-card { border:1px solid rgba(255,255,255,0.42); border-radius:18px;
               background:rgba(255,255,255,var(--navA,0));
               -webkit-backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
               backdrop-filter:blur(var(--navBlur,0px)) saturate(180%) brightness(1.06);
               box-shadow:inset 0 1px 0 rgba(255,255,255,0.60),
                          inset 0 -1px 0 rgba(255,255,255,0.12),
                          0 8px 24px rgba(0,0,0,0.12);
               padding:16px 20px; }
  .home-line { display:flex; align-items:baseline; gap:10px;
               padding:11px 0; font-size:16px; color:var(--txt,#5c3737); }
  .home-line + .home-line { border-top:1px solid rgba(92,55,55,0.14); }
  .home-line b { font-weight:600; font-size:.8em; }
  .home-refresh { margin-left:auto; padding:1px 10px; border-radius:10px;
                  border:1px solid rgba(92,55,55,0.28); background:transparent;
                  box-shadow:none; color:var(--txt,#5c3737);
                  font-family:inherit; font-size:12px; line-height:1.7;
                  font-weight:500; }
  .home-refresh::after { content:none; }
  .home-refresh:active { background:rgba(92,55,55,0.10); transform:none; }
  .flash { position:fixed; left:50%; bottom:84px; transform:translateX(-50%);
           background:#2f6f4f; color:#eafff2; padding:9px 18px; border-radius:20px;
           font-size:14px; opacity:0; transition:opacity .2s; pointer-events:none; }
  .flash.show { opacity:1; }
</style></head>
<body>
<div class="view" id="view-about" style="display:none">
<header>关于</header>
<div class="about-body">
  <div class="about-name">Remote</div>
  <div class="about-ver">版本 2.0.1</div>
  <pre class="about-dino">                        ################
                      ####################
                      ####  ##############
                      ####################
                      ####################
                      ####################
                      ##########
                      ###############
  #                 ##########
  #              #############
  ####        ################  ##
  ######    ##################
  ############################
    ##########################
      ######################
        ##################
          ##############
            ######    ##
            ####
            ##
            ##
</pre>
<pre class="about-arrows">↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓
↓</pre>
<div class="about-fine"><p class="fine-h">免责声明</p>
<p><b>网络限制</b>：本软件采用局域网明文端口直连，数据未加密。严禁在公共 Wi-Fi（如咖啡厅、公司网络）下使用，以免控制指令被他人截获。</p>
<p><b>录入提示</b>：仅在您主动点击"新建快捷键"时，软件才会识别按键。请勿在录入状态下输入密码等敏感信息，因个人误操作导致的隐私泄露，开发者不承担责任。</p>
<p><b>安全误报</b>：因软件涉及端口通信与模拟按键，且无商业签名，可能会被杀毒软件误报，请自行判断信任。</p>
<p><b>免责声明</b>：本软件为个人开源免费项目，按"原样"提供，不对使用过程中产生的任何直接或间接损失（如系统故障、隐私泄露）负责。</p></div>
<div class="about-guide">
<div class="guide-h">使用说明</div>

<div class="guide-t">先连上</div>
<p>电脑那边得先把服务程序跑起来，手机才连得进去。进 设置 → 连接，手机和电脑要么用一根线（手机开「USB 共享网络」），要么连同一个 Wi-Fi。点「自动找」它自己扫；扫不到就手填 <code>电脑IP:8760</code>，点「测试」，通了再点「保存并重载」。</p>

<div class="guide-t">底部四个格</div>
<p>从左到右：关于、主页、控制、设置。点着跳，也可以左右滑。</p>

<div class="guide-t">主页</div>
<p>一张状态卡，看当前有没有连上电脑。连不上的时候先来这儿看一眼。</p>

<div class="guide-t">控制 · 第一屏</div>
<p>上一首、播放/暂停、下一首，下面是静音和音量条，右边是锁屏。音量条直接拖，最左 0%，最右 100%，松手才真正把音量推过去。长按两端的 − 和 ＋ 可以一档一档微调。</p>

<div class="guide-t">控制 · 第二屏</div>
<p>32 个快捷键，四列八行，一屏放满，不用滚。平时都是「＋」，点右上角「编辑」才露出来，点一下格子就发出去，按下有震动。</p>

<div class="guide-t">配快捷键</div>
<p>设置 → 快捷键，进去是编辑器。点「加一条」，底部多一行；点那一行开始录，这时候按你想绑的键（可以组合键，比如 <code>Ctrl+Shift+E</code>），录到了会显示出来；起个名字，全部改完点「保存」。</p>
<p>能录的键：字母、数字、方向键、空格、回车、Esc、Tab、退格、Delete、Insert、Home、End、PageUp、PageDown、F1~F12、PrintScreen、CapsLock，还有它们和 Ctrl / Alt / Shift / Win 的组合。最多 32 条。</p>
<p>只有你点了「加一条」它才开始抓按键，平时挂着不记录任何输入。</p>

<div class="guide-t">设置 · 背景</div>
<p>一块大区域可以上下左右拖，背景跟着走；下面是缩放条，60% 到 400%；三个按钮：上传图片、默认壁纸、恢复默认。调完点「应用」。</p>
<p>壁纸是钉死的，翻页、滑动、按按钮，动的都只是内容，背景原地待着。</p>

<div class="guide-t">设置 · 颜色</div>
<p>字号 13~24px、粗细 300~900、文字色、图标色、底栏图形色、滑块色，填 <code>#5c3737</code> 或 <code>92,55,55</code> 都收。下面四组材质滑块：按钮玻璃、按钮模糊、底栏磨砂、滑块玻璃，想更透往下拖，想更实往上推。</p>

<div class="guide-t">连不上</div>
<p>先确认电脑那边服务还开着，窗口别关。再看防火墙放行 <code>8760</code> 没有，手机和电脑是不是同一个网段。按键没反应就回主页点「刷新」，看状态是不是掉线了。用线连的话，拔插之后重新点一次「自动找」。</p>
</div>
<div class="about-gap"></div>
</div>
</div>
<div class="view" id="view-home">
<div class="home-body">
  <div class="home-card" id="homeCard">
    <div class="home-line">
      <span>状态</span>
      <b id="homeConn">未连接</b>
      <button class="home-refresh" onclick="refreshHome()">刷新</button>
    </div>
  </div>
</div>
</div>
<div class="view" id="view-main" style="display:none">
<header></header>
<div class="pager" id="pager">
  <section class="page"><div class="grid" id="grid"><div class="transport" id="transport"></div><div class="transport vol-bar" id="volume"><span class="vol-sign">&#8722;</span><div class="vol-track" id="volTrack"><i class="vol-fill" id="volFill"></i><i class="vol-knob" id="volKnob"></i></div><span class="vol-sign">+</span></div></div></section>
  <section class="page"><div class="sc-grid" id="scGrid"></div><button class="sc-edit" id="scEditBtn" onclick="toggleScEdit()">编辑</button></section>
</div>
</div>
<div class="view" id="view-settings" style="display:none">
<header>设置</header>
<div class="settings-body" id="settings-body">
  <button class="set-item" onclick="showConn()">连接</button>
  <button class="set-item" onclick="showBg()">背景</button>
  <button class="set-item" onclick="showFont()">颜色</button>
  <button class="set-item" onclick="showScEditor()">快捷键</button>
</div>

</div>
<div class="view" id="view-font" style="display:none">
<header>颜色</header>
<div class="font-body">
  <div class="font-row">
    <span class="font-label">字号</span>
    <input type="range" id="fsRange" min="13" max="24" step="1" value="17">
    <span class="font-val" id="fsVal">17px</span>
  </div>
  <div class="font-row">
    <span class="font-label">粗细</span>
    <input type="range" id="fwRange" min="300" max="900" step="100" value="500">
    <span class="font-val" id="fwVal">500</span>
  </div>
  <div class="font-row">
    <span class="font-label">文字</span>
    <input class="font-input" id="colorIn" type="text" spellcheck="false"
           placeholder="#5c3737　或　92,55,55">
  </div>
  <div class="font-row">
    <span class="font-label">图标</span>
    <input class="font-input" id="icoIn" type="text" spellcheck="false"
           placeholder="#5c3737">
  </div>
  <div class="font-row">
    <span class="font-label">底栏图形</span>
    <input class="font-input" id="navIcoIn" type="text" spellcheck="false"
           placeholder="#5c3737">
  </div>
  <div class="font-row">
    <span class="font-label">滑块色</span>
    <input class="font-input" id="knobIn" type="text" spellcheck="false"
           placeholder="#ffffff">
  </div>
  <div class="font-row">
    <span class="font-label">按钮玻璃</span>
    <input type="range" id="btnARange" min="0" max="60" step="1" value="2">
    <span class="font-val" id="btnAVal">2%</span>
  </div>
  <div class="font-row">
    <span class="font-label">按钮模糊</span>
    <input type="range" id="btnBlurRange" min="0" max="4" step="0.05" value="2.5">
    <span class="font-val" id="btnBlurVal">5px</span>
  </div>
  <div class="font-row">
    <span class="font-label">底栏磨砂</span>
    <input type="range" id="navARange" min="0" max="24" step="1" value="0">
    <span class="font-val" id="navAVal">0px</span>
  </div>
  <div class="font-row">
    <span class="font-label">滑块玻璃</span>
    <input type="range" id="knobARange" min="0" max="60" step="1" value="9">
    <span class="font-val" id="knobAVal">9%</span>
  </div>
</div>

</div>
<div class="view" id="view-conn" style="display:none">
<header>连接电脑</header>
<div class="font-body">
  <div class="font-row">
    <span class="font-label">地址</span>
    <input class="font-input" id="connIn" type="text" spellcheck="false"
           placeholder="192.168.3.18:8760">
  </div>
  <div class="font-row">
    <span class="font-label">状态</span>
    <span class="font-val" id="connState" style="flex:1;text-align:left">未测试</span>
  </div>
  <div class="font-row" style="gap:10px">
    <button class="set-item" style="flex:1" onclick="scanConn()">自动找</button>
    <button class="set-item" style="flex:1" onclick="testConn()">测试</button>
  </div>
  <div class="font-row">
    <button class="set-item" style="flex:1" onclick="saveConn()">保存并重载</button>
  </div>
  <div class="font-row" style="display:block;line-height:1.75;opacity:.7;font-size:.8em">
    插线时在手机设置里打开「USB 共享网络」，电脑会分到一个地址，点自动找就行。
    走 Wi-Fi 也行，两边得同一个网。
  </div>
</div>

</div>
<div class="view" id="view-sc" style="display:none">
<header>快捷键</header>
<div class="font-body" id="scEdit"></div>
<div class="sc-actions">
  <button class="set-item" onclick="addScRow()">加一条</button>
  <button class="set-item" onclick="saveSc()">保存</button>
</div>

</div>
<div class="view" id="view-bg" style="display:none">
<header>背景</header>
<div class="bg-stage" id="bgStage">在这块区域拖动，背景跟着走</div>
<div class="bg-ctrl">
  <div class="bg-row"><span>缩放</span><input type="range" id="bgScale" min="60" max="400" value="100"><span id="bgScaleVal">100%</span></div>
  <div class="bg-btns">
    <button onclick="document.getElementById('bgFile').click()">上传图片</button>
    <button onclick="openWalls()">默认壁纸</button>
    <button onclick="resetBg()">恢复默认</button>
  </div>
</div>
<button class="apply-btn" onclick="applyBgNow()">应用</button>
<input type="file" id="bgFile" accept="image/*" style="display:none">

<div class="wall-mask" id="wallMask" style="display:none" onclick="closeWalls(event)">
  <div class="wall-panel">
    <div class="wall-head">默认壁纸</div>
    <div class="wall-grid" id="wallGrid"></div>
    <button class="wall-close" onclick="closeWalls()">关闭</button>
  </div>
</div>
</div>
<div class="nav" id="nav">
  <div class="nav-knob" id="navKnob"></div>
  <div class="nav-blue" id="navBlue"></div>
  <button class="nav-item" data-tab="0" onclick="goTab(0)"><span class="nav-ico" style="--ico:url('/icon/about')"></span></button>
  <button class="nav-item" data-tab="1" onclick="goTab(1)"><span class="nav-ico" style="--ico:url('/icon/home')"></span></button>
  <button class="nav-item on" data-tab="2" onclick="goTab(2)"><span class="nav-ico" style="--ico:url('/icon/control')"></span></button>
  <button class="nav-item" data-tab="3" onclick="goTab(3)"><span class="nav-ico" style="--ico:url('/icon/setting')"></span></button>
</div>
<div class="flash" id="flash"></div>
<script>
// 震动：WebView 里没有 navigator.vibrate，走原生桥
function buzzNow(ms) {
  try {
    if (window.AndroidBridge && window.AndroidBridge.buzz) { window.AndroidBridge.buzz(ms || 14); return; }
  } catch (e) {}
  try { if (navigator.vibrate) navigator.vibrate(ms || 14); } catch (e) {}
}
// 所有按钮按下去都要有震动（底部导航自己管，跳过）
document.addEventListener('pointerdown', function (e) {
  const b = e.target && e.target.closest ? e.target.closest('button') : null;
  if (!b) return;
  if (b.closest('.nav')) return;
  buzzNow(22);
}, true);
const flash = (t) => {
  const f = document.getElementById('flash');
  f.textContent = t; f.classList.add('show');
  clearTimeout(window._ft);
  window._ft = setTimeout(() => f.classList.remove('show'), 900);
};
/* ===== 背景自定义 ===== */
const BG_KEY = 'remoteBg2';
let bgEdit = null;
function loadBg() { try { return JSON.parse(localStorage.getItem(BG_KEY) || '{}'); } catch (e) { return {}; } }
function saveBg(o) {
  try { localStorage.setItem(BG_KEY, JSON.stringify(o)); }
  catch (e) { flash('图太大了存不下，换张小点的'); }
}
function bgVals() {
  const b = bgEdit || loadBg();
  return { img: b.img || '', scale: b.scale || (b.img ? 130 : 260),
           x: (b.x == null ? 50 : b.x), y: (b.y == null ? 50 : b.y) };
}
function paintBg(v) {
  const st = document.body.style;
  if (v.img) {
    st.backgroundImage = 'url("' + v.img + '")';
    st.backgroundSize = v.scale + '% auto';
    st.backgroundPosition = v.x + '% ' + v.y + '%';
  } else {
    // 默认底图：APK 里那份本身就是竖版；网页端按方向取
    const inApp = location.protocol === 'file:';
    const portrait = window.innerHeight > window.innerWidth;
    st.backgroundImage = inApp
      ? "url('/bg')"
      : (portrait ? "url('/bg?w=1')" : "url('/bg')");
    st.backgroundSize = 'cover';
    st.backgroundPosition = 'center top';
  }
}
function applyBg() {
  const v = bgVals();
  paintBg(v);
  const sc = document.getElementById('bgScale');
  if (sc) { sc.value = v.scale; document.getElementById('bgScaleVal').textContent = v.scale + '%'; }
}
function applyBgNow() {
  if (bgEdit) saveBg(bgEdit);
  bgEdit = null;
  applyBg();
  flash('已应用');
}
function resetBg() {
  bgEdit = { scale: 260, x: 50, y: 50 };
  applyBg();
  flash('已恢复默认，点应用生效');
}
(function () {
  const stage = document.getElementById('bgStage');
  if (!stage) return;
  let d = null;
  stage.addEventListener('pointerdown', (e) => {
    const v = bgVals();
    d = { sx: e.clientX, sy: e.clientY, x: v.x, y: v.y };
    stage.classList.add('dragging');
    try { stage.setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  });
  const onMove = (e) => {
    if (!d) return;
    if (!bgEdit) bgEdit = bgVals();
    bgEdit.x = Math.max(-300, Math.min(400, d.x - (e.clientX - d.sx) * 0.45));
    bgEdit.y = Math.max(-300, Math.min(400, d.y - (e.clientY - d.sy) * 0.45));
    applyBg();
  };
  const onEnd = () => { d = null; stage.classList.remove('dragging'); };
  window.addEventListener('pointermove', onMove);
  window.addEventListener('pointerup', onEnd);
  window.addEventListener('pointercancel', onEnd);
})();
async function openWalls() {
  const mask = document.getElementById('wallMask');
  const grid = document.getElementById('wallGrid');
  mask.style.display = 'flex';
  grid.innerHTML = '<div class="wall-empty">加载中…</div>';
  try {
    const r = await fetch('/api/wallpapers', { cache: 'no-store' });
    const d = await r.json();
    const items = d.items || [];
    if (!items.length) { grid.innerHTML = '<div class="wall-empty">还没放壁纸</div>'; return; }
    grid.innerHTML = '';
    items.forEach((n) => {
      const el = document.createElement('div');
      el.className = 'wall-item';
      el.style.backgroundImage = "url('/wallpaper/" + n + "')";
      el.onclick = () => {
        if (!bgEdit) bgEdit = bgVals();
        bgEdit.img = '/wallpaper/' + n;
        bgEdit.x = 50; bgEdit.y = 50; bgEdit.scale = 130;
        applyBg();
        closeWalls();
        flash('选好了，点应用生效');
      };
      grid.appendChild(el);
    });
  } catch (e) {
    grid.innerHTML = '<div class="wall-empty">读取失败</div>';
  }
}
function closeWalls(e) {
  if (e && e.target && !e.target.classList.contains('wall-mask')) return;
  document.getElementById('wallMask').style.display = 'none';
}
function showBg() {
  showView('view-bg', 1);
  bgEdit = loadBg();
  applyBg();
}
document.getElementById('bgScale').addEventListener('input', (e) => {
  if (!bgEdit) bgEdit = bgVals();
  bgEdit.scale = +e.target.value;
  const v = bgVals(); paintBg(v);
  document.getElementById('bgScaleVal').textContent = v.scale + '%';
});
document.getElementById('bgFile').addEventListener('change', (e) => {
  const f = e.target.files && e.target.files[0]; if (!f) return;
  const r = new FileReader();
  r.onload = () => {
    const img = new Image();
    img.onload = () => {
      const MAX = 1400, s = Math.min(1, MAX / Math.max(img.width, img.height));
      const c = document.createElement('canvas');
      c.width = Math.round(img.width * s); c.height = Math.round(img.height * s);
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      let data;
      try { data = c.toDataURL('image/jpeg', 0.82); } catch (err) { flash('这张图读不了'); return; }
      bgEdit = { img: data, x: 50, y: 50, scale: 100 }; applyBg();
      flash('换好了，点应用生效');
    };
    img.onerror = () => flash('这张图读不了');
    img.src = r.result;
  };
  r.readAsDataURL(f);
});
applyBg();
const TABS = ['view-about', 'view-home', 'view-main', 'view-settings'];
let tabIdx = 1;
// 调试用：?tab=N 打开就直接切到那一页；?sub=conn 再进对应子页
(function () {
  const m = location.search.match(/[?&]tab=(\d)/);
  const sub = (location.search.match(/[?&]sub=(\w+)/) || [])[1];
  if (m) setTimeout(function () { goTab(parseInt(m[1], 10)); }, 300);
  if (sub) setTimeout(function () {
    const fn = { bg: showBg, font: showFont, conn: showConn, sc: showScEditor }[sub];
    if (typeof fn === 'function') fn();
  }, 800);
  if (/[?&]sc=1/.test(location.search)) setTimeout(function () {
    const p = document.getElementById('pager');
    if (p) p.scrollLeft = p.clientWidth;
  }, 1000);
  if (/[?&]about=1/.test(location.search)) setTimeout(function () {
    const b = document.querySelector('#view-about .about-body');
    if (b) b.scrollTop = b.scrollHeight;
  }, 2600);
  if (/[?&]about=2/.test(location.search)) setTimeout(function () {
    const b = document.querySelector('#view-about .about-body');
    if (b) b.scrollTop = Math.round(b.scrollHeight * 0.42);
  }, 2600);
})();
// 把蓝色副本层裁成滑块那一块；传了 leftPx 就用它，避免读到还没回流的旧值
// 复制下层那 4 个按钮到蓝层，保证结构、尺寸、图标完全一致
function buildBlueLayer() {
  const blue = document.getElementById('navBlue');
  const nav = document.getElementById('nav');
  if (!blue || !nav) return;
  if (blue.dataset.built === '1') return;
  nav.querySelectorAll('.nav-item').forEach(function (it) {
    const c = it.cloneNode(true);
    c.classList.remove('on');
    c.removeAttribute('onclick');
    blue.appendChild(c);
  });
  blue.dataset.built = '1';
}
function paintBlueClip(leftPx) {
  const blue = document.getElementById('navBlue');
  const knob = document.getElementById('navKnob');
  const nav = document.getElementById('nav');
  if (!blue || !knob || !nav) return;
  const l = (leftPx !== undefined && leftPx !== null) ? leftPx : knob.offsetLeft;
  const bw = knob.offsetWidth;
  const bh = knob.offsetHeight;
  const bt = knob.offsetTop;
  // 滑块被压扁/放大时，视觉尺寸是布局尺寸乘上缩放系数；裁剪框按视觉尺寸走
  const vw = bw * blueSx;
  const vh = bh * blueSy;
  const cx = l + bw / 2;
  const cy = bt + bh / 2;
  const left = cx - vw / 2;
  const top = cy - vh / 2;
  const right = Math.max(0, nav.clientWidth - left - vw);
  const bottom = Math.max(0, nav.clientHeight - top - vh);
  const v = 'inset(' + top.toFixed(1) + 'px ' + right.toFixed(1) + 'px ' +
            bottom.toFixed(1) + 'px ' + left.toFixed(1) + 'px round 23px)';
  blue.style.clipPath = v;
  blue.style.webkitClipPath = v;
}
// 蓝层不做任何变换（否则图标会被推着走）；
// 只把裁剪框按滑块的视觉尺寸撑开，这样图标原地不动、可见范围跟着滑块
let blueSx = 1, blueSy = 1;
function setBlueSquash(sx, sy) {
  blueSx = (typeof sx === 'number' && isFinite(sx)) ? sx : 1;
  blueSy = (typeof sy === 'number' && isFinite(sy)) ? sy : 1;
  paintBlueClip();
}
function paintNav() {
  buildBlueLayer();
  const nav = document.getElementById('nav');
  const knob = document.getElementById('navKnob');
  const place = () => {
    if (!nav || !knob) return;
    const w = (nav.clientWidth - 10) / 4;
    if (w > 0) {
      const lx = 5 + tabIdx * w;
      knob.style.left = lx + 'px';
      paintBlueClip(lx);
      }
  };
  place();
  requestAnimationFrame(place);
  document.querySelectorAll('.nav-item').forEach((el) => {
    el.classList.toggle('on', +el.dataset.tab === tabIdx);
  });
}
(function bindNavDrag() {
  const nav = document.getElementById('nav');
  const knob = document.getElementById('navKnob');
  if (!nav || !knob) return;
  let dragging = false, startX = 0, moved = 0, suppressClick = false, lastSlot = -1;
  let rawX = 0, rawT = 0, squashK = 0, squashTimer = 0;

  // k=0 是普通放大；k 越大越扁，形变量连续变化
  const setSquash = (k) => {
    const sx = 1.34 + 0.34 * k;
    const sy = 1.34 - 0.34 * k;
    const tf = 'translateY(-3px) scale(' + sx.toFixed(3) + ',' + sy.toFixed(3) + ')';
    knob.style.transform = tf;
    setBlueSquash(sx, sy);
    // 整条导航跟着横向拉宽
    nav.style.transform = 'scaleX(' + (1 + 0.05 * k).toFixed(4) + ')';
  };
  const stepW = () => (nav.clientWidth - 10) / 4;
  const leftFor = (i) => 5 + i * stepW();
  const slotAt = (x) => {
    const w = stepW();
    if (w <= 0) return 0;
    return Math.max(0, Math.min(3, Math.round((x - 5) / w)));
  };
  // 手指在哪里，滑块中心就到哪里；返回实际的 left
  const moveTo = (cx) => {
    const rect = nav.getBoundingClientRect();
    const kw = knob.offsetWidth;
    // 导航条被横向放大时，屏幕坐标要除掉这个比例才能落回内部坐标
    const sc = 1 + 0.05 * squashK;
    const min = 5, max = nav.clientWidth - 5 - kw;
    let x = (cx - rect.left) / sc - kw / 2;
    x = Math.max(min, Math.min(max, x));
    knob.style.left = x + 'px';
    paintBlueClip(x);
    return x;
  };

  nav.addEventListener('pointerdown', (e) => {
    dragging = true; moved = 0;
    startX = e.clientX;
    rawX = e.clientX; rawT = performance.now();
    squashK = 0;
    knob.classList.add('press');
    nav.classList.add('press-nav');
    knob.style.transition = 'transform .13s ease-out';
    setSquash(0);
    try { nav.setPointerCapture(e.pointerId); } catch (err) {}
    lastSlot = slotAt(moveTo(e.clientX));
  });
  nav.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    moved += Math.abs(e.clientX - startX);
    const x = moveTo(e.clientX);
    const s = slotAt(x);
    if (s !== lastSlot) { lastSlot = s; buzzNow(30); }
    // 横向速度越大越扁，手指停下就慢慢回圆
    const now = performance.now();
    const dt = Math.max(8, now - rawT);
    const v = Math.abs(e.clientX - rawX) / dt;
    rawX = e.clientX; rawT = now;
    const target = Math.min(1, v / 1.1);
    squashK += (target - squashK) * 0.75;
    setSquash(squashK);
    clearTimeout(squashTimer);
    squashTimer = setTimeout(() => { squashK = 0; setSquash(0); }, 100);
  });
  const finish = () => {
    if (!dragging) return;
    dragging = false;
    clearTimeout(squashTimer);
    squashK = 0;
    // 松手后缩回原始大小，不留着放大的样子
    knob.style.transform = 'translateY(0) scale(1)';
    setBlueSquash(1, 1);
    nav.style.transform = 'scaleX(1)';
    knob.classList.remove('press');
    nav.classList.remove('press-nav');
    knob.style.transition = '';
    const w = stepW();
    // 只有拖动才在这里换页；纯点击交给紧跟其后的 click，
    // 否则会连切两次，第二次的方向是错的
    if (w > 0 && moved > 10) {
      const cur = parseFloat(knob.style.left) || 5;
      let i = Math.round((cur - 5) / w);
      i = Math.max(0, Math.min(3, i));
      goTab(i);
    }
    if (moved > 10) {
      // 拖过之后吞掉紧随其后的 click；万一那次 click 没来，也要自动复位
      suppressClick = true;
      setTimeout(() => { suppressClick = false; }, 350);
    }
  };
  nav.addEventListener('pointerup', finish);
  nav.addEventListener('pointercancel', finish);
  // 拖过之后松手不要再触发一次点击跳档
  nav.addEventListener('click', (e) => {
    if (suppressClick) {
      suppressClick = false;
      e.stopPropagation();
      e.preventDefault();
    }
  }, true);
})();
const SUB_VIEWS = ['view-bg', 'view-font', 'view-conn', 'view-sc'];
function showView(id, dir) {
  const next = document.getElementById(id);
  if (!next) return;
  const all = TABS.concat(SUB_VIEWS);
  let cur = null;
  all.forEach((v) => {
    const el = document.getElementById(v);
    if (el && el !== next && el.style.display === 'flex') cur = el;
  });
  if (cur === next) return;

  all.forEach((v) => {
    const el = document.getElementById(v);
    if (el && el !== next && el !== cur) {
      el.style.display = 'none';
      el.classList.remove('anim-in-r', 'anim-in-l', 'anim-out-l', 'anim-out-r');
    }
  });

  // 方向只看这两页在 TABS 里的先后，不看调用方怎么传
  const ni = TABS.indexOf(id);
  const ci = cur ? TABS.indexOf(cur.id) : -1;
  let dir2;
  if (ni >= 0 && ci >= 0) dir2 = (ni > ci) ? 1 : -1;
  else if (ni >= 0) dir2 = 1;
  else dir2 = (dir > 0 ? 1 : -1);

  if (!cur || !dir2) {
    all.forEach((v) => {
      const el = document.getElementById(v);
      if (!el) return;
      el.style.display = (v === id) ? 'flex' : 'none';
      el.classList.remove('anim-in-r', 'anim-in-l', 'anim-out-l', 'anim-out-r');
    });
    return;
  }

  // dir2 > 0：往左翻，旧页从左边出去、新页从右边进来；dir2 < 0 反过来
  const inCls = dir2 > 0 ? 'anim-in-r' : 'anim-in-l';
  const outCls = dir2 > 0 ? 'anim-out-l' : 'anim-out-r';
  next.classList.remove('anim-in-r', 'anim-in-l', 'anim-out-l', 'anim-out-r');
  cur.classList.remove('anim-in-r', 'anim-in-l', 'anim-out-l', 'anim-out-r');
  next.style.display = 'flex';
  void next.offsetWidth;
  next.classList.add(inCls);
  cur.classList.add(outCls);
  const end = (e) => {
    if (e.target !== next) return;
    next.removeEventListener('animationend', end);
    next.classList.remove(inCls);
  };
  next.addEventListener('animationend', end);
  setTimeout(() => {
    cur.style.display = 'none';
    cur.classList.remove(outCls);
  }, 300);
}
function goTab(i, noPush) {
  const bgV = document.getElementById('view-bg');
  const fontV = document.getElementById('view-font');
  const scV = document.getElementById('view-sc');
  const subOpen = (bgV.style.display === 'flex') || (fontV.style.display === 'flex')
                  || (scV && scV.style.display === 'flex');
  // 停在同一档、而且正开着设置子页时，别把子页关掉
  if (i === tabIdx && subOpen) { paintNav(); return; }
  const changed = (i !== tabIdx);
  const dir = (i === tabIdx) ? 1 : (i > tabIdx ? 1 : -1);
  tabIdx = i;
  showView(TABS[i], dir);
  paintNav();
  if (changed) { bgEdit = null; applyBg(); }
  if (i === 1) refreshHome();
  if (i === 2 && window.syncVol) window.syncVol();
  // 记一条历史，手机的手势返回才能一屏一屏退回来，而不是直接关掉
  if (!noPush) { try { history.pushState({ tab: i }, ''); } catch (e) {} }
}
// 设置子页：进一层就记一条历史，返回时才退得回来
const SUB_IDS = ['view-bg', 'view-font', 'view-conn', 'view-sc'];
function pushSub(name) {
  try { history.pushState({ sub: name, tab: 3 }, ''); } catch (e) {}
}
function hideSubs() {
  SUB_IDS.forEach(function (id) {
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
}
window.addEventListener('popstate', function (e) {
  const st = e.state;
  // 子页一律先关掉，再按历史记录回到对应那一档
  hideSubs();
  goTab((st && typeof st.tab === 'number') ? st.tab : 1, true);
});
async function refreshHome() {
  const conn = document.getElementById('homeConn');
  if (!conn) return;
  try {
    const r = await fetch('/api/state', { cache: 'no-store' });
    await r.json();
    conn.textContent = '已连接';
  } catch (e) {
    conn.textContent = '未连接';
  }
}
/* ---------- 连接电脑 ---------- */
function normAddr(v) {
  v = (v || '').trim();
  if (!v) return '';
  if (v.indexOf('://') < 0) v = 'http://' + v;
  v = v.replace(/[/]+$/, '');
  if (!/:[0-9]+$/.test(v)) v += ':8760';
  return v;
}
function showConn() {
  pushSub('conn');
  showView('view-conn', 1);
  const el = document.getElementById('connIn');
  if (el && !el.value) {
    el.value = (window.API || '').split('://').pop() || '';
  }
  const st = document.getElementById('connState');
  if (st) st.textContent = '未测试';
  paintNav();
}
async function testConn() {
  const st = document.getElementById('connState');
  const url = normAddr(document.getElementById('connIn').value);
  if (!url) { st.textContent = '先填地址'; return; }
  st.textContent = '测试中…';
  try {
    const r = await fetch(url + '/api/state', { cache: 'no-store' });
    if (r.ok) { st.textContent = '连上了'; }
    else { st.textContent = '不行，返回 ' + r.status; }
  } catch (e) {
    st.textContent = '连不上，检查网络和电脑上的服务';
  }
}
async function scanConn() {
  const st = document.getElementById('connState');
  const bases = ['192.168.42.', '192.168.137.', '192.168.43.', '192.168.3.', '192.168.1.'];
  const hosts = [];
  bases.forEach(function (b) { for (let i = 1; i <= 254; i++) hosts.push(b + i); });
  st.textContent = '扫描中…';
  const found = [];
  let done = 0;
  async function tryOne(h) {
    try {
      const c = new AbortController();
      const t = setTimeout(function () { c.abort(); }, 350);
      const r = await fetch('http://' + h + ':8760/api/state', { signal: c.signal, cache: 'no-store' });
      clearTimeout(t);
      if (r.ok) found.push(h);
    } catch (e) { /* 没开就没开 */ }
    done++;
    if (done % 60 === 0) st.textContent = '扫描中… ' + done + '/' + hosts.length;
  }
  for (let i = 0; i < hosts.length; i += 40) {
    await Promise.all(hosts.slice(i, i + 40).map(tryOne));
    if (found.length) break;
  }
  if (found.length) {
    document.getElementById('connIn').value = found[0] + ':8760';
    st.textContent = '找到了 ' + found.join('  ');
  } else {
    st.textContent = '没扫到，手填试试';
  }
}
function saveConn() {
  const url = normAddr(document.getElementById('connIn').value);
  if (!url) return;
  try { localStorage.setItem('apiBase', url); } catch (e) {}
  location.reload();
}
function showSettings() {
  const vf = document.getElementById('view-font');
  if (vf) vf.style.display = 'none';
  goTab(3);
}

/* ---------- 字体设置：字号 / 粗细 / 颜色 ---------- */
const FONT_KEY = 'rc_font2';
let fontCfg = { size: 17, weight: 500, color: '#5c3737' };
try {
  const s = JSON.parse(localStorage.getItem(FONT_KEY) || '{}');
  if (s.size) fontCfg.size = s.size;
  if (s.weight) fontCfg.weight = s.weight;
  if (s.color) fontCfg.color = s.color;
} catch (e) {}

/* ---------- 皮肤：图标 / 玻璃 / 滑块，各自独立 ---------- */
const SKIN_KEY = 'rc_skin2';
let skin = { ico: '', navIco: '', knob: '#ffffff',
             btnA: 2, btnBlur: 2.5, navA: 0, knobA: 9 };
try {
  const k = JSON.parse(localStorage.getItem(SKIN_KEY) || '{}');
  Object.keys(skin).forEach(function (n) {
    if (k[n] !== undefined && k[n] !== null) skin[n] = k[n];
  });
} catch (e) {}

function hexToRgbStr(h) {
  const c = parseColor(h) || '#ffffff';
  return [parseInt(c.slice(1, 3), 16),
          parseInt(c.slice(3, 5), 16),
          parseInt(c.slice(5, 7), 16)].join(' ');
}
function applySkin() {
  const r = document.documentElement.style;
  const setOrClear = (name, v) => { if (v) r.setProperty(name, v); else r.removeProperty(name); };
  setOrClear('--icoColor', skin.ico);
  setOrClear('--navIco', skin.navIco);
  r.setProperty('--knobRGB', hexToRgbStr(skin.knob));
  r.setProperty('--btnA', (skin.btnA / 100).toFixed(3));
  r.setProperty('--btnBlur', Math.min(4, Math.max(0, +skin.btnBlur || 0)).toFixed(2) + 'px');
  r.setProperty('--navA', '0');
  r.setProperty('--navBlur', Math.max(0, Math.min(24, +skin.navA || 0)).toFixed(1) + 'px');
  r.setProperty('--knobA', (skin.knobA / 100).toFixed(3));

  const bd = document.body;
  if (bd) {
    bd.classList.toggle('btn-zero', +skin.btnA === 0);
    bd.classList.toggle('nav-zero', +skin.navA === 0);
  }
}
function saveSkin() {
  try { localStorage.setItem(SKIN_KEY, JSON.stringify(skin)); } catch (e) {}
}

function applyFont() {
  const r = document.documentElement.style;
  r.setProperty('--fs', (fontCfg.size || 17) + 'px');
  r.setProperty('--fw', fontCfg.weight || 500);
  r.setProperty('--txt', fontCfg.color || '#5c3737');
  applySkin();
}
function saveFont() {
  try { localStorage.setItem(FONT_KEY, JSON.stringify(fontCfg)); } catch (e) {}
}
// 接受 #RGB / #RRGGBB / rgb(r,g,b) / 92,55,55
function parseColor(s) {
  s = (s || '').trim();
  if (!s) return null;
  let m = s.match(/^#?([0-9a-f]{6})$/i);
  if (m) return '#' + m[1].toLowerCase();
  m = s.match(/^#?([0-9a-f]{3})$/i);
  if (m) { const c = m[1]; return '#' + c[0] + c[0] + c[1] + c[1] + c[2] + c[2]; }
  m = s.match(/^(?:rgba?\s*\(\s*)?(\d{1,3})\s*[,\s]\s*(\d{1,3})\s*[,\s]\s*(\d{1,3})\s*\)?$/i);
  if (m) {
    const v = [1, 2, 3].map((i) => Math.max(0, Math.min(255, +m[i])));
    return '#' + v.map((n) => n.toString(16).padStart(2, '0')).join('');
  }
  return null;
}
function paintFont() {
  const r = document.getElementById('fsRange');
  if (!r) return;
  r.value = fontCfg.size;
  document.getElementById('fsVal').textContent = fontCfg.size + 'px';
  const w = document.getElementById('fwRange');
  w.value = fontCfg.weight;
  document.getElementById('fwVal').textContent = fontCfg.weight;
  const ci = document.getElementById('colorIn');
  if (ci) ci.value = fontCfg.color;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('icoIn', skin.ico);
  set('navIcoIn', skin.navIco);
  set('knobIn', skin.knob);
  set('btnARange', skin.btnA);
  set('btnBlurRange', skin.btnBlur);
  set('navARange', skin.navA);
  set('knobARange', skin.knobA);
  const txt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  txt('btnAVal', skin.btnA + '%');
  txt('btnBlurVal', (+skin.btnBlur || 0).toFixed(2) + 'px');
  txt('navAVal', skin.navA + 'px');
  txt('knobAVal', skin.knobA + '%');
}
function showFont() {
  pushSub('font');
  showView('view-font', 1);
  paintFont();
  paintNav();
}
(function bindFont() {
  const r = document.getElementById('fsRange');
  if (!r) return;
  r.addEventListener('input', function () {
    fontCfg.size = +r.value;
    document.getElementById('fsVal').textContent = fontCfg.size + 'px';
    applyFont();
  });
  r.addEventListener('change', saveFont);

  const w = document.getElementById('fwRange');
  w.addEventListener('input', function () {
    fontCfg.weight = +w.value;
    document.getElementById('fwVal').textContent = fontCfg.weight;
    applyFont();
  });
  w.addEventListener('change', saveFont);

  const ci = document.getElementById('colorIn');
  if (ci) {
    ci.addEventListener('input', function () {
      const c = parseColor(ci.value);
      if (c) { fontCfg.color = c; applyFont(); }
    });
    ci.addEventListener('change', function () {
      const c = parseColor(ci.value);
      if (c) { fontCfg.color = c; applyFont(); saveFont(); }
      else { ci.value = fontCfg.color; }
    });
  }

  // 皮肤里的三个颜色输入框
  const bindColor = (id, key, fallback) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', function () {
      const c = parseColor(el.value);
      if (c) { skin[key] = c; applySkin(); }
    });
    el.addEventListener('change', function () {
      const c = parseColor(el.value);
      if (c) { skin[key] = c; applySkin(); saveSkin(); }
      else { el.value = skin[key] || fallback; }
    });
  };
  bindColor('icoIn', 'ico', '#5c3737');
  bindColor('navIcoIn', 'navIco', '#5c3737');
  bindColor('knobIn', 'knob', '#ffffff');

  // 四个玻璃滑块
  const bindRange = (id, valId, key, unit) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', function () {
      skin[key] = +el.value;
      const v = document.getElementById(valId);
      if (v) v.textContent = unit === 'px'
        ? (+skin[key]).toFixed(1).replace(/\.0$/, '') + unit
        : skin[key] + unit;
      applySkin();
    });
    el.addEventListener('change', saveSkin);
  };
  bindRange('btnARange', 'btnAVal', 'btnA', '%');
  bindRange('btnBlurRange', 'btnBlurVal', 'btnBlur', 'px');
  bindRange('navARange', 'navAVal', 'navA', 'px');
  bindRange('knobARange', 'knobAVal', 'knobA', '%');

  applyFont();
})();
/* ===== 自定义快捷键 ===== */
const SC_MODS = [['ctrl', 'Ctrl'], ['alt', 'Alt'], ['shift', 'Shift'], ['win', 'Win']];
const SC_EDIT_KEYS = (() => {
  const out = [];
  'abcdefghijklmnopqrstuvwxyz'.split('').forEach((c) => out.push([c, c.toUpperCase()]));
  '0123456789'.split('').forEach((c) => out.push([c, c]));
  [['space', '空格'], ['enter', '回车'], ['tab', 'Tab'], ['esc', 'Esc'],
   ['backspace', '退格'], ['delete', 'Delete'], ['insert', 'Insert'],
   ['home', 'Home'], ['end', 'End'], ['pageup', 'PageUp'], ['pagedown', 'PageDown'],
   ['left', '←'], ['right', '→'], ['up', '↑'], ['down', '↓'],
   ['printscreen', 'PrtSc']
  ].forEach((x) => out.push(x));
  for (let i = 1; i <= 12; i++) out.push(['f' + i, 'F' + i]);
  return out;
})();
const SC_LABEL = {};
SC_MODS.forEach((x) => { SC_LABEL[x[0]] = x[1]; });
SC_EDIT_KEYS.forEach((x) => { SC_LABEL[x[0]] = x[1]; });

function scKeyLabel(k) {
  return String(k).split('+').map((p) => SC_LABEL[p] || p.toUpperCase()).join(' + ');
}
async function fetchSc() {
  try {
    const r = await fetch('/api/shortcuts', { cache: 'no-store' });
    const j = await r.json();
    return Array.isArray(j) ? j : [];
  } catch (e) { return []; }
}
let scEditMode = false;
function toggleScEdit() {
  scEditMode = !scEditMode;
  const b = document.getElementById('scEditBtn');
  if (b) {
    b.classList.toggle('on', scEditMode);
    b.textContent = scEditMode ? '完成' : '编辑';
  }
  paintSc();
}
async function paintSc() {
  const grid = document.getElementById('scGrid');
  if (!grid) return;
  const list = await fetchSc();
  grid.innerHTML = '';
  for (let i = 0; i < 32; i++) {
    const it = list[i];
    const b = document.createElement('button');
    if (it) {
      b.textContent = it.name;
      b.title = scKeyLabel(it.key);
      b.onclick = () => tap('sc:' + i, it.name);
    } else {
      b.textContent = '＋';
      b.className = 'sc-empty';
      if (scEditMode) {
        b.onclick = () => showScEditor(true);
      } else {
        b.style.visibility = 'hidden';
        b.style.pointerEvents = 'none';
      }
    }
    grid.appendChild(b);
  }
}

/* 控制页：原生横向滚动 + 圆点切换 */
(function () {
  const pager = document.getElementById('pager');
  const dots = document.getElementById('pageDots');
  if (!pager) return;
  const paintDots = function () {
    const idx = Math.round(pager.scrollLeft / (pager.clientWidth || 1));
    if (dots) {
      Array.prototype.forEach.call(dots.children, function (el, i) {
        el.classList.toggle('on', i === idx);
      });
    }
    Array.prototype.forEach.call(document.querySelectorAll('.page-arrow'), function (b) {
      b.hidden = (b.dataset.side === 'l') ? (idx <= 0) : (idx >= 1);
    });
  };
  const goTo = function (i) {
    try {
      pager.scrollTo({ left: i * pager.clientWidth, behavior: 'smooth' });
    } catch (e) {
      pager.scrollLeft = i * pager.clientWidth;
    }
  };
  if (dots) {
    Array.prototype.forEach.call(dots.children, function (el) {
      el.addEventListener('click', function () { goTo(+el.dataset.p); });
    });
  }
  pager.addEventListener('scroll', paintDots, { passive: true });
  window.addEventListener('resize', function () { paintDots(); });
  window.goPager = goTo;
  paintDots();
})();

let scEditing = [];
async function showScEditor(autoRec) {
  pushSub('sc');
  showView('view-sc', 1);
  scEditing = await fetchSc();
  renderScEditor();
  if (autoRec) addScRow();
}
function renderScEditor() {
  const box = document.getElementById('scEdit');
  box.innerHTML = '';
  if (!scEditing.length) {
    box.innerHTML = '<div class="sc-hint">还没有快捷键，点下面「加一条」。</div>';
    return;
  }
  scEditing.forEach((it, i) => box.appendChild(scRowEl(it, i)));
}
function scRowEl(it, i) {
  const parts = String(it.key).split('+').filter(Boolean);
  const mainKey = parts.length ? parts[parts.length - 1] : 'c';
  const modSet = parts.slice(0, -1);

  const row = document.createElement('div');
  row.className = 'sc-row';

  const head = document.createElement('div');
  head.className = 'sc-row-head';
  const nameIn = document.createElement('input');
  nameIn.className = 'font-input';
  nameIn.type = 'text';
  nameIn.maxLength = 12;
  nameIn.value = it.name;
  nameIn.placeholder = '名字';
  nameIn.oninput = () => { scEditing[i].name = nameIn.value; };
  head.appendChild(nameIn);
  const del = document.createElement('button');
  del.className = 'sc-del';
  del.textContent = '删';
  del.onclick = () => { scEditing.splice(i, 1); renderScEditor(); };
  head.appendChild(del);
  row.appendChild(head);

  const modBox = document.createElement('div');
  modBox.className = 'sc-mods';
  SC_MODS.forEach((pair) => {
    const k = pair[0], label = pair[1];
    const b = document.createElement('button');
    b.className = 'sc-mod' + (modSet.indexOf(k) >= 0 ? ' on' : '');
    b.textContent = label;
    b.onclick = () => {
      const on = b.classList.toggle('on');
      const ps = scEditing[i].key.split('+').filter(Boolean);
      const main = ps[ps.length - 1] || 'c';
      let ms = ps.slice(0, -1);
      if (on) { if (ms.indexOf(k) < 0) ms.push(k); }
      else { ms = ms.filter((m) => m !== k); }
      scEditing[i].key = ms.concat(main).join('+');
    };
    modBox.appendChild(b);
  });
  row.appendChild(modBox);

  const pick = document.createElement('select');
  pick.className = 'sc-pick';
  SC_EDIT_KEYS.forEach((pair) => {
    const o = document.createElement('option');
    o.value = pair[0];
    o.textContent = pair[1];
    if (pair[0] === mainKey) o.selected = true;
    pick.appendChild(o);
  });
  pick.onchange = () => {
    const ps = scEditing[i].key.split('+').filter(Boolean);
    const ms = ps.slice(0, -1);
    scEditing[i].key = ms.concat(pick.value).join('+');
  };
  row.appendChild(pick);

  return row;
}
let scRecBusy = false;
async function addScRow() {
  if (scEditing.length >= 32) { flash('最多 32 条'); return; }
  if (scRecBusy) return;
  scRecBusy = true;
  flash('去电脑上按一遍');
  try {
    const r = await fetch('/api/hotkey/rec', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'start' })
    });
    const d = await r.json();
    if (!d.hookOk) { scRecBusy = false; flash('电脑那边钩子没挂上'); return; }
  } catch (e) { scRecBusy = false; flash('连不上电脑'); return; }

  // 电脑那边停手 1.5 秒就自己收尾，这里只等结果
  const keys = await new Promise((resolve) => {
    let n = 0;
    const t = setInterval(async () => {
      n++;
      if (n > 60) { clearInterval(t); resolve([]); return; }
      try {
        const r = await fetch('/api/hotkey/rec', { cache: 'no-store' });
        const d = await r.json();
        if (!d.recording) { clearInterval(t); resolve(d.keys || []); }
      } catch (e) { clearInterval(t); resolve([]); }
    }, 350);
  });
  scRecBusy = false;
  if (!keys.length) { flash('没录到按键'); return; }
  scEditing.push({ name: '新快捷键', key: keys.join('+') });
  renderScEditor();
  flash('录到了 ' + keys.join('+') + '，改个名字再保存');
  requestAnimationFrame(() => {
    const rows = document.querySelectorAll('#scEdit .sc-row');
    const last = rows[rows.length - 1];
    const inp = last && last.querySelector('input');
    if (inp) { inp.focus(); inp.select(); }
  });
}
async function saveSc() {
  try {
    const r = await fetch('/api/shortcuts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(scEditing)
    });
    const j = await r.json();
    if (!j.ok) { flash('保存失败：' + (j.error || '未知')); return; }
    flash('已保存');
    paintSc();
  } catch (e) { flash('连不上电脑'); }
}

function showMain() { goTab(2); }
function showBg() {
  pushSub('bg');
  showView('view-bg', 1);
  bgEdit = loadBg();
  applyBg();
}
let lastAction = Date.now();
async function tap(id, label) {
  lastAction = Date.now();
  buzzNow(55);
  const ctl = new AbortController();
  const to = setTimeout(function () { try { ctl.abort(); } catch (e) {} }, 4000);
  try {
    const r = await fetch('/api/do?id=' + encodeURIComponent(id), {
      method: 'POST', signal: ctl.signal
    });
    clearTimeout(to);
    const j = await r.json();
    flash(j.ok ? label : ('失败：' + (j.error || '未知')));
  } catch (e) {
    clearTimeout(to);
    flash('连不上电脑');
  }
}
(async () => {
  const grid = document.getElementById('grid');
  let acts = null;
  try {
    const r = await fetch('/api/actions');
    acts = await r.json();
  } catch (e) { acts = null; }
  // 没连上电脑时用内置清单，界面照常显示按钮
  if (!acts || !Object.keys(acts).length) acts = window.FALLBACK_ACTIONS || {};
  const ids = Object.keys(acts);
  // 上一首/播放/下一首并进同一块玻璃，其余留在网格里
  const transport = document.getElementById('transport');
  const volume = document.getElementById('volume');
  const IN_TRANSPORT = ['prev', 'play', 'next'];
  for (const id of ids) {
    const a = acts[id];
    // 音量加减改由滑块来调，不再生成按钮
    if (id === 'volup' || id === 'voldown') continue;
    const b = document.createElement('button');
    if (a.icon) {
      const sp = document.createElement('span');
      sp.className = 'btn-icon';
      sp.style.setProperty('--ico', "url('ic_" + a.icon + ".png')");
      b.appendChild(sp);
    } else {
      const sp = document.createElement('span');
      sp.textContent = a.label;
      b.appendChild(sp);
      b.style.display = 'flex';
      b.style.alignItems = 'flex-start';
      b.style.justifyContent = 'flex-start';
      b.style.textAlign = 'left';
    }
    b.dataset.id = id;
    if (id === 'lock') b.className = 'wide';
    b.onclick = () => tap(id, a.label);
    if (transport && IN_TRANSPORT.indexOf(id) >= 0) transport.appendChild(b);
    else if (volume && id === 'mute') volume.insertBefore(b, volume.firstChild);
    else grid.appendChild(b);
  }
  // 固定成「上一首、播放、下一首」
  if (transport) {
    IN_TRANSPORT.forEach(function (id) {
      const el = transport.querySelector('[data-id="' + id + '"]');
      if (el) transport.appendChild(el);
    });
  }
  refreshState();
  setInterval(refreshState, 500);
  paintSc();
  // 音量滑块：走系统真实音量 0~100，拖动只改显示，松手才发一次
  const volTrack = document.getElementById('volTrack');
  const volKnob = document.getElementById('volKnob');
  const volFill = document.getElementById('volFill');
  if (volTrack && volKnob) {
    let volPct = 0, vDragging = false;
    const paintVol = (p, doBuzz) => {
      const next = Math.max(0, Math.min(100, Math.round(p)));
      if (doBuzz && next !== volPct) buzzNow(8);
      volPct = next;
      const w = Math.max(0, volTrack.clientWidth - volKnob.offsetWidth);
      volKnob.style.left = (w * volPct / 100).toFixed(1) + 'px';
      if (volFill) volFill.style.width = volPct + '%';
    };
    const pctAt = (cx) => {
      const r = volTrack.getBoundingClientRect();
      const w = Math.max(1, volTrack.clientWidth - volKnob.offsetWidth);
      return ((cx - r.left - volKnob.offsetWidth / 2) / w) * 100;
    };
    const syncVol = async () => {
      try {
        const r = await fetch('/api/volume', { cache: 'no-store' });
        const d = await r.json();
        if (typeof d.v === 'number' && d.v >= 0) paintVol(d.v);
      } catch (e) {}
    };
    const pushVol = async () => {
      try {
        await fetch('/api/volume?v=' + volPct, { cache: 'no-store' });
      } catch (e) {}
    };
    let lastPush = 0;
    const pushVolThrottled = () => {
      const now = Date.now();
      if (now - lastPush < 60) return;
      lastPush = now;
      pushVol();
    };
    volTrack.addEventListener('pointerdown', (e) => {
      vDragging = true;
      try { volTrack.setPointerCapture(e.pointerId); } catch (err) {}
      paintVol(pctAt(e.clientX), true);
      lastPush = 0;
      pushVolThrottled();
    });
    volTrack.addEventListener('pointermove', (e) => {
      if (!vDragging) return;
      paintVol(pctAt(e.clientX), true);
      pushVolThrottled();
    });
    const vEnd = () => {
      if (!vDragging) return;
      vDragging = false;
      pushVol();
    };
    volTrack.addEventListener('pointerup', vEnd);
    volTrack.addEventListener('pointercancel', vEnd);
    window.addEventListener('resize', () => paintVol(volPct));
    window.syncVol = syncVol;
    setTimeout(syncVol, 400);
  }
})();

// 播放中显示暂停图标，暂停中显示播放图标；10 秒没动过就回到组合图标
async function refreshState() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();
    const img = document.querySelector('[data-id="play"] .btn-icon');
    if (!img) return;
    let want;
    if (Date.now() - lastAction > 10000) {
      want = 'ic_combo.png';
    } else {
      want = s.playing ? 'ic_pause.png' : 'ic_play.png';
    }
    const wantUrl = "url('" + want + "')";
    if (img.style.getPropertyValue('--ico') !== wantUrl) img.style.setProperty('--ico', wantUrl);

    // 静音按钮跟着系统真实状态走
    const mimg = document.querySelector('[data-id="mute"] .btn-icon');
    if (mimg) {
      const wantM = s.muted ? 'ic_mute.png' : 'ic_mute_on.png';
      const wantMUrl = "url('" + wantM + "')";
      if (mimg.style.getPropertyValue('--ico') !== wantMUrl) mimg.style.setProperty('--ico', wantMUrl);
    }
  } catch (e) { /* 连不上就保持原样 */ }
}
// 关于页：滚动进度 → 中间那层玻璃的模糊（线性）
(function () {
  const v = document.getElementById('view-about');
  if (!v) return;
  const body = v.querySelector('.about-body');
  if (!body) return;
  const RANGE = 300;   // 滚到这里玻璃就完全糊满
  const upd = function () {
    const p = Math.max(0, Math.min(1, body.scrollTop / RANGE));
    v.style.setProperty('--aboutP', p.toFixed(3));
  };
  body.addEventListener('scroll', upd, { passive: true });
  upd();
})();
// 启动定位到底部导航的「主页」
paintNav();
showView('view-home');
refreshHome();
// 自检：启动后试震一次，方便排查桥是否接通
setTimeout(function () {
  try {
    if (window.AndroidBridge && window.AndroidBridge.buzz) window.AndroidBridge.buzz(60);
    else console.log('AndroidBridge missing');
  } catch (e) { console.log('buzz err ' + e); }
}, 1500);
</script>
<div class="disc-mask" id="discMask">
  <div class="disc-card">
    <div class="disc-title">免责声明</div>
    <div class="disc-body">
      <p><b>网络限制</b>：本软件采用局域网明文端口直连，数据未加密。严禁在公共 Wi-Fi（如咖啡厅、公司网络）下使用，以免控制指令被他人截获。</p>
      <p><b>录入提示</b>：仅在您主动点击"新建快捷键"时，软件才会识别按键。请勿在录入状态下输入密码等敏感信息，因个人误操作导致的隐私泄露，开发者不承担责任。</p>
      <p><b>安全误报</b>：因软件涉及端口通信与模拟按键，且无商业签名，可能会被杀毒软件误报，请自行判断信任。</p>
      <p><b>免责声明</b>：本软件为个人开源免费项目，按"原样"提供，不对使用过程中产生的任何直接或间接损失（如系统故障、隐私泄露）负责。</p>
    </div>
    <div class="disc-warn" id="discWarn">需要同意以上条款才能使用本软件。</div>
    <div class="disc-btns">
      <button class="disc-no" id="discNo">不同意</button>
      <button class="disc-yes" id="discYes">我同意</button>
    </div>
  </div>
</div>
<script>
(function () {
  var KEY = 'dshRemoteDisc';
  var mask = document.getElementById('discMask');
  if (!mask) return;
  if (/[?&]disc=off/.test(location.search)) mask.style.display = 'none';
  var agreed = false;
  try { agreed = localStorage.getItem(KEY) === '1'; } catch (e) {}
  if (agreed) mask.style.display = 'none';
  var yes = document.getElementById('discYes');
  if (yes) yes.addEventListener('click', function () {
    try { localStorage.setItem(KEY, '1'); } catch (e) {}
    mask.style.display = 'none';
  });
  var no = document.getElementById('discNo');
  if (no) no.addEventListener('click', function () {
    var w = document.getElementById('discWarn');
    if (w) w.style.display = 'block';
  });
})();
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/actions":
            slim = {}
            for k, v in ACTIONS.items():
                item = {"label": v["label"]}
                if v.get("icon"):
                    item["icon"] = v["icon"]
                slim[k] = item
            return self._send(200, json.dumps(slim, ensure_ascii=False))
        if u.path == "/api/shortcuts":
            return self._send(200, json.dumps(load_shortcuts(), ensure_ascii=False))
        if u.path == "/api/dbg":
            msg = (parse_qs(u.query or "").get("m") or [""])[0]
            api_log("DBG " + msg[:300])
            return self._send(200, "{}")
        if u.path == "/api/hotkey/rec":
            return self._send(200, json.dumps({
                "recording": bool(REC["on"]),
                "hookOk": bool(REC["hookOk"]),
                "keys": list(REC["keys"]),
            }, ensure_ascii=False))
        if u.path == "/api/volume":
            qs = parse_qs(u.query or "")
            if "v" in qs:
                try:
                    got = vol_set(float(qs["v"][0]))
                except Exception:
                    got = -1
                return self._send(200, json.dumps({"v": got}))
            return self._send(200, json.dumps({"v": vol_get()}))
        if u.path == "/api/state":
            return self._send(200, json.dumps({
                "playing": bool(MEDIA["playing"]),
                "muted": bool(MEDIA.get("muted", False)),
            }))
        if u.path == "/bg":
            want_w = "1" in parse_qs(u.query or "").get("w", [])
            names = ("bg_w.jpg", "bg.jpg", "bg_c.jpg") if want_w else ("bg.jpg", "bg_w.jpg", "bg_c.jpg")
            for name in names:
                fp = os.path.join(_RES_DIR, name)
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        return self._send(200, f.read(), "image/jpeg")
            return self._send(404, json.dumps({"ok": False, "error": "no bg"}))
        if u.path == "/api/wallpapers":
            items = []
            try:
                for fn in sorted(os.listdir(WALL_DIR)):
                    if fn.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                        items.append(fn)
            except Exception:
                pass
            return self._send(200, json.dumps({"items": items}, ensure_ascii=False))
        if u.path.startswith("/wallpaper/"):
            name = os.path.basename(u.path[len("/wallpaper/"):])
            fp = os.path.join(WALL_DIR, name)
            if os.path.isfile(fp):
                ext = name.lower().rsplit(".", 1)[-1]
                ctype = "image/png" if ext == "png" else ("image/webp" if ext == "webp" else "image/jpeg")
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), ctype)
            return self._send(404, json.dumps({"ok": False, "error": "no wallpaper"}))
        if u.path.startswith("/icon/"):
            name = os.path.basename(u.path[len("/icon/"):])
            fp = os.path.join(ICON_DIR, name + ".png")
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            return self._send(404, json.dumps({"ok": False, "error": "no icon"}))
        return self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/hotkey/rec":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n > 0 else b"{}"
                req = json.loads(raw.decode("utf-8") or "{}")
                act = str(req.get("action") or "").strip().lower()
                if act == "start":
                    ok = rec_start()
                    api_log("rec start hookOk=%s" % ok)
                    return self._send(200, json.dumps(
                        {"ok": True, "hookOk": bool(ok)}, ensure_ascii=False))
                if act == "stop":
                    keys = rec_stop()
                    api_log("rec stop keys=%s" % "+".join(keys))
                    return self._send(200, json.dumps(
                        {"ok": True, "keys": keys, "key": "+".join(keys)},
                        ensure_ascii=False))
                return self._send(400, json.dumps(
                    {"ok": False, "error": "action 只能是 start / stop"},
                    ensure_ascii=False))
            except Exception as e:
                REC["on"] = False
                return self._send(400, json.dumps(
                    {"ok": False, "error": str(e)}, ensure_ascii=False))
        if u.path == "/api/shortcuts":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n > 0 else b"[]"
                items = json.loads(raw.decode("utf-8"))
                if not isinstance(items, list):
                    raise ValueError("格式不对")
                clean = []
                for it in items[:MAX_SHORTCUTS]:
                    if not isinstance(it, dict):
                        continue
                    k = str(it.get("key") or "").strip().lower()
                    if not k:
                        continue
                    clean.append({
                        "name": str(it.get("name") or "快捷键")[:12],
                        "key": k,
                    })
                save_shortcuts(clean)
                return self._send(200, json.dumps(
                    {"ok": True, "items": clean}, ensure_ascii=False))
            except Exception as e:
                return self._send(400, json.dumps(
                    {"ok": False, "error": str(e)}, ensure_ascii=False))
        if u.path != "/api/do":
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        qs = parse_qs(u.query)
        aid = (qs.get("id") or [""])[0]

        # 自定义快捷键：id 形如 sc:3，指第 3 个
        if aid.startswith("sc:"):
            try:
                idx = int(aid[3:])
                items = load_shortcuts()
                if idx < 0 or idx >= len(items):
                    raise ValueError("没有这个快捷键")
                item = items[idx]
                api_log("sc idx=%d name=%s key=%s" % (idx, item["name"], item["key"]))
                run_shortcut(item["key"])
                api_log("sc ok")
                return self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
            except Exception as e:
                api_log("sc ERR %r" % (e,))
                return self._send(400, json.dumps(
                    {"ok": False, "error": str(e)}, ensure_ascii=False))

        act = ACTIONS.get(aid)
        if not act:
            return self._send(400, json.dumps({"ok": False, "error": "未知按钮"}, ensure_ascii=False))
        try:
            if act["kind"] == "media":
                vk_name = act["vk"]
                # 播放/切歌优先走媒体会话（前台后台都管用），接不上再退回模拟按键
                if vk_name in SMTC_MAP and smtc_cmd(SMTC_MAP[vk_name]):
                    pass
                else:
                    tap_vk(VK[vk_name])
            elif act["kind"] == "hotkey":
                hotkey(act["keys"])
            elif act["kind"] == "run":
                subprocess.Popen(act["cmd"], shell=True)
            return self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
        except Exception as e:
            return self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    start_media_pollers()
    # 监听全网卡：别的手机插 USB 开共享后，走 192.168.42.129 这一类地址也能连上
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"listening on 0.0.0.0:{PORT}")
    srv.serve_forever()
