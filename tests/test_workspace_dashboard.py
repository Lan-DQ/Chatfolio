from datetime import datetime, timedelta
from types import SimpleNamespace

from workspace_dashboard import CHINA, build_dashboard, dashboard_wallets
from workspace_ofm_standalone import display_model
from workspace_usage import UsageLedger


def test_model_names_keep_original_route_identifiers():
    assert display_model('qodercn/gfmodel') == 'GLM-5.3-Flash'
    assert display_model('qodercn/gfmodel', {'qodercn/gfmodel': 'GLM Flash 新版'}) == 'GLM Flash 新版'
    assert display_model('qodercn/future-model') == 'future-model'
    assert display_model('team/custom-model') == 'team/custom-model'


def test_unified_dashboard_deduplicates_tokens_and_preserves_partial_sources(tmp_path, monkeypatch):
    today = datetime(2026, 11, 30, 0, 1, tzinfo=CHINA)
    yesterday = today - timedelta(days=1)
    clock = [yesterday.timestamp()]
    monkeypatch.setattr('workspace_usage.time', lambda: clock[0])
    monkeypatch.setattr('workspace_dashboard.time', lambda: clock[0])
    usage = UsageLedger(tmp_path / 'usage.sqlite3')
    model = 'qodercn/gfmodel'
    day = today.date().isoformat()
    prior = yesterday.date().isoformat()
    usage.record('owner', 'r1', 'ofm_standalone', model, 'analysis', False, {'prompt_tokens': 50}, None)
    usage.record('owner', 'r1', 'deepseek:x', 'd1', 'analysis', False, {'prompt_tokens': 3}, (0.2, 0.3))
    clock[0] = today.timestamp()
    usage.record('owner', 'r2', 'ofm_standalone', model, 'analysis', False, {'prompt_tokens': 999}, None)
    usage.record('owner', 'r2', 'custom:x', 'team/custom', 'analysis', False, {'prompt_tokens': 25}, None)
    usage.record('other', 'r3', 'deepseek:y', 'd2', 'analysis', False, {'prompt_tokens': 789}, None)
    usage.timing('owner', 'ofm_standalone', model, 10, 'ok', 20)
    usage.timing('owner', 'ofm_standalone', model, 1, 'limit')
    usage.run_timing('owner', 'r2', 8)

    def gateway_day(day, input_tokens):
        return {'day': day, 'channels': [{'channel': 'gateway', 'providers': [{'provider': 'qodercn', 'accounts': [
            {'accountId': 'p1', 'models': [{'model': 'gfmodel', 'inputTokens': input_tokens, 'outputTokens': 20,
                                           'requests': 2, 'reportedRequests': 1, 'errors': 1,
                                           'avgTps': 30, 'avgTtftMs': 210}]}]}]}]}

    def rpc(method, payload, **_):
        provider = payload.get('provider')
        if method == 'usage.tokenLedgerHistory':
            return {'history': [gateway_day(day, 150), gateway_day(prior, 58)]}
        if method == 'usage.tokenLedger':
            return {'snapshot': {'entries': [{'channel': 'gateway', 'provider': 'qodercn', 'model': 'gfmodel',
                                              'accountId': 'p1', 'ts': int(clock[0] * 1000), 'error': '429'}]}}
        if method == 'account.list':
            if provider == 'buddy':
                return None
            return {'accounts': [{'id': 'p1', 'nickname': '课程账号',
                                  'modelRateLimits': {'gfmodel': (clock[0] + 90) * 1000}}]} if provider == 'qodercn' else {}
        if method == 'credits.balances':
            return None if provider == 'buddy' else ({'accounts': [{'id': 'p1', 'balance': 0}]} if provider == 'qodercn' else {})

    (tmp_path / 'settings.json').touch()
    service = SimpleNamespace(_account='owner', usage=usage, preferences={},
                              ofm_standalone=SimpleNamespace(data_dir=tmp_path, management_read=rpc,
                                  model_names=lambda _: {model: 'GLM Flash 平台名'}),
                              analysis_routes=lambda: [{'provider': 'ofm_standalone', 'model': model}],
                              _route_cooldown=lambda _: ('ofm_standalone', 'node', 'vendor'))
    state = build_dashboard(service, day)
    assert state['graph'][day] == 195 and state['graph'][prior] == 81
    qoder, custom = state['rows']
    assert (qoder['input_tokens'], qoder['requests'], qoder['failed'], qoder['unreported_requests']) == (150, 2, 1, 1)
    assert qoder['name'] == 'GLM Flash 平台名' and qoder['duration'] == 11 and qoder['speed'] == 30
    assert qoder['request_speed'] == 2 and qoder['recent_limits'] == 1
    assert custom['name'] == 'team/custom' and state['wall'] == 8
    assert state['routes'][0]['model'] == model and state['limits'][0]['account'] == '课程账号'
    assert state['account_status_unavailable'] == ['buddy']
    wallets = {row['provider']: row['accounts'] for row in dashboard_wallets(service)}
    assert wallets['buddy'] is None and wallets['qodercn'][0]['balance'] == 0

