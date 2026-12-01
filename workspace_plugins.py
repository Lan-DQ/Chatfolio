"""Versioned plugins and declarations for the desktop workspace."""
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile
from workspace_updates import APP_VERSION, version_number


MANIFEST = 'wxp-plugin.json'
MAX_MANIFEST = 32_768
MAX_TEXT = 100_000
MAX_INSTALLED = 64
HOST_API = 1
HOST_PAGES = ('chats', 'data', 'calendar')
PLUGIN_SCHEMAS = (1, 2, 3, 4)
PROGRAM_SCHEMAS = (2, 4)
HOST_SCHEMAS = (3, 4)
WORKSPACE_CAPABILITIES = ('navigate', 'context', 'file-picker')
IDENTIFIER = re.compile(r'[a-z][a-z0-9-]{1,31}(?:\.[a-z][a-z0-9-]{1,31}){0,3}')
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}')
OPERATIONS = {
    'trim-lines': set(), 'drop-empty': set(), 'deduplicate': set(),
    'sort-lines': set(), 'count': set(),
    'replace': {'from', 'to'}, 'prefix-lines': {'value'}, 'suffix-lines': {'value'},
}
CATALOG = ({
    'schema': 3,
    'id': 'workspace.text-tools',
    'name': '文本整理台',
    'version': '1.1.0',
    'publisher': 'Chatfolio',
    'description': '把复制来的名单或笔记去掉空行、清理重复行，也可以统计字数。',
    'host_api': 1,
    'min_app_version': '3.2.15',
    'view': 'text-actions',
    'pages': ['chats', 'data', 'calendar'],
    'actions': [
        {'id': 'clean', 'title': '清理并去重', 'steps': [
            {'op': 'trim-lines'}, {'op': 'drop-empty'}, {'op': 'deduplicate'}]},
        {'id': 'list', 'title': '整理成项目列表', 'steps': [
            {'op': 'trim-lines'}, {'op': 'drop-empty'}, {'op': 'prefix-lines', 'value': '• '}]},
        {'id': 'count', 'title': '统计字数与行数', 'steps': [{'op': 'count'}]},
    ],
},)


def _text(data, key, limit, *, empty=False):
    value = data.get(key)
    if (not isinstance(value, str) or len(value) > limit
            or (not empty and not value.strip())
            or any(ord(char) < 32 and char not in '\n\r\t' for char in value)
            or any(0xd800 <= ord(char) <= 0xdfff for char in value)):
        raise ValueError(f'插件字段「{key}」无效。')
    return value if empty else value.strip()


def validate(manifest):
    keys = {'schema', 'id', 'name', 'version', 'publisher', 'description', 'actions'}
    if not isinstance(manifest, dict) or type(manifest.get('schema')) is not int:
        raise ValueError('工作台插件清单版本无效。')
    schema = manifest['schema']
    if schema in PROGRAM_SCHEMAS:
        keys = keys - {'actions'} | {'kind', 'sha256'}
    if schema in HOST_SCHEMAS:
        keys = keys - {'actions'} | {'host_api', 'min_app_version', 'pages'}
        if schema == 3:
            keys.add('view')
            if manifest.get('view') == 'text-actions':
                keys.add('actions')
        if schema == 4 and 'capabilities' in manifest:
            keys.add('capabilities')
    if schema not in PLUGIN_SCHEMAS or set(manifest) != keys:
        raise ValueError('工作台插件清单字段无效。')
    if not IDENTIFIER.fullmatch(_text(manifest, 'id', 131)):
        raise ValueError('插件 ID 无效。')
    if not VERSION.fullmatch(_text(manifest, 'version', 14)):
        raise ValueError('插件版本应为 x.y.z，例如 1.0.0。')
    fields = {key: _text(manifest, key, limit) for key, limit in
              [('id', 131), ('name', 48), ('version', 14), ('publisher', 48), ('description', 300)]}
    if schema in PROGRAM_SCHEMAS:
        digest = _text(manifest, 'sha256', 64)
        kind = 'desktop-tool' if schema == 2 else 'workspace-tool'
        if manifest['kind'] != kind or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError('独立工具清单无效。')
        fields.update(kind=kind, sha256=digest)
        if schema == 2:
            return dict(schema=2, **fields)
    if schema in HOST_SCHEMAS:
        api = manifest['host_api']
        minimum = _text(manifest, 'min_app_version', 14)
        pages = manifest['pages']
        if (type(api) is not int or api < 1 or not VERSION.fullmatch(minimum)
                or not isinstance(pages, list)
                or not all(page in HOST_PAGES for page in pages) or len(pages) != len(set(pages))):
            raise ValueError('插件的宿主接口或页面入口无效。')
        fields.update(host_api=api, min_app_version=minimum, pages=list(pages))
        if schema == 4:
            caps = manifest.get('capabilities', [])
            if (not isinstance(caps, list) or len(caps) > 16 or not all(
                    isinstance(item, str) and IDENTIFIER.fullmatch(item) for item in caps)
                    or len(caps) != len(set(caps))):
                raise ValueError('插件的宿主能力声明无效。')
            return dict(schema=4, **fields, capabilities=list(caps))
        view = _text(manifest, 'view', 32)
        if not IDENTIFIER.fullmatch(view):
            raise ValueError('插件视图无效。')
        fields['view'] = view
        if view != 'text-actions':
            return dict(schema=3, **fields)
    actions = manifest['actions']
    if not isinstance(actions, list) or not 1 <= len(actions) <= 8:
        raise ValueError('一个插件需要提供 1 到 8 个操作。')
    normalized = []
    seen = set()
    for action in actions:
        if not isinstance(action, dict) or set(action) != {'id', 'title', 'steps'}:
            raise ValueError('插件操作格式无效。')
        key = _text(action, 'id', 32)
        if not IDENTIFIER.fullmatch(key) or key in seen:
            raise ValueError('操作 ID 无效或重复。')
        seen.add(key)
        steps = action['steps']
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
            raise ValueError('每个操作需要 1 到 8 个处理步骤。')
        for step in steps:
            op = step.get('op') if isinstance(step, dict) else None
            if not isinstance(op, str) or op not in OPERATIONS or set(step) != OPERATIONS[op] | {'op'}:
                raise ValueError('插件包含不支持的处理步骤。')
            for field in OPERATIONS[op]:
                value = _text(step, field, 256, empty=True)
                if field == 'from' and not value:
                    raise ValueError('替换步骤需要指定原文本。')
        normalized.append(dict(id=key, title=_text(action, 'title', 36), steps=steps))
    return dict(schema=schema, **fields, actions=normalized)


def compatible(manifest):
    return (manifest['schema'] not in HOST_SCHEMAS or manifest['host_api'] == HOST_API
            and version_number(manifest['min_app_version']) <= version_number(APP_VERSION)
            and (manifest['schema'] != 4 or set(manifest.get('capabilities', ())) <= set(WORKSPACE_CAPABILITIES)))


def read_package(path):
    try:
        if Path(path).stat().st_size > 2 * MAX_MANIFEST:
            raise ValueError('插件 ZIP 太大。')
        with ZipFile(path) as archive:
            files = archive.infolist()
            if len(files) != 1 or files[0].filename != MANIFEST or files[0].file_size > MAX_MANIFEST:
                raise ValueError(f'插件 ZIP 必须只包含根目录下的 {MANIFEST}。')
            with archive.open(files[0]) as stream:
                raw = stream.read(MAX_MANIFEST + 1)
            if len(raw) > MAX_MANIFEST:
                raise ValueError('插件清单太大。')
            manifest = validate(json.loads(raw.decode('utf-8-sig')))
            if manifest['schema'] in PROGRAM_SCHEMAS:
                raise ValueError('独立工具请从 GitHub 插件目录安装。')
            return manifest
    except (OSError, BadZipFile, RuntimeError, UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError(f'无法读取插件包。{exc}') from exc


def _version(manifest):
    return tuple(map(int, manifest['version'].split('.')))


class PluginLibrary:
    def __init__(self, data_root):
        self.path = Path(data_root) / 'plugins.json'

    def entries(self):
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(MAX_INSTALLED * MAX_MANIFEST + 1)
        except FileNotFoundError:
            return {}
        try:
            if len(raw) > MAX_INSTALLED * MAX_MANIFEST:
                raise ValueError
            state = json.loads(raw)
            if not isinstance(state, dict) or len(state) > MAX_INSTALLED:
                raise ValueError
            result = {}
            for key, entry in state.items():
                manifest = validate(entry['manifest'])
                if manifest['id'] != key or type(entry['enabled']) is not bool:
                    raise ValueError
                result[key] = {'manifest': manifest, 'enabled': entry['enabled']}
            return result
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ValueError('插件列表无法读取，原文件仍保留。') from exc

    def _write(self, entries):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                json.dump(entries, stream, ensure_ascii=False, separators=(',', ':'))
            temp.replace(self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def install(self, manifest):
        manifest = validate(manifest)
        if not compatible(manifest):
            raise ValueError('此插件需要更新版本的 Chatfolio 或宿主接口。')
        entries = self.entries()
        key = manifest['id']
        old = entries.get(key)
        if old and _version(manifest) <= _version(old['manifest']):
            raise ValueError('已安装同版或更新的版本。')
        if not old and len(entries) >= MAX_INSTALLED:
            raise ValueError('已达到插件数量上限。')
        entries[key] = {'manifest': manifest, 'enabled': old['enabled'] if old else True}
        self._write(entries)

    def set_enabled(self, key, enabled):
        entries = self.entries()
        entries[key]['enabled'] = bool(enabled)
        self._write(entries)

    def remove(self, key):
        entries = self.entries()
        del entries[key]
        self._write(entries)

    def run(self, key, action_id, text):
        entry = self.entries().get(key)
        if not entry or not entry['enabled']:
            raise ValueError('此插件未启用。')
        action = next((item for item in entry['manifest'].get('actions', ()) if item['id'] == action_id), None)
        if action is None:
            raise ValueError('找不到该插件操作。')
        _check_size(len(text))
        for step in action['steps']:
            op = step['op']
            if op == 'replace':
                start, end = step['from'], step['to']
                _check_size(len(text) + (len(end) - len(start)) * text.count(start))
                text = text.replace(start, end)
                continue
            if op == 'count':
                text = f'{len(text)} 字符 · {len(text.splitlines())} 行'
                continue
            lines = text.splitlines()
            if op == 'trim-lines':
                lines = [line.strip() for line in lines]
            elif op == 'drop-empty':
                lines = [line for line in lines if line.strip()]
            elif op == 'deduplicate':
                lines = dict.fromkeys(lines)
            elif op == 'sort-lines':
                lines.sort()
            else:
                value = step['value']
                _check_size(len(text) + len(value) * len(lines))
                lines = [value + line if op == 'prefix-lines' else line + value for line in lines]
            text = '\n'.join(lines)
        return text


def _check_size(length):
    if length > MAX_TEXT:
        raise ValueError(f'输入或处理中间结果超过 {MAX_TEXT:,} 字符。')
