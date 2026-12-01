"""Regression checks for the public release feed and Qt update notice."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic

import pytest

from workspace_updates import REPOSITORY, release_update


@pytest.mark.parametrize(('tag', 'fields', 'expected'), [
    ('v3.2.1', {}, None),
    ('v3.2.0', {}, None),
    ('v3.10.0', {}, 'v3.10.0'),
    ('3.2.2', {}, '3.2.2'),
    ('v4.0.0-beta.1', {'prerelease': True}, None),
    ('v4.0.0', {'draft': True}, None),
])
def test_notice_only_for_newer_stable_versions(tag, fields, expected):
    assert release_update(json.dumps({'tag_name': tag, **fields}), current='3.2.1') == expected


@pytest.mark.parametrize('payload', ['null', '{}', '{"tag_name": "v9.9.9/anything"}', '<html>'])
def test_invalid_release_response_cannot_supply_download_link(payload):
    with pytest.raises(ValueError):
        release_update(payload)


def test_background_update_and_manual_status_use_same_release(monkeypatch, tmp_path):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from gui import desktop_updates
    from gui.desktop import MainWindow
    from workspace_service import WorkspaceService

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    calls = []
    response = {'status': 200, 'redirect': None, 'mirror': None}

    class Feed(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers.get('Authorization'), self.headers.get('Cookie')))
            body = b'{"tag_name":"v999.2.1","html_url":"https://example.test/untrusted"}'
            if self.path == '/mirror':
                self.send_response(200 if response['mirror'] else 503)
                self.end_headers()
                if response['mirror']:
                    self.wfile.write(json.dumps({'tag_name': 'v999.4.0', 'repository': response['mirror']}).encode())
                return
            is_fallback = self.path == '/fallback'
            target = response['redirect'] if is_fallback else None
            self.send_response((302 if target else 503) if is_fallback else response['status'])
            if target:
                self.send_header('Location', target)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    def wait(condition):
        deadline = monotonic() + 4
        while not condition() and monotonic() < deadline:
            QTest.qWait(15)
        assert condition()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Feed)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    endpoint = f'http://127.0.0.1:{server.server_port}/latest'
    monkeypatch.setattr(desktop_updates, 'LATEST_RELEASE_API', endpoint)
    monkeypatch.setattr(desktop_updates, 'LATEST_RELEASE_PAGE', endpoint.removesuffix('/latest') + '/fallback')
    monkeypatch.setattr(desktop_updates, 'MIRROR_RELEASE_API', endpoint.removesuffix('/latest') + '/mirror')
    links = []
    monkeypatch.setattr(desktop_updates.QDesktopServices, 'openUrl',
                        lambda url: links.append(url.toString()) or True)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        assert window.update_button.text().strip() == '软件更新'
        window._start_update_checks()
        assert window.update_checker.schedule.isActive()
        window.update_checker.check()
        wait(lambda: window.update_checker.tag == 'v999.2.1')
        assert calls == [('/latest', None, None)]
        assert window.update_button.text().strip() == '软件更新 · 有新版'
        assert window.update_page is None

        window.update_button.click()
        dialog = window.update_page
        assert isinstance(dialog, desktop_updates.UpdatePage)
        assert window.stacks.currentWidget() is dialog and not dialog.isWindow()
        window.show_updates(refresh=False)
        assert window.update_page is dialog
        assert dialog.status.text() == '发现新版 v999.2.1。'
        dialog.open_release.click()
        assert links == [desktop_updates.RELEASES_URL + '/tag/v999.2.1']

        response['status'] = 429
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert '备用服务器' in dialog.status.text()

        response['redirect'] = desktop_updates.RELEASES_URL + '/tag/v999.2.2'
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert 'v999.2.2' in window.update_button.toolTip()
        response['redirect'] = desktop_updates.RELEASES_URL.replace('github.com', 'example.test') + '/tag/v999.3.0'
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert window.update_checker.tag == 'v999.2.2'
        assert '备用服务器' in dialog.status.text()

        response['status'] = 404
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert window.update_button.text().strip() == '软件更新'
        assert dialog.open_release.isHidden()
        response['mirror'] = 'Lan-DQ/WeChatExportPlus'
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert window.update_checker.tag is None
        assert dialog.install_button.isHidden()
        response['mirror'] = REPOSITORY
        dialog.check_again.click()
        wait(lambda: window.update_checker.reply is None)
        assert window.update_checker.tag == 'v999.4.0'
        assert dialog.install_button.isEnabled()
        dialog.reject()
    finally:
        window.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_updater_uses_public_release_when_github_api_is_rate_limited(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from urllib.parse import urlsplit

    import chatfolio_update_tool as updater

    tag = 'v9.2.1'
    releases = updater.RELEASES_URL
    filename = f'Chatfolio-{tag}-win64.zip'
    download = f'{releases}/download/{tag}/{filename}'
    cdn = 'https://release-assets.githubusercontent.com/test-asset'
    expected_hash = 'c' * 64
    link = urlsplit(download).path
    html = (f'<li><a href="{link}.sig">Other file</a>sha256:{"d" * 64}</li>'
            f'<li><a href="{link}">{filename}</a><span>sha256:{expected_hash}</span></li>').encode()
    calls = []

    def response(url, body=b'', status=200, headers=None):
        result = BytesIO(body)
        result.geturl = lambda: url
        result.status = status
        result.headers = headers or {}
        return result

    def fetch(url, **options):
        calls.append((url, options))
        if url == updater.LATEST_RELEASE_API:
            raise HTTPError(url, 403, 'rate limit exceeded', None, None)
        if url == releases + '/latest':
            return response(releases + '/tag/' + tag)
        if url == releases + '/expanded_assets/' + tag:
            return response(url, html)
        assert url == download and options['byte_range'] == 'bytes=0-0'
        return response(cdn, b'P', 206, {'Content-Range': 'bytes 0-0/100'})

    monkeypatch.setattr(updater, 'release_get', fetch)
    assert updater.latest_package() == (tag, cdn, 100, expected_hash)
    assert [url for url, _ in calls if 'api.github.com' in url] == [updater.LATEST_RELEASE_API]


def test_update_download_resumes_on_fallback_and_keeps_release_hash(monkeypatch, tmp_path):
    from hashlib import sha256
    from io import BytesIO

    import chatfolio_update_tool as updater

    content = b'new Chatfolio installer payload'
    main = 'https://release-assets.githubusercontent.com/fixture'
    mirror = 'https://example.test/chatfolio/fixture'
    calls = []
    progress = []
    switches = []

    def fetch(url, *, byte_range, **_):
        calls.append((url, byte_range))
        first = 0 if url == main else 7
        response = BytesIO(content[:7] if url == main else content[first:])
        response.status = 206
        response.headers = {'Content-Range': f'bytes {first}-{len(content) - 1}/{len(content)}'}
        return response

    monkeypatch.setattr(updater, 'release_get', fetch)
    package = tmp_path / 'candidate.zip'
    updater.download(package, main, len(content), sha256(content).hexdigest(),
                     lambda size, total: progress.append(size), mirror=mirror,
                     on_mirror=lambda: switches.append(True))
    assert package.read_bytes() == content
    assert calls == [(main, f'bytes=0-{len(content) - 1}'), (mirror, f'bytes=7-{len(content) - 1}')]
    assert switches == [True]
    assert progress == [7, len(content)]


def test_delta_reconstructs_verified_program_and_refuses_a_damaged_base(tmp_path):
    from zipfile import ZipFile
    from build_update_delta import build_delta
    from chatfolio_update_tool import unpack_delta, unpack_package

    old = tmp_path / 'Chatfolio-v3.2.11-win64.zip'
    new = tmp_path / 'Chatfolio-v3.2.12-win64.zip'
    runtime = 'Chatfolio/_internal/runtime.dll'
    for path, executable in ((old, b'version old'), (new, b'version new')):
        with ZipFile(path, 'w') as package:
            package.writestr('Chatfolio/Chatfolio.exe', executable)
            package.writestr(runtime, b'shared payload')
    base = tmp_path / 'installed'
    unpack_package(old, base)
    data = base / 'data'
    data.mkdir()
    (data / 'bookmark').write_bytes(b'persist')
    delta = build_delta(old, new, tmp_path)
    with ZipFile(delta) as package:
        assert set(package.namelist()) == {'Chatfolio/Chatfolio.exe', 'chatfolio-delta.json'}
    stage = tmp_path / 'staging'
    unpack_delta(delta, stage, base, '3.2.11', 'v3.2.12')
    assert (stage / 'Chatfolio.exe').read_bytes() == b'version new'
    assert (stage / '_internal/runtime.dll').read_bytes() == b'shared payload'
    assert not (stage / 'data').exists()
    (base / '_internal/runtime.dll').write_bytes(b'unexpected payload')
    with pytest.raises(ValueError, match='不匹配'):
        unpack_delta(delta, tmp_path / 'damaged', base, '3.2.11', 'v3.2.12')
    assert (base / 'Chatfolio.exe').read_bytes() == b'version old'
    assert (data / 'bookmark').read_bytes() == b'persist'


def test_parallel_download_retries_ranges_and_uses_mirror_only_for_missing_bytes(monkeypatch, tmp_path):
    from hashlib import sha256
    from io import BytesIO
    import chatfolio_update_tool as updater

    data = b'abcdefghijklmnopqrstuvwxyz'
    monkeypatch.setattr(updater, 'PART_BYTES', 8)
    main = 'https://release-assets.githubusercontent.com/fixture'
    backup = 'https://example.test/fixture'
    calls = []
    progress = []
    switched = []
    def fetch(url, *, byte_range, **_):
        calls.append((url, byte_range))
        start, end = map(int, byte_range.removeprefix('bytes=').split('-'))
        if url == main and start == 8:
            raise OSError('timeout')
        payload = data[start:end + 1]
        if url == main and start == 0:
            payload = payload[:3]
        response = BytesIO(payload)
        response.status = 206
        response.headers = {'Content-Range': f'bytes {start}-{end}/{len(data)}'}
        return response

    monkeypatch.setattr(updater, 'release_get', fetch)
    target = tmp_path / 'update.zip'
    updater.download(target, main, len(data), sha256(data).hexdigest(), lambda n, _: progress.append(n),
                     mirror=backup, on_mirror=lambda: switched.append(True))
    assert target.read_bytes() == data
    assert [interval for url, interval in calls if url == backup] == ['bytes=8-15']
    assert (main, 'bytes=3-7') in calls
    assert progress == sorted(progress) and progress[-1] == len(data)
    assert switched == [True]


def test_parallel_download_falls_back_when_server_sends_full_body(monkeypatch, tmp_path):
    from hashlib import sha256
    from io import BytesIO
    import chatfolio_update_tool as updater

    data = b'server ignores ranges'
    monkeypatch.setattr(updater, 'PART_BYTES', 8)
    def fetch(*args, **kwargs):
        result = BytesIO(data)
        result.status = 200
        result.headers = {'Content-Length': str(len(data))}
        return result

    monkeypatch.setattr(updater, 'release_get', fetch)
    target = tmp_path / 'update.zip'
    updater.download(target, 'https://example.test/update', len(data), sha256(data).hexdigest(), lambda *_: None)
    assert target.read_bytes() == data


def test_interrupted_parallel_download_resumes_from_verified_disk_cache(monkeypatch, tmp_path):
    from hashlib import sha256
    from io import BytesIO
    import chatfolio_update_tool as updater

    data = b'abcdefghijklmnopqrst'
    monkeypatch.setattr(updater, 'PART_BYTES', 8)
    source = 'https://release-assets.githubusercontent.com/fixture'
    digest = sha256(data).hexdigest()
    cache = tmp_path / 'cache'
    calls = []
    interrupt = True
    def fetch(url, *, byte_range, **_):
        calls.append(byte_range)
        start, end = map(int, byte_range.removeprefix('bytes=').split('-'))
        if interrupt and start >= 8:
            raise OSError('offline')
        response = BytesIO(data[start:end + 1])
        response.status = 206
        response.headers = {'Content-Range': f'bytes {start}-{end}/{len(data)}'}
        return response

    monkeypatch.setattr(updater, 'release_get', fetch)
    with pytest.raises(updater.DownloadInterrupted, match='已保存'):
        updater.download(tmp_path / 'first.zip', source, len(data), digest, lambda *_: None, cache_root=cache)
    assert len(list((cache / digest).glob('*.part'))) == 1

    interrupt = False
    calls.clear()
    result = tmp_path / 'after-restart.zip'
    updater.download(result, source, len(data), digest, lambda *_: None, cache_root=cache)
    assert result.read_bytes() == data
    assert set(calls) == {'bytes=8-15', 'bytes=16-19'}
    assert not list((cache / digest).glob('*.part'))
