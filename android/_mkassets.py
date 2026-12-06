# 把服务端页面转成可离线运行的 assets/index.html，并把素材平铺进 APK。
# 注意：aapt2 在 Windows 上会把子目录写成 "assets/icon\play.png"（反斜杠），
# Android 侧就找不到 assets/icon/play.png。所以这里全部平铺在 assets 根下。
import os, re, shutil, urllib.request

# 这个脚本所在目录就是 Android 工程根；图标/壁纸在仓库根的 pc/ 下
ROOT = os.path.dirname(os.path.abspath(__file__))
PC = os.path.join(os.path.dirname(ROOT), 'pc')
ASSETS = os.path.join(ROOT, 'assets')

html = urllib.request.urlopen(
    'http://127.0.0.1:%s/' % os.environ.get('MR_PORT', '8760'),
    timeout=10).read().decode('utf-8')
print('源页面字节:', len(html))

# --- 图标：ic_<name>.png ---
html = re.sub(r"'/icon/([A-Za-z0-9_]+)'", r"'ic_\1.png'", html)
html = re.sub(r'"/icon/([A-Za-z0-9_]+)"', r'"ic_\1.png"', html)
html = html.replace("img.src = '/icon/' + a.icon;", "img.src = 'ic_' + a.icon + '.png';")

# --- 背景 ---
html = html.replace("url('/bg')", "url('bg.jpg')")

# --- 壁纸：wp_<原文件名> ---
html = html.replace("'/wallpaper/", "'wp_")
html = html.replace('"/wallpaper/', '"wp_')

# --- API 前缀 ---
html = html.replace("fetch('/api/", "fetch(API + '/api/")

# --- 壁纸列表改成本地内置，离线也能选 ---
old_list = ("    const r = await fetch(API + '/api/wallpapers', { cache: 'no-store' });\n"
            "    const d = await r.json();\n"
            "    const items = d.items || [];")
new_list = "    const items = (window.WALLS || []);"
if old_list not in html:
    print('警告：壁纸列表那段没匹配上，需要手工检查')
else:
    html = html.replace(old_list, new_list)
    print('壁纸列表已改成本地内置')

# 壁纸图片路径 服务器 /wallpaper/x -> 本地平铺 wp_x
html = html.replace("url('/wallpaper/\" + n + \"')", "url('wp_\" + n + \"')")
html = html.replace("'/wallpaper/' + n", "'wp_' + n")

# --- 注入 API 与内置壁纸清单 ---
walls = sorted(f for f in os.listdir(os.path.join(PC, 'wallpapers'))
               if f.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')))
walls_js = '[' + ','.join('"%s"' % w for w in walls) + ']'

# 内置动作清单：没连电脑时按钮也得显示出来
import json
acts_js = json.dumps({
    "play":      {"label": "播放/暂停", "icon": "play"},
    "next":      {"label": "下一首",   "icon": "next"},
    "prev":      {"label": "上一首",   "icon": "prev"},
    "mute":      {"label": "静音",     "icon": "mute_on"},
    "volup":     {"label": "音量 +"},
    "voldown":   {"label": "音量 −"},
    "lock":      {"label": "锁屏"},
}, ensure_ascii=False)
probe = (
    "(async function(){\n"
    "  if (localStorage.getItem('apiBase')) return;\n"
    "  var fixed = ['http://127.0.0.1:8760',\n"
    "               'http://192.168.42.129:8760',\n"
    "               'http://192.168.137.1:8760',\n"
    "               'http://192.168.43.1:8760'];\n"
    "  for (var i=0;i<fixed.length;i++){\n"
    "    try {\n"
    "      var r = await fetch(fixed[i] + '/api/state', {cache:'no-store'});\n"
    "      if (r.ok) { window.API = fixed[i]; localStorage.setItem('apiBase', fixed[i]); return; }\n"
    "    } catch(e) {}\n"
    "  }\n"
    "  try {\n"
    "    var bases = ['192.168.3.','192.168.1.','192.168.0.','192.168.31.',\n"
    "                 '192.168.2.','10.0.0.','192.168.42.','192.168.137.'];\n"
    "    var hosts = [];\n"
    "    bases.forEach(function(b){ for (var n=1;n<=254;n++) hosts.push(b+n); });\n"
    "    var found = null;\n"
    "    async function tryOne(h){\n"
    "      if (found) return;\n"
    "      try {\n"
    "        var c = new AbortController();\n"
    "        var t = setTimeout(function(){ c.abort(); }, 300);\n"
    "        var rr = await fetch('http://' + h + ':8760/api/state', {signal:c.signal, cache:'no-store'});\n"
    "        clearTimeout(t);\n"
    "        if (rr.ok && !found) found = 'http://' + h + ':8760';\n"
    "      } catch(e) {}\n"
    "    }\n"
    "    for (var k=0;k<hosts.length;k+=40){\n"
    "      await Promise.all(hosts.slice(k,k+40).map(tryOne));\n"
    "      if (found) break;\n"
    "    }\n"
    "    if (found) { localStorage.setItem('apiBase', found); location.reload(); }\n"
    "  } catch(e) {}\n"
    "})();\n")
inject = ("<script>\n"
          "window.API = localStorage.getItem('apiBase') || 'http://127.0.0.1:8760';\n"
          "window.WALLS = " + walls_js + ";\n"
          "window.FALLBACK_ACTIONS = " + acts_js + ";\n"
          + probe +
          "</script>\n")
html = html.replace('</head>', inject + '</head>', 1) if '</head>' in html else inject + html

# --- 清空旧 assets（保留手工放的 rotate_icon.png） ---
os.makedirs(ASSETS, exist_ok=True)
for name in os.listdir(ASSETS):
    p = os.path.join(ASSETS, name)
    if os.path.isfile(p) and name != 'rotate_icon.png':
        os.remove(p)
    elif os.path.isdir(p):
        shutil.rmtree(p)

with open(os.path.join(ASSETS, 'index.html'), 'w', encoding='utf-8') as f:
    f.write(html)
print('写 index.html:', len(html))

# --- 图标平铺 ---
n = 0
for fn in os.listdir(os.path.join(PC, 'icons')):
    shutil.copy2(os.path.join(ROOT, 'icons', fn), os.path.join(ASSETS, 'ic_' + fn))
    n += 1
print('图标:', n)

# --- 壁纸平铺 ---
for w in walls:
    shutil.copy2(os.path.join(PC, 'wallpapers', w), os.path.join(ASSETS, 'wp_' + w))
print('壁纸:', len(walls), walls_js)

# --- 背景 ---
bg = os.path.join(PC, 'bg_w.jpg')
if not os.path.exists(bg):
    bg = os.path.join(PC, 'bg.jpg')
shutil.copy2(bg, os.path.join(ASSETS, 'bg.jpg'))

print('assets 文件:', sorted(os.listdir(ASSETS)))
total = sum(os.path.getsize(os.path.join(ASSETS, f)) for f in os.listdir(ASSETS))
print('assets 合计: %.2f MB' % (total / 1048576))
