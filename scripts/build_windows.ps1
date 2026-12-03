[CmdletBinding()]
param(
    [string]$Python,
    [switch]$IncludeCuda
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $projectRoot '.venv\Scripts\python.exe' }
$Python = (Get-Command $Python -ErrorAction Stop).Source
$artifacts = Join-Path $projectRoot '.build\bundle'
[void][IO.Directory]::CreateDirectory($artifacts)
$entry = Join-Path $projectRoot 'main.py'
$dist = Join-Path $projectRoot 'dist'
$arguments = @('--noconfirm', '--onedir', '--windowed', '--name', 'DSPWorkstation',
               '--distpath', $dist, '--workpath', $artifacts, '--specpath', $artifacts,
               '--hidden-import', 'dsp_workstation._fir_native',
               '--collect-all', '_sounddevice_data', '--collect-all', '_soundfile_data',
               '--exclude-module', 'PyQt5', '--exclude-module', 'PyQt6',
               '--exclude-module', 'PySide2')
if ($IncludeCuda) {
    & $Python -c 'import cupy; assert cupy.cuda.is_available(), "CUDA device unavailable"'
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $arguments += @('--collect-all', 'cupy', '--collect-all', 'cuda.pathfinder')
} else {
    $arguments += @('--exclude-module', 'cupy', '--exclude-module', 'cupyx')
}
Push-Location -LiteralPath $projectRoot
try {
    & $Python -c 'from dsp_workstation import _fir_native'
    if ($LASTEXITCODE -ne 0) { throw 'Build the C++ extension with scripts/build_native.ps1 first.' }
    & $Python -m PyInstaller @arguments $entry
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $releaseRoot = Join-Path $dist 'DSPWorkstation'
    Copy-Item -LiteralPath (Join-Path $projectRoot 'README.md') -Destination $releaseRoot
    $matlabBackend = Join-Path $projectRoot 'matlab\run_fir_job.m'
    if (Test-Path -LiteralPath $matlabBackend -PathType Leaf) {
        $matlabDestination = Join-Path $releaseRoot 'matlab'
        [void][IO.Directory]::CreateDirectory($matlabDestination)
        Copy-Item -LiteralPath $matlabBackend -Destination $matlabDestination
    }
} finally { Pop-Location }
