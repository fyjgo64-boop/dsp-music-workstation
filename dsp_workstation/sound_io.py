from contextlib import contextmanager
from functools import lru_cache


class AudioDeviceError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def audio_api():
    try:
        import sounddevice
    except (ImportError, OSError, RuntimeError, UnicodeError) as error:
        raise AudioDeviceError('当前 Windows 会话无法初始化声卡。可继续使用仪器和离线处理。') from error
    return sounddevice


@contextmanager
def audio_operation():
    api = audio_api()
    try:
        yield api
    except api.PortAudioError as error:
        raise AudioDeviceError(str(error)) from error
