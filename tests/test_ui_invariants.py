# -*- coding: utf-8 -*-
"""界面不变式测试：防止"背景丢失"和"按钮点不动"这两类回归。

每个问题都是真实发生过的，用断言把正确状态固定下来。
"""
import itertools
import os
import sys
import time
import tkinter as tk

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'gui'))
sys.path.insert(0, os.path.join(ROOT, 'exporters'))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import app_plus as _A       # noqa: E402


class Ev:
    """模拟 tk 事件。

    ⚠️ type 必须用真实的 tkinter.EventType 枚举，不能用裸 int。
    事故：tkinter 8.6 的 event.type 是 EventType 枚举成员，而
    `EventType.ButtonPress == 4` 是 **False**，用它查以 int 为键的字典
    永远查不到 —— 所有事件被静默丢弃，表现就是"所有按钮都点不了"。
    早期测试里传的是 int，所以测试全绿而真实运行全坏。
    """

    def __init__(self, t, x, y, delta=0):
        self.type = t
        self.x, self.y = x, y
        self.delta = delta


def _mk(kind, x, y, delta=0):
    """用真实的 EventType 构造事件。kind: 'press'|'release'|'motion'|'leave'"""
    from tkinter import EventType
    t = {'press': EventType.ButtonPress,
         'release': EventType.ButtonRelease,
         'motion': EventType.Motion,
         'leave': EventType.Leave}[kind]
    return Ev(t, x, y, delta)


def _wheel(x, y, delta):
    """构造真实的滚轮事件（EventType.MouseWheel = 38）。"""
    from tkinter import EventType
    return Ev(EventType.MouseWheel, x, y, delta)


@pytest.fixture
def sessions(app):
    """进入会话页，并保证每次都是干净状态。

    ⚠️ 只共享一个 Tk 根窗口（Tk 每进程只能有一个），但页面状态必须每个
    用例重置 —— 否则前一个用例改了 scroll / hover_row / 选中状态，会让
    后一个用例莫名其妙地失败（"单独跑都过、一起跑就挂"）。
    """
    app.build_sessions()
    app.root.update()
    lst = app.list
    lst.scroll = 0
    lst.hover_row = -1
    lst._drag_off = None
    for it in lst.items:
        it['sel'] = False
    app._selected = set()
    lst.draw()
    app.root.update()
    return app


@pytest.fixture(scope='module')
def app():
    """整个模块共用一个 Tk 根窗口。

    坑：Tk 每个进程只能有一个根窗口，逐个测试 destroy() 会让后面的测试
    报 "Tcl wasn't installed properly"。所以这里建一次、最后统一销毁。
    """
    import app_plus as A
    A.App.do_getkey = lambda self: None
    A.App.do_connect = lambda self: None
    a = A.App()
    a.root.update_idletasks()
    a.root.update()
    yield a
    try:
        a.root.destroy()
    except Exception:
        pass
    # 允许后续模块再建根窗口
    import tkinter
    tkinter._default_root = None


def _reset(a, n=40):
    """把 App 恢复到"已连库、在首页"的状态。"""
    a.sessions = [{'username': f'wxid_{i}', 'summary': f'消息{i}',
                   'last_timestamp': '1789000000'} for i in range(n)]
    a.nick_map = {f'wxid_{i}': f'会话{i}' for i in range(n)}
    a.data_dir = 'x'
    a._selected = set()
    a.build_home()
    a.root.update()


def test_default_export_path_and_mode(app):
    assert _A.DEFAULT_EXPORT_ROOT == os.path.join(_A.ROOT, 'data')
    assert app._incremental_export == (app.settings.get('archive_incremental', '1') == '1')


def test_default_export_location_is_relative_to_the_app(app, monkeypatch, tmp_path):
    import app_plus as A

    software = tmp_path / 'software'
    data = software / 'data'
    monkeypatch.setattr(A, 'ROOT', str(software))
    monkeypatch.setattr(A, 'DEFAULT_EXPORT_ROOT', str(data))
    monkeypatch.setattr(A, 'save_settings', lambda _: None)
    monkeypatch.setattr(app, 'settings', {'archive_root': str(tmp_path / 'old')})
    opened = []
    monkeypatch.setattr(os, 'startfile', opened.append)

    _reset(app, n=1)
    monkeypatch.setattr(app, 'exp_root', str(data))
    app.build_sessions()
    assert app._exp_entry.get() == os.path.join('.', 'data')
    app.open_export_root()
    assert opened == [str(data)]
    assert data.is_dir()
    assert 'archive_root' not in app.settings
    assert app._exp_entry.get() == os.path.join('.', 'data')


def test_export_toggle_passes_incremental_mode(app, monkeypatch, tmp_path):
    _reset(app, n=1)
    app.build_sessions()
    app.list.items[0]['sel'] = True
    app._exp_entry.set(str(tmp_path))
    calls = []
    monkeypatch.setattr(app, 'wcdb', object())
    monkeypatch.setattr(app, 'settings', dict(app.settings))
    monkeypatch.setattr(app, '_incremental_export', app._incremental_export)
    monkeypatch.setattr(_A, 'save_settings', lambda _settings: None)
    monkeypatch.setattr(app, '_open_export_window',
                        lambda *_args, **options: calls.append(options))

    app._on_incremental_toggle(True)
    app.do_export()
    app._on_incremental_toggle(False)
    app.do_export()
    assert calls == [
        {'incremental': True, 'archive_tag': '', 'copy_attachments': True},
        {'incremental': False, 'archive_tag': '', 'copy_attachments': True},
    ]


@pytest.fixture(autouse=True)
def _clean(app):
    _reset(app)
    yield


# ── 回归：背景必须真的画在画布上 ──

def test_home_has_background_item(app):
    """首页必须有 __bg 图元，且覆盖整个画布。

    事故：redraw_bg() 早期只生成图片、不往画布上画，画的动作散落在
    set_theme/_relayout 两处，导致正常启动路径下从来没画过背景，
    用户看到的是一块纯白底。
    """
    ids = app.sf.canvas.find_withtag('__bg')
    assert ids, '首页没有 __bg 图元 —— 背景没被画上'
    bbox = app.sf.canvas.bbox(ids[0])
    assert bbox is not None
    w, h = app.sf.size
    assert bbox[2] - bbox[0] == w and bbox[3] - bbox[1] == h, \
        f'背景尺寸 {bbox} 和画布 {w}x{h} 不一致'


def test_background_does_not_cover_content(app):
    """背景不能盖在控件上面。

    验证方式：取一个控件所在的位置，看该处最顶层的图元不是背景。
    （不能比较图元 id 大小 —— Tk 会回收被删除的 id，顺序不单调。）
    """
    cv = app.sf.canvas
    bg = set(cv.find_withtag('__bg'))
    assert bg, '没有背景'
    btn = app.btn_key
    hits = cv.find_overlapping(btn.x + 5, btn.y + 5, btn.x + 5, btn.y + 5)
    assert hits, '按钮位置没有任何图元？'
    assert hits[-1] not in bg, '背景盖在按钮上面了'
    # 画布大部分区域应该都被背景覆盖
    assert cv.bbox(list(bg)[0]) is not None, '背景 bbox 为空'


def test_sessions_page_has_background(app):
    app.build_sessions()
    app.root.update()
    assert app.sf.canvas.find_withtag('__bg'), '会话页背景丢失'


def test_background_survives_theme_switch(app):
    """切主题后背景必须还在（set_theme 里 delete('all') 会把它删掉）。"""
    for name in ('dark', 'light', 'dark'):
        app.toggle_theme()
        app.root.update()
        ids = app.sf.canvas.find_withtag('__bg')
        assert ids, f'切到 {name} 后背景丢了'
        assert app.sf.canvas.bbox(ids[0]), '切主题后背景 bbox 为空'


def test_background_survives_page_switch(app):
    """首页↔会话页来回切，背景不能丢。"""
    for _ in range(3):
        app.build_sessions()
        app.root.update()
        assert app.sf.canvas.find_withtag('__bg'), '切到会话页后背景丢了'
        app.build_home()
        app.root.update()
        assert app.sf.canvas.find_withtag('__bg'), '切回首页后背景丢了'


# ── 回归：按钮必须能被点动 ──

def test_button_click_fires_command(app):
    """一次完整的按下+抬起必须触发 command。"""
    fired = []
    from ui_widgets import Button
    btn = Button(app.sf, 100, 600, 160, 40, '测试',
                 command=lambda: fired.append(1), kind='primary')
    app.root.update()
    cx, cy = btn.x + btn.w / 2, btn.y + btn.h / 2
    app.sf.dispatch_input(_mk('press', cx, cy))
    app.sf.dispatch_input(_mk('release', cx, cy))
    assert fired == [1], '按钮按下+抬起没有触发 command'


def test_button_click_works_without_animation_frame(app):
    """Press 和 Release 之间一帧动画都不跑，也必须算作一次点击。

    事故：早期用动画进度 _press_t > 0.15 判断"是否按过"。动画是异步的，
    快速点击时 _press_t 还是 0，于是被误判成没按过 —— 按钮点了没反应，
    而且点击快慢会改变行为，极难定位。
    """
    fired = []
    from ui_widgets import Button
    btn = Button(app.sf, 100, 540, 160, 40, '快点',
                 command=lambda: fired.append(1), kind='primary')
    app.root.update()
    cx, cy = btn.x + btn.w / 2, btn.y + btn.h / 2
    # 连续派发，中间不调 root.update()（模拟极快点击）
    app.sf.dispatch_input(_mk('press', cx, cy))
    app.sf.dispatch_input(_mk('release', cx, cy))
    assert fired == [1], '快速点击丢失 —— 又用动画值判断点击了'


def test_button_release_outside_does_not_fire(app):
    """在按钮上按下、移到外面再抬起来，不应触发（标准按钮语义）。"""
    fired = []
    from ui_widgets import Button
    btn = Button(app.sf, 100, 480, 160, 40, '拖出',
                 command=lambda: fired.append(1), kind='primary')
    app.root.update()
    app.sf.dispatch_input(_mk('press', btn.x + 10, btn.y + 10))
    app.sf.dispatch_input(_mk('release', btn.x - 200, btn.y - 200))
    assert fired == [], '在按钮外抬起却触发了 command'


def test_all_home_buttons_registered_for_input(app):
    """页面上每个按钮都必须注册为输入消费者。

    事故：漏注册的控件表现就是"完全点不动"，而且不会报错。
    """
    from ui_widgets import Button
    btns = [w for w in app.sf._input_owners if isinstance(w, Button)]
    assert len(btns) >= 3, f'首页按钮注册数异常: {len(btns)}'
    assert len(app.sf._input_owners) == len(set(map(id, app.sf._input_owners))), \
        '有重复注册的输入消费者'


@pytest.mark.parametrize('width,height', [(940, 640), (1060, 700), (1440, 900)])
def test_home_account_and_busy_indicator_have_separate_space(app, monkeypatch, width, height):
    monkeypatch.setattr(app, 'W', width)
    monkeypatch.setattr(app, 'H', height)
    app.build_home()

    def rect(widget):
        return widget.x, widget.y, widget.x + widget.w, widget.y + widget.h

    account = next(widget for widget in app._widgets
                   if getattr(widget, 'command', None) == app.pick_account)
    assert rect(account)[3] <= rect(app._key_entry)[1]
    app.busy_on('连接数据库…')
    try:
        cv = app.sf.canvas
        busy_bounds = cv.bbox('busy')
        assert busy_bounds is not None
        assert max(rect(btn)[3] for btn in (app.btn_key, app.btn_conn, app.btn_browse)) < busy_bounds[1]
        assert busy_bounds[3] <= height
        app.build_home()
        assert cv.bbox('busy') is not None
        progress_tag = f'prog{id(app._busy_bar)}'
        assert cv.find_withtag(progress_tag)
    finally:
        app.busy_off()
    assert not app.sf.canvas.find_withtag('busy')
    assert not app.sf.canvas.find_withtag(progress_tag)


def test_manual_wechat_folder_survives_home_rebuild(app, tmp_path, monkeypatch):
    from tkinter import filedialog

    auto = tmp_path / 'auto'
    manual = tmp_path / 'manual'
    for root in (auto, manual):
        folder = root / 'wxid_test' / 'db_storage' / 'session'
        folder.mkdir(parents=True)
        (folder / 'session.db').touch()
    monkeypatch.setattr(_A, 'find_xwechat_dirs', lambda: str(auto))
    monkeypatch.setattr(_A, 'save_settings', lambda _settings: None)
    monkeypatch.setattr(filedialog, 'askdirectory', lambda **_options: str(manual))
    monkeypatch.setattr(app, 'settings', {})
    app.build_home()
    app.pick_data_dir()
    app.build_home()
    assert os.path.normcase(app.data_dir) == os.path.normcase(str(manual))
    assert app.settings['data_dir'] == str(manual)


# ── 回归：列表点击分工 ──

def test_checkbox_toggles_and_row_opens(sessions):
    """点方框=勾选；点行其它位置=打开详情。两者不能混淆。"""
    app = sessions
    lst = app.list
    toggled, opened = [], []
    lst.on_toggle = lambda it: toggled.append(it['title'])
    lst.on_open = lambda it: opened.append(it['title'])
    y = lst.y + lst.HEADER_H + 22

    app.sf.dispatch_input(_mk('press', lst.x + 20, y))
    assert toggled and not opened, '点勾选框应该只勾选'

    toggled.clear()
    app.sf.dispatch_input(_mk('press', lst.x + 400, y + lst.ROW_H))
    assert opened and not toggled, '点行中间应该只打开详情'


def test_click_outside_list_does_not_consume(sessions):
    """点在列表外不能被列表消费，否则会挡住后面的控件。

    事故：_on_click 早期无条件 return 'break'，Tk 会因此中止后续所有
    处理器，绑在它后面的下拉框永远收不到点击 —— 表现为下拉框点不动。
    """
    app = sessions
    lst = app.list
    r = app.sf.dispatch_input(_mk('press', lst.x + 100, lst.y - 200))
    assert r is None, '点在列表外却消费了事件'


def test_input_registration_no_leak(sessions):
    """反复切页不能累积输入消费者。"""
    app = sessions
    n = len(app.sf._input_owners)
    for _ in range(6):
        app.build_home()
        app.root.update()
        app.build_sessions()
        app.root.update()
    assert len(app.sf._input_owners) == n, \
        f'输入消费者泄漏: {n} -> {len(app.sf._input_owners)}'


def test_scrollbar_drag_changes_scroll(sessions):
    """拖动滚动条滑块必须改变滚动位置。

    事故：_scroll_drag 曾经从未被调用（死代码），拖滑块毫无反应，
    用户感受就是"下滑卡死"。
    """
    app = sessions
    lst = app.list
    g = lst._thumb_geom()
    assert g, '滚动条几何为空（列表项不够时正常，这里 40 项应该够）'
    sx = g[0] + 2
    before = lst.scroll
    app.sf.dispatch_input(_mk('press', sx, g[3] + g[4] / 2))       # 抓住滑块
    assert lst._drag_off is not None, '按下滑块没有进入拖动状态'
    app.sf.dispatch_input(_mk('motion', sx, g[3] + g[4] / 2 + 160))  # 往下拖
    assert lst.scroll > before, '拖动滑块后滚动位置没变'
    app.sf.dispatch_input(_mk('release', sx, g[3] + g[4] / 2 + 160))  # 释放
    assert lst._drag_off is None, '释放后没有结束拖动'


# ── 回归：重绘不能堆积图元 ──

def _row_item_count(lst, idx):
    cv = lst.sf.canvas
    return len(cv.find_withtag(lst._row_tag(idx)))


def test_redraw_does_not_accumulate_items(app):
    """重复 draw() 不能让行图元堆积。

    事故：draw() 只删了 'listbody'，而行图元带的是 _row_tag（cl123_row0），
    于是每次重绘旧行都留在画布上、新的一遍叠上去。实测一次多余 draw()
    行图元就翻倍。用户可见现象："窗口一闪就多一个导出格式框"、
    "切主题后勾选显示错乱"、"某一行钩子凭空消失"。
    """
    app.build_sessions()
    app.root.update()
    lst = app.list
    n0 = _row_item_count(lst, 0)
    total0 = len(lst.sf.canvas.find_all())
    assert n0 > 0, '行图元一个都没有？'
    for _ in range(4):
        lst.draw()
        app.root.update()
        assert _row_item_count(lst, 0) == n0, \
            f'draw() 后行图元从 {n0} 变成 {_row_item_count(lst, 0)} —— 在堆积'
    # 整表图元总数也不能涨
    assert len(lst.sf.canvas.find_all()) == total0, \
        '整表重绘后 Canvas 图元总数变多了 —— 有图元没被清理'


def test_theme_switch_does_not_accumulate_items(app):
    """反复切主题不能让图元堆积。"""
    app.build_sessions()
    app.root.update()
    n0 = len(app.sf.canvas.find_all())
    for _ in range(3):
        app.toggle_theme()
        app.root.update()
        app.toggle_theme()
        app.root.update()
    n1 = len(app.sf.canvas.find_all())
    assert abs(n1 - n0) <= 4, f'切主题 6 次后图元从 {n0} 变成 {n1} —— 在堆积'


# ── 回归：复选框图必须按状态区分 ──

def test_checkbox_photos_differ_by_state(app):
    """选中/未选中的复选框必须是两张不同的图（不能共用一个槽）。

    事故：复选框图曾是整个列表只有一张的单槽缓存（self._ck_photo），
    悬停切到选中状态不同的行时缓存被覆盖，而所有已画出的行都指向同一个
    属性 —— 整个列表的复选框一起变成最后画的那张。
    现象："鼠标从已勾选行移到未勾选行，钩子全没了"（计数却是对的）。
    """
    app.build_sessions()
    app.root.update()
    lst = app.list
    off = str(lst._row_ck_photo(False))
    on = str(lst._row_ck_photo(True))
    assert off != on, '选中与未选中的复选框是同一张图 —— 状态无法区分'
    # 再取一次必须是同一张（说明是缓存，不是每次新建）
    assert str(lst._row_ck_photo(False)) == off, '复选框图没有被缓存，每次都在重建'


def test_each_row_checkbox_matches_its_own_state(app):
    """每一行画出来的复选框必须和自己的选中状态一致。"""
    app.build_sessions()
    app.root.update()
    lst = app.list
    cv = lst.sf.canvas
    # 隔行选中，画一次
    for i, it in enumerate(lst.items):
        it['sel'] = (i % 2 == 0)
    lst.draw()
    app.root.update()

    off, on = str(lst._row_ck_photo(False)), str(lst._row_ck_photo(True))
    for idx in range(lst.visible_rows):
        names = [str(cv.itemcget(i, 'image'))
                 for i in cv.find_withtag(lst._row_tag(idx))
                 if cv.type(i) == 'image']
        want = on if lst.items[idx].get('sel') else off
        assert want in names, (
            f'第 {idx} 行复选框显示不对：sel={lst.items[idx].get("sel")} '
            f'期望图={want} 该行图元={names}')


def test_uncheck_one_keeps_others_checked(app):
    """取消其中一个之后，其余的仍应显示为勾选。"""
    app = _fresh_sessions(app)
    lst = app.list
    cv = lst.sf.canvas
    for it in lst.items:
        it['sel'] = True
    lst.draw()
    app.root.update()

    # 用 _row_at 反推坐标，别手算（HEADER_H/ROW_H 变化会算错行）
    row = 1
    y1 = lst.y + lst.HEADER_H + row * lst.ROW_H + lst.ROW_H // 2
    assert lst._row_at(y1) == row, f'坐标算错了：期望第 {row} 行'
    app.sf.dispatch_input(_mk('press', lst.x + 20, y1))
    app.sf.dispatch_input(_mk('release', lst.x + 20, y1))
    app.root.update()

    assert not lst.items[row]['sel'], f'第 {row} 行没有被取消勾选'
    off, on = str(lst._row_ck_photo(False)), str(lst._row_ck_photo(True))
    for idx in range(min(4, lst.visible_rows)):
        names = [str(cv.itemcget(i, 'image'))
                 for i in cv.find_withtag(lst._row_tag(idx))
                 if cv.type(i) == 'image']
        want = on if lst.items[idx].get('sel') else off
        assert want in names, (
            f'第 {idx} 行显示不对：sel={lst.items[idx].get("sel")} '
            f'期望图={want} 该行图元={names}')


# ── 回归：滚轮必须能滚动 ──

def _fresh_sessions(app, n=40):
    """把 App 重置成"刚进入会话页"的干净状态并返回它。

    共享一个 Tk 根窗口是必须的（Tk 每进程只能有一个根），但**页面状态必须
    每个用例重置** —— 否则前一个用例改过的 scroll / hover_row / 选中状态会
    让后一个用例莫名其妙地失败（典型的"单独跑都过、一起跑就挂"）。
    """
    app.sessions = [{'username': f'wxid_{i}', 'summary': f'消息{i}',
                     'last_timestamp': '1789000000'} for i in range(n)]
    app.nick_map = {f'wxid_{i}': f'会话{i}' for i in range(n)}
    app.data_dir = 'x'
    app._selected = set()
    app.build_sessions()
    app.root.update()
    lst = app.list
    lst.scroll = 0
    lst.hover_row = -1
    lst._drag_off = None
    for it in lst.items:
        it['sel'] = False
    # 前面的用例可能切过主题/重建过页面，导致这个列表被注销过输入注册。
    # 重新登记，保证它确实在收事件。
    app.sf.register_input(lst)
    lst.draw()
    app.root.update()
    return app


def test_search_then_click_opens_the_right_session(app):
    """★ 搜索后点击，必须打开**那一行显示的**会话，而不是别的。

    事故（用户实测）："输入关键词后，鼠标光标停留在输入框，然后我点击会话会跳出
    随机会话"。根因：`_row_at()` 返回的是 `self.view` 里的**可见行号**，
    而 `self.items` 是**完整列表**；搜索过滤后 `view[row] != row`，
    `_on_click` 却直接写 `self.items[i]` —— 于是点第一行打开的是 items[0]。
    修法是所有"点击 → 定位数据"都过 `item_index()` 换算。这条测试就是钉住它。
    """
    app = _fresh_sessions(app)
    lst = app.list
    opened = []
    lst.on_open = lambda it: opened.append(it['wxid'])

    # 造一个只有部分命中关键词的列表：只有 wxid_3 的标题含"命中"
    lst.items[3]['title'] = '命中目标'
    lst.items[7]['title'] = '命中目标二'
    lst.refresh_view('命中')
    app.root.update()
    assert lst.view == [3, 7], '前置条件：过滤后应只剩这两项，实际 %s' % (lst.view,)

    # 点"可见的第 0 行"（= items[3]）
    y0 = lst.y + lst.HEADER_H + 0 * lst.ROW_H + lst.ROW_H // 2
    assert lst._row_at(y0) == 0, '坐标算错，应落在可见第 0 行'
    app.sf.dispatch_input(_mk('press', lst.x + 200, y0))
    app.sf.dispatch_input(_mk('release', lst.x + 200, y0))
    app.root.update()
    assert opened == ['wxid_3'], (
        '★ 搜索后点第 0 行应打开 wxid_3（该行显示的会话），实际打开 %s' % opened)

    # 再点"可见的第 1 行"（= items[7]）
    opened.clear()
    y1 = lst.y + lst.HEADER_H + 1 * lst.ROW_H + lst.ROW_H // 2
    app.sf.dispatch_input(_mk('press', lst.x + 200, y1))
    app.sf.dispatch_input(_mk('release', lst.x + 200, y1))
    app.root.update()
    assert opened == ['wxid_7'], (
        '★ 搜索后点第 1 行应打开 wxid_7，实际打开 %s' % opened)


def test_search_then_check_toggles_the_right_row(app):
    """★ 搜索后点复选框，必须勾选**那一行显示的**会话（同一个根因的另一面）。"""
    app = _fresh_sessions(app)
    lst = app.list
    lst.items[5]['title'] = '独一无二'
    lst.refresh_view('独一无二')
    app.root.update()
    assert lst.view == [5], '前置条件：过滤后应只剩 items[5]'

    y = lst.y + lst.HEADER_H + 0 * lst.ROW_H + lst.ROW_H // 2
    app.sf.dispatch_input(_mk('press', lst.x + 20, y))       # x+20 = 勾选框区
    app.sf.dispatch_input(_mk('release', lst.x + 20, y))
    app.root.update()
    assert lst.items[5]['sel'] is True, '应勾选 items[5]（该行显示的会话）'
    others = [it['wxid'] for it in lst.items if it.get('sel')]
    assert others == ['wxid_5'], '★ 只应勾选那一行，实际勾了 %s' % others


def test_item_index_maps_view_to_items(app):
    """item_index() 的语义：可见行号 → items 下标（搜索 bug 修的就是这个换算）。"""
    app = _fresh_sessions(app)
    lst = app.list
    # 不过滤时两者一致
    assert lst.item_index(0) == 0
    # 过滤后必须走 view
    lst.refresh_view('会话11')
    app.root.update()
    if lst.view:
        assert lst.item_index(0) == lst.view[0], 'item_index 必须按 view 换算'
    # 越界要返回 -1（调用方据此放弃，而不是索引到错的项）
    assert lst.item_index(len(lst.items) + 100) == -1
    assert lst.item_index(-1) == -1


def test_click_on_canvas_takes_focus_away_from_search_box(app):
    """★ 搜索之后点别处，键盘焦点必须从搜索框交出去。

    用户原话（本轮遗留待查项）："输入关键词后鼠标光标会停留在输入框"。
    根因：搜索框是一个**叠在画布上的真 tk.Entry**，而列表/按钮都是画在图元上
    走的 `dispatch_input` —— 点画布不会自动把 Entry 的键盘焦点拿走。于是搜索完
    再点列表，用户接着敲键盘还是打进搜索框（后面那个"跳出随机会话"的 bug 就是
    在这条路上被发现的；那个已修，这条是另一个现象）。
    修法：`Surface._install_input_pump` 在画布上按下鼠标时 `canvas.focus_set()`。
    """
    app = _fresh_sessions(app)
    ent = app._search_entry.entry
    assert ent.winfo_exists(), '会话页应该有搜索框'

    # 用户点进搜索框并输入
    ent.focus_force()
    app.root.update()
    app.search_var.set('会话1')
    app.root.update()
    assert app.root.focus_get() is ent, '前置条件：焦点应该在搜索框里'

    # ⚠️ 这里必须用 `event_generate` 走**真实的 tk 绑定**，
    #    不能像别的用例那样直接 `dispatch_input(...)`：焦点交接是装在
    #    Surface 的 `<Button-1>` 绑定处理里的，绕过绑定就测不到它
    #    （第一版就是这么写的，于是"修好了还失败"）。
    lst = app.list
    x = lst.x + 200
    y = lst.y + lst.HEADER_H + lst.ROW_H // 2
    app.sf.canvas.event_generate('<Button-1>', x=x, y=y, when='now')
    app.sf.canvas.event_generate('<ButtonRelease-1>', x=x, y=y, when='now')
    app.root.update()

    focus = app.root.focus_get()
    assert focus is not ent, (
        '★ 点了列表之后焦点还留在搜索框上 —— 接着敲键盘会打进搜索框')
    assert focus is app.sf.canvas, '焦点应交给画布，实际是 %r' % (focus,)

    # 点回搜索框照样能拿到焦点（别把输入框本身弄坏了）
    ent.focus_force()
    app.root.update()
    assert app.root.focus_get() is ent


def test_mouse_wheel_scrolls(app):
    """滚轮必须能滚动列表。

    事故：dispatch 的映射表里漏了 MouseWheel(=38)，滚轮事件被静默丢弃，
    用户只能拖滚动条。
    """
    import ui_widgets as W
    assert 38 in W._EVENT_NAMES and W._EVENT_NAMES[38] == 'MouseWheel', \
        'MouseWheel 没有登记在事件映射表里 —— 滚轮会被丢弃'
    app = _fresh_sessions(app)
    lst = app.list
    wx, wy = lst.x + 300, lst.y + lst.HEADER_H + 40
    assert lst._inside(wx, wy), '滚轮坐标没落在列表内'
    app.sf.dispatch_input(_wheel(wx, wy, -120))
    app.root.update()
    assert lst.scroll > 0, (
        f'滚轮向下滚列表没动。scroll={lst.scroll} view={len(lst.view)} '
        f'visible={lst.visible_rows} canvas={len(lst.sf.canvas.find_all())} '
        f'list_y={lst.y} list_h={lst.h} wy={wy} '
        f'page={getattr(app, "page", None)}')


def test_wheel_fast_scroll_uses_delta_multiple(app):
    """快速滚动时 delta 是 120 的整数倍，要按倍数滚。"""
    app = _fresh_sessions(app)
    lst = app.list
    wx, wy = lst.x + 300, lst.y + lst.HEADER_H + 40
    app.sf.dispatch_input(_wheel(wx, wy, -360))
    app.root.update()
    assert lst.scroll >= 3, f'快速滚动只滚了 {lst.scroll} 格，应按 delta 倍数滚'


# ── 会话标签 ──

@pytest.fixture
def tagged(app, tmp_path):
    """把标签仓库指到临时文件，别污染仓库根的「会话标签.json」。"""
    import session_tags
    old = app.tag_store
    app.tag_store = session_tags.TagStore(str(tmp_path / '会话标签.json'))
    try:
        yield app
    finally:
        app.tag_store = old


def test_tag_chips_are_clickable(tagged):
    """标签行必须有 chip（自绘 Button → 必须登记进输入消费者，否则点了没反应）。"""
    a = _fresh_sessions(tagged)
    a.tag_store.assign([f'wxid_{i}' for i in range(4)], '常看')
    a.tag_store.assign([f'wxid_{i}' for i in range(4, 8)], '工作')
    a.build_sessions()
    a.root.update()
    labels = [str(getattr(w, 'text', '')) for w in a._widgets]
    assert any('常看' in x for x in labels)
    assert any('工作' in x for x in labels)
    assert any('标签管理' in x for x in labels)


def test_click_tag_replaces_selection(tagged):
    """点标签 = **替换**当前勾选（用户明确要的行为）。"""
    a = _fresh_sessions(tagged)
    a.tag_store.assign(['wxid_1', 'wxid_2', 'wxid_3'], '常看')
    a.tag_store.assign(['wxid_5'], '工作')
    a.build_sessions()
    a._sel_all(True)
    assert len(a._selected) == len(a.list.items) > 3

    a._sel_by_tag('工作')
    assert a._selected == {'wxid_5'}
    assert [it['wxid'] for it in a.list.items if it.get('sel')] == ['wxid_5']

    a._sel_by_tag('常看')
    assert a._selected == {'wxid_1', 'wxid_2', 'wxid_3'}


def test_archive_tag_prefers_clicked_tag_if_two_tags_match(tagged):
    a = _fresh_sessions(tagged)
    selected = {'wxid_0', 'wxid_1'}
    a.tag_store.assign(sorted(selected), '项目')
    a.tag_store.assign(sorted(selected), '排班')
    a._export_tag = ''
    assert a._archive_tag(selected) == ''
    a.build_sessions()
    a._sel_by_tag('排班')
    assert a._archive_tag(selected) == '排班'
    assert a._archive_tag({'wxid_0'}) == ''


def test_tag_selection_survives_page_switch(tagged):
    """按标签勾选的结果必须进 _selected，否则切页回来勾选会整体丢失。"""
    a = _fresh_sessions(tagged)
    a.tag_store.assign(['wxid_2', 'wxid_4'], '常看')
    a.build_sessions()
    a._sel_by_tag('常看')
    a.build_sessions()
    assert {it['wxid'] for it in a.list.items if it.get('sel')} == {'wxid_2', 'wxid_4'}


def test_apply_tag_persists_to_file(tagged, tmp_path):
    import json
    a = _fresh_sessions(tagged)
    a.build_sessions()
    a._sel_all(False)
    a.list.items[0]['sel'] = True
    a.list.items[1]['sel'] = True
    a._selected = {a.list.items[0]['wxid'], a.list.items[1]['wxid']}
    assert a._apply_tag('  常看  ', sorted(a._selected)) is True     # 名字会被清洗
    with open(str(tmp_path / '会话标签.json'), encoding='utf-8') as f:
        data = json.load(f)
    assert set(data['sessions']) == a._selected
    assert all(v == ['常看'] for v in data['sessions'].values())
    assert '常看' in a.tag_store.all_tags()


def test_row_tag_text_does_not_accumulate_items(tagged):
    """行内标签是拼进标题字符串的 —— 重绘不能因此堆图元。"""
    a = _fresh_sessions(tagged)
    a.tag_store.assign(['wxid_1', 'wxid_2'], '常看')
    a.build_sessions()
    a.root.update()
    lst = a.list
    before = len(a.sf.canvas.find_all())
    for _ in range(3):
        lst.draw()
    assert len(a.sf.canvas.find_all()) == before


def test_row_shows_tag_inline_with_title(tagged):
    a = _fresh_sessions(tagged)
    a.tag_store.assign(['wxid_1'], '常看')
    a.build_sessions()
    a.root.update()
    texts = []
    for iid in a.sf.canvas.find_all():
        try:
            if a.sf.canvas.type(iid) == 'text':
                texts.append(str(a.sf.canvas.itemcget(iid, 'text')))
        except Exception:
            pass
    # 标题行形如「会话1 #常看」；chip 上也会出现 #常看，所以按"会话"前缀区分
    assert any('会话' in t and '#常看' in t for t in texts), texts[:40]


def test_hover_highlight_follows_mouse_after_search(app):
    """★ 搜索之后，鼠标移到某一行上，那一行必须变灰（悬停高亮）。

    事故（用户实测："搜索词填完后鼠标移动到会话上会话没有变灰"）：
    `hover_row` 存的是**可见行号**，而 `_draw_row` 拿它当 **items 下标**用。
    不过滤时两者相等，所以一直没暴露；一搜索 `view[row] != row`，
    悬停可见第 0 行点亮的是 `items[0]` —— 高亮跑到别的行，用户看到"移上去没反应"。
    （这和 `_on_click` 那个"点会话跳出随机会话"是同一个根因的两面。）
    """
    app = _fresh_sessions(app)
    lst = app.list
    lst.items[3]['title'] = '命中目标'
    lst.items[7]['title'] = '命中目标二'

    # 未搜索时先悬停一行
    y3 = lst.y + lst.HEADER_H + 3 * lst.ROW_H + lst.ROW_H // 2
    app.sf.canvas.event_generate('<Motion>', x=lst.x + 200, y=y3, when='now')
    app.root.update()
    assert lst.hover_row == 3, '前置条件：未搜索时应该悬停到 items[3]'

    # 输入搜索词：剩下 items[3] 和 items[7]
    app.search_var.set('命中目标')
    app.root.update()
    assert lst.view == [3, 7], '前置条件：过滤后应只剩 items[3] 与 items[7]'

    # ⚠️ 关键：鼠标先移出列表（把高亮撤掉），再移到过滤结果的第 0 行。
    #    不能直接拿"刚搜索完"当基线 —— 那时指针还停在第 3 行上，高亮本来就在。
    app.sf.canvas.event_generate('<Motion>', x=lst.x + 200, y=lst.y - 20, when='now')
    app.root.update()
    assert lst.hover_row == -1, '移出列表后高亮应清零'
    base3 = len(app.sf.canvas.find_withtag(lst._row_tag(3)))

    y0 = lst.y + lst.HEADER_H + 0 * lst.ROW_H + lst.ROW_H // 2
    app.sf.canvas.event_generate('<Motion>', x=lst.x + 200, y=y0, when='now')
    app.root.update()
    assert lst.hover_row == 3, (
        '★ 搜索后 hover_row 应按 view 换算成 items 下标（期望 3，实际 %s）'
        % lst.hover_row)
    after3 = len(app.sf.canvas.find_withtag(lst._row_tag(3)))
    assert after3 > base3, (
        '★ 悬停的那一行没有多出高亮背景图元（移开=%d 悬停=%d）—— 就是"没有变灰"'
        % (base3, after3))
    # 别的行不许被点亮（老 bug 就是把高亮打到了 items[0] 上）
    assert len(app.sf.canvas.find_withtag(lst._row_tag(0))) == 0, \
        '高亮跑到 items[0] 上去了（view/items 下标又混用了）'

    # 移到过滤结果的第 1 行 → 高亮跟着走，前一行要撤掉
    y1 = lst.y + lst.HEADER_H + 1 * lst.ROW_H + lst.ROW_H // 2
    app.sf.canvas.event_generate('<Motion>', x=lst.x + 200, y=y1, when='now')
    app.root.update()
    assert lst.hover_row == 7, '悬停第 1 行应换成 items[7]，实际 %s' % lst.hover_row
    assert len(app.sf.canvas.find_withtag(lst._row_tag(3))) == base3, \
        '换行之后上一行的高亮要撤掉'


# ── 回归：标签弹窗必须真的能交互 ──
#
# 事故：弹窗创建到一半抛异常（`T.rgb2hex(theme['text'])` —— 主题里的颜色
# 有的是元组、有的本来就是 '#rrggbb' 字符串），而 Button 的 command 是在
# Surface.dispatch_input 里被调用的，那里 `except Exception: pass` 把异常吞了。
# 用户看到的就是"跳出来一个空框、点不动"，没有任何报错线索。
# 现在：rgb2hex 兼容字符串 + 异常会写 .ui_errors.log，并且有下面这组断言。

def _tag_dialog_widgets(win):
    """把一个 Toplevel 里的所有控件按类名收集起来。"""
    out = {'Button': [], 'Entry': [], 'Label': []}
    stack = [win]
    while stack:
        cur = stack.pop()
        for c in cur.winfo_children():
            cls = c.winfo_class()
            if cls in out:
                out[cls].append(c)
            stack.append(c)
    return out


def test_tag_dialog_is_interactive(tagged):
    import tkinter as tk
    a = _fresh_sessions(tagged)
    a._sel_all(False)
    a.list.items[0]['sel'] = True
    a.list.items[1]['sel'] = True
    a._selected = {a.list.items[0]['wxid'], a.list.items[1]['wxid']}
    a.tag_store.assign(['wxid_7'], '旧标签')

    a.open_tag_dialog()
    a.root.update()
    wins = [w for w in a.root.winfo_children() if isinstance(w, tk.Toplevel)]
    assert len(wins) == 1, '标签弹窗没建出来'
    win = wins[0]
    try:
        w = _tag_dialog_widgets(win)
        # 必须真的有输入框（用户要输入标签名）
        assert len(w['Entry']) == 1, '弹窗里没有输入标签名的输入框'
        labels = [str(c.cget('text')) for c in w['Button']]
        assert any('新建并贴上' in t for t in labels), labels
        assert any('贴到勾选的会话' in t for t in labels), labels
        assert any('只勾选这些会话' in t for t in labels), labels
        assert any('删除' in t for t in labels), labels
        assert any('清除' in t for t in labels), labels
        # 已有标签要显示出来
        texts = [str(c.cget('text')) for c in w['Label']]
        assert any('旧标签' in t for t in texts), texts

        # 真的点一下「新建并贴上」
        w['Entry'][0].insert(0, '新标签')
        btn = [c for c in w['Button'] if '新建并贴上' in str(c.cget('text'))][0]
        btn.invoke()
        a.root.update()
        assert a.tag_store.tags_of(a.list.items[0]['wxid']) == ['新标签']
        assert a.tag_store.tags_of(a.list.items[1]['wxid']) == ['新标签']
    finally:
        try:
            win.destroy()
        except Exception:
            pass
        a.root.update()


def test_rgb2hex_accepts_strings_and_tuples():
    """主题颜色两种形态都有，rgb2hex 必须都能吃（否则弹窗建到一半就崩）。"""
    import ui_theme as T
    assert T.rgb2hex((18, 21, 32)) == '#121520'
    assert T.rgb2hex('#1e2438') == '#1e2438'
    assert T.rgb2hex('1e2438') == '#1e2438'
    for name, th in T.THEMES.items():
        for key in ('bg_top', 'surface', 'text', 'text_dim', 'accent', 'surface2',
                    'border', 'ok', 'warn', 'err'):
            if key in th:
                assert T.rgb2hex(th[key]).startswith('#'), f'{name}.{key} 不是颜色'


def test_ui_error_hook_reports_instead_of_swallowing(app):
    seen = []
    old = app.sf.on_error
    app.sf.on_error = seen.append

    class Boom:
        def on_input(self, e):
            raise RuntimeError('boom')

    app.sf.register_input(Boom())
    try:
        app.sf.dispatch_input(_mk('motion', 5, 5))
    finally:
        app.sf._input_owners = [o for o in app.sf._input_owners
                                if not isinstance(o, Boom)]
        app.sf.on_error = old
    assert seen and isinstance(seen[0], RuntimeError), seen
