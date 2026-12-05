# 一键编译 Remote APK
# 依赖：Android SDK（build-tools + platform）和 JDK 8 或更高
# SDK 和 JDK 的位置从环境变量读取：ANDROID_SDK_ROOT / ANDROID_HOME、JAVA_HOME
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

$sdk = $env:ANDROID_SDK_ROOT
if (-not $sdk) { $sdk = $env:ANDROID_HOME }
if (-not $sdk) { throw '没找到 Android SDK：请设置环境变量 ANDROID_SDK_ROOT 或 ANDROID_HOME' }

$bt  = Join-Path $sdk 'build-tools\android-14'
$jar = Join-Path $sdk 'platform\android-35\android.jar'
if (-not (Test-Path $bt))  { throw "找不到 build-tools 目录：$bt（可在脚本里改成你实际装的版本号）" }
if (-not (Test-Path $jar)) { throw "找不到 android.jar：$jar（可在脚本里改成你实际装的版本号）" }

$jdk = $env:JAVA_HOME
if (-not $jdk) { throw '没找到 JDK：请设置环境变量 JAVA_HOME' }
$env:PATH = (Join-Path $jdk 'bin') + ';' + $env:PATH

$app = Join-Path $root 'app'
$out = Join-Path $root 'remote.apk'

if (-not (Test-Path (Join-Path $app 'assets'))) {
  throw '缺少 app\assets：请先运行 python _mkassets.py（它需要电脑端服务已在 8760 端口跑着）'
}

$build = Join-Path $app 'build'
if (Test-Path $build) { Remove-Item $build -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $build 'classes') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $build 'dex')     -Force | Out-Null

Write-Host '1/6 aapt2 compile res'
$resDir = Join-Path $app 'res'
$resZip = Join-Path $build 'res.zip'
if (Test-Path $resDir) {
  & (Join-Path $bt 'aapt2.exe') compile --dir $resDir -o $resZip
} else {
  $resZip = $null
}

Write-Host '2/6 aapt2 link'
$linkArgs = @('link', '-o', (Join-Path $build 'base.apk'), '-I', $jar,
              '--manifest', (Join-Path $app 'AndroidManifest.xml'),
              '-A', (Join-Path $app 'assets'))
if ($resZip) { $linkArgs += $resZip }
& (Join-Path $bt 'aapt2.exe') @linkArgs

Write-Host '3/6 javac'
$srcs = Get-ChildItem (Join-Path $app 'src') -Recurse -Filter '*.java' | ForEach-Object { $_.FullName }
& (Join-Path $jdk 'bin\javac.exe') -encoding UTF-8 -source 8 -target 8 `
  -bootclasspath $jar -classpath $jar -d (Join-Path $build 'classes') $srcs

Write-Host '4/6 d8'
$cls = Get-ChildItem (Join-Path $build 'classes') -Recurse -Filter '*.class' | ForEach-Object { $_.FullName }
& (Join-Path $bt 'd8.bat') --lib $jar --min-api 24 --output (Join-Path $build 'dex') @cls

Write-Host '5/6 塞 dex + zipalign'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$apk = Join-Path $build 'base.apk'
$zip = [System.IO.Compression.ZipFile]::Open($apk, 'Update')
$old = $zip.GetEntry('classes.dex'); if ($old) { $old.Delete() }
$e = $zip.CreateEntry('classes.dex', [System.IO.Compression.CompressionLevel]::Optimal)
$i = [System.IO.File]::OpenRead((Join-Path $build 'dex\classes.dex'))
$o = $e.Open(); $i.CopyTo($o); $o.Dispose(); $i.Dispose(); $zip.Dispose()

$unsigned = Join-Path $build 'unsigned.apk'
& (Join-Path $bt 'zipalign.exe') -f 4 $apk $unsigned

Write-Host '6/6 签名'
# 没有就自动生成一个 Debug 签名（和 Android 官方 debug keystore 同款密码）。
# 想要正式发布就换成你自己的 keystore，并且不要把它提交到仓库。
$ks = Join-Path $root 'debug.keystore'
if (-not (Test-Path $ks)) {
  & (Join-Path $jdk 'bin\keytool.exe') -genkeypair -noprompt -keystore $ks `
    -storepass android -keypass android -alias androiddebugkey `
    -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 -validity 10000 | Out-Null
}
if (Test-Path $out) { Remove-Item $out -Force }
& (Join-Path $bt 'apksigner.bat') sign --ks $ks --ks-pass pass:android --key-pass pass:android `
  --out $out $unsigned

Write-Host ('OK  ' + $out + '  ' + [math]::Round((Get-Item $out).Length/1KB,1) + ' KB')
