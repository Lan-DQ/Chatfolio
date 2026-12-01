# -*- coding: utf-8 -*-
"""微信聊天记录批量导出工具 v2.2.0 —— 自绘界面版。

功能与 v2.0.0 一致（获取密钥 / 连接数据库 / 勾选会话 / 批量导出 /
进度取消 / 预览 / 编辑给 AI 的指令），界面层是重写的：
  · 背景：渐变 + 柔和光晕（也支持放自己的图，见 ui_theme.find_bg_image）
  · 面板：玻璃拟态（背景与面板色混合后切圆角）
  · 控件：全部 Canvas 自绘，圆角走 PIL 超采样抗锯齿，悬停/按下带缓动
  · 深浅主题可切换，选择会记住
  · 导出目录、工作目录都会记住，下次开程序不用重选

v2.2.0 相对 v2.1.0 修的问题（都影响可用性）：
  · 所有按钮都点不动 —— tkinter 的 event.type 是 EventType 枚举而不是 int，
    查表永远查不到，事件被静默丢弃
  · 背景在正常启动路径下从未被画出来
  · 重绘时旧行图元不清理，反复重绘会叠加（"窗口一闪就多一个控件"）
  · 页面重建后旧控件仍留在输入名单里，用旧状态操作新画布
  · 滚轮事件没登记进映射表，只能拖滚动条
  · 复选框图用了单槽缓存，导致整个列表的勾选状态显示串味
  · 关窗口被数据库清理阻塞（现在先关窗，清理转后台）

界面层全部在 gui/ui_theme.py 与 gui/ui_widgets.py，本文件只负责业务编排。
"""
import datetime
import ctypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk

# ── 路径解析（PyInstaller onefile 下 __file__ 在临时解包目录，必须以 exe 为准）──
if getattr(sys, 'frozen', False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPTS_DIR = os.path.join(BASE, 'scripts')
EXPORTERS_DIR = os.path.join(BASE, 'exporters')
GUI_DIR = os.path.join(BASE, 'gui')
for _p in (SCRIPTS_DIR, EXPORTERS_DIR, GUI_DIR, BASE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

if sys.stdout:
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from export_paths import filesystem_path
import ui_theme as T            # noqa: E402
import ui_widgets as W          # noqa: E402
import session_tags             # noqa: E402

ROOT = BASE
DEFAULT_OUT = os.path.join(os.environ.get('USERPROFILE', BASE), 'Desktop', 'wx_export')
OUT = DEFAULT_OUT
DEFAULT_EXPORT_LOCATION = os.path.join('.', 'data')
DEFAULT_EXPORT_ROOT = os.path.join(ROOT, 'data')
KEY_FILE = os.path.join(OUT, 'key.txt')
SETTINGS_FILE = os.path.join(ROOT, '.ui_settings')
# 会话标签单独一份文件：.ui_settings 是逐行 key=value、非原子写，
# 塞进会随数据量增长而变脆（详见 gui/session_tags.py 的说明）。
TAGS_FILE = os.path.join(ROOT, session_tags.FILE_NAME)
APP_TITLE = '微信聊天记录批量导出工具'
APP_VERSION = 'v3.2.0'

FORMAT_CHOICES = [
    ('Markdown 单文件（推荐）', 'md'),
    ('AI 语料 JSONL（适合入库/RAG）', 'ai'),
    ('HTML（气泡页面，含图片）', 'html'),
    ('Excel（.xlsx 表格）', 'excel'),
    ('CSV（.csv 表格）', 'csv'),
    ('PDF（含内嵌图片）', 'pdf'),
    ('TXT（纯文本）', 'txt'),
    ('JSON（结构化）', 'json'),
]
FORMAT_HINTS = {
    'md': '每个会话一个 .md，直接放在导出目录下',
    'ai': '每个会话一个文件夹，含 对话.jsonl（带发言人/类型/图片路径）',
    'html': '每个会话一个文件夹，含 index.html + 图片\\',
    'excel': '每个会话一个文件夹，含 <会话名>.xlsx',
    'csv': '每个会话一个文件夹，含 对话.csv',
    'pdf': '每个会话一个文件夹，含 <会话名>.pdf（图片内嵌）',
    'txt': '每个会话一个文件夹，含 对话.txt',
    'json': '每个会话一个文件夹，含 对话.json',
}
FORMAT_DEFAULT = 'md'


def _fmt_dur(sec):
    """把秒数说成人话（进度窗显示剩余时间用）。"""
    sec = max(0, int(sec))
    if sec < 60:
        return f'{sec} 秒'
    return f'{sec // 60} 分 {sec % 60} 秒'


def load_saved_key(out_root=DEFAULT_OUT):
    for path in dict.fromkeys((os.path.join(out_root, 'key.txt'), KEY_FILE,
                               os.path.join(os.environ.get('USERPROFILE', 'C:'),
                                            'Desktop', 'wechat_export', 'WeChat', 'key.txt'))):
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8', errors='ignore') as f:
                    k = f.read().strip()
                if re.fullmatch(r'[0-9a-fA-F]{64}', k):
                    return k
            except OSError:
                pass
    return ''


from scripts.wechat_locations import (
    _documents_dirs, _wechat_configured_dirs, _is_wechat_data_dir,
    find_account_dirs, _resolve_wechat_data, _resolve_data_selection, find_xwechat_dirs,
)


def clean_wxid(wxid):
    parts = str(wxid or '').split('_')
    if len(parts) >= 3 and parts[0] == 'wxid':
        return '_'.join(parts[:2])
    return str(wxid or '')


def load_settings():
    d = {'theme': 'light'}
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, encoding='utf-8') as f:
                for line in f:
                    if '=' in line:
                        k, v = line.split('=', 1)
                        d[k.strip()] = v.strip()
    except OSError:
        pass
    return d


def save_settings(d):
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            for k, v in d.items():
                f.write(f'{k}={v}\n')
    except OSError:
        pass


class App:
    # 页面布局常量
    W, H = 1060, 700

    def __init__(self):
        self.root = tk.Tk()
        self.root.title(f'{APP_TITLE} {APP_VERSION}')
        self.root.geometry(f'{self.W}x{self.H}')
        self.root.minsize(940, 640)
        self._set_icon()

        self.settings = load_settings()
        self.theme = T.THEMES.get(self.settings.get('theme', 'light'), T.THEMES['light'])
        self._incremental_export = self.settings.get('archive_incremental', '1') == '1'
        self._copy_attachments = self.settings.get('copy_attachments', '1') == '1'
        self._export_tag = ''
        saved_export = self.settings.get('export_root', '')
        desktop = os.path.join(os.environ.get('USERPROFILE', BASE), 'Desktop')
        if os.path.normcase(os.path.normpath(saved_export)) == os.path.normcase(desktop):
            saved_export = ''
        self.exp_root = self._resolve_export_root(
            self.settings.get('archive_root') or saved_export)

        # 会话标签：单独一份 JSON。读坏了也只是标签没了，不会连累主题/目录等设置。
        self.tag_store = session_tags.TagStore(TAGS_FILE)
        saved_out = self.settings.get('out_root', '')
        self.out_root = saved_out if saved_out and os.path.isdir(saved_out) else DEFAULT_OUT
        self.key = load_saved_key(self.out_root) or None
        self.wcdb = None
        self.sessions = []
        self.nick_map = {}
        self.busy = False
        self._busy_text = ''
        self._busy_bar = None
        self._busy_job = None
        self._busy_phase = 0
        self.page = 'home'
        self._widgets = []          # 需要在重绘时重建的自绘控件
        self._entries = []          # 真实 tk.Entry（叠在 Canvas 上，必须显式销毁）
        self._sel_item = None       # 「已选 N 个」文本图元 id（只建一次，避免堆积）
        self._key_visible = False
        self._toast_job = None

        self.sf = W.Surface(self.root, self.theme,
                            T.find_bg_image(BASE))
        self.sf.font = T.pick_font(self.root)
        # 控件回调里抛异常时别再静默吞掉（写日志 + 提示一次）
        self._last_ui_err = ''
        self.sf.on_error = self._ui_error
        self.root.update_idletasks()
        self.sf.redraw_bg()

        self.root.protocol('WM_DELETE_WINDOW', self.quit_app)
        self.root.bind('<Configure>', self._on_resize)
        self.root.bind('<Escape>', lambda e: self._close_popups())

        self.build_home()
    # ────────────────────── 基础设施 ──────────────────────

    def _set_icon(self):
        self._ico = ''
        for p in (os.path.join(BASE, 'icon.ico'), os.path.join(GUI_DIR, 'icon.ico')):
            if os.path.exists(p):
                try:
                    self.root.iconbitmap(p)
                    self._ico = p
                    break
                except Exception:
                    pass

    def _clear_page(self):
        """切换页面前彻底清场。

        三个必须都做，少一个就会出现"新页面画在旧页面上"的重叠：
          1. 删掉除背景外的所有 Canvas 图元（不能靠 tag —— 手画的图元没打标签）；
          2. 销毁真实 tk 控件（Entry 是叠在 Canvas 上的，不随图元一起消失）；
          3. 清空自绘控件的引用表与动画队列（否则旧动画还在跑，去操作已删除的图元）。
        """
        cv = self.sf.canvas
        for iid in cv.find_all():
            if '__bg' not in cv.gettags(iid):
                cv.delete(iid)
        # 自绘控件都注册在 Surface 上当输入消费者，切页/重建时必须注销干净。
        # 只遍历 self._widgets 是不够的：CheckList 等不一定被登记进去，
        # 残留的旧实例会继续收事件（用旧的坐标和状态去操作新画布），
        # 表现为"某一行/某个控件行为诡异"。
        self.sf.unregister_all_input()
        for w in self._widgets:
            if hasattr(w, 'unbind'):
                try:
                    w.unbind()
                except Exception:
                    pass
        for w in self._entries:
            try:
                w.destroy()
            except Exception:
                pass
        self._entries.clear()
        self._widgets.clear()
        self._busy_bar = None
        self._sel_item = None      # 旧图元已被删除，引用必须清掉
        if getattr(self, '_anim', None):
            self.sf.anim.clear()
        self.sf.canvas.configure(cursor='')

    def _on_resize(self, e):
        if e.widget is not self.root:
            return
        if (self.W, self.H) == (e.width, e.height):
            return
        self.W, self.H = e.width, e.height
        # 拖动窗口时不必每像素重绘，停顿后再重排
        if getattr(self, '_rs_job', None):
            self.root.after_cancel(self._rs_job)
        self._rs_job = self.root.after(140, self._relayout)

    def _relayout(self):
        self._rs_job = None
        self.sf.size = (0, 0)
        self.sf.redraw_bg()
        self._rebuild_page()

    def _rebuild_page(self):
        builder = self.build_sessions if self.page == 'sessions' else self.build_home
        builder()

    def _close_popups(self):
        for w in self._widgets:
            if hasattr(w, 'close'):
                w.close()

    def _ui_error(self, exc):
        """界面回调里抛出的异常：写 `.ui_errors.log` + 弹一次提示。

        为什么需要：自绘控件的回调是在 Surface.dispatch_input 里被调用的，
        以前那里 `except Exception: pass`。后果是"点了没反应/弹出一个空框"
        这类问题完全没有线索（标签弹窗就是这么被坑过一次）。
        """
        import traceback
        txt = ''.join(traceback.format_exception_only(type(exc), exc)).strip()
        try:
            with open(os.path.join(ROOT, '.ui_errors.log'), 'a',
                      encoding='utf-8') as f:
                f.write(f'{datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")} {txt}\n')
                f.write(traceback.format_exc() + '\n')
        except OSError:
            pass
        if txt != self._last_ui_err:
            self._last_ui_err = txt
            try:
                self.toast(f'界面出错了（已记到 .ui_errors.log）：{txt[:64]}',
                           'err', 5000)
            except Exception:
                pass

    def _toast_rect(self, w=340, h=46):
        x2, y2 = self.W - 26, self.H - 26
        return x2 - w, y2 - h, x2, y2

    def toast(self, msg, kind='info', ms=2600):
        """右下角浮出提示，几秒后自己消失（比弹窗打断感小）。"""
        th = self.theme
        col = {'info': th['accent'], 'ok': th['ok'], 'err': th['err'],
               'warn': th['warn']}.get(kind, th['accent'])
        cv = self.sf.canvas
        cv.delete('toast')
        w, h = 340, 46
        x1, y1, x2, y2 = self._toast_rect(w, h)
        self.sf.draw_panel(x1, y1, x2, y2, 12, 0.96, border=True, tags='toast')
        T.round_rect_items(cv, x1, y1, x1 + 4, y2, 2, col, '', 0, tags=('toast',))
        cv.create_text(x1 + 20, (y1 + y2) / 2, text=msg, anchor='w',
                       fill=th['text'], font=(self.sf.font, 10), tags='toast')

        # 淡入
        start_y = y2 + 30

        def frame(v):
            cv.delete('toast')
            yy = start_y + (y1 - start_y) * v
            self.sf.draw_panel(x1, yy, x2, yy + h, 12, 0.96, border=True,
                               tags='toast')
            T.round_rect_items(cv, x1, yy, x1 + 4, yy + h, 2, col, '', 0,
                               tags=('toast',))
            cv.create_text(x1 + 20, yy + h / 2, text=msg, anchor='w',
                           fill=th['text'], font=(self.sf.font, 10), tags='toast')

        self.sf.anim.animate('toastin', 0.22, 'out_cubic', frame)
        if self._toast_job:
            self.root.after_cancel(self._toast_job)
        self._toast_job = self.root.after(ms, lambda: cv.delete('toast'))

    def busy_on(self, text='处理中…'):
        self.busy = True
        self._busy_text = text
        self._busy_phase = 0
        if self.page == 'home':
            self._refresh_home_actions()
            self._draw_home_progress()
        if self._busy_job is None:
            self._busy_job = self.root.after(90, self._pulse_busy)

    def _draw_home_progress(self):
        self.sf.canvas.delete('busy')
        x = (self.W - 360) / 2
        y = self.status_y + 19
        self.sf.draw_panel(x, y, x + 360, y + 58, 12, 0.90, tags='busy')
        self.sf.text(self.W / 2, y + 20, self._busy_text, 10,
                     self.theme['text'], bold=True, anchor='center', tags='busy')
        self._busy_bar = W.ProgressBar(self.sf, x + 24, y + 36, 312, 8, tags=('busy',))
        self._busy_bar.set(self._busy_phase, animate=False)

    def _pulse_busy(self):
        self._busy_job = None
        if self._busy_text:
            self._busy_phase = (self._busy_phase + 9) % 100
            if self._busy_bar is not None:
                self._busy_bar.set(self._busy_phase, animate=False)
            self._busy_job = self.root.after(90, self._pulse_busy)

    def busy_off(self):
        self.busy = False
        self._busy_text = ''
        self._busy_bar = None
        if self._busy_job is not None:
            self.root.after_cancel(self._busy_job)
            self._busy_job = None
        self.sf.canvas.delete('busy')
        if self.page == 'home':
            self._refresh_home_actions()

    # ────────────────────── 通用绘制片段 ──────────────────────

    def draw_header(self, subtitle):
        th = self.theme
        self.sf.text(38, 44, APP_TITLE, 18, th['text'], True)
        self.sf.text(38, 70, subtitle, 10, th['text_dim'])
        lbl = '🌙 深色' if th['name'] == 'light' else '☀ 浅色'
        self._widgets.append(
            W.Button(self.sf, self.W - 150, 34, 112, 38, lbl, kind='ghost',
                     font_size=10, command=self.toggle_theme, hover_dur=0.12))

    def toggle_theme(self):
        name = 'dark' if self.theme['name'] == 'light' else 'light'
        self.theme = T.THEMES[name]
        self.settings['theme'] = name
        save_settings(self.settings)
        # 行底色/复选框的图里烤着颜色，换主题必须让它们重画
        for w in self._widgets:
            if hasattr(w, '_clear_photo_cache'):
                try:
                    w._clear_photo_cache()
                except Exception:
                    pass
        self.sf.set_theme(self.theme)
        self.sf.font = T.pick_font(self.root)
        self._widgets.clear()
        self._rebuild_page()

    def _fit_text(self, s, max_px, size):
        """按像素宽度裁剪文本，超出时保留开头与结尾（路径的关键信息在两头）。

        直接按字符数截断会把 'C:\\Users\\someone\\Documents\\xwechat_files'
        变成 '...eone\\Documents\\xwechat_files' —— 开头最关键的部分反而没了。
        """
        s = str(s or '')
        if not s:
            return ''
        try:
            import tkinter.font as tkfont
            f = tkfont.Font(family=self.sf.font, size=size)
            if f.measure(s) <= max_px:
                return s
            ell = '…'
            lo, hi = 0, len(s)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                head = mid // 2 + mid % 2
                tail = mid - head
                cand = s[:head] + ell + (s[-tail:] if tail else '')
                if f.measure(cand) <= max_px:
                    lo = mid
                else:
                    hi = mid - 1
            head = lo // 2 + lo % 2
            tail = lo - head
            return s[:head] + ell + (s[-tail:] if tail else '')
        except Exception:
            return s if len(s) <= 26 else s[:13] + '…' + s[-12:]

    def draw_info_card(self, x, y, w, title, value, note, ok=True, on_click=None,
                       btn_text='浏览'):
        """一张信息卡。on_click 不为空时右下角出现按钮（默认「浏览」）。"""
        th = self.theme
        self.sf.draw_panel(x, y, x + w, y + 96, 14, 0.82)
        self.sf.text(x + 18, y + 24, title, 9, th['text_dim'])
        avail = w - 36 - (86 if on_click else 0)
        self.sf.text(x + 18, y + 50, self._fit_text(value, avail, 11),
                     11, th['text'], True)
        self.sf.text(x + 18, y + 74, self._fit_text(('✓ ' if ok else '· ') + note, avail, 9), 9,
                     th['ok'] if ok else th['text_dim'])
        if on_click:
            button = W.Button(self.sf, x + w - 84, y + 60, 66, 26, btn_text,
                              kind='ghost', font_size=9, radius=8,
                              command=on_click, hover_dur=0.12)
            self._widgets.append(button)
            self._home_folder_buttons.append(button)

    def _account_label(self):
        """「账号」那一格显示什么。"""
        acc = getattr(self, 'account_dir', '') or ''
        if not acc:
            return '未选择', '请先确认数据目录和账号'
        return os.path.basename(acc), '已选中账号'

    def pick_account(self):
        """选具体账号目录（对应 issue #2：同机多账号时会连到别人的库）。"""
        accs = find_account_dirs(getattr(self, 'data_dir', '') or '')
        usable = [(n, p) for n, p, has in accs if has]
        if not accs:
            self.toast('这个数据目录里没有找到账号文件夹（wxid_…）', 'warn', 3200)
            return
        if len(usable) <= 1:
            if usable:
                self._select_account(usable[0][1])
                self.build_home()
                self.toast(f'只有一个可用账号，已选中：{usable[0][0]}', 'ok', 3000)
            else:
                self.toast('这些账号目录里都没有 session.db', 'warn', 3200)
            return

        win = self._dlg('选择要导出的微信账号')
        win.geometry('560x420')
        win.configure(bg=T.rgb2hex(self.theme['bg_top']))
        tk.Label(win, text='请选择要导出的微信账号。数据库密钥须与所选账号匹配。',
                 bg=T.rgb2hex(self.theme['bg_top']),
                 fg=T.rgb2hex(self.theme['text']), justify='left',
                 font=(self.sf.font, 10)).pack(anchor='w', padx=18, pady=(14, 8))
        box = tk.Frame(win, bg=T.rgb2hex(self.theme['bg_top']))
        box.pack(fill='both', expand=True, padx=18)

        def choose(path, name):
            self._select_account(path)
            try:
                win.destroy()
            except Exception:                    # noqa: BLE001
                pass
            self.build_home()
            self.toast(f'已选中账号：{name}', 'ok', 3000)

        for name, path, has in accs:
            label = f'{name}' + ('' if has else '   （没有 session.db，不可用）')
            b = tk.Button(box, text=label, anchor='w', relief='flat',
                          font=(self.sf.font, 10),
                          state='normal' if has else 'disabled',
                          command=(lambda p=path, n=name: choose(p, n)) if has else None)
            b.pack(fill='x', pady=3)
        tk.Button(win, text='取消', relief='flat',
                  font=(self.sf.font, 10),
                  command=lambda: win.destroy()).pack(anchor='e', padx=18, pady=10)

    # ────────────────────── 首页 ──────────────────────

    def build_home(self):
        self.page = 'home'
        self._clear_page()
        th = self.theme
        cv = self.sf.canvas

        self.draw_header('批量勾选会话 · 一键导出 AI 语料')

        if not hasattr(self, 'data_dir'):
            saved_data = self.settings.get('data_dir', '')
            self.data_dir = _resolve_wechat_data(saved_data) or find_xwechat_dirs()
        usable = self._available_accounts()
        self._home_folder_buttons = []
        gap, margin = 20, 38
        cw = (self.W - margin * 2 - gap) // 2
        top = 106
        second_row = top + 108
        self.draw_info_card(margin, top, cw, '微信数据目录',
                            self.data_dir or '未检测到',
                            ('手动选择' if self.settings.get('data_dir') == self.data_dir
                             else '自动检测到数据库') if usable else '请浏览并选择含数据库的目录',
                            bool(usable), self.pick_data_dir)
        self.draw_info_card(margin + cw + gap, top, cw, '导出工作目录',
                            self.out_root, '密钥与日志存放处', True,
                            self.pick_out_dir)
        has_key = self._has_valid_key()
        self.draw_info_card(margin + cw + gap, second_row, cw, '数据库密钥',
                            '已输入' if has_key else '未设置',
                            '可以尝试连接所选账号' if has_key else '获取密钥，或在下方粘贴',
                            has_key)
        acc_val, acc_note = self._account_label()
        if len(usable) > 1 and not self.account_dir:
            acc_note = f'发现 {len(usable)} 个账号，请选择一个'
        self.draw_info_card(
            margin, second_row, cw, '微信账号',
            acc_val, acc_note,
            bool(getattr(self, 'account_dir', '')), self.pick_account,
            btn_text='切换' if len(usable) > 1 else '选择')

        # 密钥输入
        ey = second_row + 108
        self.sf.draw_panel(margin, ey, self.W - margin, ey + 96, 14, 0.82)
        self.sf.text(margin + 18, ey + 24, '密钥', 9, th['text_dim'])
        self.key_var = tk.StringVar(value=self.key_input_value())
        self._key_entry = W.Entry(self.sf, margin + 18, ey + 34,
                                  self.W - margin * 2 - 140, 32,
                                  textvariable=self.key_var,
                                  show='' if self._key_visible else '*')
        self._entries.append(self._key_entry)
        self._key_entry.entry.bind('<KeyRelease>', lambda e: self._on_key_changed())
        self.key_var.trace_add('write', lambda *_: self._on_key_changed())
        self._key_toggle = W.Button(
            self.sf, self.W - margin - 110, ey + 34, 92, 32,
            '隐藏' if self._key_visible else '显示', kind='ghost', font_size=9,
            radius=8, command=self.toggle_key_show, hover_dur=0.12)
        self._widgets.append(self._key_toggle)
        self.sf.text(margin + 18, ey + 80,
                     '点「获取密钥」自动捕获，或直接粘贴 64 位密钥', 8, th['text_faint'])

        # 三个主操作
        by = ey + 118
        bw, bh = 216, 46
        stride = bw + 14
        bx = (self.W - bw * 3 - 28) // 2
        self.btn_key = W.Button(self.sf, bx, by, bw, bh, '获取密钥', kind='primary',
                                icon='🔑', font_size=12, command=self.do_getkey)
        self.btn_conn = W.Button(self.sf, bx + stride, by, bw, bh, '连接数据库',
                                 kind='primary', icon='🗄', font_size=12,
                                 command=self.do_connect)
        self.btn_browse = W.Button(self.sf, bx + stride * 2, by, bw, bh,
                                   '浏览会话', kind='primary', icon='📤',
                                   font_size=12, command=self.build_sessions)
        self._widgets += [self.btn_key, self.btn_conn, self.btn_browse]

        self.status_y = by + bh + 23
        self.sf.text(self.W / 2, self.status_y, self._status_text(), 9,
                     th['text_dim'], anchor='center', tags='status')

        self.status(self._status_text(), getattr(self, '_status_kind', 'info'))
        self._refresh_home_actions()
        if self._busy_text:
            self._draw_home_progress()

    def _available_accounts(self):
        usable = [path for _, path, has in find_account_dirs(self.data_dir) if has]
        selected = self.settings.get('account_dir', '')
        self.account_dir = next((p for p in usable if os.path.normcase(p)
                                 == os.path.normcase(selected)), '')
        if not self.account_dir and len(usable) == 1:
            self.account_dir = usable[0]
        return usable

    def _select_account(self, path):
        if path != getattr(self, 'account_dir', ''):
            self._reset_connection()
        self.account_dir = path
        self.settings['account_dir'] = path
        save_settings(self.settings)

    def _reset_connection(self):
        previous = self.wcdb
        self.wcdb, self.sessions, self.nick_map = None, [], {}
        self._selected = set()
        if previous is not None:
            threading.Thread(target=previous.stop, daemon=True).start()
        self.status('请选择账号并连接数据库')

    def _status_text(self):
        return getattr(self, '_status', '就绪')

    def status(self, msg, kind='info'):
        self._status = msg
        self._status_kind = kind
        col = {'info': self.theme['text_dim'], 'ok': self.theme['ok'],
               'err': self.theme['err'], 'warn': self.theme['warn']}.get(
                   kind, self.theme['text_dim'])
        try:
            self.sf.canvas.itemconfigure('status', text=self._fit_text(msg, self.W - 100, 9), fill=col)
        except Exception:
            pass

    def key_input_value(self):
        v = getattr(self, 'key_var', None)
        if v:
            return v.get().strip()
        return self.key or ''

    def _on_key_changed(self):
        if self.page == 'home' and getattr(self, 'btn_conn', None):
            ok = self._has_valid_key()
            self.btn_conn.set_state('normal' if ok and not self.busy else 'disabled')

    def _has_valid_key(self):
        return bool(re.fullmatch(r'[0-9a-fA-F]{64}', self.key_input_value()))

    def _refresh_home_actions(self):
        normal = 'disabled' if self.busy else 'normal'
        for button in (self.btn_key, *self._home_folder_buttons):
            if button.state != normal:
                button.set_state(normal)
        self.btn_conn.set_state(normal if self._has_valid_key() else 'disabled')
        self.btn_browse.set_state(normal if self.sessions else 'disabled')
        self._key_entry.entry.configure(state='disabled' if self.busy else 'normal')

    def toggle_key_show(self):
        self._key_visible = not self._key_visible
        self._key_entry.set_show('' if self._key_visible else '*')
        self._key_toggle.set_text('隐藏' if self._key_visible else '显示')

    def pick_data_dir(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(initialdir=self.data_dir or '/')
        if not d:
            return
        root, selected = _resolve_data_selection(d)
        if not root:
            self.toast('请选择微信数据总目录，或含 session.db 的微信账号目录', 'warn')
            return
        if root != self.data_dir:
            self._reset_connection()
            self.settings.pop('account_dir', None)
        self.data_dir = root
        self.settings['data_dir'] = root
        if selected:
            self._select_account(selected)
        else:
            save_settings(self.settings)
        self.build_home()

    def pick_out_dir(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(initialdir=self.out_root or '/')
        if not d:
            return
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            self.toast(f'目录不可写：{e}', 'err')
            return
        # 记住这个目录，下次开程序直接用
        self.out_root = d
        self.settings['out_root'] = d
        save_settings(self.settings)
        self.build_home()
        self.toast('导出工作目录已更新', 'ok')

    # ────────────────────── 获取密钥 / 连接 ──────────────────────

    def do_getkey(self):
        if self.busy:
            return
        from tkinter import messagebox
        if not messagebox.askokcancel('准备', (
                '1. 关闭微信电脑端（右键系统托盘 → 退出）\n'
                '2. 点确定后等待\n'
                '3. 看到「等待微信启动」后打开微信\n'
                '4. 微信启动过程中自动捕获密钥')):
            return
        self.busy_on('等待捕获密钥…')
        threading.Thread(target=self._getkey, daemon=True).start()

    def _getkey(self):
        node = self._find_node()
        js = os.path.join(ROOT, 'scripts', 'get_key.js')
        if not node or not os.path.exists(js):
            self.root.after(0, self.busy_off)
            self.root.after(0, lambda: self.toast(f'找不到运行时: {node}', 'err'))
            return
        status_file = os.path.join(self.out_root, 'key_status.txt')
        key_file = os.path.join(self.out_root, 'key.txt')
        for p in (status_file, key_file):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        args = subprocess.list2cmdline([js, self.out_root])
        ret = ctypes.windll.shell32.ShellExecuteW(None, 'runas', node, args, None, 1)
        if ret <= 32:
            self.root.after(0, self.busy_off)
            self.root.after(0, lambda: self.toast('提权失败，请手动以管理员运行', 'err'))
            return

        status_map = {
            'started': '脚本已启动', 'dll_found': '找到 wx_key.dll',
            'dll_loaded': 'DLL 加载成功', 'dll_not_found': '找不到 wx_key.dll',
            'waiting_close': '等待微信关闭…', 'timeout_close': '关微信超时',
            'waiting_start': '等待微信启动…（请打开微信）', 'timeout_start': '等微信启动超时',
            'injecting': '正在注入 Hook…', 'hook_ok': 'Hook 成功，等登录捕获',
            'hook_failed': 'Hook 注入失败', 'polling': '等待登录中捕获…',
            'timeout_poll': '获取超时', 'captured': '已捕获',
        }
        for _ in range(180):
            if os.path.exists(key_file):
                try:
                    with open(key_file, encoding='utf-8', errors='ignore') as f:
                        k = f.read().strip()
                except OSError:
                    k = ''
                if re.fullmatch(r'[0-9a-fA-F]{64}', k):
                    self.root.after(0, self.busy_off)
                    self.root.after(0, lambda kk=k: self._key_captured(kk))
                    return
            if os.path.exists(status_file):
                try:
                    with open(status_file, encoding='utf-8', errors='ignore') as f:
                        st = f.read().strip()
                    msg = status_map.get(st.split(':')[0], st)
                    self.root.after(0, lambda m=msg: self.status('密钥：' + m))
                except OSError:
                    pass
            threading.Event().wait(1)
        self.root.after(0, self.busy_off)
        self.root.after(0, lambda: self.toast('密钥获取失败', 'err'))

    def _key_captured(self, k):
        self.key = k
        self.key_var.set(k)
        self.build_home()
        self.toast('密钥获取成功', 'ok')

    def _find_node(self):
        n = os.path.join(ROOT, 'runtime', 'node.exe')
        return n if os.path.exists(n) else (shutil.which('node') or '')

    def do_connect(self):
        if self.busy:
            return
        if not self._has_valid_key():
            self.toast('密钥无效，请先获取或粘贴 64 位密钥', 'err')
            return
        accounts = self._available_accounts()
        if not accounts:
            self.status('该数据目录下没有找到 session.db，请重新选择目录', 'err')
            return
        if not self.account_dir:
            self.pick_account()
            return
        self.key = self.key_input_value()
        self.busy_on('连接数据库…')
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self):
        from wcdb_server import WCDBClient

        cli = WCDBClient()
        try:
            # ⚠️ 传**具体账号目录**（issue #2）：服务端默认"递归找到第一个 session.db 就用"，
            #    同机登录过多个微信时会拿错账号的库 → 打不开 → 连接超时。
            cli.start(self.key, self.data_dir,
                      account_dir=getattr(self, 'account_dir', '') or '')
            sessions = cli.get_sessions()
            if getattr(self, '_closing', False):
                # 启动期间用户关窗了。quit_app 已经把手里的 wcdb 置空去关了，
                # 这个刚建好的没人管 —— 不收掉它会残留进程占着目录。
                try:
                    cli.stop()
                except Exception:
                    pass
                return
            os.makedirs(self.out_root, exist_ok=True)
            with open(os.path.join(self.out_root, 'key.txt'), 'w', encoding='utf-8') as f:
                f.write(self.key)
            users = [s.get('username', '') for s in sessions
                     if s.get('username') and not str(s.get('username')).startswith('brand')]
            names = {}
            if users:
                try:
                    names = cli.get_display_names(users[:500]) or {}
                except Exception:
                    pass
            if getattr(self, '_closing', False):
                cli.stop()
                return
            self.root.after(0, lambda: self._connected(cli, sessions, names))
        except Exception as e:
            import traceback
            cli.stop()
            err = str(e)
            # 留存完整堆栈：界面上给用户看简短版，自动化测试里能取到完整原因
            self.last_error = f'{err}\n{traceback.format_exc()}'
            if getattr(self, '_closing', False):
                return          # 窗口已销毁，再 after() 会抛 TclError
            self.root.after(0, lambda: self._connection_failed(err))

    def _connection_failed(self, error):
        self.busy_off()
        self.status(f'连接失败：{error.splitlines()[0]}', 'err')

    def _connected(self, client, sessions, names):
        if getattr(self, '_closing', False):
            client.stop()
            return
        old = self.wcdb
        self.wcdb, self.sessions, self.nick_map = client, sessions, names
        if old is not None:
            threading.Thread(target=old.stop, daemon=True).start()
        self.last_error = ''
        self.busy_off()
        self.status(f'已连接数据库，共 {len(sessions)} 个会话', 'ok')
        self.build_home()

    # ────────────────────── 会话页 ──────────────────────

    def _session_items(self):
        items = []
        for s in self.sessions:
            w = s.get('username', '') or ''
            if not w:
                continue
            name = self.nick_map.get(w) or s.get('last_sender_display_name') or w
            ts = s.get('last_timestamp', s.get('sort_timestamp', ''))
            if str(ts).isdigit():
                try:
                    ts = datetime.datetime.fromtimestamp(int(ts)).strftime('%m-%d %H:%M')
                except (ValueError, OSError):
                    pass
            items.append({'wxid': w, 'title': str(name)[:34],
                          'preview': str(s.get('summary', '') or '')[:46],
                          'time': str(ts)[:16],
                          'group': str(w).endswith('@chatroom'),
                          'tags': self.tag_store.tags_of(w),
                          'sel': w in getattr(self, '_selected', set())})
        # 有消息的排前面
        items.sort(key=lambda it: 0 if it['preview'] else 1)
        return items

    def build_sessions(self):
        self.page = 'sessions'
        if not self.sessions:
            self.build_home()
            self.toast('还没有会话数据，请先「连接数据库」', 'warn')
            return
        self._clear_page()
        th = self.theme
        if not hasattr(self, '_selected'):
            self._selected = set()

        self.draw_header(f'共 {len(self.sessions)} 个会话 · 勾选后统一导出')
        # 选中数量显示在标题栏右侧（不占列表表头，避免和勾选框挤在一起）。
        self.sf.text(self.W - 176, 66, '尚未勾选', 10, th['accent'], bold=True,
                     anchor='e', tags='selhint')

        # 返回 + 选择操作
        top = 96
        self._widgets.append(W.Button(self.sf, 38, top, 92, 34, '← 返回', kind='ghost',
                                      font_size=10, radius=9, command=self.build_home,
                                      hover_dur=0.12))
        bx = 142
        for label, cb in (('全选', lambda: self._sel_all(True)),
                          ('全不选', lambda: self._sel_all(False)),
                          ('反选', self._sel_invert),
                          ('全选搜索结果', lambda: self._sel_all(True, True))):
            w_ = 108 if label == '全选搜索结果' else 74
            self._widgets.append(W.Button(self.sf, bx, top, w_, 34, label,
                                          kind='ghost', font_size=10, radius=9,
                                          command=cb, hover_dur=0.12))
            bx += w_ + 8
        # 「打包成标签」：把当前勾选的会话一次性打上某个标签（可选已有的，也可新建）
        self._widgets.append(W.Button(self.sf, bx, top, 118, 34, '🏷 打包成标签',
                                      kind='ghost', font_size=10, radius=9,
                                      command=self.open_tag_dialog, hover_dur=0.12))

        # 搜索框（放在列表右上）
        self.search_var = tk.StringVar()
        self._search_entry = W.Entry(self.sf, self.W - 38 - 300, top, 300, 34,
                                     textvariable=self.search_var)
        self._entries.append(self._search_entry)
        self.search_var.trace_add('write', lambda *_: self._on_search())
        self._search_ph = self.sf.text(self.W - 38 - 300 + 14, top + 17,
                                       '搜索会话…', 10, th['text_faint'])

        # 标签行：点一个标签 = 把「带这个标签的会话」全部勾上（替换当前勾选）
        row_y = top + 42
        CHIP_H = 26
        self._chip_y = row_y
        self._draw_tag_chips(row_y, CHIP_H)

        # 列表
        list_top = row_y + CHIP_H + 10
        list_h = self.H - list_top - 200
        self.list = W.CheckList(self.sf, 38, list_top, self.W - 76, list_h,
                                on_toggle=self._on_toggle, on_open=self.show_chat)
        self.list.set_items(self._session_items())

        # 底部导出栏（高度要够放：标签+输入框 / 勾选行 / 提示行，共 3 行）
        BAR_H = 132
        by = self.H - BAR_H - 18
        self.sf.draw_panel(38, by, self.W - 38, by + BAR_H, 14, 0.88)
        self.sf.text(56, by + 22, '导出格式', 9, th['text_dim'])
        self._fmt = W.Dropdown(self.sf, 56, by + 32, 300, 34,
                               [lbl for lbl, _ in FORMAT_CHOICES],
                               value=next(lbl for lbl, k in FORMAT_CHOICES
                                          if k == getattr(self, '_fmt_key',
                                                          FORMAT_DEFAULT)),
                               on_change=self._on_fmt_change)
        self.sf.text(374, by + 22, '导出到（相对路径基于软件目录）', 9, th['text_dim'])
        self._exp_entry = W.Entry(self.sf, 374, by + 32, self.W - 778, 34)
        self._exp_entry.set(self._export_root_text(self.exp_root))
        self._entries.append(self._exp_entry)
        for offset, label, command in ((398, '选择', self.pick_export_root),
                                       (334, '打开', self.open_export_root)):
            self._widgets.append(W.Button(self.sf, self.W - offset, by + 32, 58, 34,
                                          label, kind='ghost', font_size=10,
                                          radius=9, command=command, hover_dur=0.12))
        self._incremental_cb = W.Checkbox(
            self.sf, 56, by + 78, 155, '增量更新',
            value=self._incremental_export,
            on_change=self._on_incremental_toggle, font_size=9)
        self._attachments_cb = W.Checkbox(
            self.sf, 222, by + 78, 190, '复制文件附件',
            value=self._copy_attachments,
            on_change=self._on_copy_attachments, font_size=9)
        self.sf.text(420, by + 90, '', 9, th['text_dim'], tags='archivehint')

        self.btn_export = W.Button(self.sf, self.W - 38 - 220, by + 26, 220, 44,
                                   '开始导出', kind='primary', icon='📦',
                                   font_size=13, command=self.do_export)
        self.btn_prompt = W.Button(self.sf, self.W - 38 - 220, by + 78, 220, 28,
                                   '✏ 编辑给 AI 的指令', kind='ghost', font_size=9,
                                   radius=8, command=self.edit_prompt)
        self._widgets += [self.btn_export, self.btn_prompt]

        # 提示放独立一行，靠右对齐到按钮左边界，避免与按钮重叠
        self._fmt_hint = self.sf.text(56, by + 110,
                                      FORMAT_HINTS.get(getattr(self, '_fmt_key',
                                                               FORMAT_DEFAULT), ''),
                                      8, th['text_faint'])
        # 这三个也是输入消费者，必须登记以便页面切换时注销（否则旧实例残留收事件）
        self._widgets += [self.list, self._fmt, self._incremental_cb, self._attachments_cb]
        self._update_sel_label()

    def _on_incremental_toggle(self, value):
        self._incremental_export = bool(value)
        self.settings['archive_incremental'] = '1' if value else '0'
        save_settings(self.settings)
        self._update_sel_label()

    def _on_copy_attachments(self, value):
        self._copy_attachments = bool(value)
        self.settings['copy_attachments'] = '1' if value else '0'
        save_settings(self.settings)
        if not value:
            self.toast('附件仅记录可定位的微信原始路径', 'info')

    def _archive_tag(self, selected):
        if not selected:
            return ''
        matches = [tag for tag in self.tag_store.all_tags()
                   if set(self.tag_store.wxids_with(tag)) == selected]
        if self._export_tag in matches:
            return self._export_tag
        return matches[0] if len(matches) == 1 else ''

    def _on_fmt_change(self, label):
        self._fmt_key = dict(FORMAT_CHOICES)[label]
        try:
            self.sf.canvas.itemconfigure(self._fmt_hint,
                                         text=FORMAT_HINTS.get(self._fmt_key, ''))
        except Exception:
            pass

    def _on_search(self):
        if getattr(self, '_search_entry', None):
            has = bool(self.search_var.get())
            try:
                self.sf.canvas.itemconfigure(self._search_ph, state='hidden' if has
                                             else 'normal')
            except Exception:
                pass
        if getattr(self, 'list', None):
            self.list.refresh_view(self.search_var.get())
            self._update_sel_label()

    def _on_toggle(self, item):
        if item.get('sel'):
            self._selected.add(item['wxid'])
        else:
            self._selected.discard(item['wxid'])
        self._update_sel_label()

    def _update_sel_label(self):
        """把「已选 N 个」写进顶部标题栏（而不是列表表头）。

        表头已经有「共 N 个 · 已选 M 个」（CheckList 自己画的），
        重复显示既冗余又会和勾选框挤在一起。
        """
        n = len(self._selected)
        tag = self._archive_tag(self._selected)
        if tag:
            scope = '按标签归档 · ' + tag
        else:
            scope = '按会话集合归档'
        self.sf.canvas.itemconfigure('archivehint', text=(
            self._fit_text(scope, self.W - 700, 9) if self._incremental_export else '每次新建快照'))
        try:
            self.sf.canvas.itemconfigure(
                'selhint', text=(f'已选 {n} 个会话' if n else '尚未勾选'))
        except Exception:
            pass

    def _sel_all(self, value, only_visible=False):
        self.list.set_all(value, only_visible)
        self._selected = {it['wxid'] for it in self.list.items if it.get('sel')}
        self._update_sel_label()

    def _sel_invert(self):
        self.list.invert()
        self._selected = {it['wxid'] for it in self.list.items if it.get('sel')}
        self._update_sel_label()

    # ────────────────────── 会话标签 ──────────────────────

    def _text_px(self, s, size):
        """文本像素宽度（用来给 chip 定宽；取不到就按每字 8px 估）。"""
        try:
            import tkinter.font as tkfont
            return tkfont.Font(family=self.sf.font, size=size).measure(str(s))
        except Exception:
            return len(str(s)) * 8

    def _draw_tag_chips(self, y, h):
        """画标签行：每个标签一个 chip，点一下就把带该标签的会话全部勾上。

        chip 就是自绘 Button（没有现成的 chip 控件），标签多的时候按可用宽度
        截断，最后一个 chip 固定是「管理」，点开标签管理窗。
        """
        th = self.theme
        tags = self.tag_store.all_tags()
        counts = self.tag_store.counts()
        x = 38
        right_limit = self.W - 38 - 120          # 给「管理」留位置
        if not tags:
            self.sf.text(38, y + h // 2,
                         '还没有标签：「勾选几个会话 → 🏷 打包成标签」，'
                         '下次点标签就能一键勾上这些会话',
                         9, th['text_faint'])
        for t in tags:
            label = f'#{t}' + (f' {counts.get(t, 0)}' if counts.get(t) else '')
            w_ = min(170, max(56, self._text_px(label, 9) + 26))
            if x + w_ > right_limit:
                self.sf.text(x + 4, y + h // 2, '…', 10, th['text_faint'])
                break
            self._widgets.append(W.Button(
                self.sf, x, y, w_, h, label, kind='ghost', font_size=9, radius=9,
                command=(lambda tag=t: self._sel_by_tag(tag)), hover_dur=0.12))
            x += w_ + 6
        # 「管理」恒在最右：新建/删除/清空标签都从这里进
        self._widgets.append(W.Button(
            self.sf, self.W - 38 - 110, y, 110, h, '🏷 标签管理', kind='ghost',
            font_size=9, radius=9, command=self.open_tag_dialog, hover_dur=0.12))

    def _sel_by_tag(self, tag):
        """按标签勾选：**替换**当前勾选（用户明确要的行为）。"""
        wxids = self.tag_store.wxids_with(tag)
        if not wxids:
            self.toast(f'没有会话带「{tag}」标签', 'warn')
            return
        self._export_tag = tag
        self.list.set_selected_wxids(wxids)
        self._selected = {it['wxid'] for it in self.list.items if it.get('sel')}
        self._update_sel_label()
        self.toast(f'已按标签「{tag}」勾选 {len(self._selected)} 个会话', 'ok')

    def _refresh_sessions(self, keep_search=True, keep_scroll=True):
        """标签改动后刷新会话页（整页重建最省心，也避免控件表/图元残留）。

        重建会丢掉搜索词与滚动位置，这里手动续上。
        """
        kw = self.search_var.get() if (keep_search and getattr(self, 'search_var', None)) else ''
        scroll = self.list.scroll if (keep_scroll and getattr(self, 'list', None)) else 0
        self.build_sessions()
        if kw:
            self.search_var.set(kw)
            self._on_search()
        if scroll and getattr(self, 'list', None):
            self.list.scroll = min(scroll, max(0, len(self.list.view) - 1))
            self.list.draw()

    def _apply_tag(self, tag, wxids):
        """把标签贴到这批会话上并落盘。"""
        tag = session_tags.clean_tag(tag)
        if not tag:
            self.toast('标签名不能为空', 'err')
            return False
        if not wxids:
            self.toast('请先勾选要打标签的会话', 'warn')
            return False
        added = self.tag_store.assign(wxids, tag)
        if not self.tag_store.save():
            self.toast('标签保存失败（文件可能被占用），本次改动没有落盘', 'err', 4000)
            return False
        self.toast(f'已给 {len(wxids)} 个会话打上「{tag}」（新增 {added} 个）', 'ok')
        self._refresh_sessions()
        return True

    def _untag_selection(self, tag):
        wxids = sorted(self._selected)
        if not wxids:
            self.toast('请先勾选会话', 'warn')
            return
        self.tag_store.untag(wxids, tag)
        self.tag_store.save()
        self.toast(f'已从 {len(wxids)} 个会话上摘掉「{tag}」', 'ok')
        self._refresh_sessions()

    def _delete_tag(self, tag):
        n = self.tag_store.delete_tag(tag)
        self.tag_store.save()
        self.toast(f'已删除标签「{tag}」（影响 {n} 个会话）', 'ok')
        self._refresh_sessions()

    def open_tag_dialog(self):
        """标签窗：给勾选的会话打标签。

        布局（自上而下）：
          1. 顶部一大行：**输入新标签名** → 「新建并贴上」（回车也行）；
          2. 已有标签列表：每个标签一行，三件事都能做 ——
             「贴到勾选的会话」/「只勾选这些会话」/「删除标签」；
          3. 底部：清除勾选会话的标签、关闭。

        用普通 tk 控件放在独立 Toplevel 里（和自绘 Canvas 无关）。
        ⚠️ 这里任何一处抛异常，用户看到的就是"跳出一个空框、点不动" ——
        因为 Button 的 command 是在 Surface 分发层被调用的（异常已改为上报日志）。
        """
        th = self.theme
        sel = sorted(self._selected)
        # ⚠️ 走 _dlg()：它会先把内嵌浏览器藏起来。浏览器是 root 的 owned 窗口，
        #    而 Tk 弹窗也是 root 的子窗口 —— 在 Windows 眼里是**兄弟**，z 序只看谁
        #    最后被激活，浏览器很容易把这个弹窗盖住（用户实测反馈过）。
        win = self._dlg('会话标签')
        win.geometry('560x460')
        win.minsize(500, 380)
        win.configure(bg=T.rgb2hex(th['bg_top']))
        win.transient(self.root)
        win.lift()
        if self._ico:
            try:
                win.iconbitmap(self._ico)
            except Exception:
                pass

        bg = T.rgb2hex(th['bg_top'])
        fg = T.rgb2hex(th['text'])
        dim = T.rgb2hex(th['text_dim'])
        accent = T.rgb2hex(th['accent'])
        font = self.sf.font

        head = tk.Frame(win, bg=bg)
        head.pack(fill='x', padx=18, pady=(16, 4))
        tk.Label(head, text=f'已勾选 {len(sel)} 个会话', bg=bg, fg=accent,
                 font=(font, 12, 'bold')).pack(side='left')
        tk.Label(head, text='（勾选变化后重新打开这个窗口即可）', bg=bg, fg=dim,
                 font=(font, 8)).pack(side='left', padx=(8, 0))

        # ① 新建
        tk.Label(win, text='① 给这批会话新建一个标签（输入名字后回车或点右边按钮）',
                 bg=bg, fg=dim, font=(font, 9)).pack(anchor='w', padx=18, pady=(10, 4))
        line = tk.Frame(win, bg=bg)
        line.pack(fill='x', padx=18)
        var = tk.StringVar()
        ent = tk.Entry(line, textvariable=var, font=(font, 12))
        ent.pack(side='left', fill='x', expand=True, ipady=5)

        def create(_e=None):
            if not sel:
                self.toast('还没有勾选会话', 'warn')
                return
            if self._apply_tag(var.get(), sel):
                win.destroy()

        tk.Button(line, text='新建并贴上', font=(font, 10), relief='flat',
                  cursor='hand2', bg=accent, fg='#ffffff', activebackground=accent,
                  command=create).pack(side='left', padx=(8, 0))
        ent.bind('<Return>', create)
        ent.focus_set()

        # ② 已有标签
        tk.Label(win, text='② 或者用已有标签（可以直接把它的会话集合勾上）',
                 bg=bg, fg=dim, font=(font, 9)).pack(anchor='w', padx=18, pady=(14, 4))
        box = tk.Frame(win, bg=bg)
        box.pack(fill='both', expand=True, padx=18)
        tags = self.tag_store.all_tags()
        counts = self.tag_store.counts()
        if not tags:
            tk.Label(box, text='（还没有标签）', bg=bg, fg=dim,
                     font=(font, 9)).pack(anchor='w')

        def apply_existing(tag):
            if not sel:
                self.toast('还没有勾选会话', 'warn')
                return
            if self._apply_tag(tag, sel):
                win.destroy()

        def select_only(tag):
            win.destroy()
            self._sel_by_tag(tag)

        for t in tags:
            row = tk.Frame(box, bg=bg)
            row.pack(fill='x', pady=2)
            tk.Label(row, text=f'#{t}', bg=bg, fg=accent, width=10, anchor='w',
                     font=(font, 10, 'bold')).pack(side='left')
            tk.Label(row, text=f'{counts.get(t, 0)} 个会话', bg=bg, fg=dim,
                     width=9, anchor='w', font=(font, 9)).pack(side='left')
            tk.Button(row, text='贴到勾选的会话', font=(font, 9), relief='flat',
                      cursor='hand2',
                      command=(lambda tag=t: apply_existing(tag))).pack(side='left')
            tk.Button(row, text='只勾选这些会话', font=(font, 9), relief='flat',
                      cursor='hand2',
                      command=(lambda tag=t: select_only(tag))).pack(side='left',
                                                                     padx=(6, 0))
            tk.Button(row, text='删除', font=(font, 9), relief='flat', fg='#c0392b',
                      cursor='hand2',
                      command=(lambda tag=t: (self._delete_tag(tag), win.destroy()))
                      ).pack(side='right')

        # ③ 清除
        foot = tk.Frame(win, bg=bg)
        foot.pack(fill='x', padx=18, pady=(8, 14))
        tk.Button(foot, text='清除这批会话的全部标签', font=(font, 10), relief='flat',
                  cursor='hand2',
                  command=lambda: (self._clear_tags_of_selection(), win.destroy())
                  ).pack(side='left')
        tk.Button(foot, text='关闭', font=(font, 10), relief='flat',
                  cursor='hand2', command=win.destroy).pack(side='right')

    def _clear_tags_of_selection(self):
        wxids = sorted(self._selected)
        if not wxids:
            self.toast('请先勾选会话', 'warn')
            return
        self.tag_store.clear(wxids)
        self.tag_store.save()
        self.toast(f'已清除 {len(wxids)} 个会话的标签', 'ok')
        self._refresh_sessions()

    @staticmethod
    def _resolve_export_root(value):
        return os.path.abspath(os.path.join(ROOT, value.strip() or DEFAULT_EXPORT_LOCATION))

    @staticmethod
    def _export_root_text(path):
        if os.path.normcase(path) == os.path.normcase(DEFAULT_EXPORT_ROOT):
            return DEFAULT_EXPORT_LOCATION
        return path

    def pick_export_root(self):
        from tkinter import filedialog
        initial = self._resolve_export_root(self._exp_entry.get())
        directory = filedialog.askdirectory(
            initialdir=initial if os.path.isdir(initial) else ROOT)
        if directory:
            self._remember_export_root(self._resolve_export_root(directory))

    def open_export_root(self):
        path = self._resolve_export_root(self._exp_entry.get())
        try:
            os.makedirs(filesystem_path(path), exist_ok=True)
            os.startfile(path)
        except OSError as exc:
            self.toast(f'无法打开导出目录：{exc}', 'err')
            return
        self._remember_export_root(path)

    def _remember_export_root(self, path):
        self.exp_root = path
        display = self._export_root_text(path)
        self._exp_entry.set(display)
        if display == DEFAULT_EXPORT_LOCATION:
            self.settings.pop('archive_root', None)
            self.settings.pop('export_root', None)
        else:
            self.settings['archive_root'] = path
        save_settings(self.settings)

    # ────────────────────── 导出 ──────────────────────

    def do_export(self):
        if self.busy:
            self.toast('正在导出中，请稍候', 'warn')
            return
        if not self.wcdb:
            self.toast('请先连接数据库', 'err')
            return
        picked = [it for it in self.list.items if it.get('sel')]
        if not picked:
            self.toast('请先勾选要导出的会话', 'warn')
            return
        path = self._resolve_export_root(self._exp_entry.get())
        try:
            os.makedirs(filesystem_path(path), exist_ok=True)
        except OSError as e:
            self.toast(f'无法创建导出目录：{e}', 'err')
            return
        self._remember_export_root(path)
        fmt = getattr(self, '_fmt_key', FORMAT_DEFAULT)
        self._open_export_window(
            [{'wxid': it['wxid'], 'title': it['title']} for it in picked],
            fmt, self.exp_root, incremental=self._incremental_export,
            archive_tag=self._archive_tag({it['wxid'] for it in picked}),
            copy_attachments=self._copy_attachments)

    def _open_export_window(self, picked, fmt, out_root, incremental=True,
                            archive_tag='', copy_attachments=True):
        """导出进度窗（独立 Toplevel，进度条与日志都在上面）。"""
        th = self.theme
        self.busy = True
        win = self._dlg('导出中…')
        win.geometry('620x400')
        win.configure(bg=T.rgb2hex(th['bg_top']))
        win.transient(self.root)
        if self._ico:
            try:
                win.iconbitmap(self._ico)
            except Exception:
                pass

        cv = tk.Canvas(win, highlightthickness=0, bd=0, bg=T.rgb2hex(th['bg_top']))
        cv.pack(fill='both', expand=True)
        bg = T.make_background((620, 400), th, '')
        ph = __import__('PIL.ImageTk', fromlist=['PhotoImage']).PhotoImage(bg)
        cv.create_image(0, 0, image=ph, anchor='nw')
        win._bg = ph

        cv.create_text(30, 34, text=f'正在导出 {len(picked)} 个会话', anchor='w',
                       fill=th['text'], font=(self.sf.font, 14, 'bold'))
        cur = cv.create_text(30, 66, text='准备中…', anchor='w',
                             fill=th['accent'], font=(self.sf.font, 10, 'bold'))

        bar_bg = 30, 88, 590, 100
        T.round_rect_items(cv, *bar_bg, 6, T.mix(th['surface2'], th['border'], 0.5),
                           '', 0)

        def set_prog(frac):
            cv.delete('pbar')
            w = (bar_bg[2] - bar_bg[0] - 4) * max(0.0, min(1.0, frac))
            if w > 2:
                T.round_rect_items(cv, bar_bg[0] + 2, bar_bg[1] + 2,
                                   bar_bg[0] + 2 + w, bar_bg[3] - 2, 5,
                                   th['accent'], '', 0, tags=('pbar',))

        set_prog(0)
        cv.create_text(30, 122, text='日志', anchor='w', fill=th['text_dim'],
                       font=(self.sf.font, 9))

        from tkinter import ttk
        log_color = T.rgb2hex(th['surface'])
        log_frame = tk.Frame(win, bg=log_color)
        log_frame.place(x=30, y=140, width=560, height=160)
        scrollbar = ttk.Scrollbar(log_frame, orient='vertical')
        log_text = tk.Text(log_frame, wrap='char', state='disabled', borderwidth=0,
                           padx=10, pady=8, background=log_color,
                           foreground=T.rgb2hex(th['text_dim']), font=(self.sf.font, 9),
                           yscrollcommand=scrollbar.set)
        scrollbar.configure(command=log_text.yview)
        scrollbar.pack(side='right', fill='y')
        log_text.pack(side='left', fill='both', expand=True)

        def add_log(line):
            follow = log_text.yview()[1] >= 1.0
            log_text.configure(state='normal')
            log_text.insert('end', str(line) + '\n')
            log_text.configure(state='disabled')
            if follow:
                log_text.see('end')

        cancel = {'v': False}
        bf = tk.Frame(win, bg=T.rgb2hex(th['bg_top']))
        bf.place(x=30, y=316)
        cancel_btn = ttk.Button(bf, text='取消导出', width=12)
        cancel_btn.pack(side='left', padx=(0, 8))
        open_btn = ttk.Button(bf, text='打开导出目录', width=14, state='disabled')
        open_btn.pack(side='left', padx=8)
        close_btn = ttk.Button(bf, text='关闭', width=10, state='disabled')
        close_btn.pack(side='left', padx=8)

        def on_cancel():
            cancel['v'] = True
            cancel_btn.config(state='disabled', text='正在停止…')

        cancel_btn.config(command=on_cancel)

        def on_progress(done, total, title):
            def upd():
                set_prog((done - 1) / max(1, total))
                cv.itemconfigure(cur, text=f'第 {done}/{total} 个：{title}')
            self.root.after(0, upd)

        result = {}

        def worker():
            import batch_export
            try:
                result.update(batch_export.export_sessions(
                    self.wcdb, self.data_dir, picked, fmt, out_root,
                    progress=on_progress,
                    should_cancel=lambda: cancel['v'],
                    log=lambda s: self.root.after(0, lambda ss=s: add_log(ss)),
                    base_dir=BASE,
                    incremental=incremental, archive_tag=archive_tag,
                    copy_attachments=copy_attachments))
            except Exception as e:
                import traceback
                result['fatal'] = f'{e}\n{traceback.format_exc()}'
            self.root.after(0, finish)

        def finish():
            self.busy = False
            set_prog(1.0)
            cancel_btn.config(state='disabled')
            close_btn.config(state='normal', command=win.destroy)
            root_dir = result.get('root') or out_root
            open_btn.config(state='normal', command=lambda: os.startfile(root_dir))
            if 'fatal' in result:
                cv.itemconfigure(cur, text='导出失败', fill=th['err'])
                add_log(result['fatal'].splitlines()[0])
                self.toast('导出失败，详见日志', 'err')
                return
            ok = result.get('ok', [])
            failed = result.get('failed', [])
            if result.get('cancelled'):
                summary = f'已取消（完成 {len(ok)} 个会话）'
            elif incremental:
                added = result['added']
                if result['baselines'] == result['total']:
                    summary = f'首次归档完成：收录 {added} 条消息'
                else:
                    summary = f'增量完成：新增 {added} 条 · 变更记录 {result["events"]} 条'
                if failed:
                    summary += f' · 失败 {len(failed)} 个'
            else:
                summary = f'完成：成功 {len(ok)} 个，失败 {len(failed)} 个'
            cv.itemconfigure(cur, text=summary, fill=th['warn'] if failed else th['ok'])
            add_log(f'导出目录：{root_dir}')
            for f in failed:
                add_log(f'失败 {f.get("title")}：{f.get("error")}')
            self.toast(summary, 'warn' if failed else 'ok')

        threading.Thread(target=worker, daemon=True).start()

    # ────────────────────── 预览窗口 ──────────────────────

    def show_chat(self, item):
        """双击会话 → 预览消息（保留原功能）。"""
        if not self.wcdb:
            return
        wxid = item['wxid']
        try:
            total = self.wcdb.get_count(wxid)
        except Exception:
            total = 0
        th = self.theme
        # ⚠️ 走 _dlg()：先把浏览器藏起来（理由见 _dlg 的说明）；标题是动态的，随后覆盖
        win = self._dlg('消息预览')
        win.title(f"{item['title']}（{total} 条）")
        win.geometry('940x680')
        win.configure(bg=T.rgb2hex(th['bg_top']))
        if self._ico:
            try:
                win.iconbitmap(self._ico)
            except Exception:
                pass

        txt = tk.Text(win, wrap='word', font=(self.sf.font, 10), bd=0,
                      bg=th['surface'], fg=th['text'], insertbackground=th['accent'],
                      padx=14, pady=12, highlightthickness=0)
        sb = tk.Scrollbar(win, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        txt.pack(fill='both', expand=True, padx=10, pady=10)
        txt.tag_configure('who', foreground=th['accent'],
                          font=(self.sf.font, 10, 'bold'))
        txt.tag_configure('sys', foreground=th['text_faint'])
        txt.insert('end', '加载中…\n')
        txt.config(state='disabled')

        def load():
            try:
                raw = self.wcdb.get_messages(wxid, 500, 0)
            except Exception as e:
                txt.config(state='normal')
                txt.delete('1.0', 'end')
                txt.insert('end', f'读取失败：{e}\n')
                txt.config(state='disabled')
                return
            import message_content
            senders = list({m.get('sender_username', '') for m in raw
                            if m.get('sender_username')})
            if wxid not in senders:
                senders.append(wxid)
            try:
                nick = self.wcdb.get_display_names(senders) or {}
            except Exception:
                nick = {}
            my = ''
            try:
                for d in os.listdir(self.data_dir or '.'):
                    if d.startswith('wxid_'):
                        my = clean_wxid(d)
                        break
            except OSError:
                pass
            rows = message_content.prepare(raw, nick, my, '我')
            txt.config(state='normal')
            txt.delete('1.0', 'end')
            for m in rows:
                if m.get('kind') == 'system':
                    txt.insert('end', f"        {m.get('time_str','')}  "
                                      f"{m.get('text','')}\n\n", 'sys')
                else:
                    txt.insert('end', f"{m.get('time_str','')}  ")
                    txt.insert('end', f"{m.get('sender_display','')}\n", 'who')
                    txt.insert('end', f"  {m.get('text','')}\n\n")
            txt.config(state='disabled')
            win.title(f"{item['title']}（{len(rows)} 条）")

        win.after(60, load)

    # ────────────────────── 给 AI 的指令 ──────────────────────

    def edit_prompt(self):
        path = os.path.join(BASE, 'AI提示词.txt')
        try:
            if not os.path.exists(path):
                import ai_prompt
                with open(path, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(ai_prompt.load_prompt(BASE).strip() + '\n')
            os.startfile(path)
            self.toast('已用记事本打开，改完保存即可生效', 'ok', 4000)
        except Exception as e:
            self.toast(f'无法打开：{e}', 'err')

    def _dlg(self, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        return win

    def quit_app(self):
        """关窗。

        要点：**先把窗口关掉，再收尾**。收尾里 wcdb.stop() 会走
        terminate → wait(5s) → taskkill(/T, 10s)，全放在 destroy() 之前
        就会让"点叉号"卡住最多十几秒。现在窗口立即消失，杀进程丢到后台。
        """
        self._closing = True
        try:
            _boot_log('quit_app：窗口关闭请求（用户点了 X 或程序自己调了它）')
        except Exception:
            pass
        wcdb = self.wcdb
        self.wcdb = None
        try:
            self.root.destroy()
        except Exception:
            pass

        def _cleanup():
            """停止数据库子进程，再清理程序的临时目录。"""
            if wcdb is not None:
                try:
                    wcdb.stop()
                except Exception:                    # noqa: BLE001
                    pass
            _wait_children_gone(deadline_s=6.0)
            _remove_mei_dir()
            os._exit(0)

        def _child_pids():
            """当前进程的直接子进程 PID（用 WMIC 太慢，这里用 tasklist 的 csv）。"""
            import subprocess
            pid = os.getpid()
            ps = ("Get-CimInstance Win32_Process -Filter \"ParentProcessId=%d\" | "
                  "Select-Object -ExpandProperty ProcessId" % pid)
            try:
                r = subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                                   capture_output=True, text=True, timeout=6,
                                   creationflags=(0x08000000 if os.name == 'nt' else 0))
                return [int(x) for x in (r.stdout or '').split() if x.strip().isdigit()]
            except Exception:                        # noqa: BLE001
                return []

        def _wait_children_gone(deadline_s=6.0):
            """等子进程消失（有上限，绝不死等）—— 它们不释放，`_MEI` 就删不掉。"""
            t0 = time.time()
            while time.time() - t0 < deadline_s:
                if not _child_pids():
                    return True
                time.sleep(0.25)
            return False

        def _remove_mei_dir():
            """重试删除 PyInstaller 的 `_MEIxxxx` 临时目录，避免退出时弹警告框。

            PyInstaller 自己也会删，但它只试一次；我们删掉之后它就没得可抱怨了。
            删不掉也不影响退出（只是下次启动会多一个残留目录，系统会清理 Temp）。
            """
            base = getattr(sys, '_MEIPASS', '') or ''
            if not base or '_MEI' not in os.path.basename(base):
                return False
            import shutil
            for _ in range(8):
                try:
                    shutil.rmtree(base, ignore_errors=False)
                    return True
                except OSError:
                    time.sleep(0.3)
            return False

        if wcdb is not None:
            import threading
            threading.Thread(target=_cleanup, daemon=False,
                             name='shutdown').start()

            # 窗口已关闭，最多给子进程 45 秒收尾。
            def _hard_exit_after(sec=45):
                time.sleep(sec)
                try:
                    os._exit(0)
                except Exception:                    # noqa: BLE001
                    pass

            threading.Thread(target=_hard_exit_after, daemon=True,
                             name='hard-exit').start()

    def run(self):
        self.root.mainloop()


def _boot_log(msg):
    """启动期插桩。

    打包成 --windowed 后没有控制台，卡住时无法诊断；这里把关键步骤写文件，
    卡在哪一步一目了然，也方便用户出问题时把日志发过来。
    """
    try:
        with open(os.path.join(ROOT, '.boot.log'), 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now().strftime("%H:%M:%S")} {msg}\n')
    except Exception:
        pass


def _boot_log_done():
    """启动成功后删掉插桩日志，不给用户目录留垃圾。

    只在确认窗口已经建好之后调用 —— 失败时这份日志正是排查依据。
    """
    try:
        os.remove(os.path.join(ROOT, '.boot.log'))
    except OSError:
        pass


def main():
    """启动入口。

    打包成 --windowed 后没有控制台，任何启动期异常都会静默消失（表现为
    "双击没反应"）。所以这里统一捕获并写日志，同时弹一个尽量朴素的原生
    错误框 —— 用最基础的 tkinter，保证即使自绘界面初始化失败也能显示出来。
    """
    # 必须在创建 Tk() 之前声明 DPI 感知：否则在 125%/150% 缩放的显示器上，
    # Windows 会把整个窗口位图拉伸，圆角和文字都会发虚。
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)     # PROCESS_SYSTEM_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        _boot_log('--- 启动 ---')
        _boot_log(f'frozen={getattr(sys, "frozen", False)} BASE={BASE}')
        _boot_log('创建 App')
        app = App()
        # 把窗口状态写进日志：打包后没有控制台，这是确认"窗口真的出来了"的唯一可靠办法
        try:
            app.root.update_idletasks()
            app.root.update()
            _boot_log(f'窗口 id={app.root.winfo_id()} '
                      f'mapped={bool(app.root.winfo_ismapped())} '
                      f'size={app.root.winfo_width()}x{app.root.winfo_height()} '
                      f'canvas_items={len(app.sf.canvas.find_all())} '
                      f'font={app.sf.font}')
        except Exception as e:
            _boot_log(f'窗口状态检查异常: {e}')
        _boot_log('App 创建完成，进入 mainloop')
        # 退出也必须留痕。事故（2026-09-15）：.boot.log 出现过三次却**从没被删掉**，
        # 说明进程在 _boot_log_done(1500ms) 之前就没了 —— 但因为退出路径不留日志，
        # 到底是"用户关窗"、"未捕获异常退出"还是"被外部结束"完全查不出来。
        # 下面这段让任何一种退出都留下最后一步是什么。
        import atexit

        def _exit_trace():
            try:
                _boot_log('atexit：进程即将退出（mainloop 已结束）')
            except Exception:
                pass
        atexit.register(_exit_trace)

        def _excepthook(etype, value, tb):
            import traceback as _tb
            try:
                _boot_log('未捕获异常：%s' % ''.join(_tb.format_exception_only(etype, value)).strip())
                with open(os.path.join(ROOT, '.ui_errors.log'), 'a', encoding='utf-8') as f:
                    f.write(''.join(_tb.format_exception(etype, value, tb)) + '\n')
            except Exception:
                pass
        try:
            sys.excepthook = _excepthook
        except Exception:
            pass

        app.root.after(1500, _boot_log_done)      # 窗口稳定后清掉插桩日志
        app.run()
        _boot_log('mainloop 已返回（窗口被关闭）')
    except Exception:
        import traceback
        tb = traceback.format_exc()
        log_path = os.path.join(ROOT, '启动错误.log')
        try:
            with open(log_path, 'w', encoding='utf-8') as f:
                f.write(f'{APP_TITLE} {APP_VERSION}\n')
                f.write(f'frozen={getattr(sys, "frozen", False)}  '
                        f'BASE={BASE}\n\n{tb}\n')
        except OSError:
            log_path = '(日志写入失败)'
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            r = _tk.Tk()
            r.withdraw()
            _mb.showerror('启动失败',
                          f'{tb.strip().splitlines()[-1]}\n\n'
                          f'完整信息已写入：\n{log_path}')
            r.destroy()
        except Exception:
            pass
        raise


if __name__ == '__main__':
    main()
