[CmdletBinding()]
param(
    [string]$Programmer = 'programmer_cli.exe',
    [ValidateSet(1, 5)] [int]$CableIndex = 1,
    [int]$Location = -1,
    [string]$Image
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$tool = (Get-Command $Programmer -ErrorAction Stop).Source
if (-not $Image) { $Image = Join-Path $projectRoot '.build\fpga\acg720_scope.fs' }
$source = (Resolve-Path -LiteralPath $Image).Path
if ($Location -lt 0) {
    $scanMode = if ($CableIndex -eq 5) { 'L' } else { 'F' }
    $detected = @(& $tool --scan-cables $scanMode | ForEach-Object {
        if ($_ -match '\(USB location:\s*(\d+)\)') { [int]$Matches[1] }
    } | Sort-Object -Unique)
    if ($detected.Count -ne 1) { throw 'Connect one ACG720 JTAG cable or pass -Location.' }
    $Location = $detected[0]
}
$directory = Join-Path ([IO.Path]::GetTempPath()) ('dsp-sram-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -Path $directory -ItemType Directory)
$staged = Join-Path $directory 'acg720_scope.fs'
Copy-Item -LiteralPath $source -Destination $staged
try {
    & $tool --cable-index $CableIndex --location $Location --freq '2.5MHz' `
        --device 'GW5AT-138B' --run 2 --fsFile $staged
    $code = $LASTEXITCODE
} finally {
    Remove-Item -LiteralPath $staged -Force
    [IO.Directory]::Delete($directory)
}
exit $code
