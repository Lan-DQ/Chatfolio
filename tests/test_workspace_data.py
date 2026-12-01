"""Contracts shared by normal export, tracking, and calendar evidence lookups."""
from datetime import datetime
import json
from pathlib import Path

import pytest

from workspace_data import Workspace
from workspace_data.workspace import REFRESH_INTERVAL
import batch_export


NOW = 1_780_000_000
ROOM = 'project@chatroom'
OTHER = 'social@chatroom'
TOPIC = {'wxid': ROOM, 'title': '项目讨论'}
SOCIAL = {'wxid': OTHER, 'title': '社团群'}


def msg(local_id, sent_at, text, *, kind=1, server=None):
    return dict(local_id=local_id, create_time=sent_at, local_type=kind, message_content=text,
                sender_username='张同学', server_id=str(server or local_id), shard_name='message_0.db')


class Source:
    def __init__(self, rows=()):
        self.rows = {ROOM: list(rows)}
        self.scans = []
        self.source_dir = ''

    def get_message_range(self, wxid, start, end):
        self.scans.append((wxid, start, end))
        rows = [row for row in self.rows.get(wxid, []) if start <= row['create_time'] < end]
        for i in range(0, len(rows), 2):
            yield rows[i:i + 2]

    def get_messages(self, wxid, limit, offset):
        return self.rows.get(wxid, [])[offset:offset + limit]

    def get_count(self, wxid):
        return len(self.rows.get(wxid, []))

    def get_display_names(self, ids):
        return {}


def logs(root):
    return [json.loads(line) for line in (Path(root) / '消息变更.jsonl').read_text(
        encoding='utf-8').splitlines()]


def test_shared_range_and_archives(tmp_path):
    source = Source([msg(1, NOW - 20, '请星期四交提案'), msg(2, NOW - 200, '太早了')])
    data = Workspace(tmp_path / 'data')
    archive = data.export('a', source, [TOPIC], NOW - 100, now=NOW)
    assert archive['added'] == 1
    assert not archive['failed']
    assert '普通导出' in archive['root']
    assert data.search('a', '星期四')[0]['title'] == '项目讨论'
    assert data.search('b', '星期四') == []
    data.begin_tracking('a', [TOPIC], NOW - 100, now=NOW)
    first = data.refresh('a', source, ROOM, now=NOW + 10)
    assert len(source.scans) == 1
    assert first['added'] == 1 and first['events'] == 0
    assert first['next_due'] == NOW + 10 + REFRESH_INTERVAL
    assert not data.list_batches('b')
    row = data.batch_messages('a', first['batch_id'])[0]
    assert row['text'] == '请星期四交提案'
    assert row['title'] == '项目讨论'
    data.fail_batch('a', first['batch_id'], '连接错误')
    assert data.list_batches('a')[0]['attempts'] == 1
    data = Workspace(tmp_path / 'data')
    assert data.finish_batch('a', first['batch_id'], {'count': 1}, now=NOW + 11)
    assert data.tracking('a')[0]['analyzed_through'] == NOW - 20
    assert data.list_batches('a') == []
    tracked_file = Path(first['root']) / f'{datetime.fromtimestamp(NOW - 20):%Y-%m-%d}.jsonl'
    assert json.loads(tracked_file.read_text(encoding='utf-8'))['id'] == row['id']
    same = data.export('a', source, [TOPIC], NOW - 40, now=NOW + 20)
    assert same['root'] == archive['root']
    assert same['unchanged'] == [ROOM]
    assert len(source.scans) == 1


def test_range_expansion_only_batches_previous_unseen_versions(tmp_path):
    source = Source([msg(1, NOW - 30, '新通知'), msg(2, NOW - 300, '历史通知')])
    data = Workspace(tmp_path / 'data')
    data.begin_tracking('a', [TOPIC], NOW - 100, now=NOW)
    recent = data.refresh('a', source, ROOM, now=NOW)
    assert data.finish_batch('a', recent['batch_id'], {}, now=NOW)
    data.begin_tracking('a', [TOPIC], NOW - 600, now=NOW + 1)
    historical = data.refresh('a', source, ROOM, now=NOW + 1)
    assert [row['text'] for row in data.batch_messages('a', historical['batch_id'])] == ['历史通知']
    source.rows[ROOM][1] = dict(source.rows[ROOM][1], message_content='历史通知更正')
    new_version = data.refresh('a', source, ROOM, now=NOW + 2)
    assert [row['text'] for row in data.batch_messages('a', new_version['batch_id'])] == ['历史通知更正']
    versions = [(row['id'], row['version']) for batch in data.list_batches('a', status=None)
                for row in data.batch_messages('a', batch['id'])]
    assert len(versions) == len(set(versions)) == 3


def test_versions_missing_recall_and_restore(tmp_path):
    initial = msg(1, NOW - 20, '交提案')
    missed = msg(2, NOW - 30, '填写报名表')
    source = Source([initial, missed])
    data = Workspace(tmp_path / 'data')
    data.begin_tracking('a', [TOPIC], NOW - 100, now=NOW)
    first = data.refresh('a', source, ROOM, now=NOW)
    data.finish_batch('a', first['batch_id'], {}, now=NOW)
    first_row, second_row = data.batch_messages('a', first['batch_id'])
    archive = data.export('a', source, [TOPIC], NOW - 100, now=NOW)
    assert archive['events'] == 0
    source.rows[ROOM] = [dict(initial, message_content='提案延至周五')]
    changed = data.refresh('a', source, ROOM, now=NOW + 1)
    assert changed['events'] == 1
    assert data.message('a', first_row['id'])['status'] == 'present'
    source.rows[ROOM].append(msg(3, NOW + 2, '新公告'))
    further = data.refresh('a', source, ROOM, now=NOW + 2)
    assert further['count'] == 2
    assert data.message('a', first_row['id'])['status'] == 'missing'
    assert data.message('a', second_row['id'], version=1)['text'] == '交提案'
    source.rows[ROOM].append(missed)
    notice = '<sysmsg type="revokemsg"><revokemsg><newmsgid>1</newmsgid>' \
             '<replacemsg>某人撤回了一条消息</replacemsg></revokemsg></sysmsg>'
    source.rows[ROOM].append(msg(4, NOW + 3, notice, kind=10000))
    end = data.refresh('a', source, ROOM, now=NOW + 3)
    assert end['count'] == 3
    assert data.message('a', first_row['id'])['status'] == 'present'
    assert data.message('a', second_row['id'])['status'] == 'recalled'
    update = data.export('a', source, [TOPIC], NOW - 100, now=NOW + 4)
    assert update['events'] == 4
    assert [item['event'] for item in logs(update['root'])] == ['edited', 'missing', 'restored', 'recalled']
    assert data.context('a', second_row['id'])[1]['text'] == '提案延至周五'


def test_pause_resume_and_independent_scopes(tmp_path):
    source = Source([msg(1, NOW - 1, '过去')])
    source.rows[OTHER] = [msg(1, NOW - 2, '另一个会话')]
    data = Workspace(tmp_path / 'data')
    data.begin_tracking('a', [TOPIC, SOCIAL], NOW - 10, now=NOW)
    data.begin_tracking('b', [TOPIC], NOW - 10, now=NOW)
    data.refresh('a', source, ROOM, now=NOW)
    assert data.tracking('b')[0]['last_sync'] is None
    assert next(row for row in data.tracking('a') if row['wxid'] == OTHER)['last_sync'] is None
    data.set_paused('a', ROOM, True, now=NOW + 1)
    assert not data.list_batches('a')
    source.rows[ROOM] += [msg(2, NOW + 3, '暂停中')]
    assert data.refresh('a', source, ROOM, now=NOW + 5)['skipped']
    data.set_paused('a', ROOM, False, from_now=True, now=NOW + 5)
    source.rows[ROOM] += [msg(3, NOW + 6, '恢复后')]
    batch = data.refresh('a', source, ROOM, now=NOW + 6)
    assert [row['text'] for row in data.batch_messages('a', batch['batch_id'])] == ['恢复后']
    same = data.export('a', source, [TOPIC], NOW - 10, tag='工作', now=NOW + 6)
    changed = data.export('a', source, [TOPIC, SOCIAL], NOW - 10, tag='工作', now=NOW + 6)
    distinct = data.export('a', source, [TOPIC, SOCIAL], NOW - 10, now=NOW + 6)
    another = data.export('b', source, [TOPIC], NOW - 10, tag='工作', now=NOW + 6)
    snapshot = data.export('a', source, [TOPIC, SOCIAL], NOW, snapshot=True, now=NOW + 6)
    assert same['root'] == changed['root']
    assert len({same['root'], distinct['root'], another['root'], snapshot['root']}) == 4
    assert snapshot['root'] != data.export('a', source, [TOPIC, SOCIAL], NOW, now=NOW + 6)['root']


def test_migrates_legacy_archive_in_place(tmp_path):
    source = Source([msg(1, NOW - 200, '保留的历史信息'), msg(2, NOW - 2, '新消息')])
    existing = batch_export.export_sessions(source, '', [TOPIC], 'md', tmp_path,
                                           incremental=True, prompt='', resolve_images=False)
    target = Path(existing['root'])
    original = next(target.glob('*.md'))
    (target / '另存的资料.txt').write_text('不能覆盖', encoding='utf-8')
    source.rows[ROOM] = [msg(3, NOW, '补充')]
    data = Workspace(tmp_path / 'data')
    upgraded = data.export('a', source, [TOPIC], NOW - 10, root=str(target), now=NOW)
    assert upgraded['root'] == str(target)
    assert not upgraded['failed']
    assert upgraded['events'] == 0
    output = original.read_text(encoding='utf-8')
    assert all(text in output for text in ('保留的历史信息', '新消息', '补充'))
    assert (target / '另存的资料.txt').read_text(encoding='utf-8') == '不能覆盖'


def test_retries_failed_file_materialization(tmp_path, monkeypatch):
    import workspace_data.workspace as implementation
    data = Workspace(tmp_path / 'data')
    data.begin_tracking('a', [TOPIC], 0, now=NOW)
    source = Source([msg(1, NOW - 1, '提交')])
    original = implementation.atomic_text
    def blocked(path):
        raise OSError('磁盘不可写')
    monkeypatch.setattr(implementation, 'atomic_text', blocked)
    with pytest.raises(OSError):
        data.refresh('a', source, ROOM, now=NOW)
    assert not data.list_batches('a')
    monkeypatch.setattr(implementation, 'atomic_text', original)
    retry = data.refresh('a', source, ROOM, now=NOW + 1)
    assert retry['count'] == 1
    assert len(source.scans) == 1
    assert data.refresh('a', source, ROOM, now=NOW + 2)['count'] == 0

def test_append_recovery_and_keyset_order(tmp_path):
    rows = [msg(1, NOW - 2, '第一段'), msg(2, NOW - 2, '第二段')]
    source = Source(rows)
    data = Workspace(tmp_path / 'data')
    first = data.export('a', source, [TOPIC], 0, now=NOW)
    target = Path(first['root'])
    entry = next((target / '.workspace-sessions').glob('*.json'))
    original_entry = entry.read_bytes()
    body = next(target.glob('*.md'))
    from workspace_data.archive import markdown_revision
    initial_cursor = markdown_revision(body)
    rows.append(msg(3, NOW + 1, '后续追加'))
    source.rows[ROOM] = rows
    result = data.export('a', source, [TOPIC], 0, now=NOW + 1)
    assert result['added'] == 1 and not result['failed']
    assert markdown_revision(body) > initial_cursor
    generated = body.read_text(encoding='utf-8')
    assert generated.count('后续追加') == 1
    # Restore prior metadata while keeping the successfully replaced file.
    # A replay after that interruption must rebuild instead of appending twice.
    entry.write_bytes(original_entry)
    with data.database.connect(write=True) as conn:
        conn.execute('UPDATE archive_ranges SET cursor=?,end=? WHERE wxid=?',
                     (initial_cursor, NOW + 1, ROOM))
    result = data.export('a', source, [TOPIC], 0, now=NOW + 1)
    assert not result['failed']
    assert body.read_text(encoding='utf-8') == generated
    data.begin_tracking('a', [TOPIC], 0, now=NOW)
    refresh = data.refresh('a', source, ROOM, now=NOW + 1)
    pages = list(data.batch_pages('a', refresh['batch_id'], page_size=1))
    assert len(pages) == 3
    assert [page[0]['sent_at'] for page in pages] == [NOW - 2, NOW - 2, NOW + 1]
    assert list(data.batch_pages('other', refresh['batch_id'], page_size=1)) == []


def test_attachment_default_reference_and_opt_in_backup(tmp_path):
    source_path = tmp_path / 'wechat'
    month = datetime.fromtimestamp(NOW - 10).strftime('%Y-%m')
    attachment = source_path / 'msg' / 'file' / month / '项目.pptx'
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b'test')
    xml = ('<msg><appmsg><title>项目.pptx</title><type>6</type><appattach>'
           '<totallen>4</totallen><filename>项目.pptx</filename></appattach></appmsg></msg>')
    source = Source([msg(1, NOW - 10, xml, kind=49)])
    source.source_dir = str(source_path)
    data = Workspace(tmp_path / 'data')
    first = data.export('a', source, [TOPIC], 0, now=NOW)
    root = Path(first['root'])
    assert not first['failed']
    assert not list(root.rglob('*.pptx'))
    assert str(attachment) in next(root.glob('*.md')).read_text(encoding='utf-8')
    row = data.find_attachments('a', query='项目')[0]
    assert row['attachment']['source_path'] == str(attachment)
    backup = data.export('a', source, [TOPIC], 0, copy_attachments=True, now=NOW + 1)
    assert backup['root'] == first['root']
    preserved = next(root.rglob('*.pptx'))
    assert preserved.read_bytes() == b'test'
    attachment.unlink()
    after = data.message('a', row['id'], row['version'])
    assert after['attachment']['source_path'] == str(preserved)
    assert after['attachment']['original_source_path'] == str(attachment)

