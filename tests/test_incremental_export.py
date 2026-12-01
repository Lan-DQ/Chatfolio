# -*- coding: utf-8 -*-
"""验证增量导出入口、归档内容和失败后的重试。"""
import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest

from test_batch_export import FakeWCDB, be, msg
from export_paths import display_path, filesystem_path
import incremental_export as ie


GROUP = 'a@chatroom'
OTHER = 'b@chatroom'
SESSIONS = [{'wxid': GROUP, 'title': '规划群'}, {'wxid': OTHER, 'title': '另一个群'}]


class PagedWCDB(FakeWCDB):
    def __init__(self, data=None):
        super().__init__(data)
        self.calls = []

    def get_messages(self, wxid, limit=0, offset=0):
        self.calls.append((wxid, limit, offset))
        rows = self.data.get(wxid, [])
        return rows[offset:offset + limit] if limit else rows[offset:]


def run(client, output, sessions=SESSIONS[:1], fmt='json', **options):
    return be.export_sessions(client, '', sessions, fmt, output, incremental=True,
                              resolve_images=False, prompt='', **options)


def record(text, lid, ts='1700000000', table='Msg_a'):
    return dict(msg(1, text, ts=ts, lid=lid), table_name=table)


def exported_messages(result, chat='规划群'):
    path = Path(result['root']) / chat / '对话.json'
    return [row['text'] for row in json.loads(path.read_text(encoding='utf-8'))]


def events(result):
    path = Path(result['root']) / ie._LOG
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def test_merges_only_difference_into_original_path(tmp_path, monkeypatch):
    legacy = tmp_path / '导出_20260213_1430'
    legacy.mkdir()
    (legacy / '历史.md').write_text('历史导出', encoding='utf-8')
    client = PagedWCDB({GROUP: [record('旧消息', '1'), record('同一秒旧消息', '2')],
                        OTHER: [record('另一个群的历史', '1')]})
    first = run(client, tmp_path, SESSIONS)
    first_dir = Path(first['root'])
    first_file = first_dir / '规划群' / '对话.json'
    other_file = first_dir / '另一个群' / '对话.json'
    original = other_file.read_bytes(), other_file.stat().st_mtime_ns
    assert first['added'] == 3

    client.data[GROUP] += [
        record('同一秒新消息', '3'),
        record('同步补回的旧时间消息', '4', ts='1699999999'),
        record('其他分表相同 local_id', '1', table='Msg_b'),
    ]
    prepared = be.message_content.prepare
    rendered = []

    def track_prepare(rows, *args):
        rendered.extend(row['message_content'] for row in rows)
        return prepared(rows, *args)

    monkeypatch.setattr(be.message_content, 'prepare', track_prepare)
    renamed = {'wxid': GROUP, 'title': '已改名'}
    second = run(client, tmp_path, [SESSIONS[1], renamed])
    assert second['root'] == first['root']
    assert second['unchanged'] == [OTHER]
    assert second['added'] == 3
    assert second['events'] == 0
    assert '旧消息' not in rendered
    assert len(rendered) == 3
    combined = exported_messages(second)
    assert set(combined) == set(rendered) | {'旧消息', '同一秒旧消息'}
    assert combined[0] == '同步补回的旧时间消息'
    assert (other_file.read_bytes(), other_file.stat().st_mtime_ns) == original
    assert not (first_dir / '已改名').exists()
    assert not list(first_dir.glob('批次_*'))
    assert (legacy / '历史.md').read_text(encoding='utf-8') == '历史导出'

    index = Path(first['root']) / '导出清单.html'
    listing = index.read_text(encoding='utf-8')
    assert quote('规划群/对话.json') in listing
    assert '6 条消息' in listing
    mtime = index.stat().st_mtime_ns
    document_mtime = first_file.stat().st_mtime_ns
    files = set(Path(first['root']).iterdir())
    third = run(client, Path(first['root']), [renamed, SESSIONS[1]])
    assert third['added'] == third['events'] == 0 and not third['ok']
    assert set(Path(first['root']).iterdir()) == files
    assert index.stat().st_mtime_ns == mtime
    assert first_file.stat().st_mtime_ns == document_mtime


def test_paginates_and_deduplicates_overlapping_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(ie, '_PAGE_SIZE', 2)
    one, two, three = [record(str(i), str(i)) for i in range(1, 4)]
    client = PagedWCDB({GROUP: [one, two, two, three]})
    result = run(client, tmp_path)
    assert client.calls == [(GROUP, 2, 0), (GROUP, 2, 2), (GROUP, 2, 4)]
    assert exported_messages(result) == ['1', '2', '3']


def test_limit_then_full_run_adds_older_unexported_messages(tmp_path):
    client = PagedWCDB({GROUP: [record(str(i), str(i)) for i in range(4)]})
    assert run(client, tmp_path, limit=2)['added'] == 2
    result = run(client, tmp_path)
    assert result['added'] == 2
    assert exported_messages(result) == ['0', '1', '2', '3']


def test_failed_session_does_not_publish_partial_files_or_mark_messages(
        tmp_path, monkeypatch):
    client = PagedWCDB({GROUP: [record('甲', '1')], OTHER: [record('乙', '1')]})
    write_json = be._write_json

    def failing_write(rows, path, prompt=None):
        if Path(path).parent.name == '规划群':
            Path(path).write_text('不完整', encoding='utf-8')
            raise OSError('写入失败')
        return write_json(rows, path, prompt)

    monkeypatch.setattr(be, '_write_json', failing_write)
    partial = run(client, tmp_path, SESSIONS)
    assert partial['added'] == 1
    assert partial['failed'][0]['wxid'] == GROUP
    assert not (Path(partial['root']) / '规划群').exists()
    monkeypatch.setattr(be, '_write_json', write_json)
    retry = run(client, tmp_path, SESSIONS)
    assert retry['unchanged'] == [OTHER]
    assert exported_messages(retry) == ['甲']


def test_cancel_during_paging_does_not_commit_that_session(tmp_path):
    client = PagedWCDB({GROUP: [record('甲', '1')], OTHER: [record('乙', '1')]})
    cancelled = run(client, tmp_path, SESSIONS,
                    should_cancel=lambda: (OTHER, ie._PAGE_SIZE, 0) in client.calls)
    assert cancelled['cancelled'] and cancelled['added'] == 1
    assert run(client, tmp_path, SESSIONS)['added'] == 1


def test_index_is_rebuilt_after_interruption_following_commit(tmp_path, monkeypatch):
    client = PagedWCDB({GROUP: [record('甲', '1')]})
    write_index = ie._write_index

    def fail_index(*_args):
        raise OSError('清单写入失败')

    monkeypatch.setattr(ie, '_write_index', fail_index)
    with pytest.raises(OSError, match='清单写入失败'):
        run(client, tmp_path)
    monkeypatch.setattr(ie, '_write_index', write_index)
    result = run(client, tmp_path)
    assert not result['ok']
    assert '1 个会话 · 1 条消息' in (Path(result['root']) / ie._INDEX).read_text(
        encoding='utf-8')


def test_archive_rejects_concurrent_writers(tmp_path):
    client = PagedWCDB({GROUP: [record('甲', '1')]})
    archive = Path(run(client, tmp_path)['root'])
    with ie._lock_archive(archive):
        with pytest.raises(RuntimeError, match='正在进行'):
            run(client, tmp_path)


def test_accounts_and_formats_have_separate_baselines(tmp_path):
    client = PagedWCDB({GROUP: [record('甲', '1')]})
    client.source_dir = tmp_path / '账号甲'
    original = run(client, tmp_path)
    client.source_dir = tmp_path / '账号乙'
    second = run(client, tmp_path)
    markdown = run(client, tmp_path, fmt='md')
    assert len({item['root'] for item in (original, second, markdown)}) == 3
    assert original['added'] == second['added'] == markdown['added'] == 1


def test_edits_missing_and_restored_are_logged_without_deleting_history(tmp_path):
    client = PagedWCDB({GROUP: [record('15:00', '1'), record('群公告', '2')]})
    start = run(client, tmp_path)
    assert not (Path(start['root']) / ie._LOG).exists()
    client.data[GROUP] = [record('16:00', '1')]
    first = run(client, tmp_path)
    assert first['added'] == 0 and first['events'] == 2
    assert exported_messages(first) == ['16:00', '群公告']
    edited, absent = events(first)
    assert (edited['event'], edited['before'], edited['after']) == ('edited', '15:00', '16:00')
    assert absent['event'] == 'not_found'
    assert run(client, tmp_path, limit=1)['events'] == 0
    assert run(client, tmp_path)['events'] == 1
    assert events(first)[-1]['event'] == 'missing'
    assert run(client, tmp_path)['events'] == 0
    client.data[GROUP].append(record('群公告', '2'))
    assert run(client, tmp_path)['events'] == 1
    restored = events(first)[-1]
    assert restored['event'] == 'restored'
    assert restored['message_id'] == absent['message_id']


def test_incomplete_scan_does_not_record_missing_messages(tmp_path, monkeypatch):
    client = PagedWCDB({GROUP: [record('甲', '1'), record('乙', '2')]})
    first = run(client, tmp_path)
    client.data[GROUP].pop()
    monkeypatch.setattr(client, 'get_count', lambda _wxid: 2)
    assert run(client, tmp_path)['events'] == 0
    assert not (Path(first['root']) / ie._LOG).exists()


def test_first_export_keeps_historical_recalls_out_of_change_log(tmp_path):
    target = '123456789012345678'
    original = dict(record('原消息', '1'), server_id=target)

    def notice(server_id, local_id):
        xml = (f'<sysmsg type="revokemsg"><revokemsg><newmsgid>{server_id}'
               '</newmsgid><replacemsg>撤回了一条消息</replacemsg></revokemsg></sysmsg>')
        return dict(record(xml, local_id), local_type=10000)

    client = PagedWCDB({GROUP: [original, notice(target, '2'), notice('987', '3')]})
    baseline = run(client, tmp_path)
    assert baseline['baselines'] == 1
    assert baseline['added'] == 3 and baseline['events'] == 0
    assert not (Path(baseline['root']) / ie._LOG).exists()
    assert sum('撤回' in message for message in exported_messages(baseline)) == 2

    client.data[GROUP].append(notice('654', '4'))
    updated = run(client, tmp_path)
    assert updated['baselines'] == 0
    event, = events(updated)
    assert event['event'] == 'recall_notice'
    assert event['target_server_id'] == '654'


def test_explicit_recall_links_to_original_message(tmp_path):
    original = dict(record('原消息', '1'), server_id='123456789012345678')
    client = PagedWCDB({GROUP: [original]})
    run(client, tmp_path)
    xml = ('<sysmsg type="revokemsg"><revokemsg><newmsgid>123456789012345678'
           '</newmsgid><content>撤回了一条消息</content></revokemsg></sysmsg>')
    client.data[GROUP].append(dict(record(xml, '2'), local_type=10000))
    result = run(client, tmp_path)
    assert result['added'] == 1
    notice, = events(result)
    assert notice['event'] == 'recalled'
    assert notice['message_id'] == ie._message_id(original)
    assert client.data[GROUP][0]['message_content'] in exported_messages(result)


def test_upgrade_retains_old_batch_and_links_it_from_index(tmp_path):
    source = ie.sha256(b'').hexdigest()
    archive = tmp_path / f'增量导出_json_{source[:12]}'
    batch = archive / '批次_20261128_1450'
    batch.mkdir(parents=True)
    ie._save(archive / ie._STATE, {'version': 1, 'format': 'json', 'source': source})
    (batch / ie._INDEX).write_text('历史清单', encoding='utf-8')
    client = PagedWCDB({GROUP: [record('当前可读', '1')]})
    result = run(client, archive)
    assert Path(result['root']) == archive
    assert exported_messages(result) == ['当前可读']
    assert (batch / ie._INDEX).read_text(encoding='utf-8') == '历史清单'
    assert quote(batch.name + '/' + ie._INDEX) in (archive / ie._INDEX).read_text(
        encoding='utf-8')


def test_interrupted_publish_recovers_before_another_scan(tmp_path, monkeypatch):
    client = PagedWCDB({GROUP: [record('15:00', '1')]})
    result = run(client, tmp_path)
    root = Path(result['root'])
    client.data[GROUP] = [record('16:00', '1')]
    replace = Path.replace

    def fail_replace(source, target):
        if ie._PENDING in source.parts and target.suffix == '.entry':
            raise OSError('目标文件暂时无法写入')
        return replace(source, target)

    monkeypatch.setattr(Path, 'replace', fail_replace)
    with pytest.raises(OSError, match='目标文件暂时无法写入'):
        run(client, tmp_path)
    assert (root / ie._PENDING).is_dir()
    monkeypatch.setattr(Path, 'replace', replace)
    assert run(client, tmp_path)['events'] == 0
    assert len(events(result)) == 1
    assert exported_messages(result) == ['16:00']
    assert not (root / ie._PENDING).exists()


def test_markdown_preserves_image_numbers_for_older_backfill(tmp_path, monkeypatch):
    def resolve(_client, _data, rows, folder, _wxid, _log):
        images = Path(folder) / '图片'
        images.mkdir(parents=True)
        for row in rows:
            name = row['local_id'] + '.jpg'
            (images / name).write_text(row['local_id'], encoding='utf-8')
            row['image_file'] = name
        return rows, len(rows)

    monkeypatch.setattr(be, '_resolve_images', resolve)
    image_xml = '<msg><img aeskey="x"/></msg>'
    client = PagedWCDB({GROUP: [dict(record(image_xml, '1'), local_type=3)]})
    first = be.export_sessions(client, '', SESSIONS[:1], 'md', tmp_path,
                               incremental=True, prompt='')
    root = Path(first['root'])
    main = root / '规划群.md'
    original = root / '规划群_图片' / '规划群_0001.jpg'
    mtime = original.stat().st_mtime_ns
    client.data[GROUP].append(dict(record(image_xml, '2', ts='1699999999'), local_type=3))
    result = be.export_sessions(client, '', SESSIONS[:1], 'md', tmp_path,
                                incremental=True, prompt='')
    document = main.read_text(encoding='utf-8')
    assert result['added'] == 1 and result['ok'][0]['images'] == 2
    assert '最近更新：' in document and '消息数：2 条' in document
    assert document.index('[图片0002]') < document.index('[图片0001]')
    assert original.stat().st_mtime_ns == mtime


@pytest.mark.parametrize('fmt', be.FORMATS)
def test_each_format_supports_incremental_exports(tmp_path, fmt):
    client = PagedWCDB({GROUP: [record('第一条', '1')]})
    first = run(client, tmp_path, fmt=fmt)
    client.data[GROUP].append(record('第二条', '2'))
    second = run(client, tmp_path, [{'wxid': GROUP, 'title': '改名'}], fmt=fmt)
    assert first['root'] == second['root']
    assert first['added'] == second['added'] == 1, (first['failed'], second['failed'])
    before, after = first['ok'][0], second['ok'][0]
    assert after['count'] == 2
    assert before['main'] == after['main'] and before['dir'] == after['dir']
    base = Path(second['root'])
    if fmt != 'md':
        base /= after['dir']
    assert (base / after['main']).is_file()


def test_exact_selection_reuses_archive_regardless_of_order(tmp_path):
    other = SESSIONS[1]['wxid']
    client = PagedWCDB({GROUP: [record('群消息', '1')],
                        other: [record('私聊消息', '1')]})
    first = run(client, tmp_path, SESSIONS)
    second = run(client, tmp_path, SESSIONS[::-1])
    third = run(client, Path(first['root']), SESSIONS[:1])
    assert first['root'] == second['root']
    assert second['added'] == 0
    assert third['root'] != first['root']
    assert len(list(Path(first['root']).glob('*/对话.json'))) == 2


def test_label_reuses_archive_when_sessions_change(tmp_path):
    other = SESSIONS[1]['wxid']
    client = PagedWCDB({GROUP: [record('群消息', '1')],
                        other: [record('私聊消息', '1')]})
    first = run(client, tmp_path, SESSIONS[:1], archive_tag='日程')
    second = run(client, tmp_path, SESSIONS[1:], archive_tag='日程')
    third = run(client, tmp_path, SESSIONS[1:], archive_tag='工作')
    assert first['root'] == second['root']
    assert len(list(Path(second['root']).glob('*/对话.json'))) == 2
    assert third['root'] != first['root']


def test_older_merged_archive_is_reused_when_scope_is_exact(tmp_path):
    client = PagedWCDB({GROUP: [record('历史消息', '1')]})
    first = run(client, tmp_path)
    root = Path(first['root'])
    config = ie._load(root / ie._STATE)
    ie._save(root / ie._STATE, dict(version=2, source=config['source'], format='json'))
    legacy = tmp_path / ('增量导出_json_' + config['source'][:12])
    root.rename(legacy)
    second = run(client, tmp_path)
    assert Path(second['root']) == legacy
    assert second['added'] == 0


def test_file_attachment_backfills_and_supports_reference_only(tmp_path):
    name = '季度报告.pptx'
    row = record(f'<msg><appmsg><title>{name}</title><type>6</type>'
                 '<appattach><totallen>8</totallen></appattach></appmsg></msg>', '1')
    client = PagedWCDB({GROUP: [row]})
    account = tmp_path / 'wxid_local'
    folder = account / 'msg' / 'file' / '2023-11'
    folder.mkdir(parents=True)
    client.source_dir = str(account)
    out = tmp_path / 'out'
    first = run(client, out, fmt='md')
    root = Path(first['root'])
    md = next(root.glob('*.md'))
    assert name in md.read_text(encoding='utf-8')
    assert '微信本地未找到' in md.read_text(encoding='utf-8')

    source = folder / name
    source.write_bytes(b'ppt-data')
    second = run(client, out, fmt='md')
    copied, = root.glob('*_附件/*/*.pptx')
    assert copied.read_bytes() == b'ppt-data'
    note = md.read_text(encoding='utf-8')
    assert copied.relative_to(root).as_posix() in note
    assert str(source) in note
    assert second['added'] == 0
    assert second['events'] == 0

    reference = run(client, out, fmt='ai', copy_attachments=False)
    archive = Path(reference['root'])
    jsonl = next(archive.glob('*/对话.jsonl'))
    records = [json.loads(line) for line in jsonl.read_text(encoding='utf-8').splitlines()]
    info, = [record['attachment'] for record in records if 'attachment' in record]
    assert info['name'] == name and info['status'] == 'available'
    assert info['source_path'] == str(source)
    assert 'path' not in info and not list(archive.rglob('*.pptx'))


@pytest.mark.skipif(os.name != 'nt', reason='Windows 路径长度回归')
def test_incremental_publishes_attachments_beyond_legacy_path_limit(tmp_path):
    name = '长文件附件' + 'a' * 124 + '.pptx'
    row = record(f'<appmsg><title>{name}</title><type>6</type>'
                 '<appattach><totallen>3</totallen></appattach></appmsg>', '1')
    client = PagedWCDB({GROUP: [row]})
    account = tmp_path / 'wxid_local'
    source = account / 'msg' / 'file' / '2023-11' / name
    source_io = Path(filesystem_path(source))
    source_io.parent.mkdir(parents=True)
    source_io.write_bytes(b'ppt')
    client.source_dir = str(account)
    out = tmp_path / ('exports_' + 'a' * 90)

    first = run(client, out, fmt='md')
    assert first['added'] == 1 and not first['failed']
    assert first['root'] == display_path(first['root'])
    root = Path(filesystem_path(first['root']))
    copied, = root.glob('*_附件/*/*.pptx')
    assert len(display_path(copied)) > 260
    assert copied.read_bytes() == b'ppt'
    assert not (root / ie._PENDING).exists()
    assert run(client, out, fmt='md')['added'] == 0


def test_file_attachment_does_not_choose_between_identical_names(tmp_path):
    name = '周报.pdf'
    row = record(f'<appmsg><title>{name}</title><type>6</type>'
                 '<appattach><totallen>3</totallen></appattach></appmsg>', '1')
    client = PagedWCDB({GROUP: [row]})
    account = tmp_path / 'wxid_local'
    folder = account / 'msg' / 'file' / '2023-11'
    folder.mkdir(parents=True)
    client.source_dir = str(account)
    (folder / name).write_bytes(b'one')
    (folder / '周报(1).pdf').write_bytes(b'two')
    result = run(client, tmp_path / 'out')
    root = Path(result['root'])
    payload = json.loads(next(root.glob('*/对话.json')).read_text(encoding='utf-8'))
    assert payload[0]['attachment']['status'] == 'ambiguous'
    assert not list(root.rglob('*.pdf'))

    (folder / '周报(1).pdf').write_bytes(b'one')
    second = run(client, tmp_path / 'out')
    payload = json.loads(next(root.glob('*/对话.json')).read_text(encoding='utf-8'))
    attachment = payload[0]['attachment']
    assert second['added'] == 0
    assert attachment['status'] == 'available'
    assert (root / '规划群' / attachment['path']).read_bytes() == b'one'
