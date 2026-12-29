@echo off
rem Starts the CS1 -> Citystate Metropolis converter. Python 3 is needed; the libraries are in the lib folder.
cd /d "%~dp0"
set PY=python
where python >nul 2>nul || set PY="%USERPROFILE%\miniconda3\python.exe"
%PY% -c "import PIL, numpy, scipy" 2>nul || %PY% -m pip install pillow numpy scipy
%PY% app_csm.py
