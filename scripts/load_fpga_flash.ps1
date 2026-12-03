[CmdletBinding()]
param(
    [string]$Programmer = 'programmer_cli.exe',
    [ValidateSet(1, 5)] [int]$CableIndex = 1,
    [Parameter(Mandatory)] [int]$Location,
    [string]$Image
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$tool = (Get-Command $Programmer -ErrorAction Stop).Source
if (-not $Image) { $Image = Join-Path $root '.build\fpga\acg720_scope.fs' }
$source = (Resolve-Path -LiteralPath $Image).Path
$scratch = Join-Path ([IO.Path]::GetTempPath()) ('dsp-flash-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($scratch)
$bitstream = Join-Path $scratch 'acg720_scope.fs'
try {
    Copy-Item -LiteralPath $source -Destination $bitstream
    & $tool --cable-index $CableIndex --location $Location --freq '2.5MHz' `
        --device 'GW5AT-138B' --run 54 --spiaddr '0x000000' --fsFile $bitstream
    $code = $LASTEXITCODE
} finally {
    Remove-Item -LiteralPath $bitstream -Force -ErrorAction SilentlyContinue
    if ((Test-Path -LiteralPath $scratch -PathType Container) -and
        -not (Get-ChildItem -LiteralPath $scratch -Force)) {
        Remove-Item -LiteralPath $scratch -Force -ErrorAction SilentlyContinue
    }
}
exit $code
