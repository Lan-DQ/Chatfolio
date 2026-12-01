from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from tests.test_workspace_assistant_ui import settle
from workspace_service import WorkspaceService


def test_theme_help_advances_on_selection_and_apply(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    stored = []
    monkeypatch.setattr('gui.desktop.apply_theme', lambda theme, reduced, save: stored.append((theme, save)))
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel

        def send(text):
            panel.prompt.setText(text)
            panel.send_button.click()
            settle(app, lambda: not window.jobs and not panel._conversation.pending)

        send('主题怎么换')
        assert '下拉框' in panel.turns[-1]['answer']
        send('引导一下')
        dialog = window.stacks.currentWidget()
        assert dialog.theme_guide.ring.targets == (dialog.theme,)
        assert '第 1 / 2 步' in panel.guide_title.text()
        send('然后呢')
        assert window.stacks.currentWidget() is dialog and len(panel.turns) == 2
        dialog.theme.setCurrentIndex((dialog.theme.currentIndex() + 1) % dialog.theme.count())
        assert dialog.theme_guide.ring.targets == (dialog.apply_button,)
        assert '第 2 / 2 步' in panel.guide_title.text()
        send('然后呢')
        assert '第 2 / 2 步' in panel.status.text()
        assert not stored
        selection = dialog.theme.currentData()
        dialog.apply_button.click()
        assert stored == [(selection, True)]
        assert '已完成' in panel.guide_title.text()
        send('然后呢')
        assert '已完成' in panel.status.text() and len(panel.turns) == 2

        # A fresh guide can reuse settings that the user opened manually.
        dialog = window.show_appearance()
        send('带我换主题')
        assert window.stacks.currentWidget() is dialog and dialog.theme_guide
        dialog.reject()
        assert '未应用' in panel.guide_detail.text()
        send('然后呢')
        assert '未应用' in panel.status.text() and stored == [(selection, True)]
    finally:
        window.close()
        app.processEvents()
