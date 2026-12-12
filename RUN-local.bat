@echo off
chcp 65001 >nul
cd /d "%~dp0"
title الأداة المحلية - نظام إدارة أجهزة البصمة
if not exist "zk-local.py" (
  echo بنزّل ملف الأداة zk-local.py ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{(New-Object Net.WebClient).DownloadFile('https://torgoman0.github.io/attendance-system/zk-local.py','zk-local.py')}catch{exit 1}"
)
if not exist "index.html" (
  echo بنزّل صفحة البرنامج index.html ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{(New-Object Net.WebClient).DownloadFile('https://torgoman0.github.io/attendance-system/index.html','index.html')}catch{exit 1}"
)
if not exist "login.html" (
  echo بنزّل صفحة الدخول login.html ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{(New-Object Net.WebClient).DownloadFile('https://torgoman0.github.io/attendance-system/login.html','login.html')}catch{exit 1}"
)
if not exist "zk-local.py" (
  echo.
  echo مش قادر ينزّل ملفات الأداة. اتأكد إن النت شغال، أو نزّلها من نفس الصفحة ^(زرار التحميل تحت الرسالة^) وحطها في نفس الفولدر.
  pause
  exit /b 1
)
where py >nul 2>nul
if %errorlevel%==0 (
  py zk-local.py %*
) else (
  python zk-local.py %*
)
echo.
echo --------------------------------------------------
echo اتقفلت الأداة. اضغط أي زرار عشان تقفل الشباك.
pause >nul
