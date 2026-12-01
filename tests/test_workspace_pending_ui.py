from types import SimpleNamespace
from time import monotonic

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from gui.desktop_calendar import CalendarPage
from gui.desktop import MainWindow


@pytest.fixture(scope='module')
def qt():
    return QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])


@pytest.fixture
def pending_page(qt):
    writes, notices = [], []

    def run(title, write, done, channel, failed=None):
        done(write())
        return True

    app = SimpleNamespace(service=SimpleNamespace(resolve_pending=lambda *args: writes.append(args)),
                          show_connection=lambda: None, account_id=lambda: 'fixture',
                          notice=lambda text, error=False: notices.append(text), run=run, jobs={})
    page = CalendarPage(app)
    page._show(1, False)
    return page, writes, notices


def test_pending_date_choices_show_exact_dates_and_accept_without_typing(pending_page):
    page, writes, notices = pending_page
    first = {'fields': {'date': '2032-05-08', 'time': '14:30'}, 'label': '第一场'}
    second = {'date': '2032-05-12', 'location': '报告厅', 'label': '第二场'}
    row = {'id': 'date-choice', 'title': '材料评审', 'question': '你确认参加哪一天？',
           'fields': {'kind': 'event'}, 'default_ready': False,
           'default_reason': '目前需核对日期，可编辑后加入。', 'candidates': [first, second]}
    page.pending_rows = [row]
    page._paint_pending([row])
    card = page.pending_cards[row['id']]
    labels = [widget.text() for widget in card.findChildren(QLabel)]
    controls = {widget.text(): widget for widget in card.findChildren(QPushButton)}
    assert '有可选方案' in labels and any('请选择日期' in item for item in labels)
    assert row['question'] not in labels and row['default_reason'] not in labels
    assert '回答问题' not in controls and '采用默认方案' not in controls
    assert any('2032-05-08 14:30' in text and '第一场' in text for text in controls)

    selection = next(widget for text, widget in controls.items() if '2032-05-12' in text)
    assert '报告厅' in selection.text()
    selection.click()
    assert writes == [(row['id'], 'accept', second)]
    assert notices == ['已保存日程'] and not page.pending_rows


def test_pending_profile_prerequisite_preserves_answer_action(pending_page):
    page, writes, _ = pending_page
    row = {'id': 'class-choice', 'title': '分班监考', 'default_ready': False,
           'profile_questions': [{'key': 'class:英语', 'question': '你属于哪个班？', 'answer': ''}],
           'fields': {'kind': 'event'}, 'candidates': [{'date': '2032-05-08', 'label': '上午'}]}
    page._paint_pending([row])
    card = page.pending_cards[row['id']]
    labels = [widget.text() for widget in card.findChildren(QLabel)]
    controls = [widget.text() for widget in card.findChildren(QPushButton)]
    assert '待补充画像' in labels and '你属于哪个班？' in labels
    assert '回答并保存画像' in controls and not any('2032-05-08' in item for item in controls)
    assert not writes


def test_pending_identity_question_keeps_answer_action_alongside_date_choices(pending_page):
    page, _, _ = pending_page
    row = {'id': 'exam', 'title': '口语考试', 'default_ready': False,
           'question': '请提供名单上的姓名或学号，以便核对日期。',
           'fields': {'kind': 'event'}, 'candidates': [{'date': '2032-05-08'}]}
    page._paint_pending([row])
    card = page.pending_cards[row['id']]
    controls = [widget.text() for widget in card.findChildren(QPushButton)]
    assert '回答问题' in controls and '2032-05-08' in controls

    row['answer'] = '机密序号123'
    page._paint_pending([row])
    card = page.pending_cards[row['id']]
    labels = [widget.text() for widget in card.findChildren(QLabel)]
    controls = [widget.text() for widget in card.findChildren(QPushButton)]
    assert '已保存答复' in labels and not any(row['answer'] in item for item in labels)
    assert '修改答复' in controls and '2032-05-08' in controls


def test_pending_answer_review_changes_footer_from_queue_to_actual_model_and_terminal_notice(pending_page):
    page, _, notices = pending_page
    app = page.app
    state = {'phase': 'idle', 'lanes': []}
    app.service.analysis_activity = lambda: state
    app.service.review_pending = lambda *_: {'scheduled': False}
    app.analysis_indicator = QPushButton()
    app.analysis_dialog = None
    app.data_page = SimpleNamespace(set_analysis_lanes=lambda snapshot: None)
    page.reload = lambda: None

    def run(title, fn, callback, channel, error):
        app.jobs[channel] = fn, callback
        return True

    app.run = run
    page._review_pending({'id': 'exam'}, answer_saved=True)
    channel, = app.jobs
    assert notices[-1] == '答复已保存，事项已排队复核。'
    MainWindow._update_analysis_activity(app)
    assert app.analysis_indicator.text() == 'AI · 待定复核排队中'

    state['followups'] = [{'phase': 'reviewing', 'title': '口语考试', 'provider': 'custom',
                           'model': 'custom-model', 'inflight': monotonic(), 'stage': 'analysis'}]
    MainWindow._update_analysis_activity(app)
    text = app.analysis_indicator.text()
    assert '待定复核' in text and 'custom-model' in text and '等待分析响应' in text

    work, done = app.jobs.pop(channel)
    state['followups'] = []
    done(work())
    MainWindow._update_analysis_activity(app)
    assert app.analysis_indicator.text() == 'AI · 空闲'
    assert notices[-1] == '复核完成，仍需确认安排。'
