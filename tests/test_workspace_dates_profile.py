from datetime import date, datetime, timedelta

import pytest

from workspace_calendar import Calendar, validate_schedule_fields
from workspace_dates import expired, grounded_fields, relative_dates
from workspace_service import WorkspaceService


def test_week_uses_calendar_week_instead_of_rolling_seven_days():
    anchor = date(2026, 11, 22)
    assert relative_dates("本周日、下周五、下下星期一", anchor) == [
        {'phrase': '本周日', 'date': '2026-11-22'},
        {'phrase': '下周五', 'date': '2026-11-27'},
        {'phrase': '下下星期一', 'date': '2026-11-30'},
    ]
    source = {'sent_at': int(datetime(2026, 11, 22, 17).timestamp()), 'text': '下周五下午举行比赛'}
    assert grounded_fields({'date': '2026-12-04'}, [{'field': 'date'}], [source])['date'] == '2026-11-27'


def test_expired_questions_skip_but_future_alternative_remains(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    old = (date.today() - timedelta(days=1)).isoformat()
    future = (date.today() + timedelta(days=1)).isoformat()
    fields = {'title': '报名', 'date': old, 'kind': 'deadline'}
    evidence = [{'id': 'message', 'version': 1}]
    assert cal.apply_ai('a', 'pending', fields, evidence, question='你是学生吗？')['status'] == 'outside_calendar'
    pending = cal.apply_ai('a', 'pending', fields, evidence, question='你是学生吗？',
                           candidates=[{'date': future}], profile_key='role')
    assert pending['profile_key'] == 'role'
    assert len(cal.pending('a')) == 1
    now = datetime(2026, 11, 29, 15, 0)
    assert expired({'date': '2026-11-29', 'time': '12:00'}, now=now)
    assert not expired({'date': '2026-11-29'}, now=now)


def test_explicit_date_beside_weekday_takes_precedence():
    source = {'sent_at': int(datetime(2026, 11, 28, 20).timestamp()),
              'text': '题号3466317，请在下周日11.29晚上十二点前完成。'}
    result = grounded_fields({'date': '2026-12-06', 'time': '24:00'},
                             [{'field': 'date', 'quote': '下周日'}], [source])
    assert result == {'date': '2026-11-29', 'time': '24:00'}


def test_same_vote_source_and_window_merge_different_titles(tmp_path):
    calendar = Calendar(tmp_path / 'calendar.db')
    day = (date.today() + timedelta(days=1)).isoformat()
    fields = {'kind': 'deadline', 'date': day, 'time': '24:00'}
    pdf = {'id': 'notice-pdf', 'version': 1, 'section': '2'}
    one = calendar.apply_ai('a', 'create', {**fields, 'title': '学院学代会正式代表选举投票（线上问卷）', 'location': '线上（问卷投票）'}, [pdf])
    two = calendar.apply_ai('a', 'create', {**fields, 'title': '学院第三十次学生代表大会代表选举投票', 'location': 'https://example.test/ballot'},
                            [{'id': 'notice-text', 'version': 1}, {**pdf, 'section': '1'}])
    assert one['id'] == two['id']
    assert len(calendar.schedule('a')) == 1
    assert {ref['id'] for ref in two['evidence']} == {'notice-pdf', 'notice-text'}
    assert two['location'] == 'https://example.test/ballot' and not calendar.pending('a')


def test_potential_essay_duplicate_waits_but_distinct_topics_can_coexist(tmp_path):
    calendar = Calendar(tmp_path / 'calendar.db')
    day = (date.today() + timedelta(days=1)).isoformat()
    fields = {'kind': 'deadline', 'date': day, 'time': '24:00'}
    calendar.apply_ai('a', 'create', {**fields, 'title': '批改网作文《自我探索》'}, [{'id': 'A', 'version': 1}])
    duplicate = calendar.apply_ai('a', 'create', {**fields, 'title': '批改网第二篇作文（题号3466317）'},
                                  [{'id': 'B', 'version': 1}])
    assert duplicate['status'] == 'pending' and not duplicate['default_ready']
    assert duplicate['event_id'] is None and len(calendar.schedule('a')) == 1
    calendar.apply_ai('a', 'create', {**fields, 'title': '批改网作文《城市生活》'}, [{'id': 'C', 'version': 1}])
    assert len(calendar.schedule('a')) == 2


def test_profile_is_optional_scoped_and_editable(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    assert cal.profile('a') == {}
    cal.save_profile('a', {'role': '本科生', 'exam_preference': '上午'})
    assert cal.read_profile('a', 'role')['value'] == '本科生'
    assert 'exam_preference' in cal.read_profile('a')['fields']
    assert cal.read_profile('b', 'role')['value'] == ''
    cal.save_profile('a', {'role': ''})
    assert cal.profile('a') == {'exam_preference': '上午'}


def test_midnight_deadline_can_be_accepted_and_remains_on_display_date(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    day = (date.today() + timedelta(days=10)).isoformat()
    fields = {'title': '提交作文', 'kind': 'deadline', 'date': day, 'time': '24:00'}
    pending = cal.apply_ai('a', 'pending', fields, [{'id': 'notice', 'version': 1}])
    event = cal.resolve('a', pending['id'], 'accept')
    assert event['date'] == day and event['time'] == '24:00'
    midnight = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time())
    assert not expired(event, now=midnight - timedelta(seconds=1))
    assert expired(event, now=midnight + timedelta(seconds=1))
    with pytest.raises(ValueError, match='有效时间'):
        validate_schedule_fields({**fields, 'time': '24:01'})


def test_scope_specific_profile_questions_and_explicitly_blocked_default(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    day = (date.today() + timedelta(days=10)).isoformat()
    key = 'class:英语口语'
    questions = [{'key': key, 'question': '你是哪一班？', 'options': ['C35', 'C36']}]
    pending = cal.apply_ai('a', 'pending', {'title': '口语考试', 'date': day},
                           [{'id': 'notice', 'version': 1}], profile_questions=questions,
                           default_ready=False)
    assert pending['profile_questions'] == questions and pending['default_ready'] is False
    cal.save_profile('a', {key: 'C36'})
    assert cal.read_profile('a', key)['label'] == '课程班级 · 英语口语'
    assert cal.read_profile('a', key)['value'] == 'C36'
    assert cal.read_profile('b', key)['value'] == ''


def test_completed_range_can_be_deleted_and_undone(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    event = cal.save('a', {'title': '提交项目', 'date': '2030-10-08', 'time': '08:00',
                          'kind': 'deadline', 'end_date': '2030-10-09', 'end_time': '24:00'})
    cal.action('a', event['id'], 'complete')
    cal.action('a', event['id'], 'delete')
    assert cal.schedule('a') == []
    delete = cal.history('a')[0]
    restored = cal.undo('a', delete['id'])
    assert restored['status'] == 'completed' and restored['end_time'] == '24:00'


def test_held_cancellation_uses_the_explicit_operation(tmp_path):
    cal = Calendar(tmp_path / 'calendar.db')
    event = cal.save('a', {'title': '口语考试', 'date': (date.today() + timedelta(days=8)).isoformat()})
    pending = cal.apply_ai('a', 'pending', {}, [{'id': 'update', 'version': 1}],
                           event_id=event['id'], pending_operation='cancel', default_ready=False)
    assert pending['existing_fields']['date'] == event['date']
    assert pending['operation'] == 'cancel' and pending['default_ready'] is False
    assert cal.resolve('a', pending['id'], 'confirm')['status'] == 'cancelled'


@pytest.fixture
def pending_notices(tmp_path, monkeypatch):
    app = WorkspaceService(tmp_path)
    app._account = 'synthetic'
    notices = {}

    def message(account, identifier, version=None):
        assert account == app._account
        assert version in (None, 1)
        return notices.get(identifier)

    def unexpected_provider(*_args, **_kwargs):
        pytest.fail('Picking a date from saved evidence must not request another model.')

    monkeypatch.setattr(app.workspace, 'message', message)
    monkeypatch.setattr(app, '_make_provider', unexpected_provider)

    def stage(title, texts, **options):
        fields = {'title': title, **options.pop('fields', {})}
        refs = []
        for text in texts:
            identifier = f'notice-{len(notices) + 1}'
            refs.append({'id': identifier, 'version': 1})
            notices[identifier] = {'id': identifier, 'version': 1, 'kind': 'text', 'role': 'other',
                                   'text': text, 'sent_at': int(datetime.now().timestamp())}
        return app.calendar.apply_ai(app._account, 'pending', fields, refs, **options)

    try:
        yield app, stage
    finally:
        app.close()


def test_old_conflicting_date_card_offers_both_evidence_dates_without_request(pending_notices):
    app, stage = pending_notices
    title = '博士生一日活动'
    first, second = ((date.today() + timedelta(days=offset)).isoformat() for offset in (2, 3))
    pending = stage(title, [f'{title}在{first}举行，14:00开始。',
                            f'{title}在{second}举行，14:00开始。'],
                    fields={'date': first, 'time': '14:00'},
                    reason='博士生一日活动两个通知的日期冲突，暂未确认。', default_ready=True)

    assert not pending['candidates']
    visible, = app.pending()
    assert visible['id'] == pending['id']
    assert visible['default_ready'] is False
    assert {choice['date'] for choice in visible['candidates']} == {first, second}
    with pytest.raises(ValueError):
        app.resolve_pending(pending['id'], 'accept')
    assert not app.schedule()

    selected = next(choice for choice in visible['candidates'] if choice['date'] == second)
    event = app.resolve_pending(pending['id'], 'accept', selected)
    assert (event['title'], event['date']) == (title, second)
    assert {ref['id'] for ref in event['evidence']} == {'notice-1', 'notice-2'}
    assert not app.pending()
    assert [item['id'] for item in app.schedule()] == [event['id']]


def test_clearly_dated_pending_keeps_single_tappable_default(pending_notices):
    app, stage = pending_notices
    title = '博士生一日活动'
    day = (date.today() + timedelta(days=2)).isoformat()
    fields = {'date': day, 'time': '14:00'}
    pending = stage(title, [f'{title}将于{day} 14:00举行。'], fields=fields,
                    candidates=[fields], default_ready=True)

    visible, = app.pending()
    assert visible['default_ready'] is True
    assert visible['fields']['date'] == day
    assert [choice['date'] for choice in visible['candidates']] == [day]
    result = app.resolve_pending(pending['id'], 'accept')
    assert (result['date'], result['time']) == (day, '14:00')


def test_explicit_reschedule_keeps_only_the_new_default_date(pending_notices):
    app, stage = pending_notices
    title = '博士生一日活动'
    first, revised = ((date.today() + timedelta(days=offset)).isoformat() for offset in (2, 3))
    pending = stage(title, [f'{title}原定于{first}举办，现改为{revised}举行。'],
                    fields={'date': first},
                    reason='博士生一日活动的日期在通知中不一致。', default_ready=False)

    visible, = app.pending()
    assert visible['default_ready'] is True
    assert visible['fields']['date'] == revised
    assert {choice['date'] for choice in visible['candidates']} <= {revised}
    assert app.resolve_pending(pending['id'], 'accept')['date'] == revised


def test_date_interval_is_not_split_into_alternative_start_dates(pending_notices):
    app, stage = pending_notices
    title = '博士论坛报名'
    first, last = ((date.today() + timedelta(days=offset)).isoformat() for offset in (2, 3))
    stage(title, [f'{title}从{first}开始，至{last}截止。'],
          fields={'date': first, 'end_date': last, 'kind': 'deadline'},
          reason='通知列出两个日期，原分析认为日期冲突。', default_ready=True)

    visible, = app.pending()
    assert not visible['candidates']
    assert (visible['fields']['date'], visible['fields']['end_date']) == (first, last)


def test_eligibility_question_stays_a_profile_question(pending_notices):
    app, stage = pending_notices
    title = '校内学业交流会报名'
    day = (date.today() + timedelta(days=2)).isoformat()
    pending = stage(title, [f'{title}在{day}截止，仅限在校学生报名。'],
                    fields={'date': day, 'kind': 'deadline'}, reason='请先确认是否为在校学生。',
                    default_ready=False)

    visible, = app.pending()
    assert not visible['candidates']
    assert visible['default_ready'] is False
    question, = visible['profile_questions']
    assert (question['key'], question['options']) == ('student_status', ['是', '否'])
    with pytest.raises(ValueError, match='资格'):
        app.resolve_pending(pending['id'], 'accept', {'date': day})
    assert not app.schedule()


def test_short_notice_dates_roll_over_the_month_without_using_building_numbers():
    from workspace_dates import pending_date_options

    stamp = int(datetime(2026, 11, 30, 13).timestamp())
    title = '博士生一日活动'
    rows = [
        {'sent_at': stamp, 'text': f'{title}安排在2号，地点为5号楼。'},
        {'sent_at': stamp + 60, 'text': f'{title}改用另一版安排，3号举行。'},
    ]
    dates, corrected = pending_date_options(title, {}, [{}, {}], rows, '日期在2号和3号之间反复。')
    assert dates == ['2026-12-02', '2026-12-03'] and corrected is None

def test_pending_lookup_and_default_when_model_asks_for_known_date(pending_notices):
    app, stage = pending_notices
    title = '实验签到'
    day = (date.today() + timedelta(days=3)).isoformat()
    row = stage(title, [f'{title}将在{day}举行。'],
                reason='需要核对日期', question='请问日期是哪一天？', default_ready=False)
    found, = app.calendar.search_pending(app._account, '实验签到')
    assert found['id'] == row['id'] and found['question']
    assert app.calendar.search_pending('other', '实验签到') == []
    visible, = app.pending()
    assert visible['default_ready'] is True
    assert not visible['question']
    assert app.resolve_pending(row['id'], 'accept')['date'] == day
