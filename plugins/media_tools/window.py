"""Shared Windows GUI for local media jobs."""
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, ttk

from plugins.media_tools.file_ops import Cancelled


class ToolWindow:
    def __init__(self, title):
        self.root = tk.Tk()
        self.root.title(title + ' · Chatfolio')
        self.root.geometry('640x460')
        self.root.minsize(548, 415)
        ttk.Style(self.root).configure('Title.TLabel', font=('Microsoft YaHei UI', 20, 'bold'))
        self.frame = ttk.Frame(self.root, padding=(22, 16))
        self.frame.pack(fill='both', expand=True)
        ttk.Label(self.frame, text=title, style='Title.TLabel').pack(anchor='w', pady=(0, 12))
        self.body = ttk.Frame(self.frame)
        self.body.pack(fill='both', expand=True)
        self.bottom = ttk.Frame(self.frame)
        self.bottom.pack(fill='x', pady=(10, 0))
        self.footer = ttk.Frame(self.frame)
        self.footer.pack(fill='x', pady=(7, 0))
        self.output = tk.StringVar()
        self.cancel_button = ttk.Button(self.bottom, text='停止', command=self.stop, state='disabled')
        self.cancel_button.pack(side='right')
        self.message = tk.StringVar(value='就绪')
        ttk.Label(self.footer, textvariable=self.message, wraplength=520).pack(anchor='w')
        self.outfile_list = []
        self.actions = []
        self.events = Queue()
        self.cancel = None
        self.closing = False
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def output_picker(self, label):
        home = Path.home()
        folder = home / 'Downloads'
        self.output.set(str(folder if folder.is_dir() else home))
        ttk.Label(self.body, text=label).pack(anchor='w', pady=(8, 3))
        row = ttk.Frame(self.body)
        row.pack(fill='x')
        ttk.Entry(row, textvariable=self.output).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='选择文件夹', command=self.choose_output).pack(side='left', padx=(8, 0))

    def choose_output(self):
        path = filedialog.askdirectory(parent=self.root, initialdir=self.output.get(), mustexist=True)
        if path:
            self.output.set(path)

    def action(self, text, command):
        action = ttk.Button(self.bottom, text=text, command=command)
        action.pack(side='left', padx=(0, 8))
        self.actions.append(action)

    def open_output(self):
        path = self.outfile_list[0].parent if self.outfile_list else Path(self.output.get())
        try:
            os.startfile(str(path))
        except OSError:
            self.message.set('打不开输出文件夹，请检查路径。')

    def start(self, job, present, *, status):
        if self.cancel is not None:
            return
        self.cancel = cancel = Event()
        self.message.set(status)
        self.cancel_button.configure(state='normal')
        for button in self.actions:
            button.configure(state='disabled')

        def work():
            try:
                result = job(cancel, lambda text: self.events.put(('status', text)))
            except Cancelled:
                self.events.put(('stopped', None))
            except Exception as error:
                self.events.put(('error', str(error)[:800] or '操作未完成。'))
            else:
                self.events.put(('done', result))

        Thread(target=work, daemon=True).start()
        self.root.after(80, self.poll, present)

    def poll(self, present):
        while True:
            try:
                action, value = self.events.get_nowait()
            except Empty:
                self.root.after(80, self.poll, present)
                return
            if action == 'status':
                if not self.cancel.is_set():
                    self.message.set(value)
                continue
            self.cancel = None
            if self.closing:
                self.root.destroy()
                return
            self.cancel_button.configure(state='disabled')
            for button in self.actions:
                button.configure(state='normal')
            if action == 'done':
                present(value)
            else:
                self.message.set('已停止。' if action == 'stopped' else value)
            return

    def stop(self):
        if self.cancel is not None:
            self.cancel.set()
            self.cancel_button.configure(state='disabled')
            self.message.set('正在停止…')

    def close(self):
        if self.cancel is None:
            self.root.destroy()
        else:
            self.closing = True
            self.stop()
