import sys
from time import monotonic

import pytest
from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_plugin_protocol import MAX_LINE, LineBuffer, ProtocolError, decode, encode
from workspace_plugins import PluginLibrary
from workspace_service import WorkspaceService


MANIFEST = dict(schema=4, id='example.counter', name='统计', version='1.0.0', publisher='Lab',
                description='在右栏运行。', kind='workspace-tool', sha256='b' * 64, host_api=1,
                min_app_version='4.0.0', pages=['chats'], capabilities=['navigate'])


def test_panel_wire_rejects_oversize_or_non_declarative_operations():
    element = {'id': 'input', 'kind': 'input', 'label': 'Enter', 'value': 'initial'}
    panel = {'type': 'panel', 'controls': [element], 'actions': []}
    wire = encode(panel)
    reader = LineBuffer()
    assert reader.feed(wire[:10]) == []
    assert reader.feed(wire[10:])[0]['controls'] == [element]
    for malformed in ({**panel, 'controls': [element, element]},
                      {**panel, 'controls': [{**element, 'command': 'hello'}]},
                      {'type': 'request', 'id': 'read-private', 'method': 'chat-history', 'event': 1}):
        with pytest.raises(ProtocolError):
            decode(encode(malformed).strip())
    with pytest.raises(ProtocolError, match='太大'):
        reader.feed(b'a' * (MAX_LINE + 1))


def settle(app, predicate):
    deadline = monotonic() + 6
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


def test_process_tool_launches_only_after_opt_in_and_uses_a_single_user_gesture(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    library = PluginLibrary(tmp_path)
    library.install(MANIFEST)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    script = tmp_path / 'plugin.py'
    script.write_text('''
import json, sys
emit = lambda value: print(json.dumps(value), flush=True)
for line in sys.stdin:
    command = json.loads(line)
    if command['type'] == 'hello':
        emit({'type':'panel','controls':[{'id':'query','kind':'input','label':'Query'},
                {'id':'result','kind':'text','label':'Result'}],
              'actions':[{'id':'go','label':'Go'}]})
        emit({'type':'request','id':'unprompted','method':'navigate','page':'data','event':1})
    if command['type'] == 'action':
        emit({'type':'set','values':{'result':command['values']['query']}})
        request = {'type':'request','id':'first','method':'navigate','page':'calendar','event':command['event']}
        emit(request)
        emit({**request, 'id':'replay', 'page':'data'})
    if command['type'] == 'shutdown':
        break
''', encoding='utf-8')
    try:
        window.show()
        host = window.plugin_host
        assert host.open(MANIFEST['id'])
        panel = host.views.currentWidget()
        assert panel.process.state() == QProcess.ProcessState.NotRunning
        spawn = panel._spawn
        monkeypatch.setattr(panel, '_spawn', lambda executable: spawn(executable, [str(script)]))
        monkeypatch.setattr('gui.desktop_process_plugin.check_program', lambda *_: tmp_path / sys.executable)
        panel.start_button.click()
        settle(app, lambda: 'query' in panel.controls)
        assert window.stacks.currentWidget() is window.chats

        panel.controls['query'][1].setText('<b>hello</b>')
        panel.action_buttons[0].click()
        settle(app, lambda: window.stacks.currentWidget() is window.calendar)
        assert panel.controls['result'][1].text() == '<b>hello</b>'
        assert host.views.currentWidget() is panel

        library.set_enabled(MANIFEST['id'], False)
        host.reload()
        assert panel.process.state() == QProcess.ProcessState.NotRunning
        assert not host.open(MANIFEST['id'])
    finally:
        window.close()
        app.processEvents()
