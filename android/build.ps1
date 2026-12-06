# 一键编译遥控器 APK
# 需要：Android SDK（build-tools + platform）、JDK 8+
# 先设置环境变量：
#   ANDROID_SDK_ROOT = 你的 Android SDK 目录
#   JAVA_HOME        = 你的 JDK 目录
$ErrorActionPreference = 'Stop'

# --- SDK：环境变量优先，没有则用作者本机的 ---
$sdk = $env:ANDROID_SDK_ROOT
if (-not $sdk) { $sdk = $env:ANDROID_HOME }
if (-not $sdk) { $sdk = 'G:\DFY_hhhhhhh\tools-installer\android-sdk' }
if (-not (Test-Path $sdk)) { throw "找不到 Android SDK，请设置环境变量 ANDROID_SDK_ROOT" }

# --- build-tools / platform 自动取最新的一个 ---
$btDir = Get-ChildItem (Join-Path $sdk 'build-tools') -Directory -ErrorAction Stop |
         Sort-Object Name -Descending | Select-Object -First 1
if (-not $btDir) { throw "SDK 里没有 build-tools" }
$bt = $btDir.FullName

$platDir = Get-ChildItem (Join-Path $sdk 'platform') -Directory -ErrorAction Stop |
           Sort-Object Name -Descending | Select-Object -First 1
if (-not $platDir) { throw "SDK 里没有 platform" }
$jar = Join-Path $platDir.FullName 'android.jar'

# --- JDK ---
$jdk = $env:JAVA_HOME
if (-not $jdk) { throw "请设置环境变量 JAVA_HOME 指向 JDK" }
if (-not (Test-Path (Join-Path $jdk 'bin\javac.exe'))) { throw "JAVA_HOME 里没有 javac.exe" }

# --- 工程位置：这个脚本所在目录就是 Android 工程根 ---
$app = $PSScriptRoot
$out = Join-Path (Split-Path $PSScriptRoot -Parent) 'remote.apk'

$env:JAVA_HOME = $jdk
$env:PATH      = (Join-Path $jdk 'bin') + ';' + $env:PATH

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
$ks = Join-Path $app 'debug.keystore'
if (-not (Test-Path $ks)) {
  & (Join-Path $jdk 'bin\keytool.exe') -genkeypair -noprompt -keystore $ks `
    -storepass android -keypass android -alias androiddebugkey `
    -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 -validity 10000 | Out-Null
}
if (Test-Path $out) { Remove-Item $out -Force }
& (Join-Path $bt 'apksigner.bat') sign --ks $ks --ks-pass pass:android --key-pass pass:android `
  --out $out $unsigned

Write-Host ('OK  ' + $out + '  ' + [math]::Round((Get-Item $out).Length/1KB,1) + ' KB')
