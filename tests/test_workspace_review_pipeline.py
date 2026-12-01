from datetime import date, datetime, timedelta
import json

import pytest

from workspace_ai import Analyzer, split_messages
from workspace_calendar import Calendar
from workspace_prompt import MessageReferences, optional_without_commitment, select_rows
from workspace_providers import ProviderReplyError
from workspace_usage import UsageLedger


def source(identifier, text, role='other', **values):
    return {'id': identifier, 'version': 1, 'sent_at': int(datetime.now().timestamp()),
            'wxid': 'test@chatroom', 'title': '英语口语', 'text': text, 'role': role,
            'kind': 'text', 'action': 'new', **values}


class Sources:
    def __init__(self, *rows):
        self.rows = {row['id']: row for row in rows}

    def message(self, account, identifier, version=None):
        return self.rows.get(identifier)


def call(name, arguments):
    return {'id': name, 'type': 'function', 'function':
            {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}


class Planner:
    official = False
    model = 'fixture'

    def __init__(self, calendar, decision='approve', *, first_error=False):
        self.calendar = calendar
        self.decision = decision
        self.first_error = first_error

    def complete(self, messages, tools, model='', force=False):
        if self.first_error:
            raise ProviderReplyError('无法解析响应', {'prompt_tokens': 17})
        if tools[0]['function']['name'] == 'review_schedule_batch':
            assert not self.calendar.schedule('account')
            assert not self.calendar.pending('account')
            items = json.loads(messages[1]['content'])['candidates']
            self.evidence = items[0]['evidence'][0]['text']
            return {'tool_calls': [call('review_schedule_batch', {'decisions': [
                {'id': item['id'], 'decision': self.decision, 'reason': '证据有不同解读'} for item in items]})]}, {
                    'prompt_tokens': 41, 'completion_tokens': 13}, 'tool_calls'
        if messages[-1]['role'] == 'tool':
            assert 'source_index' in json.loads(messages[1]['content'])
            assert not self.calendar.schedule('account')
            return {'content': '候选齐全'}, {'prompt_tokens': 49}, 'stop'
        data = json.loads(messages[1]['content'])['messages']['groups'][0][3][0]
        date_ = (date.today() + timedelta(days=2)).isoformat()
        return {'tool_calls': [call('write_schedule', {
            'action': 'create', 'fields': {'title': '英语口语期末考试', 'date': date_, 'time': '24:00'},
            'evidence': [{'id': data[0], 'version': data[1]}]})]}, {'prompt_tokens': 120}, 'tool_calls'


@pytest.mark.parametrize('decision', ['approve', 'drop', 'hold'])
def test_review_gets_full_evidence_and_precedes_writes(tmp_path, decision):
    row = source('original-long-id', '请参加英语口语考试，具体时间见通知')
    calendar = Calendar(tmp_path / 'calendar.db')
    ledger = UsageLedger(calendar.path)
    planner = Planner(calendar, decision)
    def record(stage, model, usage, cost):
        ledger.record('account', 'current-round', 'fixture', model, stage, False, usage, cost)
    runner = Analyzer(Sources(row), calendar, 'account', planner, staged=True, review=True, record=record)
    result = runner.run(split_messages([row]), 'batch')
    assert result['review']['checked'] == 1
    assert planner.evidence == row['text']
    statistics = ledger.summary('account', run='current-round')
    assert statistics['total_tokens'] == 223
    assert statistics['by_stage']['review']['total_tokens'] == 54
    if decision == 'approve':
        event, = calendar.schedule('account')
        assert event['time'] == '24:00' and event['evidence'][0]['id'] == row['id']
    elif decision == 'hold':
        item, = calendar.pending('account')
        assert item['default_ready'] is False
    else:
        assert not calendar.schedule('account') and not calendar.pending('account')


def test_retry_billed_response_is_recorded_without_checkpoint(tmp_path):
    row = source('notice', '通知下周考试')
    calendar = Calendar(tmp_path / 'calendar.db')
    ledger = UsageLedger(calendar.path)
    def record(stage, model, usage, cost):
        ledger.record('account', 'current-round', 'fixture', model, stage, True, usage, cost)
    analyzer = Analyzer(Sources(row), calendar, 'account', Planner(calendar, first_error=True),
                        staged=True, record=record)
    with pytest.raises(ProviderReplyError):
        analyzer.run(split_messages([row]), 'batch')
    summary = ledger.summary('account', run='current-round')
    assert summary['input_tokens'] == 17 and summary['retry_requests'] == 1
    assert not calendar.schedule('account')


def test_filter_keeps_change_and_confirmation_and_uses_exact_version():
    noise = source('noise', '辛苦啦')
    notice = source('original', '周五截止，一班必须提交')
    correction = source('new', '周五不用交，改到下周一 24:00')
    answer = source('me', '我报了', 'self')
    values = [noise, noise | {'id': 'other-noise'}, notice, correction, answer]
    filtered, dropped = select_rows(values, remembered={('noise', 1)})
    assert {'original', 'new', 'me'}.issubset({row['id'] for row in filtered})
    assert ('noise', 1, '上次已筛过相同版本') in dropped
    table = MessageReferences()
    header = table.table(filtered)
    alias = header['groups'][0][3][0][0]
    assert table.expand({'id': alias}) == {'id': filtered[0]['id'], 'version': 1}


def test_voluntary_event_ignores_other_people_and_unrelated_first_person():
    invitation = source('post', '校医室自愿接种，周三 9:00 有意同学可报名')
    fields = {'title': '校医室自愿接种'}
    assert optional_without_commitment([invitation, source('other', '我报了')], fields)
    assert optional_without_commitment([invitation, source('me', '我去吃饭', 'self')], fields)
    assert not optional_without_commitment([invitation, source('me', '我报名了。', 'self')], fields)


def test_class_branches_trigger_specific_question_even_for_direct_create(tmp_path):
    row = source('notice', '英语口语考试分班 C35 C36 C37，按各教学班安排。')
    calendar = Calendar(tmp_path / 'calendar.db')
    analyzer = Analyzer(Sources(row), calendar, 'account', None)
    args = {'action': 'create', 'fields': {'title': '英语口语期末考试',
            'date': (date.today() + timedelta(days=1)).isoformat()},
            'evidence': [{'id': 'notice', 'version': 1}]}
    result = analyzer._tool_call('write_schedule', args, {('notice', 1)}, {}, 'batch')
    assert result['default_ready'] is False
    question, = result['profile_questions']
    assert question['key'] == 'class:英语口语' and question['options'] == ['C35', 'C36', 'C37']



def test_economy_starts_with_fewer_tools_and_never_sends_quiet_batches(tmp_path):
    class CountingPlanner(Planner):
        calls = 0

        def complete(self, messages, tools, model='', force=False):
            self.calls += 1
            if self.calls == 1:
                assert 'open_research' in {tool['function']['name'] for tool in tools}
                assert 'read_attachment' not in {tool['function']['name'] for tool in tools}
            return super().complete(messages, tools, model, force)

    notice = source('notice', '英语口语考试安排，明天请参加。')
    noise = source('noise', '收到')
    calendar = Calendar(tmp_path / 'calendar.db')
    planner = CountingPlanner(calendar)
    result = Analyzer(Sources(notice, noise), calendar, 'account', planner, staged=True,
                      economy=True).run([*split_messages([noise]), *split_messages([notice])], 'batch')
    assert result['filtered'] == 1 and result['submitted'] == 1
    assert planner.calls == 3
    assert result['review']['checked'] == 1


def test_confirmed_class_is_available_to_the_same_round_reviewer(tmp_path):
    class InspectingPlanner(Planner):
        def complete(self, messages, tools, model='', force=False):
            if tools[0]['function']['name'] == 'review_schedule_batch':
                payload = json.loads(messages[1]['content'])
                assert payload['profile_facts'] == {'class:英语口语': 'C35'}
                assert not payload['candidates'][0]['profile_questions']
            return super().complete(messages, tools, model, force)

    row = source('class-notice', '英语口语考试，C35 班、C36 班、C37 班按各自时段。')
    calendar = Calendar(tmp_path / 'calendar.db')
    calendar.save_profile('account', {'class:英语口语': 'C35'})
    planner = InspectingPlanner(calendar)
    Analyzer(Sources(row), calendar, 'account', planner, staged=True).run(split_messages([row]), 'batch')
    assert len(calendar.schedule('account')) == 1
    assert calendar.pending('account') == []


def test_sparse_notice_without_keywords_survives_economy_filter():
    rows = [source(str(i), '收到') for i in range(40)]
    rows[19] = source('notice', '还是老地方碰头，记着把蓝本捎上')
    selected, _ = select_rows(rows, remembered={('notice', 1)})
    assert [row['id'] for row in selected] == ['notice']
