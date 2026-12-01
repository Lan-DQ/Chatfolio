import json

from workspace_calendar import Calendar
from workspace_data.database import Database


TITLE = '几何与代数期末/公民素养/最小题集 接龙'
VARIANT = '期末复习资料接龙（几何与代数期末、公民素养、最小题集）'
HEADER = '参与接龙：#接龙\n几何与代数期末，公民素养，最小题集'
ROSTER = '\n1. 甲 几何与代数\n2. 乙 公民素养'


def setup_calendar(tmp_path):
    path = tmp_path / 'workspace.sqlite3'
    storage = Database(path)
    calendar = Calendar(path)
    return storage, calendar


def add_message(storage, identifier, *, chat='group', timestamp=3000, text=HEADER + ROSTER):
    with storage.connect(write=True) as db:
        db.execute('''INSERT INTO versions (account,wxid,id,version,sent_at,observed_at,status,action,text,body)
                      VALUES ('account',?,?,1,?,?,'present','new',?,'{}')''',
                   (chat, identifier, timestamp, timestamp, text))
    return [{'id': identifier, 'version': 1}]


def test_relay_updates_reuse_the_same_pending_question_and_respect_dismissal(tmp_path):
    storage, calendar = setup_calendar(tmp_path)
    first = add_message(storage, 'first')
    second = add_message(storage, 'second', text=HEADER + ROSTER + '\n3. 丙 最小题集')
    third = add_message(storage, 'third', text=HEADER + ROSTER + '\n3. 丙 最小题集\n4. 丁 公民素养')
    original = calendar.apply_ai('account', 'pending', {'title': TITLE, 'kind': 'deadline'}, first,
                                 question='你打算参加吗？')
    repeated = calendar.apply_ai('account', 'pending', {'title': VARIANT}, second,
                                 question='截止是什么时候，是否参与？')
    assert repeated['id'] == original['id']
    assert {ref['id'] for ref in repeated['evidence']} == {'first', 'second'}

    calendar.resolve('account', original['id'], 'ignore')
    assert calendar.apply_ai('account', 'pending', {'title': TITLE}, third)['status'] == 'suppressed'
    assert calendar.search_pending('account', '最小题集') == []

    different_chat = add_message(storage, 'elsewhere', chat='other-group')
    new_notice = add_message(storage, 'notice', text=HEADER + '\n截止日已更新' + ROSTER)
    new_roster = add_message(storage, 'new-roster', text=HEADER + '\n1. 戊 几何与代数\n2. 己 最小题集')
    later = add_message(storage, 'later', timestamp=3000 + 3 * 86400)
    for refs in (different_chat, new_notice, new_roster, later):
        assert calendar.apply_ai('account', 'pending', {'title': TITLE}, refs)['status'] == 'pending'
    assert len(calendar.pending('account')) == 4


def test_existing_relay_duplicates_keep_the_answer_and_evidence(tmp_path):
    storage, calendar = setup_calendar(tmp_path)
    first = add_message(storage, 'first')
    second = add_message(storage, 'second', text=HEADER + ROSTER + '\n3. 丙 最小题集')
    with storage.connect(write=True) as db:
        for identifier, title, refs, answer in [('saved', TITLE, first, '我会参加'), ('duplicate', VARIANT, second, '')]:
            row = {'id': identifier, 'status': 'pending', 'title': title, 'fields': {'title': title},
                   'event_id': None, 'operation': 'create', 'evidence': refs, 'answer': answer}
            db.execute('INSERT INTO calendar_pending VALUES (?,?,?,?)',
                       ('account', identifier, 'pending', json.dumps(row)))

    item, = calendar.pending('account')
    assert item['id'] == 'saved' and item['answer'] == '我会参加'
    assert {ref['id'] for ref in calendar.get_pending('account', 'saved')['evidence']} == {'first', 'second'}
    calendar.resolve('account', 'saved', 'ignore')
    assert calendar.get_pending('account', 'duplicate')['status'] == 'ignored'
    assert calendar.pending('account') == []


def test_old_dismissal_hides_later_duplicate_without_erasing_history(tmp_path):
    storage, calendar = setup_calendar(tmp_path)
    older = add_message(storage, 'dismissed')
    newer = add_message(storage, 'duplicate', text=HEADER + ROSTER + '\n3. 丙 最小题集')
    with storage.connect(write=True) as db:
        for identifier, refs, status in [('dismissed', older, 'ignored'), ('duplicate', newer, 'pending')]:
            row = {'id': identifier, 'status': status, 'title': TITLE, 'fields': {'title': TITLE},
                   'event_id': None, 'operation': 'create', 'evidence': refs}
            db.execute('INSERT INTO calendar_pending VALUES (?,?,?,?)',
                       ('account', identifier, status, json.dumps(row)))

    assert calendar.pending('account') == []
    with storage.connect() as db:
        assert db.execute('SELECT count(*) FROM calendar_pending').fetchone()[0] == 2
