"""Replay the profile screenshot and inspect the payload of a subsequent conversation."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from time import monotonic, time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


MARKER = '密林渡口849'
RECALL = '我们刚开始给这次散步取了什么名字？'
SUGGESTION = '把散步的名字和要带的东西整理成一行'


@pytest.fixture
def replay(tmp_path):
    app = QApplication.instance() or QApplication([])
    account = 'isolated-profile-owner'
    sent_at = int(time()) - 25
    calls, scans = [], []

    class Chat:
        source_dir = ''

        def get_sessions(self):
            return [{'username': 'study@chatroom', 'nickname': '学习小组', 'last_timestamp': sent_at}]

        def get_display_names(self, names):
            return {name: name for name in names}

        def get_messages(self, wxid, limit):
            return []

        def get_message_range(self, wxid, start, end):
            scans.append(wxid)
            if start <= sent_at < end:
                yield [{'local_id': n, 'server_id': str(n), 'create_time': sent_at, 'local_type': 1,
                        'message_content': text, 'sender_username': sender, 'shard_name': 'message_0.db'}
                       for n, (sender, text) in enumerate(((account, '我是研二。'), ('peer', '我是大一。')), 1)]

        def stop(self):
            pass

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            messages = body['messages']
            calls.append(messages)
            verify = any(t['function']['name'] == 'verify_connection' for t in body.get('tools', []))
            if verify:
                message = {'content': '', 'tool_calls': [{'id': 'probe', 'type': 'function',
                           'function': {'name': 'verify_connection', 'arguments': '{}'}}]}
            else:
                answer = '记下了。'
                if '具体例子' in messages[-1]['content'] and '画像' in str(messages):
                    answer = '比如你自己说“我现在是大三”，就能核对年级。'
                if RECALL in messages[-1]['content']:
                    answer = MARKER if MARKER in str(messages[:-1]) else '没有找到名字。'
                    if answer == MARKER:
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.end_headers()
                        for fragment in (answer, '\n<nex', 't_question>' + SUGGESTION, '</next_question>'):
                            packet = {'choices': [{'index': 0, 'delta': {'content': fragment}}]}
                            self.wfile.write(b'data: ' + json.dumps(packet).encode() + b'\n\n')
                        self.wfile.write(b'data: [DONE]\n\n')
                        return
                message = {'content': answer}
            data = json.dumps({'choices': [{'message': message, 'finish_reason': 'tool_calls' if verify else 'stop'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        service = WorkspaceService(tmp_path)
        service._account = account
        service._client = Chat()
        window = None
        try:
            url = f'http://127.0.0.1:{server.server_port}/v1'
            service.save_api(url, 'context-fixture', 'fixture-api-key', provider='custom')
            assert service.test_api(url, 'context-fixture', provider='custom')['ok']
            window = MainWindow(service, startup=False)
            window.connection = {'connected': True, 'account_id': account}
            window.show()
            window.open_assistant()
            panel = window.assistant_panel

            def ask(question):
                count = len(panel.turns)
                panel.prompt.setText(question)
                QTest.keyClick(panel.prompt, Qt.Key_Return)
                deadline = monotonic() + 6
                while monotonic() < deadline:
                    app.processEvents()
                    if (len(panel.turns) == count + 1 and panel._conversation.pending is None
                            and panel.turns[-1].get('answer')):
                        break
                    QTest.qWait(8)
                assert len(panel.turns) == count + 1 and not panel._conversation.pending, question
                return panel.turns[-1]['answer']

            yield ask, panel, service, calls, scans
        finally:
            if window:
                window.close()
                app.processEvents()
            else:
                service.close()
            server.shutdown()
            thread.join(timeout=2)


def test_screenshot_profile_followup_from_main_window(replay):
    ask, panel, service, calls, scans = replay
    ask('帮我补充一下个人画像')
    assert not scans
    assert '大三' in ask('能举个具体例子吗？')
    assert not scans
    ask('那你查群消息吧')
    assert scans and service.profile()['education'] == '研二'
    completed_scans = list(scans)
    ask('查完帮我补充好个人画像啊')
    assert scans == completed_scans and service.profile()['education'] == '研二'
    assert '能举个具体例子吗' not in panel.prompt.placeholderText()
    assert '我是大一' not in str(calls)


def test_three_turn_recall_reaches_http_and_new_chat_starts_clean(replay):
    ask, panel, _, calls, _ = replay
    ask('我把这次散步叫作' + MARKER)
    ask('当天天气是晴天。')
    ask('我们打算带一瓶水。')
    assert MARKER in ask(RECALL)
    assert '模型已响应' in panel.transcript.toPlainText()
    assert '<next_question>' not in panel.transcript.toPlainText()
    assert SUGGESTION not in panel.transcript.toPlainText()
    assert SUGGESTION in panel.prompt.placeholderText()
    sent = len(calls)
    QTest.keyClick(panel.prompt, Qt.Key_Tab)
    assert panel.prompt.text() == SUGGESTION and len(calls) == sent
    assert any(MARKER in row['content'] for row in calls[-1][:-1])
    assert all('个人画像' not in row['content'] for row in calls[-1] if row['role'] != 'system')

    panel.new_conversation.click()
    assert MARKER not in ask(RECALL)
    assert all(MARKER not in row['content'] for row in calls[-1])
