@echo off
chcp 65001 >nul
title 手机遥控 - 电脑端
echo.
echo   ==========================================
echo      手机遥控  电脑端
echo   ==========================================
echo.

echo   [1/2] 检查服务是否在跑...
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8760 -State Listen -ErrorAction SilentlyContinue) { Write-Host '        服务已经在跑，8760 端口在听' } else { Write-Host '        服务没跑。先双击 server.py 或 pc-remote-server.exe' }"
echo.

echo   [2/2] 这台电脑的地址（手机 App 里要填的那个）：
echo.
powershell -NoProfile -Command "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | ForEach-Object { Write-Host ('        ' + $_.IPAddress + '    ' + $_.InterfaceAlias) }"
echo.
echo   ------------------------------------------
echo   手机那个 App 里点「连接」，地址填上面某个
echo   后面加冒号 8760，例如  192.168.1.100:8760
echo.
echo   插线的话：手机通知栏里把「USB 共享网络」打开，
echo   然后重新跑一下这个，会多出一个新地址。
echo   ------------------------------------------
echo.
pause
