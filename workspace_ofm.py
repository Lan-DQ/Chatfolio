"""Local OpenAI-compatible client for OFM's embedded gateway."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, ProxyHandler, build_opener

from workspace_ai import ChatProvider, _DeadlineHTTP, _DeadlineHTTPS, _NoRedirect


def _allowed(model, channels):
    channel, separator, name = model.partition('/')
    return channel in channels and bool(separator and name and model.isprintable()) and len(model) <= 240


def _opener():
    return build_opener(ProxyHandler({}), _NoRedirect(), _DeadlineHTTP(), _DeadlineHTTPS())


def _catalog(opener, key, *, base_url, channels):
    try:
        request = Request(base_url + '/models', headers={'Authorization': 'Bearer ' + key})
        with opener.open(request, timeout=5) as response:
            body = json.loads(response.read(4 << 20))
    except HTTPError as exc:
        exc.close()
        if exc.code == 401:
            raise RuntimeError('第三方模型连接服务拒绝本机凭证，请重启微信工作台。') from None
        raise RuntimeError(f'账号模型清单返回 HTTP {exc.code}。') from None
    except (URLError, TimeoutError, OSError):
        raise RuntimeError('第三方模型连接服务未响应，请稍后重试。') from None
    except ValueError:
        raise RuntimeError('账号模型清单格式无法读取。') from None
    rows = body.get('data') if isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError('账号模型清单格式无法读取。')
    return sorted({model for row in rows if isinstance(row, dict)
                   if isinstance(model := row.get('id'), str) and _allowed(model, channels)}, key=str.casefold)


class OFMProvider(ChatProvider):
    supports_required_tool_choice = False
    supports_reasoning_effort = True

    def __init__(self, model, *, base_url, key, channels):
        if not _allowed(model, channels):
            raise ValueError('请先登录账号并选择模型。')
        super().__init__(base_url, model, key)
        self.channels = channels
        self.opener = _opener()
        self.supports_images = False

    def _http_error_code(self, error):
        if error.code not in (500, 502, 503):
            return error.code
        try:
            payload = json.loads(error.read(64 << 10))['error']
            detail = payload if isinstance(payload, str) else f"{payload.get('code')} {payload.get('message')}"
        except (ValueError, KeyError, AttributeError, TypeError, OSError):
            return error.code
        detail = detail.casefold()
        if any(signal in detail for signal in ('积分不足', '积分已用完', '额度不足', '额度已用尽', 'insufficient_quota')):
            return 402
        if any(signal in detail for signal in ('限流', 'rate_limit', 'rate limit', 'too many requests', 'quota_exceeded')):
            return 429
        if any(signal in detail for signal in ('没有可用账号', '未配置凭据', 'invalid credential', 'missing credential')):
            return 401
        return error.code

    def check_catalog(self):
        if self.model not in _catalog(self.opener, self.key, base_url=self.base_url, channels=self.channels):
            raise ValueError('所选模型当前不可用。请检查账号登录状态或刷新模型清单。')
    def test(self):
        self.check_catalog()
        return super().test()

    def complete(self, messages, tools, *, model='', force=False, max_tokens=1600, reasoning_effort=None):
        if model and model != self.model:
            raise ValueError('本机网关仅使用当前选中的模型。')
        return super().complete(messages, tools, model=self.model, force=force, max_tokens=max_tokens,
                                reasoning_effort=reasoning_effort)
