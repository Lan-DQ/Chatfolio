from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO
import json
from threading import Event, Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from workspace_ai import ChatProvider, ProviderReplyError, ProviderUnavailable
from workspace_ofm import OFMProvider


class Opener:
    def __init__(self, reply):
        self.reply = reply
        self.timeout = None

    def open(self, request, *, timeout):
        self.timeout = timeout
        if isinstance(self.reply, Exception):
            raise self.reply
        return BytesIO(self.reply)


@contextmanager
def completion_server(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            respond(self, payload)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/v1'
        finally:
            server.shutdown()
            thread.join(timeout=2)


def _event(handler, *, delta=None, final=None, usage=None):
    payload = {'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': final}]}
    if usage:
        payload = {'choices': [], 'usage': usage}
    handler.wfile.write(b'data: ' + json.dumps(payload, ensure_ascii=False).encode() + b'\r\n\r\n')
    handler.wfile.flush()


def _open_stream(handler):
    handler.send_response(200)
    handler.send_header('Content-Type', 'text/event-stream; charset=utf-8')
    handler.end_headers()


def test_assistant_stream_reports_thinking_and_output_before_finish_on_ofm():
    thinking, first_text = Event(), Event()
    events, requests = [], []

    def respond(handler, payload):
        requests.append(payload)
        _open_stream(handler)
        handler.wfile.write(b': heartbeat\r\n\r\n')
        _event(handler, delta={'reasoning': 'never expose this'})
        if not thinking.wait(2):
            return
        _event(handler, delta={'content': '查到'})
        if not first_text.wait(2):
            return
        _event(handler, delta={'content': '了。', 'tool_calls': [
            {'index': 0, 'id': 'call_1', 'function': {'name': 'show_control', 'arguments': '{"step":'}}]})
        _event(handler, delta={'tool_calls': [{'index': 0, 'function': {'arguments': '1}'}}]})
        _event(handler, usage={'prompt_tokens': 11, 'completion_tokens': 4})
        _event(handler, final='tool_calls')
        handler.wfile.write(b'data: [DONE]')  # Some gateways omit the terminal blank line.

    def received(kind, value):
        events.append((kind, value))
        if kind == 'thinking':
            thinking.set()
        if kind == 'output':
            first_text.set()

    with completion_server(respond) as url:
        provider = OFMProvider('buddy/example', base_url=url, key='key', channels={'buddy'})
        reply, usage, reason = provider.complete_stream([], [], on_event=received, cancelled=lambda: False)
    assert requests[0]['stream'] is True and requests[0]['stream_options'] == {'include_usage': True}
    assert events == [('thinking', ''), ('output', '查到'), ('output', '了。')]
    assert reply['content'] == '查到了。' and reason == 'tool_calls'
    assert reply['tool_calls'][0]['function'] == {'name': 'show_control', 'arguments': '{"step":1}'}
    assert usage == {'prompt_tokens': 11, 'completion_tokens': 4}


def test_assistant_stream_handles_untagged_finish_and_hidden_content_markup():
    def respond(handler, _):
        _open_stream(handler)
        for text in ('<th', 'ink>secret', '</thi', 'nk>最终', '答案'):
            _event(handler, delta={'content': text})
        _event(handler, final='stop')

    events = []
    with completion_server(respond) as url:
        provider = ChatProvider(url, 'example', 'key')
        reply, _, _ = provider.complete_stream([], [], on_event=lambda *event: events.append(event),
                                               cancelled=lambda: False)
    assert reply['content'] == '最终答案'
    assert events == [('thinking', ''), ('output', '最终'), ('output', '答案')]


def test_assistant_stream_preserves_usage_on_in_band_ofm_failure():
    def respond(handler, _):
        _open_stream(handler)
        _event(handler, usage={'prompt_tokens': 10})
        body = b'{"error":{"message":"all accounts rate limited detail secret"}}'
        handler.wfile.write(b'data: ' + body + b'\n\n')

    with completion_server(respond) as url:
        provider = OFMProvider('buddy/example', base_url=url, key='key', channels={'buddy'})
        with pytest.raises(ProviderUnavailable) as failure:
            provider.complete_stream([], [], on_event=lambda *_: None, cancelled=lambda: False)
    assert failure.value.code == 429 and failure.value.scope == 'supplier'
    assert failure.value.usage == {'prompt_tokens': 10}
    assert 'secret' not in str(failure.value)


def test_assistant_stream_retries_only_an_explicit_stream_compatibility_rejection():
    requests, events = [], []

    def respond(handler, payload):
        requests.append(payload)
        if payload.get('stream'):
            handler.send_response(400)
            body = b'{"error":{"message":"stream_options is not supported"}}'
        else:
            handler.send_response(200)
            body = '{"choices":[{"message":{"content":"普通回复"}}],"usage":{"completion_tokens":4}}'.encode()
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    with completion_server(respond) as url:
        provider = ChatProvider(url, 'example', 'key')
        reply, usage, _ = provider.complete_stream([], [], on_event=lambda *event: events.append(event),
                                                   cancelled=lambda: False)
    assert len(requests) == 2 and requests[0]['stream'] and 'stream' not in requests[1]
    assert [kind for kind, _ in events] == ['status']
    assert reply['content'] == '普通回复' and usage == {'completion_tokens': 4}


def test_assistant_stop_interrupts_a_connected_stream_waiting_for_data():
    stopped, open_response, release_server = Event(), Event(), Event()
    response = []

    def respond(handler, _):
        _open_stream(handler)
        _event(handler, delta={'role': 'assistant'})
        open_response.set()
        release_server.wait(4)

    with completion_server(respond) as url:
        provider = ChatProvider(url, 'example', 'key')

        def request():
            try:
                provider.complete_stream([], [], on_event=lambda *_: None, cancelled=stopped.is_set)
            except (ProviderReplyError, ProviderUnavailable) as error:
                response.append(error)

        thread = Thread(target=request, daemon=True)
        thread.start()
        assert open_response.wait(2)
        try:
            stopped.set()
            thread.join(1)
            assert not thread.is_alive()
        finally:
            release_server.set()
    assert len(response) == 1 and '已取消' in str(response[0])


@pytest.mark.parametrize('status,payload,code,scope', [
    (401, 'secret', 401, ''),
    (429, 'secret', 429, ''),
    (429, {'code': 'platform_rate_limit', 'message': 'secret'}, 429, 'supplier'),
    (402, {'message': 'all enabled accounts credits exhausted secret'}, 402, 'supplier'),
    (429, {'code': 'insufficient_quota', 'message': 'secret'}, 402, ''),
    (502, {'message': 'upstream code 14003 model busy secret'}, 429, 'model'),
    (503, {'message': 'all accounts rate limited secret'}, 429, 'supplier'),
    (503, {'message': 'upstream temporarily unavailable secret'}, 503, ''),
])
def test_explicit_errors_are_sanitized_and_keep_retry_after(status, payload, code, scope):
    provider = OFMProvider('buddy/test', base_url='http://127.0.0.1:3000/v1', key='key', channels={'buddy'})
    error = HTTPError('http://127.0.0.1/', status, 'secret', {'Retry-After': ' 42 '},
                      BytesIO(json.dumps({'error': payload}).encode()))
    provider.opener = Opener(error)
    with pytest.raises(ProviderUnavailable) as failure:
        provider.complete([], [])
    assert (failure.value.code, failure.value.scope, failure.value.retry_after) == (code, scope, 42)
    assert 'secret' not in str(failure.value) and str(status) in str(failure.value)
    assert provider.opener.timeout == 75


def test_http_date_retries_and_timeout_classification():
    later = datetime.now(timezone.utc) + timedelta(seconds=60)
    assert 58 <= ChatProvider._retry_seconds({'Retry-After': format_datetime(later, usegmt=True)}) <= 60
    assert ChatProvider._retry_seconds({'Retry-After': 'invalid'}) == 0
    provider = ChatProvider('https://example.test', 'example', 'key')
    provider.opener = Opener(URLError(TimeoutError('private connection data')))
    with pytest.raises(ProviderUnavailable) as failure:
        provider.complete([], [])
    assert failure.value.code == 408
    assert 'private' not in str(failure.value)
    provider.opener = Opener(URLError(ConnectionResetError('private connection data')))
    with pytest.raises(ProviderUnavailable) as failure:
        provider.complete([], [])
    assert failure.value.code is None


def test_invalid_reply_and_usage_shape_are_normalized():
    provider = ChatProvider('https://example.test', 'example', 'key')
    provider.opener = Opener(b'not JSON; private body')
    with pytest.raises(ProviderReplyError) as failure:
        provider.complete([], [])
    assert 'private' not in str(failure.value)
    provider.opener = Opener(b'{"choices":[{"message":{"role":"assistant"}}],"usage":"bad shape"}')
    assert provider.complete([], [])[1] == {}


def test_trickling_non_streaming_body_obeys_overall_deadline():
    done = Event()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header('Content-Length', '99')
            self.end_headers()
            for _ in range(99):
                if done.wait(.03):
                    return
                try:
                    self.wfile.write(b'x')
                except OSError:
                    return

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = ChatProvider(f'http://127.0.0.1:{server.server_port}', 'example', 'key')
            provider.request_timeout = .2
            started = monotonic()
            with pytest.raises(ProviderUnavailable) as failure:
                provider.complete([], [])
            assert failure.value.code == 408
            assert monotonic() - started < 1
        finally:
            done.set()
            server.shutdown()
            thread.join(timeout=2)


def test_trickling_response_headers_obey_deadline():
    stopped = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: ')
            for _ in range(60):
                if stopped.wait(.03):
                    return
                try:
                    self.wfile.write(b'x')
                except OSError:
                    return

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = ChatProvider(f'http://127.0.0.1:{server.server_port}', 'example', 'key')
            provider.request_timeout = .2
            started = monotonic()
            with pytest.raises(ProviderUnavailable) as failure:
                provider.complete([], [])
            assert failure.value.code == 408
            assert monotonic() - started < .8
        finally:
            stopped.set()
            server.shutdown()
            thread.join(timeout=2)

@pytest.mark.parametrize('chunked', [False, True])
def test_real_loopback_gateway_probe_reads_complete_response_and_calls_model(chunked):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def write_response(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Connection', 'close')
            if chunked:
                self.send_header('Transfer-Encoding', 'chunked')
                body = b'%x\r\n%s\r\n0\r\n\r\n' % (len(body), body)
            else:
                self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(self.path)
            self.write_response({'data': [{'id': 'buddy/test'}]})

        def do_POST(self):
            calls.append(self.path)
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert payload['model'] == 'buddy/test' and payload['max_tokens'] == 256
            assert payload['tools'][0]['function']['name'] == 'verify_connection'
            self.write_response({'choices': [{'message': {'role': 'assistant', 'tool_calls': [
                {'id': 'check', 'type': 'function', 'function': {'name': 'verify_connection', 'arguments': '{}'}}
            ]}}], 'usage': {'completion_tokens': 5}})

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = OFMProvider('buddy/test', base_url=f'http://127.0.0.1:{server.server_port}/v1',
                                   key='test', channels={'buddy'})
            provider.check_catalog()
            assert calls == ['/v1/models']
            assert provider.test()['usage'] == {'completion_tokens': 5}
            assert calls == ['/v1/models', '/v1/models', '/v1/chat/completions']
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize('headers,error,delay,scope', [
    ({'Retry-After': '20'}, {'retryAfter': 90}, 20, ''),
    ({}, {'retryAfterMs': 45001}, 46, ''),
    ({}, {'resetAtMs': 1796020380000}, 180, ''),
    ({'X-RateLimit-Reset': '1796020380'}, {}, 180, ''),
    ({}, {'message': '模型的可用账号均在限流中，最近一个将于 2026-11-30T06:33:00Z 解禁'}, 180, 'model'),
    ({}, {'message': '预计 2 分钟后重试'}, 120, ''),
    ({}, {'message': '上一次请求时间 2026-11-30T06:33:00Z'}, 0, ''),
])
def test_provider_error_uses_explicit_recovery_time(monkeypatch, headers, error, delay, scope):
    # 2026-11-30 06:30 UTC
    monkeypatch.setattr('workspace_ai.time', lambda: 1796020200)
    provider = ChatProvider('https://example.test', 'example', 'key')
    provider.opener = Opener(HTTPError('', 429, '', headers, BytesIO(json.dumps({'error': error}).encode())))
    with pytest.raises(ProviderUnavailable) as failure:
        provider.complete([], [])
    assert (failure.value.retry_after, failure.value.scope) == (delay, scope)
