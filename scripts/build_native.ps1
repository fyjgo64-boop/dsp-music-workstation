[CmdletBinding()]
param(
    [string]$Python,
    [string]$Generator
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $Python = Join-Path $projectRoot '.venv\Scripts\python.exe'
}
$Python = (Get-Command $Python -ErrorAction Stop).Source
$cmakePath64 = & $Python -c "import base64, pybind11; print(base64.b64encode(pybind11.get_cmake_dir().encode('utf-8')).decode('ascii'))"
if ($LASTEXITCODE -ne 0) { throw 'Install requirements-build.txt in this Python environment.' }
$pybindDir = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($cmakePath64))

$build = Join-Path $projectRoot '.build\native'
$native = Join-Path $projectRoot 'native'
$arguments = @('-S', $native, '-B', $build, "-Dpybind11_DIR=$pybindDir",
               "-DPython_EXECUTABLE=$Python", '-DCMAKE_BUILD_TYPE=Release')
if ($Generator) { $arguments += @('-G', $Generator) }
& cmake @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& cmake --build $build --config Release --parallel
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& cmake --install $build --config Release --prefix $projectRoot
exit $LASTEXITCODE
