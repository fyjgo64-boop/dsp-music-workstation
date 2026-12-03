from dataclasses import dataclass
import os
from pathlib import Path
from shutil import which
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

from .matlab_launcher import DesktopMatlabProcess
from .scope_ssh import MatlabScope


_dll_search_lock = Lock()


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


def start_matlab(command, job):
    launcher = os.environ.get('DSP_MATLAB_DESKTOP_JOBS')
    if launcher and os.name == 'nt':
        return DesktopMatlabProcess(launcher, command, job)
    options = dict(cwd=job, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    with (job / 'launcher.log').open('wb') as output:
        bundle = getattr(sys, '_MEIPASS', None)
        if os.name != 'nt' or not bundle:
            return subprocess.Popen(command, stdout=output, **options)

        import ctypes
        bundle_dir = Path(bundle).resolve()
        env = os.environ.copy()
        for name in ('PATH', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QML_IMPORT_PATH'):
            entries = env.get(name, '').split(os.pathsep)
            kept = [entry for entry in entries if entry and
                    not Path(os.path.abspath(entry.strip('"'))).is_relative_to(bundle_dir)]
            if kept:
                env[name] = os.pathsep.join(kept)
            else:
                env.pop(name, None)
        set_dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
        # MATLAB must inherit the system DLL search path from the Windows launcher.
        with _dll_search_lock:
            set_dll_directory(None)
            try:
                return subprocess.Popen(command, stdout=output, env=env, **options)
            finally:
                set_dll_directory(str(bundle_dir))


def matlab_details(job):
    return log_tail(job / 'matlab.log') or log_tail(job / 'launcher.log')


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
            with start_matlab(command, job) as process:
                try:
                    code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired as error:
                    process.kill()
                    process.wait()
                    raise RuntimeError('本机 MATLAB FIR 计算超时') from error
            if code or not result.is_file():
                raise RuntimeError(f'本机 MATLAB FIR 退出码 {code}。{matlab_details(job)}')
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
            self.process = start_matlab(command, job)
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
                code = self.process.poll()
                detail = '等待超时' if code is None else f'退出码 {code}'
                raise RuntimeError(f'本机 MATLAB 未就绪（{detail}）。{matlab_details(job)}')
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
