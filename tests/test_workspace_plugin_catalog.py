from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from urllib.error import HTTPError
from zipfile import ZipFile

import pytest

from workspace_plugin_catalog import (
    INDEX_URL, RAW_INDEX_URL, RELEASE_URL, cached_index, check_program, download_plugin, parse_index, refresh_index,
)
from workspace_plugins import CATALOG, MANIFEST, PluginLibrary


def record(payload, manifest, asset):
    return {'manifest': manifest, 'tag': 'plugin-test-1', 'asset': asset,
            'sha256': sha256(payload).hexdigest()}


def index(*entries):
    return json.dumps({'schema': 1, 'plugins': entries}).encode()


def test_index_can_deliver_new_plugin_without_client_update(tmp_path):
    manifest = deepcopy(CATALOG[0])
    manifest.update(id='test.new-plugin', version='5.3.1')
    blob = BytesIO()
    with ZipFile(blob, 'w') as zf:
        zf.writestr(MANIFEST, json.dumps(manifest))
    payload = blob.getvalue()
    entry = record(payload, manifest, 'text.zip')
    route = {
        INDEX_URL: index(entry, {'manifest': {'schema': 99}}),
        f"{RELEASE_URL}/plugin-test-1/text.zip": payload,
    }
    opener = lambda url: BytesIO(route[url])
    entries = refresh_index(tmp_path, opener=opener)
    saved = download_plugin(tmp_path, entries[manifest['id']], opener=opener)
    store = PluginLibrary(tmp_path)
    store.install(saved)
    assert store.run(manifest['id'], 'clean', '  甲\n甲\n\n乙 ') == '甲\n乙'

    def offline(url):
        raise HTTPError(url, 404, '', {}, None)

    with pytest.raises(ValueError, match='尚未发布'):
        refresh_index(tmp_path, opener=offline)
    assert cached_index(tmp_path) == entries
    with pytest.raises(ValueError, match='校验失败'):
        download_plugin(tmp_path, entry, opener=lambda _: BytesIO(payload + b'bad'))


def test_downloaded_desktop_tool_is_verified_before_open(tmp_path):
    program = b'MZ' + b'\0' * 80
    manifest = dict(schema=2, id='test.converter', name='转换工具', version='1.0.0',
                    publisher='示例', description='测试独立工具', kind='desktop-tool',
                    sha256=sha256(program).hexdigest())
    entry = record(program, manifest, 'converter.exe')
    parsed = parse_index(index(entry))
    assert download_plugin(tmp_path, parsed[manifest['id']], opener=lambda _: BytesIO(program)) == manifest
    store = PluginLibrary(tmp_path)
    store.install(manifest)
    assert store.entries()[manifest['id']]['enabled']
    path = check_program(tmp_path, manifest)
    path.write_bytes(b'not the same')
    with pytest.raises(ValueError, match='校验失败'):
        check_program(tmp_path, manifest)


@pytest.mark.parametrize('field, value', [('tag', '..'), ('asset', '../text.zip'), ('sha256', 'invalid')])
def test_catalog_rejects_invalid_release_path_or_digest(field, value):
    entry = record(b'zip', CATALOG[0], 'text.zip')
    entry[field] = value
    with pytest.raises(ValueError, match='格式有误'):
        parse_index(index(entry))


def test_catalog_uses_raw_github_when_api_is_rate_limited(tmp_path):
    plugin = deepcopy(CATALOG[0])
    entry = record(b'fixture', plugin, 'text.zip')
    seen = []

    def open_url(url):
        seen.append(url)
        if url == INDEX_URL:
            raise HTTPError(url, 403, 'rate limit', {}, None)
        return BytesIO(index(entry))

    loaded = refresh_index(tmp_path, opener=open_url)
    assert seen == [INDEX_URL, RAW_INDEX_URL]
    assert loaded[plugin['id']] == entry
    assert cached_index(tmp_path) == loaded


def test_refused_loopback_proxy_retries_with_fresh_github_request(monkeypatch):
    from urllib.error import URLError
    from urllib.request import ProxyHandler

    import workspace_plugin_catalog as catalog

    class Opener:
        def __init__(self, direct):
            self.direct = direct

        def open(self, request, timeout):
            assert request.host == 'api.github.com'
            assert request.get_header('Accept') == 'application/vnd.github.raw+json'
            if self.direct:
                return 'public response'
            request.set_proxy('localhost:8080', 'https')
            raise URLError(ConnectionRefusedError())

    monkeypatch.setattr(catalog, 'getproxies', lambda: {'https': 'http://localhost:8080'})
    monkeypatch.setattr(catalog, 'build_opener',
                        lambda *handlers: Opener(any(isinstance(h, ProxyHandler) for h in handlers)))
    assert catalog._open(catalog.INDEX_URL) == 'public response'


def test_plugin_uses_asset_api_when_browser_link_times_out(tmp_path):
    from workspace_plugin_catalog import RELEASE_API

    manifest = deepcopy(CATALOG[0])
    blob = BytesIO()
    with ZipFile(blob, 'w') as archive:
        archive.writestr(MANIFEST, json.dumps(manifest))
    payload = blob.getvalue()
    entry = record(payload, manifest, 'text.zip')
    direct = f"{RELEASE_URL}/{entry['tag']}/{entry['asset']}"
    meta = f"{RELEASE_API}/tags/{entry['tag']}"
    api_asset = f'{RELEASE_API}/assets/123'
    metadata = {'tag_name': entry['tag'], 'assets': [
        {'name': entry['asset'], 'browser_download_url': direct, 'id': 123}]}
    requested = []
    def open_url(url):
        requested.append(url)
        if url == direct:
            raise TimeoutError('browser link timed out')
        return BytesIO({meta: json.dumps(metadata).encode(), api_asset: payload}[url])

    assert download_plugin(tmp_path, entry, opener=open_url) == manifest
    assert requested == [direct, meta, api_asset]
