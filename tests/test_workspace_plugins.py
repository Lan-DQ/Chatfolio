import json
from copy import deepcopy
from zipfile import ZipFile

import pytest

from workspace_plugins import CATALOG, MANIFEST, PluginLibrary, read_package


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
