@echo off
rem 映射工作文件夹到桌面.bat —— 双击在桌面重建「__FOLDER_LINK_NAME__」入口（T-RUST-6，2026-12-13）
rem 优先建真目录符号链接（mklink /D，资源管理器与程序都当真目录）；
rem 没有权限就自动回退建 .lnk 快捷方式。随时可重复双击（幂等重建）。
chcp 65001 >nul
set "TARGET=\\wsl.localhost\__SLUG__\share"
set "LINKNAME=__FOLDER_LINK_NAME__"
for /f "usebackq delims=" %%d in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "DESK=%%d"
if "%DESK%"=="" set "DESK=%USERPROFILE%\Desktop"
set "LINK=%DESK%\%LINKNAME%"
if exist "%LINK%\" rmdir "%LINK%" 2>nul
if exist "%LINK%.lnk" del /q "%LINK%.lnk" 2>nul
cmd /c mklink /D "%LINK%" "%TARGET%" >nul 2>&1
if %errorlevel%==0 (
  echo 已在桌面建好真目录链接：%LINK%
) else (
  echo 没有建符号链接的权限，回退为快捷方式…
  powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LINK%.lnk');$s.TargetPath='%TARGET%';$s.Save()" >nul 2>&1
  if exist "%LINK%.lnk" (
    echo 已在桌面建好快捷方式：%LINK%.lnk
  ) else (
    echo 两种方式都没建成：请确认工作台已在运行（\\wsl.localhost\__SLUG__\share 存在）后重试。
  )
)
echo 完成。
pause
