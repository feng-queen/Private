@echo off
chcp 65001 >nul
title AI岗位匹配器

echo ================================
echo   AI岗位匹配器 v1.0
echo ================================
echo.

:: Check Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未找到 Python，请先安装 Python 3.9+
    echo 下载地址：https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [1/2] 正在安装依赖...
pip install -r requirements.txt -q
if %errorlevel% neq 0 (
    echo [错误] 依赖安装失败，请检查网络连接
    pause
    exit /b 1
)

echo [2/2] 正在启动服务...
echo.
echo 浏览器将自动打开 http://localhost:5000
echo 按 Ctrl+C 可停止服务
echo ================================
echo.

:: Wait a moment then open browser
start "" http://localhost:5000

python app.py
pause
