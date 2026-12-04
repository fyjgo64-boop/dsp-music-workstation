from collections import deque
from pathlib import PureWindowsPath
from queue import Empty, SimpleQueue
from secrets import randbelow
import socket
import struct
import subprocess
from threading import Thread
from time import monotonic
from uuid import uuid4

import numpy as np

from .matlab_ssh import powershell_literal


MATLAB_FIR_BLOCK = 16_384


def validate_matlab_fir_shape(samples, coefficients):
    if samples.ndim != 2 or samples.shape[0] == 0 or not 1 <= samples.shape[1] <= 8:
        raise ValueError('MATLAB 实时 FIR 需要非空的 1 至 8 声道样本')
    if coefficients.ndim != 1 or not 1 <= coefficients.size <= 4097:
        raise ValueError('MATLAB 实时 FIR 需要 1 至 4097 个系数')


class MatlabScope:
    def __init__(self, endpoint, stop):
        self.endpoint = endpoint
        self.stop = stop
        self.process = None
        self.socket = None
        self.messages = deque(maxlen=8)

    def __enter__(self):
        if self.endpoint is None:
            raise RuntimeError('请先在「多后端对比」配置 MATLAB 的 SSH 连接')
        for attempt in range(3):
            try:
                self._connect()
                return self
            except RuntimeError as error:
                if attempt == 2 or self.stop.is_set() or 'java.net.BindException' not in str(error):
                    raise

    def _connect(self):
        self.messages.clear()
        remote_port = 40000 + randbelow(9000)
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            local_port = reserve.getsockname()[1]
        args = self.endpoint._ssh(self.endpoint._options(), self._command(remote_port))
        args[1:1] = ['-o', 'ExitOnForwardFailure=yes', '-L',
                     f'127.0.0.1:{local_port}:127.0.0.1:{remote_port}']
        self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            self._wait_ready()
            self.socket = socket.create_connection(('127.0.0.1', local_port), timeout=2)
            # Each request is followed by a blocking receive.
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.socket.settimeout(5)
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _command(self, port):
        project = PureWindowsPath(self.endpoint.project_dir)
        job = project / '.dsp-jobs' / ('scope-' + uuid4().hex)
        startup = (f'addpath({powershell_literal(project / "matlab")}); '
                   f'run_scope_stream({port},{powershell_literal(job / "ready")});')
        return f'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$job = {powershell_literal(job)}
$ready = Join-Path $job 'ready'
$log = Join-Path $job 'matlab.log'
$startup = {powershell_literal(startup)}
Set-Location -LiteralPath {powershell_literal(project)}
[void][IO.Directory]::CreateDirectory($job)
try {{
    $arguments = @('-wait', '-logfile', ('"' + $log + '"'), '-batch', ('"' + $startup + '"'))
    $matlab = Start-Process -FilePath {powershell_literal(self.endpoint.matlab_executable)} `
        -ArgumentList $arguments -WindowStyle Hidden -PassThru
    $limit = [DateTime]::UtcNow.AddSeconds(75)
    while (-not $matlab.HasExited -and -not [IO.File]::Exists($ready)) {{
        if ([DateTime]::UtcNow -gt $limit) {{ throw 'MATLAB scope startup timed out.' }}
        Start-Sleep -Milliseconds 100
    }}
    if ([IO.File]::Exists($ready)) {{ [Console]::WriteLine('DSP_SCOPE_READY') }}
    $matlab.WaitForExit()
    if ($matlab.ExitCode -ne 0) {{
        if ([IO.File]::Exists($log)) {{ Get-Content -LiteralPath $log -Tail 14 }}
        exit $matlab.ExitCode
    }}
}} finally {{
    if ($matlab -and -not $matlab.HasExited) {{ $matlab.Kill() }}
    [IO.File]::Delete($ready)
    [IO.File]::Delete($log)
    [IO.Directory]::Delete($job)
}}
'''

    def _wait_ready(self):
        stdout = self.process.stdout
        lines = SimpleQueue()

        def read_log():
            try:
                for line in stdout:
                    message = line.decode('utf-8', errors='replace').strip()
                    self.messages.append(message)
                    if message == 'DSP_SCOPE_READY':
                        lines.put(message)
            finally:
                lines.put(None)

        Thread(target=read_log, name='MATLAB scope SSH output', daemon=True).start()
        deadline = monotonic() + 80
        while not self.stop.is_set() and monotonic() < deadline:
            try:
                line = lines.get(timeout=0.1)
            except Empty:
                continue
            if line == 'DSP_SCOPE_READY':
                return
            if line is None:
                break
        details = '\n'.join(self.messages)
        raise RuntimeError(f'MATLAB 实时服务未就绪。{details}')

    def compute(self, count, waveform, *parameters):
        return self._exchange(count, struct.pack('>9d', count, waveform, *parameters))

    def filter(self, samples, alpha, state):
        count = len(samples)
        header = struct.pack('>9d', count, 4, 0, 0, 0, 0, alpha, 0, state)
        return self._exchange(count, header + np.asarray(samples, dtype='<f8').tobytes())

    def fir(self, samples, coefficients):
        samples, coefficients = np.asarray(samples), np.asarray(coefficients)
        validate_matlab_fir_shape(samples, coefficients)
        frames, channels = samples.shape
        if frames > MATLAB_FIR_BLOCK:
            raise ValueError(f'MATLAB 实时 FIR 每块最多 {MATLAB_FIR_BLOCK} 个样本')
        if np.iscomplexobj(samples) or np.iscomplexobj(coefficients):
            raise ValueError('MATLAB 实时 FIR 样本和系数必须是实数')
        samples = np.asarray(samples, dtype='<f8', order='C')
        coefficients = np.asarray(coefficients, dtype='<f8', order='C')
        if not np.isfinite(samples).all() or not np.isfinite(coefficients).all():
            raise ValueError('MATLAB 实时 FIR 样本和系数必须是有限值')
        request = struct.pack('>9d', frames, 5, channels, len(coefficients), 0, 0, 0, 0, 0)
        request += coefficients.tobytes()
        request += samples.tobytes()
        return self._exchange(frames, request, channels)

    def _exchange(self, count, request, channels=2):
        self.socket.sendall(request)
        data = bytearray(count * channels * 8)
        remaining = memoryview(data)
        while remaining:
            received = self.socket.recv_into(remaining)
            if not received:
                try:
                    self.process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
                raise ConnectionError('MATLAB 实时连接关闭。' + '\n'.join(self.messages))
            remaining = remaining[received:]
        return np.frombuffer(data, dtype='<f8').reshape(count, channels)

    def __exit__(self, *_):
        connected = self.socket is not None
        if self.socket is not None:
            self.socket.close()
            self.socket = None
        if self.process is not None:
            try:
                # After the sample socket reaches EOF, let the remote job
                # finish MATLAB shutdown and remove its temporary directory.
                self.process.wait(timeout=10 if connected else 3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
            self.process = None
