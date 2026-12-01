"""Fill ordinary archives from the same index used by the tracking scheduler."""
import csv
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

import ai_exporter
import batch_export
from export_paths import display_path, filesystem_path
from file_attachments import attachment_text
import incremental_export
import index_exporter
import md_exporter
import message_content

from .database import CURRENT, VERSIONS, decode, json_row
from .ingest import check_cancel, digest, fingerprint, identity, source_dir, timestamp
from .workspace import atomic_text


MARKER = '.workspace-archive.json'
ENTRIES = '.workspace-sessions'
LOG = '消息变更.jsonl'
INDEX = '导出清单.html'


def read_json(path, default=None):
    if path.is_file():
        return json.loads(path.read_text(encoding='utf-8'))
    return default


def write_json(path, value):
    with atomic_text(path) as stream:
        stream.write(json_row(value) + '\n')


def scope_for(selected, tag):
    return {'tag': tag} if tag else {'sessions': sorted(selected)}


def old_export_matches(path, client, format, scope, selected):
    config = read_json(path / incremental_export._STATE)
    if not config or config.get('format') != format:
        return False
    source = source_dir(client)
    old_source = os.path.normcase(os.path.realpath(source)) if source else ''
    if config.get('source') != sha256(old_source.encode('utf-8')).hexdigest():
        return False
    if config.get('scope') is not None:
        return config['scope'] == scope
    old_sessions = {entry['wxid'] for item in (path / '.wx-sessions').glob('*.entry')
                    if (entry := read_json(item)) and entry.get('wxid')}
    return not scope.get('tag') and old_sessions == set(selected)


def output_path(workspace, account, client, selected, format, root, tag, snapshot):
    scope = scope_for(selected, tag)
    if snapshot:
        scope['sessions'] = sorted(selected)
    config = {'version': 1, 'account': account, 'format': format, 'scope': scope,
              'mode': 'snapshot' if snapshot else 'cumulative'}
    base = Path(filesystem_path(root or workspace.root / '普通导出'))
    explicit = root is not None
    if read_json(base / MARKER) == config:
        return base, config, False
    if not snapshot and old_export_matches(base, client, format, scope, selected):
        return base, config, True
    if (base / MARKER).exists() or (base / incremental_export._STATE).exists():
        base = base.parent
    if not snapshot:
        parents = (base,) if explicit else (base, Path(filesystem_path(workspace.root)))
        for parent in parents:
            for candidate in sorted(parent.iterdir()) if parent.is_dir() else ():
                if not candidate.is_dir() or candidate.is_symlink():
                    continue
                marker = read_json(candidate / MARKER)
                if marker == config:
                    return candidate, config, False
                if marker is None and old_export_matches(candidate, client, format, scope, selected):
                    return candidate, config, True
    name = (batch_export.safe_name(tag)[:32].rstrip(' .') if tag else f'{len(selected)} 个会话')
    prefix = '滚动快照' if snapshot else '归档'
    directory = f'{prefix}_{name}_{format}_{digest(config)[:16]}'
    candidate = base / directory
    if candidate.is_dir() and read_json(candidate / MARKER) is None and any(candidate.iterdir()):
        candidate = base / batch_export.unique_dir(base, directory)
    return candidate, config, False


def old_record_fields(row):
    sender = row.get('sender_display') or row.get('sender_username') or ''
    kind = row.get('kind') or message_content.extract(row)['kind']
    fields = {'sender': sender, 'sender_id': row.get('sender_username') or '',
              'role': 'self' if row.get('is_mine') else 'system' if kind == 'system' else 'other',
              'kind': kind, 'time': row.get('time_str') or message_content.fmt_time(row.get('create_time')),
              'extra': row.get('extra') or {}}
    if row.get('attachment'):
        fields['attachment'] = {k: v for k, v in row['attachment'].items() if k != 'path'}
    if kind in {'image', 'video', 'voice', 'sticker'}:
        fields['media'] = {key: row[key] for key in ('local_id', 'local_type', 'message_content',
                                                    'packed_info_data', 'table_name') if key in row}
    return fields


def migrate_legacy(workspace, account, root, path, wxid, title, now):
    key = sha256(wxid.encode('utf-8')).hexdigest()
    source = read_json(root / '.wx-sessions' / f'{key}.json')
    if not source or not source.get('messages'):
        return None
    entry = source.get('item') or read_json(root / '.wx-sessions' / f'{key}.entry')
    if not entry:
        return None
    assets = {}
    with workspace.database.connect(write=True) as conn:
        conn.execute("""
            INSERT INTO sessions VALUES (?, ?, ?)
            ON CONFLICT(account, wxid) DO UPDATE SET title=excluded.title
            """, (account, wxid, title))
        lower, upper = now, 0
        index_after = workspace.ingest.latest_sequence(conn)
        for old in source['messages'].values():
            row = old['row']
            sent = timestamp(row.get('create_time'))
            message_id, server = identity(wxid, row)
            value = fingerprint(row)
            if not server and row.get('table_name') and not row.get('shard_name'):
                same = conn.execute(
                    'SELECT id FROM messages WHERE account=? AND wxid=? AND sent_at=? AND fingerprint=? LIMIT 2',
                    (account, wxid, sent, value)).fetchall()
                if len(same) == 1:
                    message_id = same[0]['id']
                else:
                    conn.execute('INSERT OR IGNORE INTO legacy_aliases VALUES (?,?,?,?,NULL)',
                                 (account, message_id, message_id, value))
            media = {field: row[field] for field in ('_md_image', 'image_file')
                     if valid_filename(row.get(field))}
            attachment = row.get('attachment') or {}
            if attachment.get('path'):
                media['attachment'] = attachment
            if media:
                assets[message_id] = media
            lower = min(lower, sent)
            upper = max(upper, sent)
            if conn.execute('SELECT 1 FROM messages WHERE account=? AND id=?',
                            (account, message_id)).fetchone():
                continue
            body = old_record_fields(row)
            status = 'recalled' if old.get('recalled') else (
                'missing' if old.get('misses', 0) >= 2 else 'present')
            workspace.ingest.save_version(conn, account, wxid, message_id, sent, now, server,
                                          value, None, status, 'baseline',
                                          row.get('text') or '', json_row(body))
        workspace.ingest.index_versions(conn, index_after)
        cursor = conn.execute('SELECT max(seq) FROM versions WHERE account=? AND wxid=?',
                              (account, wxid)).fetchone()[0]
        write_json(root / ENTRIES / f'{key}.json', entry)
        if assets:
            write_json(root / ENTRIES / f'{key}.assets', assets)
        conn.execute('INSERT OR IGNORE INTO archive_ranges VALUES (?, ?, ?, ?, ?, ?)',
                     (account, path, wxid, lower, upper + 1, cursor or 0))
    return entry


def valid_filename(value):
    return value and isinstance(value, str) and Path(value).name == value and value not in {'.', '..'}


def status_text(row):
    return {'missing': '（微信本地已确认找不到，保留原文）',
            'recalled': '（已撤回，保留原文）'}.get(row['status'], '')


def compatibility(row):
    old = dict(row, _wx_export_id=row['id'], create_time=row['sent_at'], time_str=row['time'],
               sender_raw=row['sender_id'], sender_display=row['sender'], is_mine=row['role'] == 'self')
    old.update(old.pop('media', {}))
    status = status_text(row)
    if status:
        old['text'] += ' ' + status
    return old


def restore_asset(row, assets):
    if old := assets.get(row['id']):
        for field in ('_md_image', 'image_file'):
            if old.get(field):
                row[field] = old[field]
        if old.get('attachment'):
            row['attachment'] = old['attachment'] | dict(row.get('attachment', {}))
    return row


def prepare_copy(row, folder, source_root):
    attachment = row.get('attachment')
    if not attachment or not attachment.get('source_path') or attachment.get('status') != 'available':
        return row
    source = Path(filesystem_path(attachment['source_path']))
    try:
        root = Path(filesystem_path(source_root)).resolve() if source_root else None
        source = source.resolve()
        if not root or not source.is_relative_to(root) or not source.is_file():
            return row
        stat = source.stat()
        prefix = digest([display_path(source), stat.st_size, stat.st_mtime_ns])[:16]
        relative = Path(folder[1]) / prefix / source.name
        target = folder[0] / relative
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f'.copying-{prefix}.tmp')
            try:
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        row['attachment'] = dict(attachment, mode='copy', path=relative.as_posix())
    except OSError:
        row['attachment'] = dict(attachment, status='error')
    return row


def add_images(client, root, folder, fmt, wxid, stable_base, rows, assets, check):
    """Bound media decoding buffers while keeping the existing Markdown image numbers."""
    if not source_dir(client) or fmt not in batch_export.IMAGE_FORMATS:
        return
    image_rows = (row for row in rows if row['kind'] == 'image' and row.get('media') and
                  not assets.get(row['id'], {}).get('_md_image' if fmt == 'md' else 'image_file'))
    highest = max((int(md_exporter._image_no(item['_md_image'])) for item in assets.values()
                   if str(md_exporter._image_no(item.get('_md_image', ''))).isdigit()), default=0)
    while page := list(islice(image_rows, 12)):
        check()
        prepared = [compatibility(row) for row in page]
        with TemporaryDirectory(prefix='.images-', dir=root) as tmp:
            batch_export._resolve_images(client, source_dir(client), prepared, tmp, wxid)
            for row in prepared:
                name = row.get('image_file')
                if not valid_filename(name):
                    continue
                image = Path(tmp) / '图片' / name
                if fmt == 'md':
                    highest += 1
                    prefix = md_exporter._image_prefix(stable_base)
                    filename = f'{prefix}_{highest:04d}{image.suffix}'
                    target = root / f'{stable_base}_图片' / filename
                    asset = {'_md_image': filename}
                else:
                    target = folder / '图片' / name
                    asset = {'image_file': name}
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    os.replace(image, target)
                assets.setdefault(row['id'], {}).update(asset)


def append_events(conn, root, path, account, wxid, start, end, cursor):
    events = conn.execute(VERSIONS + """
          WHERE v.account=? AND v.wxid=? AND v.sent_at>=? AND v.sent_at<?
            AND v.seq>? AND v.action NOT IN ('added','baseline') ORDER BY v.seq
          """, (account, wxid, start, end, cursor))
    first = events.fetchone()
    if first is None:
        return 0
    seen = cursor
    log = root / LOG
    count = 0
    with atomic_text(log) as file:
        if log.is_file():
            with log.open(encoding='utf-8') as previous:
                for line in previous:
                    if not line.strip():
                        continue
                    file.write(line.rstrip('\r\n') + '\n')
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if record.get('workspace') == path and record.get('chat_id') == wxid:
                        seen = max(seen, int(record.get('revision') or 0))
        def write(source):
            if source['seq'] <= seen:
                return 0
            canonical = decode(source)
            before = conn.execute('SELECT text FROM versions WHERE account=? AND id=? AND version=?',
                                  (account, canonical['id'], canonical['version'] - 1)).fetchone()
            file.write(json_row({
                'event': canonical['action'], 'chat_id': wxid, 'message_id': canonical['id'],
                'version': canonical['version'], 'message_time': canonical['time'],
                'recorded_at': datetime.fromtimestamp(canonical['observed_at']).astimezone().isoformat(),
                'before': before['text'] if before else None, 'after': canonical['text'],
                'status': canonical['status'], 'workspace': path, 'revision': source['seq'],
            }) + '\n')
            return 1
        count += write(first)
        count += sum(write(row) for row in events)
    return count


def markdown_revision(path):
    if path.is_file():
        with path.open(encoding='utf-8') as stream:
            for line in islice(stream, 12):
                if match := re.fullmatch(r'<!-- WeChatExportPlus revision ([0-9]+) -->', line.rstrip()):
                    return int(match[1])
    return None


def markdown_output(path, rows, item, start, end, revision, append_body):
    safe_title = item['title'].replace('\n', ' ').replace('\r', ' ')
    with atomic_text(path) as stream:
        stream.write(f"# {safe_title}\n\n- 消息数：{item['count']} 条\n"
                     f"- 最近更新：{item['updated_at']}\n")
        if start is not None and end is not None:
            stream.write(f'- 消息时间：{datetime.fromtimestamp(start).date()} ～ '
                         f'{datetime.fromtimestamp(end).date()}\n')
        if item['images']:
            stream.write(f"- 图片文件夹：{item['dir']}_图片\n")
        stream.write(f'\n<!-- WeChatExportPlus revision {revision} -->\n\n---\n\n')
        if append_body:
            with path.open(encoding='utf-8') as old:
                for line in old:
                    if line == '---\n':
                        old.readline()
                        break
                shutil.copyfileobj(old, stream, length=1 << 16)
        for record in rows:
            if record.get('_md_image'):
                record['text'] = f"[图片{md_exporter._image_no(record['_md_image'])}]" + status_text(record)
            line = ai_exporter.render_text(record, with_image_path=False)
            if line:
                stream.write(line.replace('\n', '\n    ') + '\n')


def body_output(fmt, rows, folder, chat, first, last, revision, append_body):
    if fmt == 'md':
        main = f"{chat['dir']}.md"
        markdown_output(folder / main, rows, chat, first, last, revision, append_body)
        return main
    folder.mkdir(parents=True, exist_ok=True)
    if fmt in {'ai', 'jsonl'}:
        with atomic_text(folder / '对话.jsonl') as data, atomic_text(folder / '对话.txt') as plain:
            for row in rows:
                records = ai_exporter.build_records([row], chat)
                if records:
                    record = dict(records[0], version=row['version'], status=row['status'])
                    data.write(json_row(record) + '\n')
                    plain.write(record['render'] + '\n')
        return '对话.txt'
    if fmt == 'txt':
        with atomic_text(folder / '对话.txt') as file:
            for row in rows:
                line = ai_exporter.render_text(row, with_image_path=False)
                if line:
                    file.write(line + '\n')
        return '对话.txt'
    if fmt == 'json':
        separator = ''
        with atomic_text(folder / '对话.json') as file:
            file.write('[\n')
            for row in rows:
                file.write(separator + json_row(row))
                separator = ',\n'
            file.write('\n]\n')
        return '对话.json'
    if fmt == 'csv':
        with atomic_text(folder / '对话.csv') as file:
            file.write('\ufeff')
            writer = csv.writer(file)
            writer.writerow(['时间', '发言人', '类型', '内容', '附件', '消息 ID'])
            for row in rows:
                writer.writerow([row['time'], row['sender'], row['kind'], row['text'],
                                 attachment_text(row.get('attachment')), row['id']])
        return '对话.csv'
    with TemporaryDirectory(prefix='.rendering-', dir=folder.parent) as temp:
        rendered = batch_export._export_one(fmt, list(rows), temp, chat)
        for file in Path(temp).iterdir():
            if file.is_file():
                os.replace(file, folder / file.name)
        return rendered['main']


def render_session(workspace, conn, account, client, root, path, wxid, title, format, start, end,
                   snapshot, copy_attachments, now, old, should_cancel):
    key = sha256(wxid.encode('utf-8')).hexdigest()
    entry_path = root / ENTRIES / f'{key}.json'
    asset_path = entry_path.with_suffix('.assets')
    entry = read_json(entry_path)
    query = ' WHERE m.account=? AND m.wxid=? AND m.sent_at>=? AND m.sent_at<?'
    params = (account, wxid, start, end)
    cursor = old['cursor'] if old else 0
    stable_base = (entry['dir'] if entry and valid_filename(entry.get('dir'))
                   else f'{batch_export.safe_name(title)[:48].rstrip(" .")}_{key[:8]}')
    entry_main = entry.get('main', '') if entry else ''
    folder = root if format == 'md' else root / stable_base
    mode = 'copy' if copy_attachments else 'reference'
    if (old and entry and old['start'] == start and entry.get('title') == title
            and entry.get('attachment_mode', 'reference') == mode and valid_filename(entry_main)
            and (folder / entry_main).is_file()
            and not conn.execute('SELECT 1 FROM messages m' + query + ' AND m.seq>? LIMIT 1',
                                 (*params, cursor)).fetchone()):
        conn.execute('UPDATE archive_ranges SET end=? WHERE account=? AND path=? AND wxid=?',
                     (end, account, path, wxid))
        return entry, 0, 0, False
    count, latest, first, last = conn.execute(
        'SELECT count(*), COALESCE(max(m.seq), 0), min(m.sent_at), max(m.sent_at) FROM messages m' +
        query, params).fetchone()
    added = conn.execute(
        "SELECT count(*) FROM messages m JOIN versions v ON v.seq=m.seq" + query +
        " AND m.seq>? AND v.action IN ('added','baseline')", (*params, cursor)).fetchone()[0]
    event_count = append_events(conn, root, path, account, wxid, start, end, cursor) if old else 0
    render = (not entry or latest > cursor or (old and old['start'] != start)
              or entry.get('count') != count or entry.get('title') != title
              or entry.get('attachment_mode', 'reference') != mode
              or not valid_filename(entry_main) or not (folder / entry_main).is_file())
    if render:
        assets = read_json(asset_path, {})
        append_body = False
        if (format == 'md' and old and entry and old['start'] == start and old['end'] <= end
                and entry.get('attachment_mode', 'reference') == mode and entry.get('last_sent') is not None
                and valid_filename(entry_main) and count == entry.get('count', 0) + added
                and latest > cursor and markdown_revision(folder / entry_main) == cursor):
            earliest, changed = conn.execute(
                "SELECT min(m.sent_at), count(*) FROM messages m" + query + " AND m.seq>?",
                (*params, cursor)).fetchone()
            append_body = changed == added and earliest > entry['last_sent']
        body_filter = query + ' AND m.seq>?' if append_body else query
        body_params = (*params, cursor) if append_body else params
        # Decode only messages whose saved versions changed, except when creating
        # the initial media projection. Deferred, unavailable images keep their text.
        if format in batch_export.IMAGE_FORMATS and source_dir(client):
            image_rows = (decode(row) for row in conn.execute(
                CURRENT + query + " AND json_extract(v.body, '$.kind')='image'"
                " AND m.seq>? ORDER BY m.sent_at,m.id", (*params, cursor)))
            add_images(client, root, folder, format, wxid, stable_base, image_rows, assets,
                       lambda: check_cancel(should_cancel))
        n_images = sum(bool(item.get('image_file') or item.get('_md_image')) for item in assets.values())
        item = {'wxid': wxid, 'title': title, 'dir': stable_base, 'file_base': stable_base,
                'count': count, 'images': n_images, 'is_group': wxid.endswith('@chatroom'),
                'updated_at': datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds'),
                'attachment_mode': mode, 'last_sent': last}
        target = (folder, f'{stable_base}_附件' if format == 'md' else '附件')
        def records():
            messages = conn.execute(CURRENT + body_filter + ' ORDER BY m.sent_at,m.id', body_params)
            for source_row in messages:
                check_cancel(should_cancel)
                row = decode(source_row)
                restore_asset(row, assets)
                if copy_attachments:
                    prepare_copy(row, target, source_dir(client))
                if (attachment := row.get('attachment')) and attachment.get('path'):
                    backup = (folder / attachment['path']).resolve()
                    if backup.is_relative_to(folder.resolve()) and backup.is_file():
                        conn.execute('INSERT OR IGNORE INTO archive_attachments VALUES (?,?,?,?)',
                                     (account, row['id'], row['version'], display_path(backup)))
                yield compatibility(row)
        item['main'] = body_output(format, records(), folder, item, first, last, latest, append_body)
        write_json(entry_path, item)
        if assets:
            write_json(asset_path, assets)
        entry = item
    conn.execute("""
        INSERT INTO archive_ranges VALUES (?,?,?,?,?,?)
        ON CONFLICT (account,path,wxid) DO UPDATE SET start=excluded.start,end=excluded.end,
            cursor=max(archive_ranges.cursor,excluded.cursor)
        """, (account, path, wxid, start, end, latest))
    return entry, added, event_count, render


def export_archive(workspace, account, client, selected, start, format, root, tag, snapshot,
                   copy_attachments, progress, now, should_cancel):
    if format not in {*batch_export.FORMATS, 'jsonl'}:
        raise ValueError(f'未知导出格式 {format}')
    target, config, legacy = output_path(workspace, account, client, selected, format, root, tag, snapshot)
    if target.is_symlink() or (hasattr(target, 'is_junction') and target.is_junction()):
        raise ValueError('请选择实际的归档目录。')
    target.mkdir(parents=True, exist_ok=True)
    path = display_path(target)
    result = {'root': path, 'format': format, 'total': len(selected), 'ok': [],
              'failed': [], 'unchanged': [], 'added': 0, 'events': 0, 'baselines': 0,
              'cancelled': False, 'snapshot': snapshot}
    with incremental_export._lock_archive(target):
        existing = read_json(target / MARKER)
        if existing is not None and existing != config:
            raise ValueError('这个目录属于其他微信账号或归档')
        if legacy:
            incremental_export._publish(target)
        if existing is None:
            write_json(target / MARKER, config)
        for index, (wxid, title) in enumerate(selected.items(), 1):
            if progress:
                progress(index, len(selected), title)
            with workspace.chat_lock[account, wxid]:
                try:
                    check_cancel(should_cancel)
                    with workspace.database.connect() as conn:
                        old = conn.execute('SELECT * FROM archive_ranges WHERE account=? AND path=? AND wxid=?',
                                           (account, path, wxid)).fetchone()
                    if old is None and (legacy or (target / incremental_export._STATE).exists()):
                        migrate_legacy(workspace, account, target, path, wxid, title, now)
                        with workspace.database.connect() as conn:
                            old = conn.execute('SELECT * FROM archive_ranges WHERE account=? AND path=? AND wxid=?',
                                               (account, path, wxid)).fetchone()
                    output_start = min(start, old['start']) if old and not snapshot else start
                    with workspace.database.connect() as conn:
                        tracked = conn.execute('SELECT last_sync FROM tracking WHERE account=? AND wxid=?',
                                               (account, wxid)).fetchone()
                    recently_tracked = (tracked and tracked['last_sync'] is not None and
                                        0 <= now - tracked['last_sync'] <= 45)
                    observed_end = workspace.ingest.sync(
                        account, client, wxid, title, start if legacy else output_start,
                        now + 1, now, force=bool(old and not recently_tracked), verify_old=True,
                        reuse_recent=bool(recently_tracked), should_cancel=should_cancel)
                    output_end = min(now + 1, observed_end)
                    if old and not snapshot:
                        output_end = max(old['end'], output_end)
                    with workspace.database.connect(write=True) as conn:
                        item, added, events, rendered = render_session(
                            workspace, conn, account, client, target, path, wxid, title, format,
                            output_start, output_end, snapshot, copy_attachments, now, old, should_cancel)
                    result['added'] += added
                    result['events'] += events
                    result['baselines'] += int(old is None)
                    if rendered:
                        result['ok'].append(item)
                    else:
                        result['unchanged'].append(wxid)
                except batch_export.Cancelled:
                    result['cancelled'] = True
                    break
                except Exception as exc:
                    result['failed'].append({'wxid': wxid, 'title': title, 'error': str(exc)})
        items = {item['wxid']: item for directory in (target / '.wx-sessions', target / ENTRIES)
                 for entry in directory.glob('*.entry' if directory.name == '.wx-sessions' else '*.json')
                 if (item := read_json(entry))}
        histories = sorted(entry.name for entry in target.iterdir()
                           if re.fullmatch(r'批次_\d{8}_\d{4}(?:_\d+)?', entry.name)
                           and (entry / INDEX).is_file())
        document = index_exporter.build_document(
            target, list(items.values()), 'ai' if format == 'jsonl' else format,
            result['cancelled'], incremental=not snapshot, legacy_batches=histories,
            change_log=LOG if (target / LOG).is_file() else '')
        index = target / INDEX
        if not index.is_file() or index.read_text(encoding='utf-8') != document:
            with atomic_text(index) as stream:
                stream.write(document)
    return result
