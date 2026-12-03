import json
from pathlib import Path
import subprocess
from time import monotonic, sleep
from uuid import uuid4


class DesktopMatlabProcess:
    """Track MATLAB started by the workstation's local Windows launcher."""

    def __init__(self, root, command, job):
        root = Path(root)
        root.mkdir(exist_ok=True)
        self.folder = root / uuid4().hex
        self.folder.mkdir()
        self.command = command
        request = {'executable': command[0], 'arguments': subprocess.list2cmdline(command[1:]),
                   'directory': str(job)}
        staged = self.folder / 'request.tmp'
        staged.write_text(json.dumps(request), encoding='utf-8')
        staged.replace(self.folder / 'request.json')

    @property
    def pid(self):
        return int((self.folder / 'pid').read_text(encoding='ascii'))

    def poll(self):
        try:
            return int((self.folder / 'exit').read_text(encoding='ascii'))
        except FileNotFoundError:
            return None

    def wait(self, timeout=None):
        deadline = monotonic() + (timeout if timeout is not None else 12)
        code = self.poll()
        while code is None:
            if monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.command, timeout)
            sleep(.04)
            code = self.poll()
        return code

    def kill(self):
        (self.folder / 'stop').touch()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.wait()
