"""Run the existing local capture helper, with a Windows permission fallback."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import os
import subprocess

from scripts.wcdb_server import _NO_WINDOW


class _ExecuteInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('fMask', ctypes.c_ulong), ('hwnd', wintypes.HWND),
        ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
        ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
        ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
        ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE), ('hProcess', wintypes.HANDLE),
    ]


class _ElevatedHelper:
    def __init__(self, runtime, script, folder):
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        info = _ExecuteInfo(cbSize=ctypes.sizeof(_ExecuteInfo), fMask=0x40 | 0x100,
                            lpVerb='runas', lpFile=runtime,
                            lpParameters=subprocess.list2cmdline([str(script), str(folder)]),
                            lpDirectory=str(script.parent), nShow=0)
        if not shell.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
            raise RuntimeError('Windows 未启动提权捕获。可重试或粘贴已有密钥。')
        self.handle = wintypes.HANDLE(info.hProcess)

    def poll(self):
        if self.kernel.WaitForSingleObject(self.handle, 0) == 0x102:
            return None
        code = wintypes.DWORD()
        if not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            return 1
        return code.value

    def close(self):
        if self.poll() is None:
            self.kernel.TerminateProcess(self.handle, 1)
            self.kernel.WaitForSingleObject(self.handle, 8000)
        self.kernel.CloseHandle(self.handle)


def capture_attempt(runtime, script, directory, cancel, observe, *, elevated=False):
    folder = Path(directory)
    for filename in ('key_status.txt', 'key.txt', 'image_key.json'):
        (folder / filename).unlink(missing_ok=True)
    if elevated and os.name == 'nt':
        helper = _ElevatedHelper(runtime, script, folder)
        stop = helper.close
    else:
        helper = subprocess.Popen([runtime, str(script), str(folder)], cwd=script.parent,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, **_NO_WINDOW)

        def stop():
            if helper.poll() is None:
                helper.terminate()
                helper.wait(timeout=8)

    def status():
        try:
            return (folder / 'key_status.txt').read_text(encoding='utf-8').split(':', 1)[0].strip()
        except OSError:
            return ''

    try:
        while helper.poll() is None and not cancel.wait(0.4):
            observe(status())
        if cancel.is_set():
            raise RuntimeError('已取消捕获。')
        code = helper.poll()
        state = status()
        key = (folder / 'key.txt').read_text(encoding='utf-8').strip() if (
            code == 0 and (folder / 'key.txt').is_file()) else ''
        return state, key
    finally:
        stop()
