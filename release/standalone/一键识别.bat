@echo off
setlocal
rem exe 用通配符定位，避免 bat 编码导致中文文件名路径错乱
set EXE=
for %%f in ("%~dp0*.exe") do set EXE=%%f
if "%EXE%"=="" (echo [ERR] exe not found next to this bat & pause & exit /b 1)

rem TMP/TEMP 指向 bat 所在目录，避免系统 TEMP 不可写时 exe 报错
set TMP=%~dp0tmp
set TEMP=%~dp0tmp
if not exist "%TMP%" mkdir "%TMP%"

rem 方式一：把照片目录拖到 bat 图标上（%1 = 照片目录）
if not "%~1"=="" (
  set SRC=%~1
  goto RUN
)

rem 方式二：双击运行，提示输入照片目录
set /p SRC=Input photo folder then Enter:
if "%SRC%"=="" goto END

:RUN
if not exist "%SRC%\" (
  echo [ERR] folder not found: %SRC%
  goto END
)
set OUT=%SRC%\识别结果
echo.
echo Running: %SRC%
echo Output : %OUT%
echo.
"%EXE%" "%SRC%" "%OUT%"
echo.
echo DONE. Output in "识别结果" folder.
:END
echo.
pause
endlocal
