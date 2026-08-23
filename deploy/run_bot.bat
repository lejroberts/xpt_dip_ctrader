@echo off
REM ---------------------------------------------------------------------------
REM  XPT dip bot. DRY-RUN by default. Adding --live is a deliberate act.
REM
REM  The MT5 terminal must be running and logged into the demo account before
REM  this starts. The Python API drives the terminal; it does not replace it.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0.."

if not exist config.env (
  echo config.env not found. Copy config.env.template to config.env and fill it in.
  exit /b 1
)

REM  Change to  --live  only after GATE 3, and only with Leon's approval.
set MODE=

python src\xpt_dip_bot.py %MODE% %*
exit /b %ERRORLEVEL%
