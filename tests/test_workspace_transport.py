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
