# 构建说明

分两部分：电脑端（Python）和手机端（Android 原生 Java）。

---

## 目录结构

```
server.py                  电脑端全部逻辑。前端 HTML/CSS/JS 也内嵌在这个文件里
_mkassets.py               把服务端页面转成离线 HTML，并把图标壁纸平铺进 app/assets
build.ps1                  打 APK 的脚本，六步：aapt2 compile → link → javac → d8 → zipalign → apksigner

icons/                     12 个界面图标 PNG
wallpapers/                6 张内置壁纸
bg.jpg                     离线模式下的默认背景

app/
  AndroidManifest.xml
  src/com/chengxing/remote/
    MainActivity.java      WebView 壳子
    RotateIcon.java
  res/mipmap-*/ic_launcher.png

app/assets/                生成的，不在仓库里
```

---

## 电脑端

### 直接跑

```bash
python server.py
```

默认监听 `0.0.0.0:8760`，可以用环境变量 `PORT` 改端口。

浏览器打开 `http://127.0.0.1:8760` 就能看到界面，和手机上是同一份。

**没有第三方依赖**，只用标准库。Windows 专用（SMTC + 音频 COM 接口）。

### 打包成单文件 exe

```bash
pip install pyinstaller
pyinstaller --onefile --noconfirm ^
  --name pc-remote-server ^
  --add-data "wallpapers;wallpapers" ^
  --add-data "icons;icons" ^
  server.py
```

`--add-data` 那两个必须带，否则生成的 exe 里没有图标和壁纸，界面会缺资源。
注意 Windows 下的分隔符是分号 `;`，Linux/macOS 用冒号。

---

## 手机端

### 需要什么

- **Android SDK**：build-tools 34 和 platform android-35
- **JDK 8** 或更高（javac 要能编 `-source 8`）

设两个环境变量，脚本从这里读：

```
ANDROID_SDK_ROOT=D:\android-sdk
JAVA_HOME=C:\Program Files\Java\jdk1.8.0_202
```

`build.ps1` 里写死了找 `build-tools\android-14` 和 `platform\android-35\android.jar`。
你装的版本号不一样的话，改脚本开头那两行。

### 构建步骤

**第一步，先生成 app/assets。**

`_mkassets.py` 会把正在运行的服务端页面抓下来，改写成离线可用的版本，
再把 `icons/`、`wallpapers/`、`bg.jpg` 平铺进去（Android 的 assets 不支持子目录，
aapt2 会在 Windows 上把路径写成反斜杠，所以全部平铺在根下）。

**所以它要求电脑端已经在跑**：

```bash
# 终端 1：先把服务跑起来
python server.py

# 终端 2：再生成 assets
python _mkassets.py
```

**第二步，打包 APK。**

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

跑完在根目录得到 `remote.apk`。

第一次运行会自动生成 `debug.keystore`（和 Android 官方 debug keystore 同样的 `android` 密码）。
要正式发布就换成你自己的 keystore。**注意别把 keystore 提交到仓库**，`.gitignore` 已经排除了 `*.keystore`。

---

## adb 反向端口（调试用）

如果你不想走 Wi-Fi，可以直接让手机连电脑：

```bash
adb reverse tcp:8760 tcp:8760
```

然后 App 里地址填 `127.0.0.1:8760`。

注意插拔数据线、重启手机后都要重跑这条命令。

---

## 已知的坑

**`app/assets` 不存在时 `aapt2 link` 会报错**
先跑 `_mkassets.py`。

**`_mkassets.py` 报连接被拒绝**
`server.py` 没在跑，或者端口不是 8760。

**aapt2 link 报资源找不到**
`res` 目录要先 `aapt2 compile` 成 `res.zip` 再参与 `link`，`build.ps1` 已经处理了，
但如果你手动改过流程要注意这一步不能省。

**javac 报编码错误**
`build.ps1` 里已经带 `-encoding UTF-8`，Java 源码必须存成 UTF-8 无 BOM。
