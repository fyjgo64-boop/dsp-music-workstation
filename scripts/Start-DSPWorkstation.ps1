param([string]$VerifyMatlabReport)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$install = [IO.Path]::GetFullPath($env:DSP_WORKSTATION_HOME)
$appPath = Join-Path $install 'DSPWorkstation.exe'
$installRoot = $install.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
$jobs = Join-Path $install ('.dsp-matlab-' + [Guid]::NewGuid().ToString('N'))
$active = @{}
$workstation = $null

function Write-MatlabStatus($folder, $name, $content) {
    $pending = Join-Path $folder "$name.tmp"
    [IO.File]::WriteAllText($pending, [string]$content, [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($pending, (Join-Path $folder $name))
}

try {
    $env:DSP_MATLAB_DESKTOP_JOBS = $jobs
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $appPath
    $start.WorkingDirectory = $install
    $start.UseShellExecute = $false
    if ($VerifyMatlabReport) {
        $start.Arguments = '--backend matlab-local --verify-backend "' + $VerifyMatlabReport + '"'
    }
    $workstation = [Diagnostics.Process]::Start($start)
    Remove-Item Env:DSP_MATLAB_DESKTOP_JOBS
    while (-not $workstation.HasExited) {
        if (-not [IO.Directory]::Exists($jobs)) {
            Start-Sleep -Milliseconds 80
            continue
        }
        foreach ($folder in [IO.Directory]::EnumerateDirectories($jobs)) {
            $exitFile = Join-Path $folder 'exit'
            if ([IO.File]::Exists($exitFile)) { continue }
            $stop = [IO.File]::Exists((Join-Path $folder 'stop'))
            if ($active.ContainsKey($folder)) {
                $process = $active[$folder]
                if ($stop -and -not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
                if ($process.HasExited) {
                    Write-MatlabStatus $folder 'exit' $process.ExitCode
                    $process.Dispose()
                    $active.Remove($folder)
                }
                continue
            }
            $requestPath = Join-Path $folder 'request.json'
            if (-not [IO.File]::Exists($requestPath)) { continue }
            if ($stop) {
                Write-MatlabStatus $folder 'exit' 1
                continue
            }
            $request = [IO.File]::ReadAllText($requestPath) | ConvertFrom-Json
            try {
                if ([IO.Path]::GetFileName($request.executable) -ne 'matlab.exe') {
                    throw '请选择本机安装目录中的 matlab.exe。'
                }
                $matlab = Start-Process -FilePath $request.executable -ArgumentList $request.arguments `
                    -WorkingDirectory $request.directory -WindowStyle Hidden -PassThru
                $active[$folder] = $matlab
                Write-MatlabStatus $folder 'pid' $matlab.Id
            } catch {
                [IO.File]::WriteAllText((Join-Path $request.directory 'launcher.log'), $_.Exception.Message)
                Write-MatlabStatus $folder 'exit' 1
            }
        }
        Start-Sleep -Milliseconds 80
    }
    exit $workstation.ExitCode
} finally {
    foreach ($process in $active.Values) {
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
        $process.Dispose()
    }
    if ($workstation) { $workstation.Dispose() }
    $resolvedJobs = [IO.Path]::GetFullPath($jobs)
    if ($resolvedJobs.StartsWith($installRoot, [StringComparison]::OrdinalIgnoreCase) -and
        [IO.Path]::GetFileName($resolvedJobs) -match '^\.dsp-matlab-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $resolvedJobs -Recurse -Force -ErrorAction SilentlyContinue
    }
}
