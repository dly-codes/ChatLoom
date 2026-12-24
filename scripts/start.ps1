param([switch]$Demo)
$ErrorActionPreference='Stop';$projectRoot=Split-Path -Parent $PSScriptRoot
Push-Location "$projectRoot\apps\desktop"
try {
    if($Demo){& npm.cmd start -- --demo}else{& npm.cmd start}
    if($LASTEXITCODE){throw "桌面端启动失败（退出码：$LASTEXITCODE），请查看上方错误信息"}
} finally{Pop-Location}
