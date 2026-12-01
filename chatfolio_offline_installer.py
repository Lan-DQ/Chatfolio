"""Offline Chatfolio installer which upgrades the existing portable directory."""
from base64 import b64encode
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg

import psutil

from chatfolio_update_tool import apply_program, unpack_package
from workspace_updates import APP_VERSION


ARCHIVE = f'Chatfolio-v{APP_VERSION}-win64.zip'
ARCHIVE_SHA256 = '0b0305edf160c097cedafe8bff8370bb23feacc6577506592e589ab80f115b0b'
APP_REGISTRY = r'Software\Microsoft\Windows\CurrentVersion\App Paths\Chatfolio.exe'


def existing_install(path):
    try:
        return (path / 'Chatfolio.exe').is_file() and (path / '_internal').is_dir()
    except OSError:
        return False


def running_installs():
    found = set()
    for process in psutil.process_iter(['name', 'exe']):
        info = process.info
        if (info.get('name') or '').casefold() == 'chatfolio.exe' and info.get('exe'):
            path = Path(info['exe']).parent
            if existing_install(path):
                found.add(path.resolve())
    return found


def known_folders():
    home = Path.home()
    folders = {home / name for name in ('Desktop', 'Downloads', 'Documents')}
    key_name = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name) as key:
            for name in ('Desktop', 'Personal', '{374DE290-123F-4565-9164-39C4925C467B}'):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                    folders.add(Path(os.path.expandvars(value)))
                except OSError:
                    continue
    except OSError:
        pass
    return folders


def suggest_installs():
    candidates = running_installs()
    exe_dir = Path(sys.executable).resolve().parent
    program_root = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'Programs'
    hints = {Path.cwd(), exe_dir, program_root / 'Chatfolio'}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_REGISTRY) as key:
            hints.add(Path(winreg.QueryValue(key, None)).parent)
    except OSError:
        pass
    candidates.update(path.resolve() for path in hints if existing_install(path))
    for start in known_folders():
        remaining = 900
        for base, dirs, _ in os.walk(start):
            if remaining <= 0:
                break
            remaining -= 1
            current = Path(base)
            if existing_install(current):
                candidates.add(current.resolve())
                dirs.clear()
            elif len(current.relative_to(start).parts) >= 3:
                dirs.clear()
            else:
                dirs[:] = [name for name in dirs if not name.startswith(('.', '$'))
                           and not (current / name).is_symlink() and not (current / name).is_junction()]
    return sorted(candidates, key=lambda value: str(value).casefold())


def install_offline(root, archive, *, fresh):
    if fresh:
        if root.exists() and any(root.iterdir()):
            raise ValueError('首次安装请选择空目录。已有旧版时请选择覆盖更新。')
        root.mkdir(parents=True, exist_ok=True)
    elif not existing_install(root):
        raise ValueError('请选择已有 Chatfolio.exe 和 _internal 的旧程序目录。')
    if root in running_installs():
        raise ValueError('已经找到这份旧版。请退出 Chatfolio，再点覆盖更新。')
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != ARCHIVE_SHA256:
            raise ValueError('离线安装包校验失败。请重新获取安装程序。')
    lock = root / '.chatfolio-update-lock'
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError('这个目录已有另一个更新正在运行。') from exc
    try:
        with TemporaryDirectory(prefix='.chatfolio-stage-', dir=root) as temp:
            stage = Path(temp) / 'program'
            unpack_package(archive, stage)
            if root in running_installs():
                raise ValueError('请退出 Chatfolio，再点覆盖更新。')
            apply_program(root, stage)
    finally:
        lock.rmdir()
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APP_REGISTRY) as key:
            winreg.SetValueEx(key, '', 0, winreg.REG_SZ, str(root / 'Chatfolio.exe'))
    except OSError:
        pass


def delete_setup_after_exit():
    if not getattr(sys, 'frozen', False):
        return
    setup = str(Path(sys.executable).resolve()).replace("'", "''")
    script = f"""
Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue
for ($attempt = 0; $attempt -lt 120; $attempt++) {{
    try {{
        Remove-Item -LiteralPath '{setup}' -Force -ErrorAction Stop
        exit
    }} catch {{
        if (-not (Test-Path -LiteralPath '{setup}')) {{ exit }}
        Start-Sleep -Milliseconds 500
    }}
}}
"""
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    encoded = b64encode(script.encode('utf-16-le')).decode('ascii')
    subprocess.Popen([str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                     creationflags=subprocess.CREATE_NO_WINDOW, cwd=powershell.parent)


class OfflineInstaller:
    def __init__(self, window):
        self.window = window
        self.window.title(f'Chatfolio v{APP_VERSION} 安装与更新')
        self.window.resizable(False, False)
        self.busy = False
        self.only_upgrade = False
        frame = ttk.Frame(window, padding=22)
        frame.grid(sticky='nsew')
        ttk.Label(frame, text=f'Chatfolio v{APP_VERSION}', font=('Microsoft YaHei UI', 15, 'bold')).grid(
            row=0, column=0, columnspan=2, sticky='w')
        ttk.Label(frame, text='覆盖现有程序，日程、设置和插件会继续使用原来的 data。',
                  wraplength=500).grid(row=1, column=0, columnspan=2, sticky='w', pady=(9, 14))
        self.path = tk.StringVar()
        self.delete_setup = tk.BooleanVar(value=False)
        self.paths = ttk.Combobox(frame, width=68, textvariable=self.path)
        self.paths.grid(row=2, column=0, sticky='ew')
        self.browse = ttk.Button(frame, text='选择安装位置', command=self.browse_folder)
        self.browse.grid(row=2, column=1, padx=(8, 0))
        self.status = ttk.Label(frame, text='正在查找已安装的 Chatfolio…', wraplength=510)
        self.status.grid(row=3, column=0, columnspan=2, sticky='w', pady=(14, 10))
        self.delete_option = ttk.Checkbutton(frame, text='安装成功并退出后删除此安装包',
                                             variable=self.delete_setup)
        self.delete_option.grid(row=4, column=0, columnspan=2, sticky='w', pady=(0, 9))
        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=2, sticky='e')
        self.fresh = ttk.Button(buttons, text='首次安装', command=self.first_install)
        self.fresh.pack(side='left', padx=(0, 8))
        self.update = ttk.Button(buttons, text='覆盖更新', command=self.start)
        self.update.pack(side='left')
        self.update.configure(state='disabled')
        self.fresh.configure(state='disabled')
        window.protocol('WM_DELETE_WINDOW', lambda: None if self.busy else window.destroy())
        window.after(0, lambda: Thread(target=self.discover, daemon=True).start())

    def discover(self):
        candidates = suggest_installs()
        self.window.after(0, self.discovered, candidates)

    def discovered(self, candidates):
        self.only_upgrade = bool(candidates)
        self.paths.configure(values=tuple(map(str, candidates)))
        if len(candidates) == 1 and not self.path.get():
            self.path.set(str(candidates[0]))
        if not candidates and not self.path.get():
            default = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'Programs' / 'Chatfolio'
            self.path.set(str(default))
        message = {0: '可使用上面的默认安装位置，也可以点「选择安装位置」。已有旧版时请选择原目录。',
                   1: '找到旧版。关闭 Chatfolio 后，点「覆盖更新」。'}
        self.status.configure(text=message.get(len(candidates), '找到多份旧版，请从下拉框选择你平时使用的目录。'))
        self.update.configure(state='normal')
        self.fresh.configure(state='disabled' if candidates else 'normal')

    def browse_folder(self):
        current = Path(self.path.get())
        initial = current if current.is_dir() else current.parent if current.parent.is_dir() else Path.home()
        folder = filedialog.askdirectory(
            title='选择旧版程序目录' if self.only_upgrade else '选择安装目录',
            initialdir=str(initial), mustexist=False)
        if folder:
            self.path.set(folder)
            self.only_upgrade = self.only_upgrade or existing_install(Path(folder))
            self.fresh.configure(state='disabled' if self.only_upgrade else 'normal')

    def first_install(self):
        self.start(fresh=True)

    def start(self, *, fresh=False):
        if fresh and self.only_upgrade:
            return
        if not self.path.get().strip():
            self.status.configure(text='请先选择原 Chatfolio.exe 所在目录。')
            return
        try:
            root = Path(self.path.get().strip()).expanduser().resolve()
        except OSError as exc:
            self.status.configure(text=str(exc))
            return
        self.busy = True
        self.update.configure(state='disabled')
        self.fresh.configure(state='disabled')
        self.browse.configure(state='disabled')
        self.paths.configure(state='disabled')
        self.delete_option.configure(state='disabled')
        self.status.configure(text='正在校验离线包并安装，原来的 data 会保留…')
        Thread(target=self.work, args=(root, fresh), daemon=True).start()

    def work(self, root, fresh):
        try:
            install_offline(root, Path(__file__).resolve().with_name(ARCHIVE), fresh=fresh)
        except (OSError, RuntimeError, ValueError) as exc:
            self.window.after(0, self.failed, str(exc), fresh)
            return
        self.window.after(0, self.finished, root)

    def failed(self, text, fresh):
        self.busy = False
        self.status.configure(text=text)
        self.update.configure(state='normal')
        self.fresh.configure(state='disabled' if self.only_upgrade else 'normal')
        self.browse.configure(state='normal')
        self.paths.configure(state='normal')
        self.delete_option.configure(state='normal')

    def finished(self, root):
        self.busy = False
        status = f'已完成 v{APP_VERSION}。'
        if self.delete_setup.get():
            try:
                delete_setup_after_exit()
                status += '退出后会删除此安装包。'
            except OSError:
                status += '无法安排自动删除，可在退出后手动删除安装包。'
        self.status.configure(text=status)

        def run():
            try:
                subprocess.Popen([str(root / 'Chatfolio.exe')], cwd=root,
                                 env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})
            except OSError as exc:
                messagebox.showerror('无法打开 Chatfolio', str(exc))
                return
            self.window.destroy()
        self.update.configure(text='打开 Chatfolio', state='normal', command=run)


if __name__ == '__main__':
    window = tk.Tk()
    OfflineInstaller(window)
    window.mainloop()
