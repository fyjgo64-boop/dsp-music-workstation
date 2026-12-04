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
$appIcon = Join-Path $projectRoot 'dsp_workstation\assets\workstation.ico'
$arguments = @('--noconfirm', '--onedir', '--windowed', '--name', 'DSPWorkstation',
               '--distpath', $dist, '--workpath', $artifacts, '--specpath', $artifacts,
               '--icon', $appIcon, '--add-data', "$appIcon;dsp_workstation/assets",
               '--hidden-import', 'dsp_workstation._fir_native',
               '--collect-all', '_sounddevice_data', '--collect-all', '_soundfile_data',
               '--exclude-module', 'PyQt5', '--exclude-module', 'PyQt6',
               '--exclude-module', 'PySide2', '--exclude-module', 'cupy',
               '--exclude-module', 'cupyx', '--exclude-module', 'cupy_backends')
if ($IncludeCuda) {
    $cudaLibrary = Join-Path $projectRoot 'dsp_workstation\dsp_cuda.dll'
    if (-not (Test-Path -LiteralPath $cudaLibrary -PathType Leaf)) {
        throw 'Build the native CUDA library with scripts/build_cuda.ps1 first.'
    }
    $arguments += @('--add-binary', "$cudaLibrary;dsp_workstation")
}
Push-Location -LiteralPath $projectRoot
try {
    & $Python -c 'import mido, soxr; from dsp_workstation import _fir_native; from dsp_workstation.app import Workstation'
    if ($LASTEXITCODE -ne 0) {
        throw 'Install requirements-build.txt and build the C++ extension before packaging the workstation.'
    }
    & $Python -m PyInstaller @arguments $entry
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $releaseRoot = Join-Path $dist 'DSPWorkstation'
    Copy-Item -LiteralPath (Join-Path $projectRoot 'README.md') -Destination $releaseRoot
    foreach ($launcher in 'Start-DSPWorkstation.cmd', 'Start-DSPWorkstation.ps1') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $launcher) -Destination $releaseRoot
    }
    $matlabDestination = Join-Path $releaseRoot 'matlab'
    [void][IO.Directory]::CreateDirectory($matlabDestination)
    foreach ($name in 'run_fir_job.m', 'run_scope_stream.m') {
        Copy-Item -LiteralPath (Join-Path $projectRoot "matlab\$name") -Destination $matlabDestination
    }
} finally { Pop-Location }
