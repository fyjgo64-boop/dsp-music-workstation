[CmdletBinding()]
param([string]$GowinShell = 'gw_sh.exe')

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$compiler = (Get-Command $GowinShell -ErrorAction Stop).Source
$stagingRoot = Join-Path ([IO.Path]::GetTempPath()) ('dsp-acg720-' + [Guid]::NewGuid().ToString('N'))
$output = Join-Path $projectRoot '.build\fpga'
[void](New-Item -Path $stagingRoot, $output -ItemType Directory -Force)
Copy-Item -LiteralPath (Join-Path $projectRoot 'fpga\src') -Destination $stagingRoot -Recurse
foreach ($file in 'build.tcl', 'acg720_scope.gprj') {
    Copy-Item -LiteralPath (Join-Path $projectRoot "fpga\$file") -Destination $stagingRoot
}
Push-Location -LiteralPath $stagingRoot
try {
    & $compiler build.tcl
    $code = $LASTEXITCODE
    $reports = Join-Path $stagingRoot 'impl\pnr'
    Get-ChildItem -LiteralPath $reports -File -ErrorAction SilentlyContinue |
        Where-Object Name -Match '\.(fs|tr|rpt\.txt|log)$' |
        Copy-Item -Destination $output -Force
    if ($code -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $reports 'acg720_scope.fs'))) {
        throw "Gowin build failed. Project and logs are in $stagingRoot"
    }
    Write-Output (Join-Path $output 'acg720_scope.fs')
} finally {
    Pop-Location
}
