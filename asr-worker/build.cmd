@echo off
rem Build asr-worker.exe (ARM64 native) with the clang in ..\toolchain and the sherpa-onnx C API.
setlocal
set ROOT=%~dp0..
set SH=%ROOT%\engines\sherpa\sherpa-onnx-v2.0.3-win-arm64-shared-MD-Release-no-tts
call "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvarsall.bat" arm64 >nul || exit /b 1
if "%OUTNAME%"=="" set OUTNAME=asr-worker.exe
if not exist "%~dp0bin" mkdir "%~dp0bin"
"%ROOT%\toolchain\clang+llvm-23.1.4-aarch64-pc-windows-msvc\bin\clang-cl.exe" /nologo /O2 /MD /utf-8 /I"%SH%\include" "%~dp0asr_worker.c" /Fe"%~dp0bin\%OUTNAME%" /Fo"%~dp0bin\asr_worker.obj" /link /LIBPATH:"%SH%\lib" sherpa-onnx-c-api.lib || exit /b 1
copy /y "%SH%\lib\sherpa-onnx-c-api.dll" "%~dp0bin\" >nul
copy /y "%SH%\lib\onnxruntime.dll" "%~dp0bin\" >nul
copy /y "%SH%\lib\onnxruntime_providers_shared.dll" "%~dp0bin\" >nul
echo built
