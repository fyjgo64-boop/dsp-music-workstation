[CmdletBinding()]
param(
    [string]$Compiler = 'nvcc.exe',
    [string]$HostCompiler,
    [switch]$AllowNewMSVC
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$nvcc = (Get-Command $Compiler -ErrorAction Stop).Source
$staging = Join-Path ([IO.Path]::GetTempPath()) ('dsp-cuda-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -Path $staging -ItemType Directory)
foreach ($file in 'cuda_dsp.cu', 'scope_phase.h') {
    Copy-Item -LiteralPath (Join-Path $projectRoot "native\$file") -Destination $staging
}
$arguments = @('--shared', '--cudart', 'static', '--std=c++17', '--fmad=false', '-O3',
               '-gencode', 'arch=compute_75,code=sm_75', '-gencode', 'arch=compute_86,code=sm_86',
               '-gencode', 'arch=compute_89,code=[sm_89,compute_89]')
if ($HostCompiler) { $arguments += @('-ccbin', $HostCompiler) }
if ($AllowNewMSVC) { $arguments += @('--allow-unsupported-compiler', '-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH') }
Push-Location -LiteralPath $staging
try {
    & $nvcc @arguments -o dsp_cuda.dll cuda_dsp.cu
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $destination = Join-Path $projectRoot 'dsp_workstation\dsp_cuda.dll'
    Copy-Item -LiteralPath (Join-Path $staging 'dsp_cuda.dll') -Destination $destination -Force
    Write-Output $destination
} finally {
    Pop-Location
}
