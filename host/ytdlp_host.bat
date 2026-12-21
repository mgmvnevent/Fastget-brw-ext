@echo off
setlocal
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%USERPROFILE%\.deno\bin;%PATH%"

py -3 -c "import sys" >nul 2>&1
if %errorlevel%==0 goto :run_py

python -c "import sys" >nul 2>&1
if %errorlevel%==0 goto :run_python

python3 -c "import sys" >nul 2>&1
if %errorlevel%==0 goto :run_python3

for /f "delims=" %%P in ('dir /b /ad /o-n "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
  if exist "%LOCALAPPDATA%\Programs\Python\%%P\python.exe" (
    "%LOCALAPPDATA%\Programs\Python\%%P\python.exe" -u "%~dp0ytdlp_host.py" %*
    exit /b %errorlevel%
  )
)

for /f "delims=" %%P in ('dir /b /ad /o-n "C:\Python3*" 2^>nul') do (
  if exist "C:\%%P\python.exe" (
    "C:\%%P\python.exe" -u "%~dp0ytdlp_host.py" %*
    exit /b %errorlevel%
  )
)

python -u "%~dp0ytdlp_host.py" %*
exit /b %errorlevel%

:run_py
py -3 -u "%~dp0ytdlp_host.py" %*
exit /b %errorlevel%

:run_python
python -u "%~dp0ytdlp_host.py" %*
exit /b %errorlevel%

:run_python3
python3 -u "%~dp0ytdlp_host.py" %*
exit /b %errorlevel%
