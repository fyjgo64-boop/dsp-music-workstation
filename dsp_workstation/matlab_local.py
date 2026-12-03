from dataclasses import dataclass
import os
from pathlib import Path
from shutil import which
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from .scope_ssh import MatlabScope


def matlab_literal(path):
    return "'" + str(path).replace("'", "''") + "'"


def scripts_directory():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent / 'matlab'
    return Path(__file__).resolve().parent.parent / 'matlab'


def installed_matlab():
    configured = os.environ.get('DSP_MATLAB_EXE') or which('matlab.exe') or which('matlab')
    if configured:
        return Path(configured)
    if os.name != 'nt':
        return None

    import winreg

    roots = set()
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r'SOFTWARE\MathWorks\MATLAB', access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                count, _, _ = winreg.QueryInfoKey(key)
                for index in range(count):
                    with winreg.OpenKey(key, winreg.EnumKey(key, index)) as release:
                        for name in ('MATLABROOT', 'InstallPath'):
                            try:
                                roots.add(Path(winreg.QueryValueEx(release, name)[0]))
                            except FileNotFoundError:
                                continue
        except OSError:
            continue
    program_files = Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
    for location in (program_files / 'MATLAB', Path(r'D:\Program Files\MATLAB')):
        roots.update(location.glob('R20[0-9][0-9][ab]'))
    versions = sorted(roots, key=lambda root: root.name, reverse=True)
    return next((root / 'bin' / 'matlab.exe' for root in versions if (root / 'bin' / 'matlab.exe').is_file()), None)


def log_tail(path):
    try:
        return '\n'.join(path.read_text(encoding='utf-8', errors='replace').splitlines()[-12:])
    except OSError:
        return ''


@dataclass(frozen=True)
class LocalMatlab:
    executable: Path
    scripts: Path

    def command(self, function, parameters, job):
        if not self.executable.is_file():
            raise ValueError(f'找不到本机 MATLAB 可执行文件 {self.executable}')
        if not (self.scripts / f'{function}.m').is_file():
            raise ValueError(f'找不到 MATLAB 后端脚本 {function}.m')
        arguments = ','.join(parameters)
        startup = f'addpath({matlab_literal(self.scripts)}); {function}({arguments});'
        return [str(self.executable), '-wait', '-logfile', str(job / 'matlab.log'), '-batch', startup]

    def run(self, request, timeout=180):
        with TemporaryDirectory(prefix='dsp-local-matlab-') as directory:
            job = Path(directory)
            source, result = job / 'input.mat', job / 'output.mat'
            source.write_bytes(request)
            command = self.command('run_fir_job', (matlab_literal(source), matlab_literal(result)), job)
            try:
                completed = subprocess.run(command, cwd=job, stdin=subprocess.DEVNULL, timeout=timeout,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('本机 MATLAB FIR 计算超时') from error
            if completed.returncode or not result.is_file():
                details = log_tail(job / 'matlab.log')
                raise RuntimeError(f'本机 MATLAB FIR 退出码 {completed.returncode}。{details}')
            return result.read_bytes()


class LocalMatlabStream(MatlabScope):
    def __init__(self, endpoint, stop):
        super().__init__(endpoint, stop)
        self.directory = None

    def __enter__(self):
        if self.endpoint is None:
            raise RuntimeError('请先选择这台电脑安装的 matlab.exe')
        self.directory = TemporaryDirectory(prefix='dsp-matlab-stream-')
        job = Path(self.directory.name)
        ready = job / 'ready'
        try:
            command = self.endpoint.command('run_scope_stream', ('0', matlab_literal(ready)), job)
            self.process = subprocess.Popen(command, cwd=job, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            deadline = monotonic() + 80
            while not self.stop.is_set() and monotonic() < deadline and self.process.poll() is None:
                if ready.is_file():
                    port = ready.read_text(encoding='ascii').strip()
                    if port.isdecimal():
                        self.socket = socket.create_connection(('127.0.0.1', int(port)), timeout=2)
                        self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.socket.settimeout(5)
                        break
                self.stop.wait(.08)
            if self.socket is None:
                raise RuntimeError(f'本机 MATLAB 未就绪。{log_tail(job / "matlab.log")}')
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        connected = self.socket is not None
        if self.socket is not None:
            self.socket.close()
            self.socket = None
        if self.process is not None:
            try:
                self.process.wait(timeout=10 if connected else 3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
