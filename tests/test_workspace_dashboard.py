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
    usage.record('owner', 'a1', 'ofm_standalone', model, 'assistant', False, {'completion_tokens': 14}, None)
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
    assert qoder['local_purposes']['assistant']['total_tokens'] == 14
    assert qoder['local_purposes']['analysis']['total_tokens'] == 999
    assert qoder['local_purposes']['analysis']['requests'] == 2
    assert qoder['local_purposes']['analysis']['unreported_requests'] == 1
    assert state['purposes']['assistant']['total_tokens'] == 14
    assert state['purposes']['analysis']['total_tokens'] == 1024
    assert custom['name'] == 'team/custom' and state['wall'] == 8
    assert state['routes'][0]['model'] == model and state['limits'][0]['account'] == '课程账号'
    assert state['account_status_unavailable'] == ['buddy']
    wallets = {row['provider']: row['accounts'] for row in dashboard_wallets(service)}
    assert wallets['buddy'] is None and wallets['qodercn'][0]['balance'] == 0


def test_usage_by_purpose_preserves_scope_and_day_without_gateway(tmp_path, monkeypatch):
    today = datetime(2026, 11, 30, 0, 1, tzinfo=CHINA)
    clock = [today.timestamp()]
    monkeypatch.setattr('workspace_usage.time', lambda: clock[0])
    ledger = UsageLedger(tmp_path / 'usage.sqlite3')
    service = SimpleNamespace(_account='', usage=ledger,
                              ofm_standalone=SimpleNamespace(data_dir=tmp_path), analysis_routes=lambda: [])
    for account, stage, tokens in (
            ('', 'assistant', 3), ('', 'test', 7), ('first', 'assistant', 13),
            ('first', 'analysis', 17), ('first', 'review', 19), ('first', 'image', 29),
            ('first', 'test', 23), ('second', 'assistant', 31), ('second', 'analysis', 37)):
        ledger.record(account, stage, 'custom:credential-hash', 'model', stage, False, {'prompt_tokens': tokens}, None)
    ledger.record('first', 'a2', 'custom:credential-hash', 'model', 'assistant', False, {}, None)
    clock[0] -= 86400
    ledger.record('', 'prior', 'custom:credential-hash', 'model', 'assistant', False, {'prompt_tokens': 2}, None)

    day = today.date().isoformat()
    prior = (today - timedelta(days=1)).date().isoformat()
    unlinked = build_dashboard(service, day)
    assert unlinked['purposes']['assistant']['total_tokens'] == 3
    assert unlinked['purposes']['test']['total_tokens'] == 7
    assert unlinked['graph'][day] == 10 and unlinked['graph'][prior] == 2

    service._account = 'first'
    first = build_dashboard(service, day)
    assert first['purposes']['assistant']['total_tokens'] == 16
    assert first['purposes']['assistant']['requests'] == 3
    assert first['purposes']['assistant']['unreported_requests'] == 1
    assert first['unlinked_assistant_requests'] == 1
    assert first['purposes']['analysis']['total_tokens'] == 65
    assert first['purposes']['test']['total_tokens'] == 23
    assert first['graph'][day] == 104 and first['graph'][prior] == 2

    service._account = 'second'
    second = build_dashboard(service, day)
    assert second['purposes']['assistant']['total_tokens'] == 34
    assert second['purposes']['analysis']['total_tokens'] == 37
    assert 'test' not in second['purposes']
    assert build_dashboard(service, day, account='first')['purposes'] == first['purposes']


def test_dashboard_updates_purpose_tiles_after_wechat_account_switch(tmp_path, monkeypatch):
    from time import monotonic

    from PySide6.QtCore import QDate
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from gui.desktop import MainWindow
    from gui.desktop_usage import UsageDialog, open_usage_dashboard
    from workspace_service import WorkspaceService

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    day = datetime(2026, 11, 30, 12, tzinfo=CHINA)
    monkeypatch.setattr('workspace_usage.time', day.timestamp)
    monkeypatch.setattr(UsageDialog, '_today', staticmethod(lambda: QDate(2026, 11, 30)))
    service = WorkspaceService(tmp_path)
    service._account = 'owner'
    for account, stage, tokens in (('', 'assistant', 2), ('owner', 'assistant', 3),
                                   ('owner', 'review', 5), ('other', 'analysis', 9)):
        service.usage.record(account, stage, 'custom', 'model', stage, False, {'prompt_tokens': tokens}, None)
    window = MainWindow(service, startup=False)

    def wait_for(predicate):
        until = monotonic() + 4
        while not predicate() and monotonic() < until:
            app.processEvents()
            QTest.qWait(5)
        assert predicate()

    try:
        window.show()
        dashboard = open_usage_dashboard(window, window)
        assistant = dashboard.purpose_tiles['assistant'][0]
        analysis = dashboard.purpose_tiles['analysis'][0]
        wait_for(lambda: dashboard.snapshot is not None)
        assert (assistant.text(), analysis.text()) == ('5 Token', '5 Token')
        assert '1 次本机未关联微信' in dashboard.purpose_scope.text()

        service._account = 'other'
        window.dispatch.account_changed.emit()
        assert assistant.text() == '—' and analysis.text() == '—'
        wait_for(lambda: dashboard.snapshot is not None)
        assert (assistant.text(), analysis.text()) == ('2 Token', '9 Token')
    finally:
        window.close()
        wait_for(lambda: not window.jobs)

