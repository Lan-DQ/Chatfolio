"""Lifecycle and documented local interfaces for the pinned OFM standalone service."""

import json
import os
import queue
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from statistics import mean
from time import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request

from workspace_ofm import OFMProvider, _catalog, _opener

CHANNELS = {'buddy': 'WorkBuddy 国内版', 'trae': 'TRAE', 'qodercn': 'QoderCN'}
_QODER_CN_NAMES = {'auto': '自动选择', 'qmodel_38max': 'Qwen3.8-Max', 'qfmodel': 'Qwen3.8-Flash',
                   'qmodel_latest': 'Qwen3.7-Max', 'qmodel': 'Qwen3.7-Plus', 'q37fmodel': 'Qwen3.7-Flash',
                   'dmodel': 'DeepSeek-V4-Pro', 'dfmodel': 'DeepSeek-Flash', 'gmodel': 'GLM-5.3',
                   'gfmodel': 'GLM-5.3-Flash', 'gm51model': 'GLM-5.2', 'kmodel_latest': 'Kimi-K3',
                   'kmodel': 'Kimi-K2.8-Preview', 'mmodel': 'MiniMax-M2.7'}


def display_model(model, names=None):
    model = str(model or '')
    channel, _, alias = model.partition('/')
    if channel not in CHANNELS or not alias:
        return model
    name = (names or {}).get(model) or alias
    return _QODER_CN_NAMES.get(alias, alias) if channel == 'qodercn' and name == alias else name


_LOGIN_DOMAINS = {'buddy': ('workbuddy.cn', 'tencent.com', 'qq.com'),
                  'trae': ('trae.cn',), 'qodercn': ('qoder.cn',)}
_USAGE_KEYS = ('requests', 'reportedRequests', 'errors', 'inputTokens', 'outputTokens',
               'cacheReadTokens', 'cacheWriteTokens', 'reasoningTokens')
_LIMIT_SIGNALS = ('429', 'too many requests', 'rate limit', 'rate_limit', 'quota exceeded', 'quota_exceeded',
                  'resource exhausted', 'resource_exhausted', '限流', '限额', '额度不足', '额度已用尽', '积分不足')
_BOOT = """
import {pathToFileURL} from 'node:url';
const [entry, data] = process.argv.slice(1);
const {startStandalone} = await import(pathToFileURL(entry));
const service = await startStandalone({
  dataDir: data, host: '127.0.0.1', port: 0, refresh: false, probe: false,
  lanEnabled: false, logger: {warn() {}},
});
console.log(JSON.stringify({ofmUrl: service.url, version: service.version}));
process.stdin.resume();
process.stdin.once('end', async () => {
  try { await service.close(); } catch { process.exitCode = 1; }
});
"""


class StandaloneOFM:
    def __init__(self, app_dir, data_dir):
        dev_runtime = None if getattr(sys, 'frozen', False) else os.environ.get('WXP_OFM_RUNTIME')
        self.runtime = Path(dev_runtime or app_dir / 'runtime' / 'ofm').resolve()
        self.data_dir = data_dir
        self._lock = threading.RLock()
        self._child = None
        self._origin = ''
        self._opener = _opener()

    def _start(self):
        with self._lock:
            if self._child is not None and self._child.poll() is None and self._origin:
                return self._origin
            entry = self.runtime / 'packages' / 'standalone' / 'service.mjs'
            node = self.runtime / 'node.exe'
            if not entry.is_file() or not node.is_file():
                raise RuntimeError('缺少第三方模型连接组件，请使用完整的发行包。')
            child = subprocess.Popen(
                [str(node), '--input-type=module', '-e', _BOOT, str(entry.resolve()), str(self.data_dir)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=self.runtime,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                env={name: value for name, value in os.environ.items()
                     if not name.upper().startswith(('OFM_', 'NODE_'))},
            )
            self._child = child
            ready = queue.Queue()

            def read_startup():
                for line in child.stdout:
                    if line.startswith(b'{"ofmUrl":'):
                        ready.put(line)
                ready.put(None)

            threading.Thread(target=read_startup, daemon=True).start()
            try:
                line = ready.get(timeout=20)
                if line is None:
                    raise ValueError('process exited')
                startup = json.loads(line)
                address = urlsplit(startup['ofmUrl'])
                if (startup['version'] != '2.5.4' or address.scheme != 'http' or address.hostname != '127.0.0.1'
                        or not address.port or address.username or address.password or address.path
                        or address.fragment or address.query):
                    raise ValueError('bad OFM address')
                self._origin = startup['ofmUrl']
                self._key()
                self._rpc('usage.autoCheckin', {'enabled': False})
                return self._origin
            except (OSError, RuntimeError, ValueError, KeyError, queue.Empty):
                self.close()
                raise RuntimeError('第三方模型连接服务启动失败。请确认组件完整，且未同时启动另一份微信工作台。') from None

    def _key(self):
        try:
            with (self.data_dir / 'settings.json').open(encoding='utf-8') as handle:
                key = json.loads(handle.read(1 << 20))['forwardKey']
            if isinstance(key, str) and 16 <= len(key) <= 8192 and key.isascii() and key.isprintable() and not any(
                    char.isspace() for char in key):
                return key
        except (OSError, ValueError, KeyError, TypeError):
            pass
        raise ValueError('第三方模型连接服务的本机凭证无法读取。')

    def models(self, *, refresh=False):
        origin = self._start()
        if refresh:
            headers = {'Authorization': 'Bearer ' + self._key(), 'Content-Type': 'application/json'}
            request = Request(origin + '/api/management/models/refresh', b'{"probe":false}', headers)
            try:
                with self._opener.open(request, timeout=25):
                    pass
            except OSError:
                raise RuntimeError('第三方模型清单暂未刷新，请稍后重试。') from None
        return _catalog(self._opener, self._key(), base_url=origin + '/v1', channels=CHANNELS)

    def provider(self, model):
        return OFMProvider(model, base_url=self._start() + '/v1', key=self._key(), channels=CHANNELS)

    def model_names(self, channel):
        if channel not in CHANNELS:
            raise ValueError('请选择账号平台。')
        rows = self.management_read('model.list', {'provider': channel}) or {}
        return {item['id'] if item['id'].startswith(channel + '/') else f'{channel}/{item["id"]}': item['name'].strip()
                for item in rows.get('models', [])
                if isinstance(item.get('id'), str) and isinstance(item.get('name'), str) and item['name'].strip()}

    def management_read(self, method, payload, *, max_bytes=1 << 20, timeout=5):
        try:
            return self._rpc(method, payload, max_bytes=max_bytes, timeout=timeout)
        except RuntimeError:
            return None

    def _rpc(self, method, payload, *, max_bytes=1 << 20, timeout=25):
        try:
            origin = self._start()
            headers = {'Authorization': 'Bearer ' + self._key(), 'Content-Type': 'application/json'}
            body = json.dumps({'method': method, 'payload': payload}).encode()
            with self._opener.open(Request(origin + '/api/management/channels/rpc', body, headers), timeout=timeout) as response:
                result = json.loads(response.read(max_bytes))
            if result.get('ok') is True:
                return result.get('value')
        except (OSError, ValueError, AttributeError, KeyError):
            pass
        raise RuntimeError('第三方模型连接服务暂未完成此操作，请重试或检查网络。')

    def login(self, channel):
        if channel not in CHANNELS:
            raise ValueError('请选择要登录的平台。')
        result = self._rpc('account.create', {'provider': channel})
        url = result.get('loginUrl', '')
        address = urlsplit(url)
        host = address.hostname or ''
        if (address.scheme != 'https' or address.username or address.password or address.port not in (None, 443)
                or not any(host == domain or host.endswith('.' + domain) for domain in _LOGIN_DOMAINS[channel])
                or not isinstance(result.get('accountId'), str)
                or not result['accountId'].startswith(channel + '-')):
            raise RuntimeError('第三方平台返回的网页登录地址无法验证。')
        return result['accountId'], url

    def login_status(self, channel, account_id):
        return self._rpc('login.poll', {'provider': channel, 'accountId': account_id}, timeout=5)

    def accounts(self, channel, *, include_disabled=False):
        rows = self._rpc('account.list', {'provider': channel}, timeout=5).get('accounts', [])
        return [row for row in rows if (include_disabled or row.get('enabled', True)) and row.get('id')
                and (row.get('refreshable') or not row.get('expiresAt') or row['expiresAt'] > time() * 1000)
                and self.login_status(channel, row['id']).get('success')]

    def set_account_enabled(self, channel, account, enabled):
        if channel not in CHANNELS or not account.startswith(channel + '-'):
            raise ValueError('未找到选中的平台账号。')
        self._rpc('account.update', {'accountId': account, 'patch': {'enabled': bool(enabled)}}, timeout=5)

    def balances(self, channel):
        data = self._rpc('credits.balances', {'provider': channel}, timeout=12)
        return _usage_summary(channel, None, data, None, None)

    def usage(self, channel, *, include_balance=True):
        if channel not in CHANNELS:
            raise ValueError('请选择账号平台。')
        self._start()

        def read(method, payload, max_bytes=1 << 20):
            try:
                return self._rpc(method, payload, max_bytes=max_bytes, timeout=5)
            except RuntimeError:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            accounts = pool.submit(read, 'account.list', {'provider': channel})
            balance = pool.submit(self.balances, channel) if include_balance else None
            history = pool.submit(read, 'usage.tokenLedgerHistory', {'sinceDays': 90}, 16 << 20)
            recent = pool.submit(read, 'usage.tokenLedger', {'limit': 150}, 8 << 20)
        summary = _usage_summary(channel, accounts.result(), None, history.result(), recent.result())
        if balance:
            try:
                remote = balance.result()
            except RuntimeError:
                pass
            else:
                for key in ('balances', 'balance_entries', 'active_credits_used'):
                    summary[key] = remote[key]
        return summary

    def close(self):
        with self._lock:
            child, self._child = self._child, None
            self._origin = ''
            if child is None:
                return
            try:
                child.stdin.close()
            except BrokenPipeError:
                pass
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)

def _usage_summary(channel, account_result, balance_result, history, recent):
    totals = None
    latest_performance = {}
    if history is not None:
        totals = dict.fromkeys(_USAGE_KEYS, 0)
        for day in history.get('history', []):
            for lane in day.get('channels', []):
                if lane.get('channel') == 'gateway':
                    for provider in lane.get('providers', []):
                        if provider.get('provider') == channel:
                            day_totals = provider.get('totals', {})
                            for key in totals:
                                totals[key] += day_totals.get(key, 0)
                            if not latest_performance and any(key in day_totals for key in ('avgTps', 'avgTtftMs')):
                                latest_performance = day_totals

    now = time() * 1000
    accounts = None if account_result is None else [
        row for row in account_result.get('accounts', []) if row.get('enabled', True)]
    limits = {}
    for account in accounts or []:
        for model, end in (account.get('modelRateLimits') or {}).items():
            if isinstance(end, (int, float)) and now < end < 253402214400000:
                limits[model] = max(end, limits.get(model, 0))

    balances = []
    active_credits_used = []
    for row in (balance_result or {}).get('accounts', []):
        data = row.get('balance')
        if isinstance(data, dict):
            used = [item['used'] for item in data.get('packages', [])
                    if item.get('active') is True and item.get('unit') == 'credits'
                    and isinstance(item.get('used'), (int, float))]
            if used:
                active_credits_used.append(sum(used))
            data = data.get('total')
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            balances.append(data)
    recent_rows = [row for row in (recent or {}).get('snapshot', {}).get('entries', [])
                   if row.get('channel') == 'gateway' and row.get('provider') == channel]
    speeds = [row['tps'] for row in recent_rows if isinstance(row.get('tps'), (int, float)) and row['tps'] > 0]
    first_tokens = [row['ttftMs'] for row in recent_rows
                    if isinstance(row.get('ttftMs'), (int, float)) and row['ttftMs'] > 0]
    limit_hits = sum(any(signal in str(row.get('error', '')).lower() for signal in _LIMIT_SIGNALS)
                     for row in recent_rows)
    calls = [{'ts': row.get('ts'), 'model': row.get('model'), 'tps': row.get('tps'),
              'input': row.get('inputTokens') if row.get('usageReported') else None,
              'output': row.get('outputTokens') if row.get('usageReported') else None,
              'limit': any(signal in str(row.get('error', '')).lower() for signal in _LIMIT_SIGNALS),
              'failed': bool(row.get('error'))} for row in recent_rows[:8]]
    return {'totals': totals, 'accounts': None if accounts is None else len(accounts),
            'balance_entries': len((balance_result or {}).get('accounts', [])), 'balances': balances,
            'active_credits_used': sum(active_credits_used) if active_credits_used else None,
            'limits': None if accounts is None else limits, 'recent_available': recent is not None,
            'recent_count': len(recent_rows), 'limit_hits': limit_hits, 'calls': calls,
            'tps': mean(speeds) if speeds else latest_performance.get('avgTps'),
            'ttft': mean(first_tokens) if first_tokens else latest_performance.get('avgTtftMs'),
            'performance_from_history': not speeds and not first_tokens and bool(latest_performance)}
