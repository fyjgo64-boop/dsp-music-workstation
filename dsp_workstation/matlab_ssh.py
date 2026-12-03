from dataclasses import asdict, dataclass
from base64 import b64encode
import json
import locale
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4


def powershell_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _sftp_path(path):
    return "/" + path.as_posix()


@dataclass(frozen=True)
class MatlabEndpoint:
    host: str
    project_dir: str
    port: int = 22
    identity_file: str = ""
    known_hosts_file: str = ""
    host_key_alias: str = ""
    matlab_executable: str = "matlab.exe"

    def __post_init__(self):
        if not re.fullmatch(r"[A-Za-z0-9_@.\-:\[\]]+", self.host) or self.host.startswith("-"):
            raise ValueError("SSH 地址应为用户@主机、IP 或主机别名")
        if not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("SSH 端口必须在 1 至 65535 之间")
        remote = PureWindowsPath(self.project_dir)
        if not remote.is_absolute() or not re.fullmatch(r"[A-Za-z]:", remote.drive) or ".." in remote.parts:
            raise ValueError("远端项目目录应为 Windows 驱动器上的绝对路径")
        for value in (self.project_dir, self.identity_file, self.known_hosts_file,
                      self.host_key_alias, self.matlab_executable):
            if any(char in value for char in "\r\n\0"):
                raise ValueError("SSH 设置中存在无效字符")
        if self.host_key_alias and not re.fullmatch(r"[A-Za-z0-9_.:\-]+", self.host_key_alias):
            raise ValueError("主机密钥别名格式无效")
        if not self.matlab_executable.strip():
            raise ValueError("请指定远端 MATLAB 可执行文件")

    @classmethod
    def read(cls, path):
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # The configuration contains local file paths and is stored outside source control.
        staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            staged.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)

    def _options(self):
        options = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15",
                   "-o", "ServerAliveCountMax=3"]
        if self.identity_file:
            identity = Path(self.identity_file).expanduser()
            if not identity.is_file():
                raise ValueError(f"找不到 SSH 私钥文件 {identity}")
            options.extend(("-o", "IdentitiesOnly=yes", "-i", str(identity)))
        if self.known_hosts_file:
            known_hosts = Path(self.known_hosts_file).expanduser()
            if not known_hosts.is_file():
                raise ValueError(f"找不到 SSH 主机密钥记录 {known_hosts}")
            options.extend(("-o", f'UserKnownHostsFile="{known_hosts.as_posix()}"'))
        if self.host_key_alias:
            options.extend(("-o", f"HostKeyAlias={self.host_key_alias}"))
        return options

    def run(self, request, timeout=180):
        options = self._options()
        project = PureWindowsPath(self.project_dir)
        remote_dir = project / ".dsp-jobs" / uuid4().hex
        remote_input = remote_dir / "input.mat"
        remote_output = remote_dir / "output.mat"
        remote_log = remote_dir / "matlab.log"
        directory = powershell_literal(remote_dir)
        _run(self._ssh(
            options, f"$ErrorActionPreference='Stop'; [void][IO.Directory]::CreateDirectory({directory})"
        ), "建立远端任务目录", 20)
        can_clean_remote = True
        try:
            with TemporaryDirectory(prefix="dsp-fir-") as folder:
                local_input = Path(folder) / "input.mat"
                local_output = Path(folder) / "output.mat"
                local_input.write_bytes(request)
                _run(self._scp(options, str(local_input), self._remote_file(remote_input)),
                     "上传 MATLAB 请求", 45)
                command = self._matlab_command(project, remote_input, remote_output, remote_log)
                # A timed-out SSH client cannot tell whether MATLAB is still using its files.
                can_clean_remote = False
                result = _execute(self._ssh(options, command), "运行 MATLAB FIR", timeout)
                can_clean_remote = result.returncode != 255
                _require_success(result, "运行 MATLAB FIR")
                _run(self._scp(options, self._remote_file(remote_output), str(local_output)),
                     "下载 MATLAB 结果", 45)
                return local_output.read_bytes()
        finally:
            if can_clean_remote:
                files = ",".join(map(powershell_literal, (remote_input, remote_output, remote_log)))
                cleanup = (
                    f"Remove-Item -LiteralPath {files} -ErrorAction SilentlyContinue; "
                    f"if ([IO.Directory]::Exists({directory})) {{ [IO.Directory]::Delete({directory}) }}"
                )
                try:
                    _execute(self._ssh(options, cleanup), "清理远端任务文件", 12)
                except (OSError, RuntimeError):
                    pass

    def _ssh(self, options, command):
        encoded = b64encode(command.encode("utf-16le")).decode("ascii")
        shell = f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded}"
        return ["ssh", "-T", "-p", str(self.port), *options, self.host, shell]

    def _matlab_command(self, project, request, response, log):
        matlab_folder = project / "matlab"
        batch = (f"addpath({powershell_literal(matlab_folder)}); "
                 f"run_fir_job({powershell_literal(request)},{powershell_literal(response)});")
        # Windows OpenSSH accepts an encoded command without changing the shell's script policy.
        return f"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Set-Location -LiteralPath {powershell_literal(project)}
$backend = {powershell_literal(matlab_folder / 'run_fir_job.m')}
$log = {powershell_literal(log)}
if (-not (Test-Path -LiteralPath $backend -PathType Leaf)) {{
    [Console]::Error.WriteLine("The remote MATLAB backend is missing: $backend")
    exit 2
}}
& {powershell_literal(self.matlab_executable)} -wait -logfile $log -batch {powershell_literal(batch)} | Out-Null
$code = $LASTEXITCODE
if ($code -ne 0) {{
    if (Test-Path -LiteralPath $log) {{
        [Console]::Error.WriteLine((Get-Content -LiteralPath $log -Tail 18) -join [Environment]::NewLine)
    }}
    exit $code
}}
if (-not (Test-Path -LiteralPath {powershell_literal(response)} -PathType Leaf)) {{
    [Console]::Error.WriteLine('MATLAB exited without writing an output MAT file.')
    exit 2
}}
"""

    def _scp(self, options, source, destination):
        return ["scp", "-B", "-P", str(self.port), *options, source, destination]

    def _remote_file(self, path):
        return f"{self.host}:{_sftp_path(path)}"


def _execute(args, label, timeout):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{label}超时（{timeout} 秒）") from error
    except FileNotFoundError as error:
        raise RuntimeError("本机未找到 OpenSSH 的 ssh 或 scp") from error


def _require_success(result, label):
    if result.returncode:
        output = result.stderr + b"\n" + result.stdout
        try:
            details = output.decode("utf-8").strip()
        except UnicodeDecodeError:
            details = output.decode(locale.getpreferredencoding(False), errors="replace").strip()
        raise RuntimeError(f"{label}失败（退出码 {result.returncode}）\n{details[-1800:]}")


def _run(args, label, timeout):
    _require_success(_execute(args, label, timeout), label)
