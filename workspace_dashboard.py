from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as wall_time, timedelta, timezone
from statistics import mean
from time import time

from workspace_ofm_standalone import CHANNELS, _LIMIT_SIGNALS, display_model

CHINA = timezone(timedelta(hours=8))
NAMES = {'deepseek': 'DeepSeek 官方 API', 'custom': '自定义兼容接口', 'ofm_standalone': '账号登录', **CHANNELS}
_METRICS = {'input_tokens': 'inputTokens', 'output_tokens': 'outputTokens', 'cache_hit_tokens': 'cacheReadTokens',
            'requests': 'requests', 'failed': 'errors'}


def provider_model(provider, model):
    prefix, _, _ = model.partition('/')
    if provider == 'ofm_standalone' and prefix in CHANNELS:
        provider = prefix
    return provider, model


def _range_day(day):
    start = datetime.combine(day, wall_time.min, CHINA).timestamp()
    return start, start + 86400


def _account_name(row, index):
    identifier = row.get('id') or row.get('accountId')
    nickname = row.get('nickname')
    return nickname if nickname and nickname != identifier else f'账号 {index}'


def _gateway_model(provider, model):
    model = str(model or '未知模型')
    return model if model.startswith(provider + '/') else f'{provider}/{model}'


def _gateway_models(history):
    by_day = {}
    for day in (history or {}).get('history', []):
        rows = by_day.setdefault(day['day'], {})
        for lane in day.get('channels', []):
            if lane.get('channel') != 'gateway':
                continue
            for section in lane.get('providers', []):
                provider = section.get('provider')
                if provider not in CHANNELS:
                    continue
                for account in section.get('accounts', []):
                    for item in account.get('models', []):
                        key = provider, _gateway_model(provider, item.get('model'))
                        row = rows.setdefault(key, {'source': '第三方平台', 'speeds': [], 'first': []})
                        for target, source in _METRICS.items():
                            row[target] = row.get(target, 0) + (item.get(source) or 0)
                        unreported = max(0, (item.get('requests') or 0) - (item.get('reportedRequests') or 0))
                        row['unreported_requests'] = row.get('unreported_requests', 0) + unreported
                        if item.get('avgTps'):
                            row['speeds'].append(item['avgTps'])
                        if item.get('avgTtftMs'):
                            row['first'].append(item['avgTtftMs'])
        for row in rows.values():
            speeds, first = row.pop('speeds'), row.pop('first')
            row['speed'] = mean(speeds) if speeds else None
            row['first_ms'] = mean(first) if first else None
    return by_day


def _mix(local, gateway):
    rows = {}
    for provider, model, data in local:
        key = provider_model(provider, model)
        row = rows.setdefault(key, {'source': '工作台记录'})
        for field in (*_METRICS, 'unreported_requests', 'cost_cny_low', 'cost_cny_high'):
            if field in data:
                row[field] = row.get(field, 0) + data[field]
    rows.update({key: dict(value) for key, value in gateway.items()})
    return rows


def _token_sum(rows):
    return sum(row.get('input_tokens', 0) + row.get('output_tokens', 0) for row in rows)


def _add_usage(target, usage):
    for field, value in usage.items():
        target[field] = target.get(field, 0) + value


def _local_timing(rows, timings, purposes):
    out = {}
    for provider, model, elapsed, failed, limited, count, output, output_seconds in timings:
        key = provider_model(provider, model)
        totals = out.setdefault(key, [0] * 6)
        for index, value in enumerate((elapsed, failed, limited, count, output, output_seconds)):
            totals[index] += value or 0
    for key, (elapsed, failed, limited, count, output, output_seconds) in out.items():
        row = rows.setdefault(key, {'source': '工作台记录'})
        row['duration'] = elapsed
        row['limits'] = limited
        row['timed'] = count
        analysis = row.setdefault('local_purposes', {}).setdefault('analysis', {})
        extra = max(0, count - analysis.get('requests', 0))
        if extra:
            missing = {'requests': extra, 'unreported_requests': extra}
            _add_usage(analysis, missing)
            _add_usage(purposes.setdefault('analysis', {}), missing)
        if row['source'] == '工作台记录':
            row['unreported_requests'] = row.get('unreported_requests', 0) + extra
            row['failed'] = failed
            row['requests'] = row.get('requests', 0) + extra
        if output_seconds:
            row['request_speed'] = output / output_seconds


def _wallet(channel, data):
    if data is None:
        return {'provider': channel, 'accounts': None}
    accounts = []
    for index, row in enumerate(data.get('accounts', []), 1):
        balance = row.get('balance')
        totals = balance.get('total') if isinstance(balance, dict) else balance
        packages = [item for item in balance.get('packages', []) if item.get('active', True)] if isinstance(balance, dict) else []
        accounts.append({'name': _account_name(row, index), 'balance': totals, 'packages': packages,
                         'unavailable': balance is None and bool(row.get('error'))})
    return {'provider': channel, 'accounts': accounts}


def dashboard_wallets(service):
    ofm = service.ofm_standalone
    if not (ofm.data_dir / 'settings.json').is_file():
        return [_wallet(channel, {}) for channel in CHANNELS]
    with ThreadPoolExecutor(max_workers=len(CHANNELS)) as pool:
        jobs = {channel: pool.submit(ofm.management_read, 'credits.balances', {'provider': channel}, timeout=12)
                for channel in CHANNELS}
        return [_wallet(channel, task.result()) for channel, task in jobs.items()]


def _recent_activity(recent, statuses, chosen):
    by_account = {channel: {row.get('id'): _account_name(row, number)
                            for number, row in enumerate((data or {}).get('accounts', []), 1)}
                  for channel, data in statuses.items()}
    hits = {}
    latest = {}
    begin, end = _range_day(chosen)
    for event in (recent or {}).get('snapshot', {}).get('entries', []):
        provider = event.get('provider')
        if event.get('channel') != 'gateway' or provider not in CHANNELS:
            continue
        stamp = (event.get('ts') or 0) / 1000
        key = provider, _gateway_model(provider, event.get('model'))
        name = by_account[provider].get(event.get('accountId'))
        if name and stamp > latest.get(key, (0, ''))[0]:
            latest[key] = stamp, name
        if begin <= stamp < end and any(signal in str(event.get('error') or '').lower() for signal in _LIMIT_SIGNALS):
            hits[key] = hits.get(key, 0) + 1
    return hits, latest


def _live_limits(service, routes, statuses, names):
    now = time()
    limits = []
    for provider, data in statuses.items():
        for nth, entry in enumerate((data or {}).get('accounts', []), 1):
            for model, until in (entry.get('modelRateLimits') or {}).items():
                if isinstance(until, (int, float)) and now * 1000 < until < 253402214400000:
                    limits.append({'provider': provider, 'account': _account_name(entry, nth),
                                   'model': display_model(_gateway_model(provider, model), names),
                                   'until': until / 1000, 'state': '平台账号模型受限' if entry.get('enabled', True)
                                   else '账号停用，模型仍有冷却标记'})
    seen = set()
    for route in routes:
        provider, model = provider_model(route['provider'], route['model'])
        for index, key in enumerate(service._route_cooldown(route)[1:]):
            value = service.preferences.get(key) or {}
            if key not in seen and value.get('until', 0) > now:
                seen.add(key)
                limits.append({'provider': provider, 'account': '工作台路由',
                               'model': display_model(model, names) if index == 0 else '供应商范围',
                               'until': value['until'], 'state': value['reason']})
    return sorted(limits, key=lambda row: row['until'])


def build_dashboard(service, day, *, account=None):
    chosen = date.fromisoformat(day)
    if account is None:
        account = service._account or ''
    begin, end = _range_day(chosen)
    local, timings, wall = service.usage.daily(account, begin, end)
    routes = service.analysis_routes()
    ofm = service.ofm_standalone
    needs_ofm = (ofm.data_dir / 'settings.json').is_file()
    history, recent, statuses, names = None, None, {}, {}
    if needs_ofm:
        days_needed = max(14, min(90, (datetime.now(CHINA).date() - chosen).days + 14))
        with ThreadPoolExecutor(max_workers=6) as pool:
            ledger = pool.submit(ofm.management_read, 'usage.tokenLedgerHistory', {'sinceDays': days_needed},
                                 max_bytes=16 << 20)
            tail = pool.submit(ofm.management_read, 'usage.tokenLedger', {'limit': 500}, max_bytes=8 << 20)
            account_jobs = {channel: pool.submit(ofm.management_read, 'account.list', {'provider': channel})
                            for channel in CHANNELS}
            catalog = pool.submit(ofm.model_names, 'qodercn')
            history, recent, names = ledger.result(), tail.result(), catalog.result()
            statuses = {key: task.result() for key, task in account_jobs.items()}
    gateway = _gateway_models(history)
    rows = _mix(((provider, model, usage) for provider, model, _, _, usage in local), gateway.get(day, {}))
    purposes = {}
    unlinked_assistant_requests = 0
    for provider, model, purpose, unlinked, usage in local:
        model_purposes = rows[provider_model(provider, model)].setdefault('local_purposes', {})
        unlinked_assistant_requests += unlinked
        _add_usage(purposes.setdefault(purpose, {}), usage)
        _add_usage(model_purposes.setdefault(purpose, {}), usage)
    _local_timing(rows, timings, purposes)
    graph = {}
    local_trend = {}
    trend_start, _ = _range_day(chosen - timedelta(days=13))
    _, trend_end = _range_day(chosen)
    for key, provider, model, value in service.usage.trend(account, trend_start, trend_end,
                                                          include_unlinked_assistant=True):
        if provider_model(provider.partition(':')[0], model) not in gateway.get(key, {}):
            local_trend[key] = local_trend.get(key, 0) + value
    for offset in range(14):
        past = chosen - timedelta(days=offset)
        key = past.isoformat()
        graph[key] = (_token_sum(gateway.get(key, {}).values()) + local_trend.get(key, 0)
                      if offset else _token_sum(rows.values()))
    hits, latest = _recent_activity(recent, statuses, chosen)
    for (provider, model), row in rows.items():
        row.update(provider=provider, model=model,
                   name=display_model(model, names) if provider in CHANNELS else model,
                   recent_limits=hits.get((provider, model), 0))
    ordered = sorted(rows.values(), key=lambda row: -_token_sum([row]))
    route_labels = []
    for route in routes:
        provider, model = provider_model(route['provider'], route['model'])
        route_labels.append({'provider': provider, 'model': model,
                             'name': display_model(model, names) if provider in CHANNELS else model})
    return {'day': day, 'rows': ordered, 'routes': route_labels, 'limits': _live_limits(service, routes, statuses, names),
            'purposes': purposes, 'unlinked_assistant_requests': unlinked_assistant_requests,
            'graph': graph, 'wall': wall, 'gateway_state': 'ready' if history is not None else 'unavailable' if needs_ofm else 'absent',
            'account_status_unavailable': [channel for channel, result in statuses.items() if result is None],
            'recent_available': recent is not None, 'latest_accounts': latest, 'names': names}

