"""Launch the standalone public media downloader."""
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk

from plugins.media_tools.downloader import SIZES, download, parse_link, preview
from plugins.media_tools.window import ToolWindow


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '--smoke':
        link = parse_link(sys.argv[2])
        Path(sys.argv[3]).write_text(f'{link.platform}|{link.kind}|{link.address}', encoding='utf-8')
        return
    if len(sys.argv) == 4 and sys.argv[1] == '--smoke-preview':
        result = preview(sys.argv[2])
        Path(sys.argv[3]).write_text(f'{result.platform}|{result.kind}|{result.detail}', encoding='utf-8')
        return
    window = ToolWindow('媒体链接下载')
    link = tk.StringVar()
    mode = tk.StringVar(value=next(iter(SIZES)))
    title = tk.StringVar()
    ttk.Label(window.body, text='粘贴 B 站视频、B 站图文动态或抖音视频的分享链接。', wraplength=510).pack(anchor='w')
    entry = ttk.Entry(window.body, textvariable=link)
    entry.pack(fill='x', pady=(7, 11))
    entry.focus_set()
    ttk.Label(window.body, text='视频画质').pack(anchor='w', pady=(0, 4))
    ttk.Combobox(window.body, values=tuple(SIZES), textvariable=mode, state='readonly').pack(anchor='w')
    window.output_picker('保存到')
    ttk.Label(window.body, textvariable=title, wraplength=510).pack(anchor='w', pady=(12, 0))

    def show_preview():
        address, maximum = link.get(), SIZES[mode.get()]
        title.set('')

        def present(result):
            title.set(f'{result.title}\n{result.platform} · {result.detail}')
            window.message.set('可以下载')

        window.start(lambda cancel, _: preview(address, maximum=maximum, cancel=cancel), present,
                     status='正在读取链接…')

    def save():
        address, maximum, directory = link.get(), SIZES[mode.get()], window.output.get()

        def present(files):
            window.outfile_list = files
            title.set(files[0].name if len(files) == 1 else f'已保存 {len(files)} 张图片')
            window.message.set(f'保存完成 · {files[0].parent}')

        window.start(lambda cancel, notify: download(address, directory, maximum=maximum, cancel=cancel,
                                                      notify=notify), present, status='正在读取链接…')

    window.action('预览', show_preview)
    window.action('下载', save)
    window.action('打开输出文件夹', window.open_output)
    window.root.mainloop()


if __name__ == '__main__':
    main()
