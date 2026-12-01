"""Local configuration and Windows-protected secrets for the desktop app."""
import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock


class _Blob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.c_void_p)]


def _crypt(data, encrypt):
    if os.name != 'nt':
        raise OSError('当前系统无法访问 Windows 凭据。')
    data = ctypes.create_string_buffer(data)
    incoming = _Blob(len(data) - 1, ctypes.addressof(data))
    outgoing = _Blob()
    library = ctypes.windll.crypt32
    function = library.CryptProtectData if encrypt else library.CryptUnprotectData
    if not function(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(outgoing.pbData))


class Preferences:
    def __init__(self, root):
        self.path = Path(root) / 'settings.json'
        self.lock = RLock()
        try:
            self.values = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.values = {}
        if not isinstance(self.values, dict):
            self.values = {}

    def get(self, name, default=None):
        with self.lock:
            return self.values.get(name, default)

    def update(self, **values):
        with self.lock:
            current = {**self.values, **values}
            temp = None
            try:
                with NamedTemporaryFile(mode='w', encoding='utf-8', delete=False,
                                        dir=self.path.parent, prefix='.settings-') as stream:
                    temp = Path(stream.name)
                    json.dump(current, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                temp.replace(self.path)
                self.values = current
            finally:
                if temp:
                    temp.unlink(missing_ok=True)

    def secret(self, name):
        value = self.get(name, '')
        if not value:
            return ''
        try:
            return _crypt(base64.b64decode(value, validate=True), False).decode('utf-8')
        except (OSError, ValueError):
            return ''

    @staticmethod
    def encode_secret(value):
        return base64.b64encode(_crypt(value.encode('utf-8'), True)).decode('ascii') if value else ''
