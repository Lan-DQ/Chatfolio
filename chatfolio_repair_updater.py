"""Migrate the v3.2.9 updater in place without replacing the desktop application."""
import hashlib
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
import tkinter as tk
from tkinter import filedialog, ttk

from chatfolio_offline_installer import suggest_installs


LEGACY_DESKTOP_SHA256 = '6daea751a4a3d8edda14df3daca4cf14c3f02b577b20ecf47a0b5a9e70260756'
HELPER = 'Chatfolio-Update-Windows.exe'


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def repair(root, component, expected):
    root = root.resolve()
    app = root / 'Chatfolio.exe'
    folder = root / '_internal' / 'update'
    target = folder / HELPER
    if (not app.is_file() or checksum(app) != LEGACY_DESKTOP_SHA256 or not target.is_file()
            or any(path.is_symlink() or path.is_junction() for path in (app, folder.parent, folder, target))):
        raise ValueError('请选原来使用的 Chatfolio v3.2.9 程序目录。')
    if checksum(component) != expected:
        raise ValueError('更新组件校验失败。')
    if checksum(target) == expected:
        return
    backup = folder / (HELPER + '.bak')
    if not backup.exists():
        with target.open('rb') as original, backup.open('xb') as saved:
            shutil.copyfileobj(original, saved)
    with NamedTemporaryFile(dir=folder, suffix='.pending', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with component.open('rb') as source:
                shutil.copyfileobj(source, stream)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        if checksum(temporary) != expected:
            raise ValueError('复制后的更新组件校验失败。')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    window = tk.Tk()
    window.title('Chatfolio v3.2.9 更新组件修复')
    frame = ttk.Frame(window, padding=18)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='只替换更新组件，保留原程序和 data 文件夹。').grid(
        row=0, column=0, columnspan=2, sticky='w')
    location = tk.StringVar()
    status = tk.StringVar(value='请选择原来的 Chatfolio 安装目录。')
    ttk.Combobox(frame, width=62, textvariable=location, values=[str(p) for p in suggest_installs()]).grid(
        row=1, column=0, sticky='ew', pady=(10, 8))

    def browse():
        selected = filedialog.askdirectory(title='选择 Chatfolio v3.2.9 的程序目录')
        if selected:
            location.set(selected)

    def apply():
        raw = location.get().strip()
        if not raw:
            status.set('请先选择 Chatfolio v3.2.9 的程序目录。')
            return
        payload = Path(__file__).resolve().parent / 'repair-component'
        try:
            repair(Path(raw), payload / HELPER, (payload / 'sha256.txt').read_text(encoding='ascii').strip())
        except (OSError, ValueError) as error:
            status.set(str(error))
        else:
            status.set('更新组件已修复。回到 Chatfolio，重新检查更新。')

    ttk.Button(frame, text='选择目录', command=browse).grid(row=1, column=1, padx=(8, 0))
    ttk.Label(frame, textvariable=status, wraplength=470).grid(row=2, column=0, columnspan=2, sticky='w')
    ttk.Button(frame, text='修复更新', command=apply).grid(row=3, column=1, pady=(10, 0))
    window.mainloop()


if __name__ == '__main__':
    main()
