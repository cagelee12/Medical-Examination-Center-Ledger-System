@echo off
rem Emergency launcher: skips the single-instance check.
rem Use it only when the normal exe refuses to start.
rem Make sure only ONE window is open at a time.
setlocal
set LEDGER_SKIP_SINGLE_INSTANCE=1
start "" "%~dp0??????.exe"
