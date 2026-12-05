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


def hotkey(keys):
    """keys: ['ctrl','alt','z'] 这样的列表"""
    mods = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
    codes = []
    for k in keys:
        k = k.lower()
        if k in mods:
            codes.append(mods[k])
        elif len(k) == 1:
            codes.append(ord(k.upper()))
        else:
            codes.append(getattr(ctypes.wintypes, k, 0x5A))
    for c in codes:
        user32.keybd_event(c, 0, 0, 0)
    time.sleep(0.03)
    for c in reversed(codes):
        user32.keybd_event(c, 0, 2, 0)


# ---------------- 按钮表 ----------------
# kind: media / hotkey / run
ACTIONS = {
    "play":   {"label": "播放/暂停", "kind": "media", "vk": "playpause", "icon": "play"},
    "next":   {"label": "下一首",   "kind": "media", "vk": "next", "icon": "next"},
    "prev":   {"label": "上一首",   "kind": "media", "vk": "prev", "icon": "prev"},
    "mute":   {"label": "静音",     "kind": "media", "vk": "mute", "icon": "mute_on"},
    "volup":  {"label": "音量 +",   "kind": "media", "vk": "volup"},
    "voldown": {"label": "音量 −",  "kind": "media", "vk": "voldown"},
    "pause_all": {"label": "暂停全部", "kind": "hotkey", "keys": ["ctrl", "alt", "p"]},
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
  body { margin:0; color:var(--txt, #e8ecef); height:100vh;
         background:#0b0e13 url('/bg') 50% center/cover no-repeat fixed;
         display:flex; flex-direction:column;
         font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }
  header { padding:18px 62px 10px 20px; font-size:.88em; color:var(--txt,#8b96a0); opacity:.62; letter-spacing:.5px; flex:none; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; padding:0 16px 24px;
          flex:1; align-content:center; }
  button { position:relative; overflow:hidden;
           border:1px solid rgba(255,255,255,0.40); color:var(--txt, #f8fafc);
           background:rgba(255,255,255,var(--btnA,0.015));
           -webkit-backdrop-filter:blur(calc(var(--btnBlur,5px) * var(--btnA,0.02) / 0.02)) saturate(130%);
           backdrop-filter:blur(calc(var(--btnBlur,5px) * var(--btnA,0.02) / 0.02)) saturate(130%);
           box-shadow:inset 0 1px 0 rgba(255,255,255,0.55),
                      inset 0 -1px 0 rgba(255,255,255,0.10),
                      inset 1px 0 0 rgba(255,255,255,0.18),
                      inset -1px 0 0 rgba(255,255,255,0.18),
                      0 6px 18px rgba(0,0,0,0.10);
           border-radius:16px; padding:26px 10px; font-size:1em;
           font-weight:var(--fw, 500); transition:transform .06s, background .12s; }
  button::after { content:''; position:absolute; inset:0; border-radius:inherit;
                  pointer-events:none;
                  background:linear-gradient(128deg,
                    rgba(255,255,255,0.34) 0%,
                    rgba(255,255,255,0.10) 22%,
                    rgba(255,255,255,0) 46%,
                    rgba(255,255,255,0) 72%,
                    rgba(255,255,255,0.12) 100%); }
  button:active { transform:scale(.93);
                  background:rgba(255,255,255,0.14);
                  box-shadow:inset 0 2px 8px rgba(0,0,0,0.22),
                             inset 0 1px 0 rgba(255,255,255,0.35); }
  /* 图标压在按钮下层，由按钮的磨砂玻璃把它糊掉 */
  .btn-icon { position:relative; z-index:0; height:38px; width:38px; display:block;
              margin:0 auto; pointer-events:none; background:none;
              background-color:var(--icoColor,var(--txt,#f8fafc));
              -webkit-mask:var(--ico) center / contain no-repeat;
                      mask:var(--ico) center / contain no-repeat; }
  .grid > button > span { position:relative; z-index:3; }
  .wide { grid-column:1 / -1; }
  /* 控制页按钮里的字稍微小一点（主页的不动） */
  .grid > button { font-size:.87em; }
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
    button[data-id="pause_all"] { order:7; }
    button[data-id="lock"]      { order:8; }
  }
  .view { flex:1; display:flex; flex-direction:column; min-height:0;
          position:relative; z-index:1; }
  .settings-body { flex:1; display:grid; grid-template-columns:1fr 1fr; gap:12px;
                   padding:0 16px 16px; align-content:start; overflow:auto; }
  .empty { grid-column:1 / -1; text-align:center; color:var(--txt,#5a646d); opacity:.7; font-size:14px; padding:40px 0; }
  .back-btn { margin:0 16px 24px; flex:none; }
  .set-item { grid-column:1 / -1; padding:22px 18px; font-size:16px; text-align:left; }
  /* 字体设置页 */
  .font-body { flex:1; padding:6px 18px 0; overflow:auto; }
  .font-row { display:flex; align-items:center; gap:12px; padding:18px 4px;
              font-size:.88em; color:var(--txt,#e8eef4); }
  .font-row input[type=range] { flex:1; accent-color:#8fd0ff; }
  .font-val { min-width:52px; text-align:right; color:var(--txt,#f8fafc); opacity:.72; }
  .font-seg { display:flex; gap:10px; padding:4px 0 18px; }
  .font-seg button { flex:1; padding:14px 6px; font-size:.88em; border-radius:12px; }
  .font-seg button.on { background:rgba(255,255,255,0.30); border-color:rgba(255,255,255,0.78); }
  .font-label { min-width:64px; }
  .font-input { flex:1; height:46px; padding:0 14px; border-radius:12px;
                border:1px solid rgba(255,255,255,0.35);
                background:rgba(255,255,255,0.10); color:var(--txt,#f8fafc);
                font-size:.88em; outline:none; }
  .font-input::placeholder { color:rgba(255,255,255,0.45); }
  .font-input:focus { border-color:rgba(255,255,255,0.75);
                      background:rgba(255,255,255,0.16); }
  .bg-stage { flex:1; margin:0 16px; border-radius:16px; background:transparent;
              border:1px dashed rgba(255,255,255,0.30);
              display:flex; align-items:center; justify-content:center;
              font-size:13px; color:var(--txt,#f8fafc); opacity:.65;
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
  .apply-btn { margin:12px 16px 6px; padding:15px; font-size:15px; font-weight:600;
               border-radius:13px; border-color:rgba(150,195,255,0.45);
               background:linear-gradient(158deg, rgba(58,104,178,0.78), rgba(40,74,132,0.66)); }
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
                border:1px solid rgba(255,255,255,0.40); color:var(--txt,#f8fafc);
                background:rgba(255,255,255,0.015);
                -webkit-backdrop-filter:blur(3px) saturate(130%);
                backdrop-filter:blur(3px) saturate(130%);
                box-shadow:inset 0 1px 0 rgba(255,255,255,0.55),
                           inset 0 -1px 0 rgba(255,255,255,0.10),
                           inset 1px 0 0 rgba(255,255,255,0.18),
                           inset -1px 0 0 rgba(255,255,255,0.18),
                           0 6px 18px rgba(0,0,0,0.10);
                display:flex; align-items:center; justify-content:center; }
  .corner-btn img { width:22px; height:22px; display:block; pointer-events:none; }
  /* 底部四档滑块导航 */
  .nav { position:fixed; left:14px; right:14px; bottom:16px; height:56px;
         display:flex; align-items:center; z-index:60;
         touch-action:none;
         -webkit-user-select:none; user-select:none;
         -webkit-tap-highlight-color:transparent;
         transition:height .12s ease-out, transform .09s ease-out;
         border:1px solid rgba(255,255,255,0.40);
         border-radius:28px; background:rgba(255,255,255,var(--navA,0.015));
         -webkit-backdrop-filter:blur(calc(3px * var(--navA,0.02) / 0.14)) saturate(130%);
         backdrop-filter:blur(calc(3px * var(--navA,0.02) / 0.02)) saturate(130%);
         box-shadow:inset 0 1px 0 rgba(255,255,255,0.55),
                    inset 0 -1px 0 rgba(255,255,255,0.10),
                    0 6px 18px rgba(0,0,0,0.10); }
  .nav-knob { position:absolute; top:5px; left:5px; height:46px; width:calc((100% - 10px) / 4);
              border-radius:23px; pointer-events:none;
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
  .nav-knob.press { z-index:3;
                    background:rgb(var(--knobRGB,255 255 255) / calc(var(--knobA,0.09) * 2.6));
                    box-shadow:0 10px 26px rgba(0,0,0,0.20),
                               inset 0 1px 0 rgba(255,255,255,0.65),
                               inset 0 -1px 0 rgba(255,255,255,0.14); }
  /* 按下时整条导航压扁一点，滑块放大后不会顶出栏外 */
  .nav.press-nav { height:52px; }
  .nav.press-nav .nav-item { height:52px; }
  .nav-item { flex:1; height:56px; padding:0; border:0; background:none; box-shadow:none;
              color:var(--navIco, var(--txt, #f8fafc)); font-size:.82em; font-weight:var(--fw, 500); z-index:1;
              touch-action:none;
              -webkit-user-select:none; user-select:none;
              -webkit-tap-highlight-color:transparent;
              display:flex; align-items:center; justify-content:center;
              overflow:visible; }
  .nav-item::after { display:none; }
  /* 导航条的文字按钮不要吃全局按下样式，否则会出现一块白色 */
  .nav-item:active { transform:none; background:none; box-shadow:none; }
  .nav-item.on { font-weight:700; }
  body { padding-bottom:88px; font-size:var(--fs, 17px);
         font-family:var(--ff, system-ui, -apple-system, "PingFang SC", "Noto Sans CJK SC", sans-serif); }
  .about-body { padding:10px 22px; }
  .about-name { font-size:26px; font-weight:700; color:var(--txt,#f8fafc); margin-bottom:6px; }
  .about-logo { display:block; height:130px; width:auto; margin:0 auto 14px;
                filter:drop-shadow(0 4px 14px rgba(0,0,0,0.35)); }
  .about-ver { font-size:14px; color:var(--txt,#f8fafc); opacity:.80; margin-bottom:18px; }
  .about-text { font-size:15px; line-height:1.7; color:var(--txt,#f8fafc); opacity:.92; }

  .about-dino { font-family:'Courier New',Consolas,monospace; font-size:10px; line-height:1.0; letter-spacing:0; color:var(--txt,#f8fafc); opacity:.85; margin:18px 0 0 0; white-space:pre; text-align:left; }
  .home-body { padding:10px 18px; }
  .home-card { border:1px solid rgba(255,255,255,0.40); border-radius:18px;
               background:rgba(255,255,255,0.015);
               -webkit-backdrop-filter:blur(3px) saturate(130%);
               backdrop-filter:blur(3px) saturate(130%);
               box-shadow:inset 0 1px 0 rgba(255,255,255,0.55),
                          inset 0 -1px 0 rgba(255,255,255,0.10),
                          0 6px 18px rgba(0,0,0,0.10);
               padding:16px 20px; }
  .home-line { display:flex; justify-content:space-between; align-items:baseline;
               padding:11px 0; font-size:16px; color:var(--txt,#f8fafc); }
  .home-line + .home-line { border-top:1px solid rgba(255,255,255,0.22); }
  .home-line b { font-weight:600; }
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
  <div class="about-ver">版本 2.0</div>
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
</div>
</div>
<div class="view" id="view-home" style="display:none">
<header>主页</header>
<div class="home-body">
  <div class="home-card">
    <div class="home-line"><span>电脑</span><b id="homeConn">未连接</b></div>
    <div class="home-line"><span>播放</span><b id="homePlaying">—</b></div>
    <div class="home-line"><span>声音</span><b id="homeMuted">—</b></div>
  </div>
</div>
</div>
<div class="view" id="view-main">
<header></header>
<div class="grid" id="grid"></div>
</div>
<div class="view" id="view-settings" style="display:none">
<header>设置</header>
<div class="settings-body" id="settings-body">
  <button class="set-item" onclick="showConn()">连接</button>
  <button class="set-item" onclick="showBg()">背景</button>
  <button class="set-item" onclick="showFont()">颜色</button>
</div>
<button class="back-btn" onclick="showMain()">返回</button>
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
           placeholder="#f8fafc　或　248,250,252">
  </div>
  <div class="font-row">
    <span class="font-label">图标</span>
    <input class="font-input" id="icoIn" type="text" spellcheck="false"
           placeholder="#f8fafc">
  </div>
  <div class="font-row">
    <span class="font-label">底栏图形</span>
    <input class="font-input" id="navIcoIn" type="text" spellcheck="false"
           placeholder="#f8fafc">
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
    <span class="font-label">底栏玻璃</span>
    <input type="range" id="navARange" min="0" max="25" step="1" value="2">
    <span class="font-val" id="navAVal">2%</span>
  </div>
  <div class="font-row">
    <span class="font-label">滑块玻璃</span>
    <input type="range" id="knobARange" min="0" max="60" step="1" value="9">
    <span class="font-val" id="knobAVal">9%</span>
  </div>
</div>
<button class="back-btn" onclick="showSettings()">返回</button>
</div>
<div class="view" id="view-conn" style="display:none">
<header>连接电脑</header>
<div class="font-body">
  <div class="font-row">
    <span class="font-label">地址</span>
    <input class="font-input" id="connIn" type="text" spellcheck="false"
           placeholder="192.168.1.100:8760">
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
<button class="back-btn" onclick="showSettings()">返回</button>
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
<button class="back-btn" onclick="showSettings()">返回</button>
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
  st.backgroundImage = v.img ? 'url("' + v.img + '")' : "url('/bg')";
  st.backgroundSize = v.scale + '% auto';
  st.backgroundPosition = v.x + '% ' + v.y + '%';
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
  document.getElementById('view-settings').style.display = 'none';
  document.getElementById('view-bg').style.display = 'flex';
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
let tabIdx = 2;
function paintNav() {
  const nav = document.getElementById('nav');
  const knob = document.getElementById('navKnob');
  const place = () => {
    if (!nav || !knob) return;
    const w = (nav.clientWidth - 10) / 4;
    if (w > 0) knob.style.left = (5 + tabIdx * w) + 'px';
  };
  place();
  requestAnimationFrame(place);
  document.querySelectorAll('.nav-item').forEach((el) => {
    el.classList.toggle('on', +el.dataset.tab === tabIdx);
  });
}
// 底部导航可以按住左右拖着走，松手吸附到最近一档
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
    knob.style.transform = 'translateY(-3px) scale(' + sx.toFixed(3) + ',' + sy.toFixed(3) + ')';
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
    nav.style.transform = 'scaleX(1)';
    knob.classList.remove('press');
    nav.classList.remove('press-nav');
    knob.style.transition = '';
    const w = stepW();
    if (w > 0) {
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
function showView(id) {
  TABS.concat('view-bg', 'view-font', 'view-conn').forEach((v) => {
    const el = document.getElementById(v);
    if (el) el.style.display = (v === id) ? 'flex' : 'none';
  });
}
function goTab(i) {
  const bgV = document.getElementById('view-bg');
  const fontV = document.getElementById('view-font');
  const subOpen = (bgV.style.display === 'flex') || (fontV.style.display === 'flex');
  // 停在同一档、而且正开着设置子页时，别把子页关掉
  if (i === tabIdx && subOpen) { paintNav(); return; }
  const changed = (i !== tabIdx);
  // 切到别处时，子页一律收起来
  bgV.style.display = 'none';
  fontV.style.display = 'none';
  const connV = document.getElementById('view-conn');
  if (connV) connV.style.display = 'none';
  tabIdx = i;
  showView(TABS[i]);
  paintNav();
  if (changed) { bgEdit = null; applyBg(); }
  if (i === 1) refreshHome();
}
async function refreshHome() {
  const conn = document.getElementById('homeConn');
  const pl = document.getElementById('homePlaying');
  const mu = document.getElementById('homeMuted');
  if (!conn) return;
  try {
    const r = await fetch('/api/state', { cache: 'no-store' });
    const s = await r.json();
    conn.textContent = '已连接';
    pl.textContent = s.playing ? '播放中' : '已暂停';
    mu.textContent = s.muted ? '静音' : '有声';
  } catch (e) {
    conn.textContent = '未连接';
    pl.textContent = '—';
    mu.textContent = '—';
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
  document.getElementById('view-settings').style.display = 'none';
  document.getElementById('view-conn').style.display = 'flex';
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
const FONT_KEY = 'rc_font';
let fontCfg = { size: 17, weight: 500, color: '#f8fafc' };
try {
  const s = JSON.parse(localStorage.getItem(FONT_KEY) || '{}');
  if (s.size) fontCfg.size = s.size;
  if (s.weight) fontCfg.weight = s.weight;
  if (s.color) fontCfg.color = s.color;
} catch (e) {}

/* ---------- 皮肤：图标 / 玻璃 / 滑块，各自独立 ---------- */
const SKIN_KEY = 'rc_skin';
let skin = { ico: '', navIco: '', knob: '#ffffff',
             btnA: 2, btnBlur: 2.5, navA: 2, knobA: 9 };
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
  r.setProperty('--navA', (skin.navA / 100).toFixed(3));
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
  r.setProperty('--txt', fontCfg.color || '#f8fafc');
  applySkin();
}
function saveFont() {
  try { localStorage.setItem(FONT_KEY, JSON.stringify(fontCfg)); } catch (e) {}
}
// 接受 #RGB / #RRGGBB / rgb(r,g,b) / 248,250,252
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
  txt('navAVal', skin.navA + '%');
  txt('knobAVal', skin.knobA + '%');
}
function showFont() {
  document.getElementById('view-settings').style.display = 'none';
  document.getElementById('view-font').style.display = 'flex';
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
  bindColor('icoIn', 'ico', '#f8fafc');
  bindColor('navIcoIn', 'navIco', '#f8fafc');
  bindColor('knobIn', 'knob', '#ffffff');

  // 四个玻璃滑块
  const bindRange = (id, valId, key, unit) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', function () {
      skin[key] = +el.value;
      const v = document.getElementById(valId);
      if (v) v.textContent = unit === 'px' ? (+skin[key]).toFixed(2) + unit : skin[key] + unit;
      applySkin();
    });
    el.addEventListener('change', saveSkin);
  };
  bindRange('btnARange', 'btnAVal', 'btnA', '%');
  bindRange('btnBlurRange', 'btnBlurVal', 'btnBlur', 'px');
  bindRange('navARange', 'navAVal', 'navA', '%');
  bindRange('knobARange', 'knobAVal', 'knobA', '%');

  applyFont();
})();
function showMain() { goTab(2); }
function showBg() {
  document.getElementById('view-settings').style.display = 'none';
  document.getElementById('view-bg').style.display = 'flex';
  bgEdit = loadBg();
  applyBg();
}
let lastAction = Date.now();
async function tap(id, label) {
  lastAction = Date.now();
  buzzNow(55);
  try {
    const r = await fetch('/api/do?id=' + encodeURIComponent(id), { method: 'POST' });
    const j = await r.json();
    flash(j.ok ? label : ('失败：' + (j.error || '未知')));
  } catch (e) { flash('连不上电脑'); }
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
  // 竖屏两列排布：把「下一首」和「静音」对调，第一行右侧是静音、第二行右侧是下一首
  if (window.matchMedia && window.matchMedia('(orientation: portrait)').matches) {
    const iN = ids.indexOf('next'), iM = ids.indexOf('mute');
    if (iN >= 0 && iM >= 0) { const t = ids[iN]; ids[iN] = ids[iM]; ids[iM] = t; }
  }
  for (const id of ids) {
    const a = acts[id];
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
    if (id === 'lock' || id === 'pause_all') b.className = 'wide';
    b.onclick = () => tap(id, a.label);
    grid.appendChild(b);
  }
  refreshState();
  setInterval(refreshState, 500);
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
// 启动定位到底部导航的「控制」
paintNav();
showView('view-main');
// 自检：启动后试震一次，方便排查桥是否接通
setTimeout(function () {
  try {
    if (window.AndroidBridge && window.AndroidBridge.buzz) window.AndroidBridge.buzz(60);
    else console.log('AndroidBridge missing');
  } catch (e) { console.log('buzz err ' + e); }
}, 1500);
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
        if u.path == "/api/state":
            return self._send(200, json.dumps({
                "playing": bool(MEDIA["playing"]),
                "muted": bool(MEDIA.get("muted", False)),
            }))
        if u.path == "/bg":
            for name in ("bg_w.jpg", "bg_c.jpg", "bg.jpg"):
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
        if u.path != "/api/do":
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        qs = parse_qs(u.query)
        aid = (qs.get("id") or [""])[0]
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
