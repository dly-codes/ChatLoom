param([string]$BasePython='python')
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
if(-not(Get-Command $BasePython -ErrorAction SilentlyContinue)){throw '请安装64位Python 3.11+，或通过 -BasePython 指定解释器'}
& $BasePython -c "import sys, struct; sys.exit(0 if sys.version_info >= (3,11) and struct.calcsize('P') == 8 else 1)"
if($LASTEXITCODE){throw '需要64位Python 3.11+'}
if(-not(Test-Path -LiteralPath "$projectRoot\.venv\Scripts\python.exe")){& $BasePython -m venv "$projectRoot\.venv";if($LASTEXITCODE){throw '创建虚拟环境失败'}}
if(Test-Path -LiteralPath "$projectRoot/requirements.lock.txt"){
& "$projectRoot/.venv/Scripts/python.exe" -m pip install -r "$projectRoot/requirements.lock.txt"
if($LASTEXITCODE){throw "锁定依赖安装失败"}
& "$projectRoot/.venv/Scripts/python.exe" -m pip install -e "${projectRoot}[dev,ai]"
}else{
& "$projectRoot/.venv/Scripts/python.exe" -m pip install -e "${projectRoot}[dev,ai]"
}
if($LASTEXITCODE){throw 'Python依赖安装失败'}
& npm.cmd --prefix "$projectRoot\apps\desktop" install
if($LASTEXITCODE){throw '桌面依赖安装失败'}
& npm.cmd --prefix "$projectRoot\apps\desktop" run build
if($LASTEXITCODE){throw '桌面构建失败'}

& node "$projectRoot/apps/desktop/node_modules/electron/install.js"
if($LASTEXITCODE){throw "Electron运行时安装失败"}

& "$projectRoot/.venv/Scripts/python.exe" "$projectRoot/scripts/inventory.py"
if($LASTEXITCODE){throw "依赖清单生成失败"}
