"""Render assistant replies in the native transcript without enabling raw model markup."""
from time import monotonic

from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_answer_emphasis_is_rendered_and_user_text_and_model_html_stay_literal(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    reply = ('1. **从插件市场安装**\n'
             '2. **从本地文件安装**，选择 `plugin.zip`。\n'
             '<b>原样文字</b> [网页](https://example.test) 和单独的 *。')

    class Engine:
        def __init__(self, _service):
            pass

        def ask(self, _prompt, **kwargs):
            kwargs['on_stream']('output', reply[:15])
            kwargs['on_stream']('output', reply[15:])
            return {'answer': reply}

    monkeypatch.setattr('gui.desktop_assistant.AssistantEngine', Engine)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('**用户输入照原样显示**')
        panel.send_button.click()
        deadline = monotonic() + 5
        while (not panel.turns or 'answer' not in panel.turns[-1]) and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)

        def check_message():
            text = panel.transcript.toPlainText()
            assert '**用户输入照原样显示**' in text
            assert '**从插件市场安装**' not in text and '**从本地文件安装**' not in text
            assert '`plugin.zip`' not in text and 'plugin.zip' in text
            doc = panel.transcript.document()
            assert doc.find('从插件市场安装').charFormat().fontWeight() >= QFont.Weight.Bold
            assert doc.find('从本地文件安装').charFormat().fontWeight() >= QFont.Weight.Bold
            assert '<b>原样文字</b>' in text
            assert '[网页](https://example.test)' in text
            assert not doc.find('网页').charFormat().isAnchor()

        check_message()
        panel._load_conversations()
        check_message()
    finally:
        window.close()
        app.processEvents()


def test_plugin_follow_up_opens_real_catalog_and_resumes_context(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _root: [])
    window = MainWindow(service, startup=False)

    def wait(predicate):
        deadline = monotonic() + 5
        while not predicate() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)
        assert predicate()

    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel

        def ask(prompt):
            length = len(panel.turns)
            panel.prompt.setText(prompt)
            panel.send_button.click()
            wait(lambda: len(panel.turns) == length + 1 and 'answer' in panel.turns[-1])

        ask('怎么下载安装插件')
        ask('引导一下')
        catalog = window.stacks.currentWidget()
        assert catalog.windowTitle() == '插件中心'
        assert panel.guide_card.isVisible()
        assert '安装方式' in panel.guide_title.text()
        assert '发现插件' in panel.guide_detail.text() and '从文件安装' in panel.guide_detail.text()
        assert not catalog.library.entries()

        catalog.tabs[0].click()
        wait(lambda: catalog.search in catalog.install_guide.ring.targets and not window.jobs)
        assert panel.guide_card.isVisible()
        assert '搜索' in panel.guide_title.text()
        panel.new_conversation.click()
        assert not panel.guide_card.isVisible()
        assert not catalog.install_guide.ring.targets
        assert window.stacks.currentWidget() is catalog
        window.show_page(2)
        ask('引导一下')
        assert window.stacks.currentWidget() is window.calendar
        assert '哪个功能' in panel.turns[-1]['answer']

        ask('只告诉我怎么从 ZIP 安装插件，不要打开页面')
        assert window.stacks.currentWidget() is window.calendar
        assert '从文件安装' in panel.turns[-1]['answer']
        ask('带我从本地 ZIP 安装插件')
        catalog = window.stacks.currentWidget()
        assert catalog.windowTitle() == '插件中心'
        assert catalog.import_button in catalog.install_guide.ring.targets
        assert not catalog.library.entries()
        wait(lambda: not window.jobs)
    finally:
        window.close()
        app.processEvents()
