# -*- coding: utf-8 -*-
"""按会话比对消息并更新固定路径的导出文件。"""
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile, TemporaryDirectory
import xml.etree.ElementTree as ET

import batch_export
from export_paths import display_path, filesystem_path
import index_exporter


_STATE = '.wx-export.json'
_INDEX = '导出清单.html'
_LOG = '消息变更.jsonl'
_SESSIONS = '.wx-sessions'
_PENDING = '.wx-pending'
_BATCH_NAME = re.compile(r'批次_\d{8}_\d{4}(?:_\d+)?')
_PAGE_SIZE = 500


@contextmanager
def _lock_archive(root):
    # 锁随进程退出释放。锁文件本身保留，防止两个进程锁住不同的文件。
    with (root / '.wx-export.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('该归档正在进行另一次增量导出，请稍后重试') from exc
        yield


def _write_atomic(path, text):
    temp = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                dir=path.parent, prefix='.wx-', delete=False) as f:
            temp = Path(f.name)
            f.write(text)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _message_id(row):
    time = str(row.get('create_time') or '')
    table = str(row.get('table_name') or '')
    local_id = str(row.get('local_id') or '')
    if local_id and local_id != '0':
        # local_id 可能在分表之间重复，同一秒也可能有多条消息。
        fields = ('local', table, local_id, time)
    else:
        fields = ('content', table, time, str(row.get('sender_username') or ''),
                  str(row.get('local_type') or ''), row.get('message_content'),
                  row.get('compress_content'))
    return sha256(json.dumps(fields, ensure_ascii=False).encode('utf-8')).hexdigest()


def _fingerprint(row):
    fields = (str(row.get('local_type') or ''), row.get('message_content')
              or row.get('compress_content') or '')
    return sha256(json.dumps(fields, ensure_ascii=False).encode('utf-8')).hexdigest()


def _count(wcdb, wxid):
    try:
        return wcdb.get_count(wxid)
    except Exception:
        # 无法验证扫描范围时，仍然可以写入实际读到的新增消息。
        return None


def _scan(wcdb, wxid, history, limit, should_cancel):
    changes = {}
    seen = set()
    offset = 0
    previous_page = None
    expected = _count(wcdb, wxid) if not limit else None
    overlap = False
    while not limit or offset < limit:
        if should_cancel and should_cancel():
            raise batch_export.Cancelled
        size = min(_PAGE_SIZE, limit - offset) if limit else _PAGE_SIZE
        page = wcdb.get_messages(wxid, size, offset)
        if not isinstance(page, list):
            raise ValueError('无法读取会话消息：数据库返回了无效数据')
        if should_cancel and should_cancel():
            raise batch_export.Cancelled
        page_ids = []
        for row in page[:size]:
            key = _message_id(row)
            page_ids.append(key)
            if key in seen:
                overlap = True
                continue
            seen.add(key)
            fingerprint = _fingerprint(row)
            if history.get(key, {}).get('fingerprint') != fingerprint:
                changes[key] = (fingerprint, dict(row, _wx_export_id=key))
        if page_ids and page_ids == previous_page:
            raise ValueError('数据库重复返回同一页消息，请重试')
        previous_page = page_ids
        offset += min(len(page), size)
        if len(page) < size:
            break
    complete = (not limit and not overlap and expected is not None
                and expected == offset == _count(wcdb, wxid))
    return changes, seen, complete


def _load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def _publish(root):
    """继续提交已经完整生成的文件。每个目标均原子替换。"""
    pending = root / _PENDING
    if not pending.is_dir():
        return
    files = (path.relative_to(pending) for path in pending.rglob('*') if path.is_file())
    # 会话状态最后推进。若中途退出，下一次运行先继续替换未提交的文件。
    for relative in sorted(files, key=lambda path: (path.parts[0] == _SESSIONS, path)):
        target = root / relative
        if not target.parent.resolve().is_relative_to(root.resolve()):
            raise ValueError(f'导出路径指向归档外部：{relative}')
        target.parent.mkdir(parents=True, exist_ok=True)
        (pending / relative).replace(target)
    shutil.rmtree(pending)


def _server_id(value):
    # JS 解析大整数可能丢精度。只接受字符串或可精确表示的整数。
    if isinstance(value, int) and not 0 < value < 2**53:
        return ''
    text = str(value or '').strip()
    return text if text.isascii() and text.isdigit() and text.strip('0') else ''


def _recall_target(row):
    if row.get('kind') != 'system':
        return None
    content = row.get('message_content') or ''
    if not isinstance(content, str) or '<revokemsg' not in content:
        return None
    try:
        message = ET.fromstring(content)
        if message.tag != 'revokemsg':
            message = message.find('.//revokemsg')
        return _server_id(message.findtext('newmsgid')) if message is not None else ''
    except ET.ParseError:
        return ''


def _event(action, wxid, key, row, now, **detail):
    return {'event': action, 'chat_id': wxid, 'message_id': key,
            'message_time': row.get('time_str', ''), 'recorded_at': now, **detail}


def _record_changes(history, rows, changes, seen, complete, wxid, now, initial):
    # 首次导入的撤回属于微信原有历史，正文照常收录。
    events = []
    added = 0
    for row in rows:
        key = row['_wx_export_id']
        fingerprint = changes[key][0]
        if key in history:
            entry = history[key]
            previous = entry['row']
            events.append(_event('edited', wxid, key, row, now,
                                 before=previous.get('text', ''), after=row.get('text', ''),
                                 previous_fingerprint=entry['fingerprint'],
                                 fingerprint=fingerprint))
            # 已编号的图片保持原引用，只有新解出的图片才更新相应文件。
            if row.get('kind') == 'image':
                for field in ('image_file', '_md_image'):
                    if field in previous:
                        row[field] = previous[field]
            entry.update(row=row, fingerprint=fingerprint)
        else:
            added += 1
            history[key] = {'row': row, 'fingerprint': fingerprint, 'misses': 0}

    by_server_id = {}
    for key, entry in history.items():
        row = entry['row']
        server = _server_id(row.get('server_id') or row.get('serverId'))
        if server:
            by_server_id.setdefault(server, []).append(key)
    for row in rows:
        target = _recall_target(row)
        if target is None:
            continue
        matches = by_server_id.get(target, [])
        if len(matches) == 1:
            key = matches[0]
            if not history[key].get('recalled'):
                history[key]['recalled'] = True
                if not initial:
                    events.append(_event('recalled', wxid, key, history[key]['row'], now,
                                         notice_id=row['_wx_export_id']))
        elif not initial:
            events.append(_event('recall_notice', wxid, row['_wx_export_id'], row, now,
                                 target_server_id=target))
    for key, entry in history.items():
        row = entry['row']
        misses = entry['misses']
        if key in seen and misses:
            entry['misses'] = 0
            events.append(_event('restored', wxid, key, row, now))
        elif complete and key not in seen and misses < 2:
            entry['misses'] += 1
            action = 'not_found' if not misses else 'missing'
            events.append(_event(action, wxid, key, row, now))
    return added, events


def _render(stage, scratch, fmt, rows, delta, item, chat, wcdb, data_dir,
            resolve_images, prompt, log):
    base = item['dir']
    if resolve_images and fmt in batch_export.IMAGE_FORMATS and delta:
        # _resolve_images 会查看 image_data，不重解历史图片。
        batch_export._resolve_images(wcdb, data_dir, delta, str(scratch), chat['wxid'], log)
    source = scratch / '图片'
    if fmt == 'md':
        import md_exporter

        number = max((int(md_exporter._image_no(row['_md_image'])) for row in rows
                      if row.get('_md_image')), default=0)
        prefix = md_exporter._image_prefix(base)
        for row in delta:
            name = row.get('image_file')
            if not name or not (source / name).is_file():
                continue
            if not row.get('_md_image'):
                number += 1
                row['_md_image'] = f'{prefix}_{number:04d}{Path(name).suffix}'
            target = stage / f'{base}_图片' / row['_md_image']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
        images = {row['_wx_export_id']: row['_md_image'] for row in rows
                  if row.get('_md_image')}
        document, records = md_exporter.build_document(rows, dict(chat, title=base), images)
        main = f'{base}.md'
        (stage / main).write_text(document, encoding='utf-8', newline='\n')
        n_images = len(images)
        count = len(records)
    else:
        folder = stage / base
        folder.mkdir(exist_ok=True)
        if source.is_dir():
            source.rename(folder / '图片')
        output = batch_export._export_one(fmt, rows, str(folder), chat, prompt)
        main = output['main']
        n_images = sum(bool(row.get('image_file')) for row in rows)
        count = len(rows)
    item.update(main=main, count=count, images=n_images, updated_at=chat['updated_at'])


def _update_session(root, wcdb, data_dir, session, fmt, limit, should_cancel,
                    resolve_images, prompt, now, log, attachments):
    wxid = session['wxid']
    key = sha256(wxid.encode('utf-8')).hexdigest()
    store = Path(_SESSIONS) / (key + '.json')
    entry_path = store.with_suffix('.entry')
    data = _load(root / store) if (root / store).exists() else {'messages': {}}
    history = data['messages']
    initial = not history
    changes, seen, complete = _scan(wcdb, wxid, history, limit, should_cancel)
    if not history and not changes:
        raise ValueError('没有消息')
    delta = batch_export._prepare_rows(
        wcdb, data_dir, wxid, [row for _, row in changes.values()], log) if changes else []
    added, events = _record_changes(history, delta, changes, seen, complete, wxid, now, initial)

    if not delta and not events and not any(
            entry['row'].get('kind') == 'file' for entry in history.values()):
        return None, 0, 0, False

    title = session.get('title') or wxid
    item = data.get('item')
    if item is None:
        name = batch_export.safe_name(title, wxid)
        if fmt != 'md' and name in {_INDEX, _LOG, _STATE, _SESSIONS, _PENDING,
                                       '.wx-export.lock', '给AI的指令.txt'}:
            name += '_会话'
        name = (batch_export.unique_base(root, name) if fmt == 'md'
                else batch_export.unique_dir(root, name))
        item = {'wxid': wxid, 'title': title, 'dir': name}
        data['item'] = item
    with TemporaryDirectory(prefix='.wx-', dir=root.parent) as temp:
        stage = Path(temp) / 'files'
        stage.mkdir()
        rows = [value['row'] for value in history.values()]
        folder = stage if fmt == 'md' else stage / item['dir']
        archive = root if fmt == 'md' else root / item['dir']
        media = item['dir'] + '_附件' if fmt == 'md' else '附件'
        attachment_changed = False
        for row in rows:
            if row.get('kind') == 'file':
                extra = row.get('extra') or {}
                if not extra.get('size_bytes') and not row.get('attachment'):
                    parsed = batch_export.message_content.extract(row)
                    row['extra'] = parsed['extra'] or extra
                attachment_changed |= attachments.update(row, folder, archive, media)
        render_needed = bool(delta) or attachment_changed
        if not render_needed and not events:
            return None, 0, 0, False
        if render_needed:
            rows.sort(key=lambda row: row.get('time_str', ''))
            chat = {'wxid': wxid, 'title': title, 'is_group': wxid.endswith('@chatroom'),
                    'updated_at': now, 'file_base': item['dir']}
            item['title'] = title
            _render(stage, Path(temp) / 'scratch', fmt, rows, delta, item, chat,
                    wcdb, data_dir, resolve_images, prompt, log)
            _save(stage / entry_path, item)
        if events:
            if (root / _LOG).is_file():
                shutil.copyfile(root / _LOG, stage / _LOG)
            with (stage / _LOG).open('a', encoding='utf-8', newline='\n') as f:
                for event in events:
                    f.write(json.dumps(event, ensure_ascii=False) + '\n')
        _save(stage / store, data)
        stage.rename(root / _PENDING)
        _publish(root)
    return item if render_needed else None, added, len(events), initial


def _write_index(root, fmt, prompt):
    items = [_load(path) for path in sorted((root / _SESSIONS).glob('*.entry'))]
    batches = sorted(path.name for path in root.iterdir() if _BATCH_NAME.fullmatch(path.name)
                     and (path / _INDEX).is_file())
    document = index_exporter.build_document(
        root, items, fmt, prompt=prompt, incremental=True, legacy_batches=batches,
        change_log=_LOG if (root / _LOG).is_file() else '')
    index = root / _INDEX
    if not index.is_file() or index.read_text(encoding='utf-8') != document:
        _write_atomic(index, document)
    if prompt:
        prompt_path = root / '给AI的指令.txt'
        text = prompt.strip() + '\n'
        if not prompt_path.is_file() or prompt_path.read_text(encoding='utf-8') != text:
            _write_atomic(prompt_path, text)


def _archive_scope(selected, tag):
    if tag:
        return {'tag': tag}
    return {'sessions': sorted(selected)}


def _legacy_matches(root, selected):
    entries = list((root / _SESSIONS).glob('*.entry'))
    return bool(entries) and {_load(path)['wxid'] for path in entries} == set(selected)


def export(wcdb, data_dir, sessions, fmt, out_root, progress, should_cancel,
           log, resolve_images, limit, prompt, archive_tag, attachments):
    source_dir = getattr(wcdb, 'source_dir', '') or data_dir
    source = os.path.normcase(os.path.realpath(source_dir)) if source_dir else ''
    source_id = sha256(source.encode('utf-8')).hexdigest()
    selected = {item['wxid']: item for item in sessions if item.get('wxid')}
    scope = _archive_scope(selected, archive_tag)
    scope_id = sha256(json.dumps(scope, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]
    config = {'version': 3, 'format': fmt, 'source': source_id, 'scope': scope}
    legacy_config = {'version': 2, 'format': fmt, 'source': source_id}
    legacy_name = f'增量导出_{fmt}_{source_id[:12]}'
    label = ('标签_' + batch_export.safe_name(archive_tag)[:24] if archive_tag
             else f'会话_{len(selected)}组')
    archive_name = f'{label}_{fmt}_{source_id[:12]}_{scope_id}'
    output = Path(filesystem_path(out_root))
    explicit = (output / _STATE).is_file()
    if explicit:
        existing = _load(output / _STATE)
        compatible = existing in (config, dict(legacy_config, version=1))
        compatible |= (existing == legacy_config and not archive_tag
                       and _legacy_matches(output, selected))
        if not compatible:
            output = output.parent
            explicit = False
            log(f'已选择的文件夹属于另一份归档，本次将导出到同级目录：{display_path(output)}')
    legacy = output / legacy_name
    root = output if explicit else output / archive_name
    if not explicit and not root.exists() and not archive_tag and (legacy / _STATE).is_file():
        existing = _load(legacy / _STATE)
        if existing == config or (existing == legacy_config and _legacy_matches(legacy, selected)):
            root = legacy
    root.mkdir(exist_ok=True)
    if root.is_symlink() or (hasattr(root, 'is_junction') and root.is_junction()):
        raise ValueError('请选择实际的增量归档目录')

    with _lock_archive(root):
        state = root / _STATE
        if not state.exists():
            if any(path.name != '.wx-export.lock' for path in root.iterdir()):
                raise ValueError('目标目录已有文件，但缺少增量归档信息')
            _write_atomic(state, json.dumps(config, ensure_ascii=False))
            log('首次增量导出：正在建立基线，已有导出目录会保留')
        else:
            existing = _load(state)
            upgrade_v1 = explicit and existing == dict(legacy_config, version=1)
            upgrade_v2 = (existing == legacy_config and not archive_tag
                          and _legacy_matches(root, selected))
            if upgrade_v1 or upgrade_v2:
                _write_atomic(state, json.dumps(config, ensure_ascii=False))
                log('已将原归档纳入当前归档范围，历史记录已保留')
            elif existing != config:
                raise ValueError('该目录属于其他标签、会话集合、账号或格式，请选择上一级目录')
        _publish(root)
        log(f'增量归档目录：{display_path(root)}')

        result = {'root': display_path(root), 'total': len(selected), 'format': fmt, 'ok': [],
                  'failed': [], 'unchanged': [], 'added': 0, 'events': 0,
                  'baselines': 0, 'cancelled': False}
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        for number, (wxid, session) in enumerate(selected.items(), 1):
            title = session.get('title') or wxid
            if progress:
                progress(number, len(selected), title)
            try:
                item, added, events, initial = _update_session(
                    root, wcdb, data_dir, session, fmt, limit, should_cancel,
                    resolve_images, prompt, now, log, attachments)
            except batch_export.Cancelled:
                result['cancelled'] = True
                break
            except Exception as exc:
                if (root / _PENDING).exists():
                    raise
                result['failed'].append({'wxid': wxid, 'title': title, 'error': str(exc)})
                log(f'{title}：{exc}')
                continue
            if item is not None:
                result['ok'].append(item)
            elif not events:
                result['unchanged'].append(wxid)
            result['baselines'] += int(initial)
            result['added'] += added
            result['events'] += events
        _write_index(root, fmt, prompt)
        return result
