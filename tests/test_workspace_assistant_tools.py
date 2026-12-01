"""The assistant reads and archives without creating tracking jobs."""
from datetime import datetime
import json
from pathlib import Path

from workspace_ai import ProviderUnavailable
from workspace_service import WorkspaceService
from workspace_assistant_tools import AssistantTools


STAMP = int(datetime(2026, 12, 1, 12).timestamp())
GROUP = {'id': 'project@chatroom', 'title': '项目组讨论', 'category': 'group', 'tracked': False}


class Source:
    source_dir = ''

    def __init__(self):
        self.scans = []

    def get_message_range(self, wxid, start, end):
        self.scans.append((wxid, start, end))
        assert wxid == GROUP['id']
        yield [{'local_id': i, 'server_id': str(i), 'create_time': sent, 'local_type': 1,
                'message_content': body, 'sender_username': 'student', 'shard_name': 'message_0.db'}
               for i, sent, body in [(1, STAMP - 60, '需要交实验报告。'), (2, STAMP - 15, '附实验报告模板。')]
               if start <= sent < end]

    @staticmethod
    def get_display_names(_):
        return {'student': '张同学'}


def test_read_reuses_archive_and_fills_gaps_without_enabling_tracking(tmp_path):
    service = WorkspaceService(tmp_path)
    service._account = 'account-test'
    source = service._client = Source()
    service.sessions = lambda: [GROUP]
    tools = AssistantTools(service)
    archive = tools.export(GROUP, STAMP - 65, STAMP - 30)
    assert Path(archive).is_dir()
    assert source.scans == [(GROUP['id'], STAMP - 65, STAMP - 30)]
    unrelated = {'id': 'another@chatroom', 'title': '其他群', 'timestamp': STAMP}
    ranked = tools.rank_groups([unrelated, GROUP], STAMP - 65, STAMP - 30, ['实验报告'])
    assert [row['id'] for row in ranked] == [GROUP['id'], unrelated['id']]
    assert source.scans == [(GROUP['id'], STAMP - 65, STAMP - 30)]
    sampled, miss, limited = tools.sample_messages(GROUP, STAMP - 65, STAMP - 30, lambda _: None,
                                                   terms=['实验报告'])
    assert not miss and not limited and len(sampled) == 1 and sampled[0]['text'] == '需要交实验报告。'
    rows, missing, limited = tools.messages(GROUP, STAMP - 65, STAMP, lambda _: None)
    assert not missing and not limited
    assert source.scans == [(GROUP['id'], STAMP - 65, STAMP - 30), (GROUP['id'], STAMP - 30, STAMP)]
    assert [(row['version'], row['text']) for row in rows] == [(None, '附实验报告模板。'), (1, '需要交实验报告。')]
    assert rows[0]['cursor'][0] == STAMP - 15
    assert service.workspace.tracking(service._account) == []
    assert service.workspace.list_batches(service._account) == []
    service._client = None
    service.sessions = lambda: []
    assert tools.groups()[0]['id'] == GROUP['id']
    offline, gaps, clipped = tools.messages(GROUP, STAMP - 65, STAMP, lambda _: None)
    assert not clipped and len(offline) == 1 and gaps == [(STAMP - 30, STAMP)]


def test_duplicate_pending_merge_keeps_evidence_and_has_scoped_history_undo(tmp_path):
    service = WorkspaceService(tmp_path)
    service._account = 'account-test'
    calendar = service.calendar
    before = {}
    for number in range(3):
        key = f'entry-{number}'
        title = '几何复习通知' if number < 2 else '几何第二次复习通知'
        before[key] = {'id': key, 'status': 'pending', 'title': title, 'operation': 'create', 'event_id': None,
                       'fields': {'title': title}, 'evidence': [{'id': 'shared', 'version': 1, 'field': ''}],
                       'candidates': [{'date': f'2026-12-0{number + 2}'}]}
    before['entry-0']['answer'] = '参加'
    with calendar._transaction() as db:
        db.executemany('INSERT INTO calendar_pending VALUES (?,?,?,?)', [
            (service._account, key, row['status'], json.dumps(row)) for key, row in before.items()])

    tools = AssistantTools(service)
    assert tools.duplicates()['duplicates'] == 1
    assert calendar.history(service._account) == []
    result = tools.duplicates(apply=True)
    assert result['merged'] == 1
    assert calendar.get_pending(service._account, 'entry-1')['status'] == 'merged'
    leader = calendar.get_pending(service._account, 'entry-0')
    assert leader['answer'] == '参加'
    assert {item['date'] for item in leader['candidates']} == {'2026-12-02', '2026-12-03'}
    assert calendar.get_pending(service._account, 'entry-2')['status'] == 'pending'
    assert calendar.history(service._account)[0]['action'] == '合并重复待定'
    tools.undo_pending(result['undo_id'])
    assert calendar.history(service._account)[0]['undone']
    with calendar._connect() as db:
        assert {row['id']: json.loads(row['value']) for row in db.execute('SELECT * FROM calendar_pending')} == before


def test_assistant_uses_configured_fallback_and_respects_supplier_cooldown(tmp_path):
    service = WorkspaceService(tmp_path)
    service._account = 'account-test'
    first = {'provider': 'ofm_standalone', 'base_url': '', 'model': 'buddy/primary'}
    second = {'provider': 'deepseek', 'base_url': 'https://api.deepseek.com', 'model': 'fallback'}
    service.analysis_routes = lambda: [first, second]
    selected = []

    class Provider:
        def __init__(self, model):
            self.model = model

        def complete(self, messages, tools):
            assert messages[0]['content'] == '看合成示例'
            assert tools == []
            if self.model == first['model']:
                raise ProviderUnavailable('限流', code=429, retry_after=20, scope='supplier')
            return {'content': '已查询'}, {}, 'stop'

    def make_provider(url, model, *, provider):
        selected.append(model)
        return Provider(model)

    service._make_provider = make_provider
    tools = AssistantTools(service)
    query = [{'role': 'user', 'content': '看合成示例'}]
    assert tools.answer(query, lambda _: None) == '已查询'
    assert selected == [first['model'], second['model']]
    _, model_key, supplier_key = service._route_cooldown(first)
    assert service.preferences.get(model_key) is None
    assert service.preferences.get(supplier_key)['reason'] == '供应商限流'
    assert tools.answer(query, lambda _: None) == '已查询'
    assert selected == [first['model'], second['model'], second['model']]
    reported = service.usage.summary('account-test')['by_stage']['assistant']
    assert reported['requests'] == reported['unreported_requests'] == 3
