"""Provider contracts tested using synthetic subprocess and network replies."""
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import workspace_providers as providers


@pytest.mark.parametrize('kind', ['trae', 'qodercn'])
def test_cli_verify_uses_stdin_and_isolated_session(tmp_path, monkeypatch, kind):
    binary = tmp_path / {'trae': 'traecli.exe', 'qodercn': 'qodercn.exe'}[kind]
    binary.touch()
    captured = {}
    reply = json.dumps({'content': '', 'tool_calls': [{'name': 'verify_connection', 'arguments': {}}]})
    usage = {'input_tokens': 120, 'output_tokens': 12, 'cached_input_tokens': 30}

    def run(command, *, input, cwd, **kwargs):
        captured['command'] = command
        captured['directory'] = Path(cwd)
        assert Path(cwd).is_dir() and Path(cwd) != tmp_path
        assert 'verify_connection' in input.decode('utf-8')
        assert all('verify_connection' not in arg for arg in command)
        assert command[0] == str(binary.resolve())
        if kind == 'trae':
            assert command[-1] == '-'
            assert '--ephemeral' in command and '--ignore-user-config' in command
            assert command[command.index('--sandbox') + 1] == 'read-only'
            Path(command[command.index('--output-last-message') + 1]).write_text(reply, encoding='utf-8')
        else:
            assert '--no-session-persistence' in command and '--strict-mcp-config' in command
            assert command[command.index('--tools') + 1] == ''
        output = {'type': 'result', 'result': reply, 'usage': usage}
        return SimpleNamespace(stdout=json.dumps(output).encode('utf-8'), returncode=0)

    monkeypatch.setattr(providers.subprocess, 'run', run)
    assert providers.external_ready(kind, str(binary))
    client = providers.make_external_provider(kind, executable=str(binary))
    assert not client.supports_images
    result = client.test()
    assert result['ok']
    assert result['usage'] == {'prompt_tokens': 120, 'completion_tokens': 12,
                               'prompt_cache_hit_tokens': 30, 'prompt_cache_miss_tokens': 90}
    assert not captured['directory'].exists()


def test_cli_rejects_unknown_tool_and_does_not_use_model_written_usage(tmp_path, monkeypatch):
    client = providers.make_external_provider('qodercn')
    def hostile_reply(prompt, model):
        return '{"content":"", "tool_calls":[{"name":"read_file","arguments":{}}]}', {}, 'stop'
    monkeypatch.setattr(client, '_request', hostile_reply)
    with pytest.raises(RuntimeError, match='未声明'):
        client.test()

    def made_up_usage(prompt, model):
        return '{"content":"{}","tool_calls":[],"usage":{"inputTokens":100}}', {}, 'stop'
    monkeypatch.setattr(client, '_request', made_up_usage)
    result, usage, finish = client.complete([{'role': 'user', 'content': '测试'}], [])
    assert result['content'] == '{}'
    assert usage == {} and finish == 'stop'


def test_workbuddy_routes_access_and_session_tokens_separately(tmp_path, monkeypatch):
    access_token, session_token = 'oauth_access', 'acp_session'
    task_id = '77'
    url = 'https://acp.workbuddy.cn/sessions/' + task_id
    client = providers.make_external_provider('workbuddy', access_token=access_token)
    stream = BytesIO(('\n\n'.join('data: ' + json.dumps(evt) for evt in (
        {'id': 1, 'result': {'protocolVersion': 1}},
        {'id': 2, 'result': {}},
        {'id': 99, 'method': 'session/request_permission', 'params': {}},
        {'method': 'session/update', 'params': {'sessionId': task_id, 'update': {
            'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text':
                '{"content":"","tool_calls":[{"name":"verify_connection","arguments":{}}]}'}}}},
        {'id': 3, 'result': {'stopReason': 'end_turn', 'usage': {'inputTokens': 65, 'outputTokens': 9}}},
    )) + '\n\n').encode())
    stream.headers = {'Acp-Connection-Id': 'conn-id'}
    sent = []

    def open_mock(target, token, payload=None, *, headers=None):
        sent.append((target, token, payload, headers))
        if target == providers._WORKBUDDY_TASKS:
            return BytesIO(json.dumps({'task_id': task_id, 'link': url, 'token': session_token}).encode())
        assert target == url and token == session_token
        if payload is None:
            assert headers == {'Accept': 'text/event-stream'}
            return stream
        assert headers == {'Acp-Connection-Id': 'conn-id'}
        return BytesIO(b'')

    monkeypatch.setattr(client, '_open', open_mock)
    result = client.test()
    assert result['ok'] and result['usage'] == {'prompt_tokens': 65, 'completion_tokens': 9}
    assert sent[0][0:2] == (providers._WORKBUDDY_TASKS, access_token)
    assert sent[2][2]['params']['clientCapabilities']['fs']['readTextFile'] is False
    assert sent[3][2]['params']['mcpServers'] == []
    assert sent[-1][2]['result'] == {'outcome': {'outcome': 'cancelled'}}


@pytest.mark.parametrize('url', (
    'http://acp.workbuddy.cn/acp', 'https://acp.workbuddy.cn.fake.example/acp',
    'https://user@acp.workbuddy.cn/acp', 'https://acp.workbuddy.cn:3333/acp',
))
def test_workbuddy_rejects_unofficial_session_host(url):
    with pytest.raises(RuntimeError, match='无法验证'):
        providers._official_acp_url(url)
