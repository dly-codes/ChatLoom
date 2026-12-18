param([switch]$Demo)
$ErrorActionPreference='Stop';$projectRoot=Split-Path -Parent $PSScriptRoot
Push-Location "$projectRoot\apps\desktop"
try {if($Demo){& npm.cmd start -- --demo}else{& npm.cmd start}} finally{Pop-Location}
