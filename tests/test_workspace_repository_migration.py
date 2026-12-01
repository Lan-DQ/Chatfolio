"""Repository migration checks using local fixtures, no GitHub access needed."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

import chatfolio_update_tool as updater
import workspace_plugin_catalog as catalog
import workspace_updates as updates
from build_update_delta import build_delta


CANONICAL = 'Lan-DQ/Chatfolio'
LEGACY = 'Lan-DQ/WeChatExportPlus'
HELPER = '_internal/update/Chatfolio-Update-Windows.exe'


def test_new_clients_use_the_canonical_repository_for_updates_and_plugins():
    assert updates.REPOSITORY == updater.REPOSITORY == catalog.REPO == CANONICAL
    assert updates.LATEST_RELEASE_API == f'https://api.github.com/repos/{CANONICAL}/releases/latest'
    assert updates.RELEASES_URL == updater.RELEASES_URL == f'https://github.com/{CANONICAL}/releases'
    assert catalog.INDEX_URL == f'https://api.github.com/repos/{CANONICAL}/contents/plugin-catalog.json?ref=main'
    assert catalog.RAW_INDEX_URL == f'https://raw.githubusercontent.com/{CANONICAL}/main/plugin-catalog.json'
    assert catalog.RELEASE_URL == f'https://github.com/{CANONICAL}/releases/download'

    release = json.dumps({'tag_name': 'v4.0.0', 'draft': False, 'prerelease': False})
    assert updates.release_update(release, '3.2.14') == 'v4.0.0'
    assert updates.release_update(release, '4.0.0') is None
    assert updates.release_tag_from_redirect(f'https://github.com/{CANONICAL}/releases/tag/v4.0.1') == 'v4.0.1'
    with pytest.raises(ValueError):
        updates.release_tag_from_redirect(f'https://github.com/{LEGACY}/releases/tag/v4.0.1')


def test_canonical_delta_ignores_matching_filename_from_legacy_repository(monkeypatch):
    tag = 'v4.0.1'
    filename = updater.delta_name(tag, '4.0.0')
    assert filename == 'Chatfolio-v4.0.1-from-v4.0.0-win64.zip'
    assert updater.delta_name('v4.0.0', '3.2.14') == 'Chatfolio-v4.0.0-from-v3.2.14-win64.zip'
    payload = b'fixture delta'
    digest = sha256(payload).hexdigest()
    canonical_api = f'https://api.github.com/repos/{CANONICAL}/releases'
    canonical_cdn = 'https://release-assets.githubusercontent.com/fixture-delta'

    def asset(repo, identifier):
        return {'name': filename, 'id': identifier, 'size': len(payload), 'digest': f'sha256:{digest}',
                'browser_download_url': f'https://github.com/{repo}/releases/download/{tag}/{filename}'}

    def get_release(url, **_):
        assert url == f'{canonical_api}/tags/{tag}'
        return BytesIO(json.dumps({'tag_name': tag, 'draft': False,
                                   'assets': [asset(LEGACY, 1), asset(CANONICAL, 2)]}).encode())

    def resolve_asset(url):
        assert url == f'{canonical_api}/assets/2'
        return canonical_cdn

    monkeypatch.setattr(updater, 'release_get', get_release)
    monkeypatch.setattr(updater, 'resolve_asset_download', resolve_asset)
    assert updater.github_asset(tag, filename) == (tag, canonical_cdn, len(payload), digest)


def _plugin_index(identifier):
    digest = 'a' * 64
    manifest = {'schema': 2, 'id': identifier, 'name': 'Fixture tool', 'version': '1.0.0',
                'publisher': 'Fixture', 'description': 'Repository migration fixture.',
                'kind': 'desktop-tool', 'sha256': digest}
    entry = {'manifest': manifest, 'tag': 'fixture-1.0.0', 'asset': 'Fixture.exe', 'sha256': digest}
    return json.dumps({'schema': 1, 'plugins': [entry]}).encode()


def test_canonical_catalog_never_reuses_the_legacy_cache(tmp_path):
    old = _plugin_index('fixture.legacy-tool')
    old_cache = tmp_path / 'plugin-catalog-cache.json'
    old_cache.write_bytes(old)
    assert catalog.cached_index(tmp_path) == {}

    def fetch(url):
        assert url == catalog.INDEX_URL
        return BytesIO(_plugin_index('fixture.canonical-tool'))

    assert set(catalog.refresh_index(tmp_path, opener=fetch)) == {'fixture.canonical-tool'}
    assert set(catalog.cached_index(tmp_path)) == {'fixture.canonical-tool'}
    assert old_cache.read_bytes() == old


@pytest.mark.parametrize(('repo', 'tag', 'flags'), [
    (None, 'v4.0.1', {}),
    (LEGACY, 'v4.0.1', {}),
    (CANONICAL, 'v4.0.1-beta.1', {}),
    (CANONICAL, 'v4.0.1', {'prerelease': True}),
    (CANONICAL, 'v4.0.1', {'draft': True}),
])
def test_canonical_helper_rejects_unproven_mirror_metadata(monkeypatch, repo, tag, flags):
    payload = {'tag_name': tag, **flags}
    if repo:
        payload['repository'] = repo

    def mirror(url, **_):
        assert url == updates.MIRROR_RELEASE_API
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(updater, 'release_get', mirror)
    with pytest.raises(ValueError):
        updater.mirror_release()


def _write_fixture_package(path, helper):
    with ZipFile(path, 'w') as archive:
        archive.writestr('Chatfolio/Chatfolio.exe', b'artificial program payload')
        archive.writestr('Chatfolio/_internal/shared.dll', b'unchanged runtime')
        archive.writestr(f'Chatfolio/{HELPER}', helper)


def test_bridge_delta_replaces_the_helper_and_keeps_user_files(tmp_path):
    old = tmp_path / 'Chatfolio-v3.2.14-win64.zip'
    new = tmp_path / 'Chatfolio-v4.0.0-win64.zip'
    old_helper, canonical_helper = LEGACY.encode(), CANONICAL.encode()
    _write_fixture_package(old, old_helper)
    _write_fixture_package(new, canonical_helper)
    installed = tmp_path / 'installed'
    updater.unpack_package(old, installed)
    data = installed / 'data'
    data.mkdir()
    profile = data / 'profile.json'
    profile.write_bytes(b'{"theme":"peach"}')

    delta = build_delta(old, new, tmp_path)
    with ZipFile(delta) as archive:
        assert f'Chatfolio/{HELPER}' in archive.namelist()
    working = tmp_path / 'working'
    updater.unpack_delta(delta, working, installed, '3.2.14', '4.0.0')
    updater.apply_program(installed, working)
    assert profile.read_bytes() == b'{"theme":"peach"}'
    assert (installed / HELPER).read_bytes() == canonical_helper
    assert next((installed / '.chatfolio-backup').glob(f'*/{HELPER}')).read_bytes() == old_helper


def test_offline_installer_uses_release_asset_name_and_checks_integrity(tmp_path, monkeypatch):
    pytest.importorskip('winreg')
    import chatfolio_offline_installer as installer

    assert installer.ARCHIVE == f'Chatfolio-v{updates.APP_VERSION}-win64.zip'
    archive = tmp_path / installer.ARCHIVE
    _write_fixture_package(archive, CANONICAL.encode())
    monkeypatch.setattr(installer, 'running_installs', set)

    def no_registry_write(*_):
        raise OSError('fixture uses no system registry')

    monkeypatch.setattr(installer.winreg, 'CreateKey', no_registry_write)
    monkeypatch.setattr(installer, 'ARCHIVE_SHA256', '0' * 64)
    with pytest.raises(ValueError, match='校验失败'):
        installer.install_offline(tmp_path / 'invalid', archive, fresh=True)
    assert not (tmp_path / 'invalid' / 'Chatfolio.exe').exists()

    monkeypatch.setattr(installer, 'ARCHIVE_SHA256', sha256(archive.read_bytes()).hexdigest())
    target = tmp_path / 'fresh'
    installer.install_offline(target, archive, fresh=True)
    assert (target / HELPER).read_bytes() == CANONICAL.encode()
