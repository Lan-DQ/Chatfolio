"""Exercise the native assistant through the application's real AI transport."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_model_callout_reaches_the_main_window_through_http(tmp_path):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    requests = []
    credential = 'synthetic-http-test-key'

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, self.headers.get('Authorization'), payload))
            functions = [tool['function']['name'] for tool in payload.get('tools', ())]
            if 'verify_connection' in functions:
                name, arguments, content = 'verify_connection', {}, ''
            else:
                name, arguments, content = 'show_control', {
                    'operation': 'callout', 'target': 'api.test', 'message': '从这里验证当前模型'
                }, '可以先测试连接。'
            message = {'role': 'assistant', 'content': content, 'tool_calls': [
                {'id': 'test-tool', 'type': 'function',
                 'function': {'name': name, 'arguments': json.dumps(arguments)}}
            ]}
            output = json.dumps({'choices': [{'message': message, 'finish_reason': 'tool_calls'}],
                                 'usage': {'prompt_tokens': 90, 'completion_tokens': 24}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(output)))
            self.end_headers()
            self.wfile.write(output)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        service = WorkspaceService(tmp_path)
        window = None
        try:
            url = f'http://127.0.0.1:{server.server_port}/v1'
            service.save_api(url, 'test-guide-model', credential, provider='custom')
            assert not service.assistant_ready()
            assert service.test_api(url, 'test-guide-model', provider='custom')['ok']
            assert service.assistant_ready()
            window = MainWindow(service, startup=False)
            window.show()
            window.assistant_launcher.click()
            panel = window.assistant_panel
            panel.prompt.setText('我已经选好模型，下一步怎么确认可用？')
            panel.send_button.click()
            overlay = window.ui_guidance.overlay
            deadline = monotonic() + 5
            while not overlay.isVisible() and monotonic() < deadline:
                app.processEvents()
                QTest.qWait(10)
            app.processEvents()
            assert 'chat-assistant' not in window.jobs
            assert '测试连接' in panel.transcript.toPlainText()
            assert len(requests) == 2
            path, auth, payload = requests[-1]
            assert path == '/v1/chat/completions' and auth == f'Bearer {credential}'
            assert [item['function']['name'] for item in payload['tools']] == ['show_control']
            assert payload['max_tokens'] <= 750
            assert credential not in json.dumps(payload)
            assert window.stacks.currentWidget().windowTitle() == 'AI 与接口'
            assert overlay.target is window.stacks.currentWidget().check
            assert overlay.bubble.isVisible()
            assert overlay.caption.text() == '从这里验证当前模型'
            assert '已标出「测试连接」' in panel.transcript.toPlainText()
        finally:
            if window is not None:
                window.close()
                app.processEvents()
            else:
                service.close()
            server.shutdown()
            thread.join(timeout=2)


def test_visible_stream_and_usage_before_wechat_connection(tmp_path):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    received = []
    allow_output = Event()
    allow_finish = Event()
    private_reasoning = 'provider-internal-reasoning-marker'

    def wait_for(predicate):
        deadline = monotonic() + 5
        while not predicate() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(15)
        assert predicate()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(payload)
            self.send_response(200)
            if not payload.get('stream'):
                body = json.dumps({'choices': [{'message': {'content': '', 'tool_calls': [
                    {'id': 'verify', 'type': 'function',
                     'function': {'name': 'verify_connection', 'arguments': '{}'}}
                ]}, 'finish_reason': 'tool_calls'}]}).encode()
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.emit({'choices': [{'index': 0, 'delta': {'reasoning_content': private_reasoning}}]})
            if not allow_output.wait(8):
                return
            self.emit({'choices': [{'index': 0, 'delta': {'content': '这是第一段。'}}]})
            if not allow_finish.wait(8):
                return
            self.emit({'choices': [{'index': 0, 'delta': {'content': '这是最后一段。'}, 'finish_reason': 'stop'}]})
            self.emit({'choices': [], 'usage': {'prompt_tokens': 19, 'completion_tokens': 12}})
            self.wfile.write(b'data: [DONE]\n\n')
            self.wfile.flush()

        def emit(self, packet):
            self.wfile.write(b'data: ' + json.dumps(packet, ensure_ascii=False).encode() + b'\n\n')
            self.wfile.flush()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        service = WorkspaceService(tmp_path)
        window = None
        try:
            url = f'http://127.0.0.1:{server.server_port}/v1'
            service.save_api(url, 'stream-model', 'fixture-key', provider='custom')
            assert service.test_api(url, 'stream-model', provider='custom')['ok']
            window = MainWindow(service, startup=False)
            window.show()
            window.assistant_launcher.click()
            panel = window.assistant_panel
            panel.prompt.setText('给我讲个简短的笑话')
            panel.send_button.click()
            wait_for(lambda: '思考中' in panel.status.text())
            assert private_reasoning not in panel.transcript.toPlainText()
            allow_output.set()
            wait_for(lambda: '这是第一段。' in panel.transcript.toPlainText())
            assert '这是最后一段。' not in panel.transcript.toPlainText()
            assert 'chat-assistant' in window.jobs
            allow_finish.set()
            wait_for(lambda: '这是最后一段。' in panel.transcript.toPlainText() and not window.jobs)
            assert private_reasoning not in panel.transcript.toPlainText()
            assert len(received) == 2 and received[-1]['stream'] is True
            usage = service.usage.summary('')['by_stage']['assistant']
            assert usage['requests'] == 1 and usage['total_tokens'] == 31
        finally:
            allow_output.set()
            allow_finish.set()
            if window is not None:
                window.close()
                app.processEvents()
            else:
                service.close()
            server.shutdown()
            thread.join(timeout=2)
