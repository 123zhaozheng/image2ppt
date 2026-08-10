# image2-ppt 依赖安装脚本（国内镜像优先）
#
# 用法（在技能目录下）:
#   powershell -ExecutionPolicy Bypass -File install.ps1
#       # 默认用清华 TUNA 镜像安装
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Mirror "https://mirrors.aliyun.com/pypi/simple"
#       # 换阿里云镜像
#   powershell -ExecutionPolicy Bypass -File install.ps1 -NoMirror
#       # 直连官方 PyPI（非国内网络时）
#
# 也可在环境中设置全局 PIP_INDEX_URL 指向镜像，pip（含脚本内自动补装的 pywin32）会原生生效。

param(
    [string]$Mirror = "https://pypi.tuna.tsinghua.edu.cn/simple",
    [switch]$NoMirror
)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$req = Join-Path $root "requirements.txt"

Write-Host "==> 安装 image2-ppt 依赖 (requirements.txt)" -ForegroundColor Cyan
if ($NoMirror) {
    Write-Host "==> 使用官方 PyPI" -ForegroundColor Yellow
    python -m pip install -r $req
} else {
    Write-Host "==> 使用镜像: $Mirror" -ForegroundColor Yellow
    python -m pip install -r $req -i $Mirror
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> 校验依赖是否齐全" -ForegroundColor Cyan
python -c "import requests, dotenv, pptx, PIL, fitz; print('[ok] 依赖齐全')"
if ($LASTEXITCODE -ne 0) {
    Write-Host "(!) 校验失败：请检查上方 pip 输出" -ForegroundColor Red
    exit $LASTEXITCODE
}
Write-Host "==> 完成" -ForegroundColor Green
