import json
from copy import deepcopy
from zipfile import ZipFile

import pytest

from workspace_plugins import CATALOG, MANIFEST, PluginLibrary, compatible, read_package, validate


def test_plugin_upgrade_retains_disabled_state(tmp_path):
    plugin = deepcopy(CATALOG[0])
    library = PluginLibrary(tmp_path)
    key = plugin['id']
    library.install(plugin)
    assert library.run(key, 'clean', '  小林\n\n小林\n小李  ') == '小林\n小李'
    with pytest.raises(ValueError, match='已安装'):
        library.install(plugin)
    library.set_enabled(key, False)
    plugin['version'] = '1.1.1'
    zip_path = tmp_path / 'plugin.zip'
    with ZipFile(zip_path, 'w') as archive:
        archive.writestr(MANIFEST, json.dumps(plugin, ensure_ascii=False))
    library.install(read_package(zip_path))
    library = PluginLibrary(tmp_path)
    with pytest.raises(ValueError, match='未启用'):
        library.run(key, 'clean', '小林')
    library.set_enabled(key, True)
    assert library.run(key, 'count', '小林\n小李') == '5 字符 · 2 行'
    library.remove(key)
    assert not library.entries()


def test_plugin_package_does_not_extract_and_rejects_unsupported_steps(tmp_path):
    package = tmp_path / 'plugin.zip'
    plugin = deepcopy(CATALOG[0])
    plugin['actions'][0]['steps'] = [{'op': 'run-script'}]
    with ZipFile(package, 'w') as archive:
        archive.writestr(MANIFEST, json.dumps(plugin))
    with pytest.raises(ValueError, match='不支持'):
        read_package(package)
    with ZipFile(package, 'a') as archive:
        archive.writestr('../outside.py', 'example')
    with pytest.raises(ValueError, match='只包含'):
        read_package(package)
    assert not (tmp_path.parent / 'outside.py').exists()


def test_plugin_rejects_expansion_before_allocating_output(tmp_path):
    plugin = deepcopy(CATALOG[0])
    plugin['actions'][0]['steps'] = [{'op': 'replace', 'from': 'x', 'to': 'y' * 250}]
    library = PluginLibrary(tmp_path)
    library.install(plugin)
    with pytest.raises(ValueError, match='中间结果'):
        library.run(plugin['id'], 'clean', 'x' * 10_000)


def _workspace_plugin(**changes):
    return dict(schema=4, id='example.workspace-tool', kind='workspace-tool', name='内嵌工具',
                publisher='Example', description='在右栏提供操作。', version='1.0.0',
                sha256='a' * 64, host_api=1, min_app_version='4.0.0', pages=['chats']) | changes


def test_workspace_binary_plugin_declares_optional_host_capabilities(tmp_path):
    library = PluginLibrary(tmp_path)
    manifest = validate(_workspace_plugin())
    assert manifest['capabilities'] == []
    assert compatible(manifest)
    assert compatible(validate(_workspace_plugin(capabilities=['context', 'file-picker', 'navigate'])))
    library.install(manifest)
    library.set_enabled(manifest['id'], False)
    library.install(_workspace_plugin(version='1.0.1', capabilities=['navigate']))
    installed = library.entries()[manifest['id']]
    assert installed['manifest']['capabilities'] == ['navigate'] and not installed['enabled']


def test_future_workspace_plugin_stays_listable_but_cannot_install(tmp_path):
    manifest = validate(_workspace_plugin(capabilities=['future.tool']))
    library = PluginLibrary(tmp_path)
    assert not compatible(manifest)
    assert not compatible(validate(_workspace_plugin(min_app_version='999.0.0')))
    assert not compatible(validate(_workspace_plugin(host_api=2)))
    with pytest.raises(ValueError, match='需要更新版本'):
        library.install(manifest)


@pytest.mark.parametrize('changes', [
    {'kind': 'desktop-tool'}, {'sha256': 'short'}, {'pages': ['outside']},
    {'capabilities': ['navigate', 'navigate']}, {'capabilities': 'navigate'},
    {'capabilities': [[]]}, {'view': 'text-actions'},
])
def test_workspace_plugin_rejects_invalid_binary_or_host_manifest(changes):
    with pytest.raises(ValueError):
        validate(_workspace_plugin(**changes))


def test_plain_manifest_archive_cannot_install_workspace_binary(tmp_path):
    path = tmp_path / 'manifest-only.zip'
    with ZipFile(path, 'w') as archive:
        archive.writestr(MANIFEST, json.dumps(_workspace_plugin()))
    with pytest.raises(ValueError, match='从 GitHub 插件目录安装'):
        read_package(path)
