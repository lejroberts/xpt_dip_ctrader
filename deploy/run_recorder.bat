@echo off
REM ---------------------------------------------------------------------------
REM  Bar and spread recorder. Trades nothing and has no code path that could.
REM  Safe to start on day one, before anything else has been reviewed.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0.."
python src\recorder.py --backfill %*
exit /b %ERRORLEVEL%
