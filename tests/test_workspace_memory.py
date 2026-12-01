from datetime import date, datetime, timedelta

import pytest

from workspace_ai import Analyzer
from workspace_calendar import Calendar
from workspace_memory import self_profile_statements
from workspace_service import WorkspaceService


ACCOUNT = 'test-person'
REFERENCE = {'id': 'notice', 'version': 1, 'section': 1, 'quote': '线性代数 周一 SX202'}


class Sources:
    def __init__(self, *rows):
        self.rows = {row['id']: row for row in rows}

    def message(self, account, identifier, version=None):
        row = self.rows.get(identifier)
        return row if row and version in (None, row['version']) else None


def source(identifier, text, **fields):
    return {'id': identifier, 'version': 1, 'text': text, 'role': 'other', 'kind': 'text',
            'title': '英语口语', 'wxid': 'mock@chatroom',
            'sent_at': int(datetime.now().timestamp()), **fields}


def test_fact_preserves_prior_value_and_resolves_conflict_once(tmp_path):
    calendar = Calendar(tmp_path / 'schedule.db')
    key, value, quote = next(self_profile_statements(
        {**source('own', '我的英语口语班级是 C37。'), 'role': 'self'}))
    assert key == 'class:英语口语' and value == 'C37'
    assert not list(self_profile_statements(source('other', '我的英语口语班级是 C36。')))
    assert not list(self_profile_statements({**source('own', '我英语口语可能是C35？'), 'role': 'self'}))
    proof = {'id': 'own', 'version': 1, 'quote': quote}
    memory = calendar.memory
    assert memory.record_fact(ACCOUNT, key, value, proof)['status'] == 'active'
    assert calendar.read_profile(ACCOUNT, key)['value'] == 'C37'
    assert calendar.read_profile('another-account', key)['value'] == ''
    new = {'id': 'new', 'version': 1, 'quote': '我英语口语是 C38'}
    assert memory.record_fact(ACCOUNT, key, 'C38', new)['status'] == 'conflict'
    assert memory.record_fact(ACCOUNT, key, 'C38', new)['status'] == 'conflict'
    assert memory.fact_sources(ACCOUNT)[key]['candidate']['source'] == new
    assert memory.fact_sources(ACCOUNT)[key]['source'] == proof
    memory.use_fact(ACCOUNT, key, 'keep')
    assert memory.record_fact(ACCOUNT, key, 'C38', new)['status'] == 'kept'
    assert calendar.read_profile(ACCOUNT, key)['value'] == 'C37'
    memory.use_fact(ACCOUNT, key, 'disable')
    assert calendar.read_profile(ACCOUNT, key)['value'] == ''
    memory.use_fact(ACCOUNT, key, 'enable')
    assert calendar.read_profile(ACCOUNT, key)['value'] == 'C37'


def test_roster_only_saves_unique_confirmed_identifier(tmp_path):
    calendar = Calendar(tmp_path / 'schedule.db')
    roster = tmp_path / '英语口语.csv'
    roster.write_text('编号,教学班\n0009,C37\n0008,C36\n', encoding='utf-8')
    row = source('file', '英语口语分班表', attachment={'source_path': str(roster)})
    analyzer = Analyzer(Sources(row), calendar, ACCOUNT, None)
    calendar.save_profile(ACCOUNT, {'roster_identifier': '0009'})
    analyzer._tool_call('read_attachment', {'id': 'file'}, {('file', 1)}, {}, 'batch')
    args = {'key': 'class:英语口语', 'value': 'C37', 'evidence':
            {'id': 'file', 'version': 1, 'section': 2, 'quote': '0009 | C37'}}
    roster.write_text('编号,教学班\n0009,C37\n0009,C36\n', encoding='utf-8')
    with pytest.raises(ValueError, match='唯一'):
        analyzer._tool_call('remember_class', args, {('file', 1)}, {}, 'batch')
    assert not calendar.read_profile(ACCOUNT, 'class:英语口语')['value']
    roster.write_text('编号,教学班\n0009,C37\n0008,C36\n', encoding='utf-8')
    assert analyzer._tool_call('remember_class', args, {('file', 1)}, {}, 'batch')['status'] == 'active'
    assert '0009' not in calendar.memory.fact_sources(ACCOUNT)['class:英语口语']['source']['quote']


def test_document_scope_search_expiry_and_idempotent_timetable_import(tmp_path):
    calendar = Calendar(tmp_path / 'schedule.db')
    sample = tmp_path / '课程表.txt'
    sample.write_text('C37 线性代数 周一 10:00–11:00 SX202', encoding='utf-8')
    item = source('notice', '本学期课程表', attachment={'source_path': str(sample), 'name': sample.name})
    analyzer = Analyzer(Sources(item), calendar, ACCOUNT, None)
    visible = {('notice', 1)}
    analyzer._tool_call('read_attachment', {'id': 'notice'}, visible, {}, 'batch')
    start = date.today() - timedelta(days=date.today().weekday()) + timedelta(days=7)
    finish = (start + timedelta(days=14)).isoformat()
    source_text = 'C37 线性代数 周一 10:00–11:00 SX202'
    data = {'kind': 'timetable', 'title': '数学课表', 'summary': '三周的线性代数课',
            'scope': 'C37', 'scope_key': 'class:线性代数', 'valid_from': str(start),
            'valid_to': finish, 'week_one': str(start),
            'schedule': [{'course': '线性代数', 'weekday': 1, 'weeks': [1, 2, 3],
                          'start_time': '10:00', 'end_time': '11:00', 'location': 'SX202',
                          'except_dates': [(start + timedelta(days=7)).isoformat()]}],
            'evidence': [{**REFERENCE, 'quote': source_text}]}
    stored = analyzer._tool_call('remember_document', data, visible, {}, 'batch')
    assert stored['status'] == 'check_scope'
    assert calendar.memory.search(ACCOUNT, '线性代数', str(start)) == []
    calendar.save_profile(ACCOUNT, {'class:线性代数': 'C37'})
    active = analyzer._tool_call('remember_document', data, visible, {}, 'batch')
    assert active == {'id': stored['id'], 'status': 'active'}
    result = calendar.memory.search(ACCOUNT, on=str(start), kind='timetable')
    assert result[0]['schedule'][0]['location'] == 'SX202'
    assert result[0]['sources'][0]['section'] == 1
    assert not calendar.memory.search('other', on=str(start))
    assert not calendar.memory.search(ACCOUNT, on=(start + timedelta(days=21)).isoformat())
    assert not calendar.schedule(ACCOUNT)
    calendar.save(ACCOUNT, {'title': '碰巧撞期的考试', 'date': str(start), 'time': '10:35'})
    preview = calendar.memory.timetable_preview(ACCOUNT, stored['id'])
    assert preview['total'] == 2 and len(preview['overlaps']) == 1
    assert calendar.memory.timetable_import(ACCOUNT, stored['id']) == 2
    assert calendar.memory.timetable_import(ACCOUNT, stored['id']) == 0
    assert len(calendar.schedule(ACCOUNT)) == 3

    other = {**data, 'kind': 'course_rule', 'title': '数学过程考核规则', 'schedule': [],
             'summary': '考核与线性代数课堂安排有关'}
    saved = analyzer._tool_call('remember_document', other, visible, {}, 'batch')
    assert calendar.memory.get(ACCOUNT, saved['id'])['kind'] == 'course_rule'
    with pytest.raises(ValueError, match='原文'):
        analyzer._tool_call('remember_document', {**other, 'evidence': [{**REFERENCE, 'quote': '编造来源'}]},
                            visible, {}, 'batch')


def test_known_start_missing_location_and_unknown_eligibility(tmp_path):
    calendar = Calendar(tmp_path / 'schedule.db')
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    item = source('notice', f'全体同学于 {tomorrow} 16:20 上生涯规划课，地点稍后通知。')
    analyzer = Analyzer(Sources(item), calendar, ACCOUNT, None)
    args = {'action': 'pending', 'fields': {'title': '生涯规划课', 'date': tomorrow, 'time': '16:20'},
            'applies_to_user': True, 'missing_fields': ['location'],
            'evidence': [{'id': 'notice', 'version': 1}]}
    result = analyzer._tool_call('write_schedule', args, {('notice', 1)}, {}, 'location')
    assert result['status'] == 'active' and calendar.schedule(ACCOUNT)[0]['location'] == '待确认'
    limited = source('limited', f'仅限中共党员参加，{tomorrow} 16:20 开会，地点稍后通知。')
    analyzer = Analyzer(Sources(limited), calendar, ACCOUNT, None)
    result = analyzer._tool_call('write_schedule', {**args, 'fields': {**args['fields'], 'title': '党员会议'},
                                                   'evidence': [{'id': 'limited', 'version': 1}]},
                                 {('limited', 1)}, {}, 'eligibility')
    assert result['status'] == 'pending'
    assert calendar.pending(ACCOUNT)[0]['profile_key'] == 'party_membership'


def test_pending_scope_choices_allow_self_entered_answer(tmp_path):
    service = WorkspaceService(tmp_path)
    service._account = ACCOUNT
    try:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        item = source('notice', f'{tomorrow} 16:20 生涯规划课，信息类 SX202，智能类 SX203，请确认班级。')
        service.workspace = Sources(item)
        row = service.calendar.apply_ai(ACCOUNT, 'pending', {'title': '生涯规划课', 'date': tomorrow, 'time': '16:20'},
                                        [{'id': 'notice', 'version': 1}], reason='地点按分组',
                                        profile_key='class:生涯规划课', question='你在哪个教学班？', default_ready=False)
        card, = service.pending()
        assert card['profile_questions'][0]['options'] == ['信息类', '智能类']
        assert '确认' in card['default_reason']
        service.resolve_pending(row['id'], 'answer', {'answers': {'class:生涯规划课': '跨院补修组'}}, defer_review=True)
        answered, = service.pending()
        assert answered['profile_questions'][0]['answer'] == '跨院补修组'
        assert '已保存画像' in answered['default_reason']
    finally:
        service.close()
