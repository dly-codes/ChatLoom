param([ValidateSet('Installer','Directory')][string]$Target='Installer',[switch]$SkipBackend)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$python=Join-Path $projectRoot '.venv\Scripts\python.exe'
if(-not(Test-Path -LiteralPath $python)){throw '请先运行 scripts/setup.ps1 安装项目环境'}
Push-Location $projectRoot
try {
    & $python -c "import sys,struct,PyInstaller; assert sys.platform=='win32' and struct.calcsize('P')==8"
    if($LASTEXITCODE){throw '请在64位Windows构建，并先安装 requirements-build.lock.txt'}
    & $python scripts/inventory.py --skip-lock
    if($LASTEXITCODE){throw '依赖许可清单生成失败'}
    & $python scripts/release-licenses.py
    if($LASTEXITCODE){throw '发布许可证收集失败'}
    if(-not $SkipBackend){
        & $python -m PyInstaller --noconfirm --clean --distpath build/windows/backend --workpath build/windows/pyinstaller packaging/backend.spec
        if($LASTEXITCODE){throw '独立后端构建失败'}
    }
    $backend=Join-Path $projectRoot 'build\windows\backend\chatloom-backend\chatloom-backend.exe'
    if(-not(Test-Path -LiteralPath $backend)){throw '缺少独立后端，不能生成安装包'}
    & node scripts/check-backend.cjs $backend
    if($LASTEXITCODE){throw '独立后端离线自检失败'}
    & npm.cmd --prefix apps/desktop run build
    if($LASTEXITCODE){throw '桌面构建失败'}
    $command=if($Target -eq 'Directory'){'pack:win'}else{'dist:win'}
    & npm.cmd --prefix apps/desktop run $command
    if($LASTEXITCODE){throw 'Windows发布包生成失败'}
    Write-Host '构建完成，输出位于 release/windows；未签名产物请先完成干净系统及真实微信验证。'
} finally {Pop-Location}
