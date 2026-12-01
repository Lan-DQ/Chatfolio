"""Launch the standalone format converter."""
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from plugins.media_tools.converter import FORMATS, convert
from plugins.media_tools.file_ops import Cancelled
from plugins.media_tools.window import ToolWindow


def main():
    if len(sys.argv) == 6 and sys.argv[1] == '--smoke':
        result = convert(sys.argv[2], sys.argv[3], sys.argv[4])
        Path(sys.argv[5]).write_text(str(result), encoding='utf-8')
        return
    window = ToolWindow('格式转换')
    selected = []
    files = tk.StringVar(value='尚未选择文件')
    mode = tk.StringVar(value=next(iter(FORMATS)))
    ttk.Button(window.body, text='添加文件', command=lambda: add_files()).pack(anchor='w')
    ttk.Label(window.body, textvariable=files).pack(anchor='w', pady=(7, 4))
    listing = tk.Listbox(window.body, height=6, selectmode='extended', exportselection=False)
    listing.pack(fill='both', expand=True)
    ttk.Label(window.body, text='输出格式').pack(anchor='w', pady=(8, 3))
    ttk.Combobox(window.body, values=tuple(FORMATS), textvariable=mode, state='readonly').pack(anchor='w')
    window.output_picker('输出到')

    def add_files():
        paths = filedialog.askopenfilenames(parent=window.root, title='选择图片、视频或音频')
        for name in paths:
            path = Path(name)
            if path not in selected:
                selected.append(path)
                listing.insert('end', path.name)
        files.set(f'已选 {len(selected)} 个文件' if selected else '尚未选择文件')

    def remove():
        for index in reversed(listing.curselection()):
            listing.delete(index)
            selected.pop(index)
        files.set(f'已选 {len(selected)} 个文件' if selected else '尚未选择文件')

    def convert_selected():
        if not selected:
            window.message.set('请先选择文件。')
            return
        directory = Path(window.output.get())
        if not directory.is_dir():
            window.message.set('请选择一个存在的输出文件夹。')
            return
        items, target = tuple(selected), FORMATS[mode.get()]

        def job(cancel, notify):
            outputs, errors = [], []
            for index, source in enumerate(items, 1):
                notify(f'正在处理 {index} / {len(items)} · {source.name}')
                try:
                    outputs.append(convert(source, directory, target, cancel=cancel))
                except Cancelled:
                    return outputs, errors, True
                except (OSError, ValueError, Warning) as error:
                    reason = (str(error).splitlines() or ['无法转换'])[0]
                    errors.append(f'{source.name} · {reason[:180]}')
            return outputs, errors, False

        def present(result):
            outputs, errors, stopped = result
            window.outfile_list = outputs
            summary = f'{"已停止" if stopped else "处理完成"} · 成功 {len(outputs)} · 失败 {len(errors)}'
            window.message.set(summary + (f'\n{errors[0]}' if errors else ''))

        window.start(job, present, status='正在准备转换…')

    window.action('开始转换', convert_selected)
    window.action('移除所选', remove)
    window.action('打开输出文件夹', window.open_output)
    window.root.mainloop()


if __name__ == '__main__':
    main()
