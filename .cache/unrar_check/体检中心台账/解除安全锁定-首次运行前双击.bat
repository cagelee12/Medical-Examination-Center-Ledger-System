@echo off
rem ============================================================
rem  Clears the "downloaded / from another computer" marker
rem  (Mark of the Web) from every file in this folder.
rem
rem  It fixes this dialog, which does NOT mean the files are corrupt:
rem    Windows Security Center - opening these files might be harmful
rem    Your Internet security settings blocked one or more files
rem
rem  Chinese instructions: see the .txt files in this folder.
rem ============================================================
setlocal
echo Clearing network-origin marker ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem -LiteralPath '%~dp0' -Recurse -File ^| Unblock-File"
if errorlevel 1 goto failed
echo.
echo Done. You can run the exe now.
goto end
:failed
echo.
echo FAILED. Workaround: right-click the archive BEFORE extracting,
echo choose Properties, tick "Unblock", then extract again.
:end
echo.
pause
