"""Account-scoped calendar with optimistic edits, evidence and reversible history."""
from contextlib import contextmanager, closing
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from unicodedata import normalize
from uuid import uuid4
from workspace_dates import expired, grounded_fields, schedule_moment
from workspace_memory import SchedulingMemory


_FIELDS = ('title', 'kind', 'date', 'time', 'end_date', 'end_time', 'location', 'details')
_VISIBLE = ('active', 'completed')
PROFILE_FIELDS = {
    'role': '身份或职业', 'education': '年级、专业或培养阶段', 'organization': '学校或单位',
    'groups': '班级、团队与组织', 'responsibilities': '职务与分工', 'location': '常驻地点',
    'availability': '常规作息与可用时间', 'interests': '想参加的活动', 'exclusions': '不关注的活动',
    'priorities': '优先事项', 'preferences': '日程偏好', 'notes': '其他长期背景',
    'student_status': '是否为在读学生', 'party_membership': '是否为中共党员',
    'roster_identifier': '名单核对编号（学号或工号）',
}
ELIGIBILITY_QUESTIONS = {'student_status': '你目前是在读学生吗？',
                         'party_membership': '你目前是中共党员吗？'}


def valid_profile_key(key):
    return isinstance(key, str) and key == key.strip() and bool(re.fullmatch(
        r'(?:[a-z][a-z_0-9]{0,47}|class:[^:\x00-\x1f]{1,96})', key
    ))


def profile_label(key):
    if key.startswith('class:'):
        return f'课程班级 · {key.partition(":")[2]}'
    return PROFILE_FIELDS.get(key, key)


def profile_boolean(key, answer):
    text = str(answer or '').strip().casefold()
    if text in {'是', '是的', 'yes', 'true', '1'}:
        return True
    if text in {'否', '不是', '不是的', 'no', 'false', '0'}:
        return False
    if key == 'student_status' and text in {'不是学生', '已毕业', '非在读', '非学生'}:
        return False
    if key == 'party_membership' and text in {'群众', '非党员', '不是党员', '不是中共党员'}:
        return False
    if key == 'student_status' and text in {'在读', '本科在读', '研究生在读', '学生', '本科生', '研究生', '大学生'}:
        return True
    if key == 'party_membership' and text in {'党员', '中共党员', '正式党员', '中共正式党员'}:
        return True
    return None


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _now():
    return int(datetime.now().timestamp())


def _normalize_title(title):
    return re.sub(r'[\W_]+', '', title.casefold())


def _relay_subject(title):
    title = _normalize_title(title)
    return re.sub(r'(?:期末复习)?(?:资料)?接龙', '', title) if '接龙' in title else ''


def _same_pending(left, right):
    if any(left.get(key) != right.get(key) for key in ('event_id', 'operation')):
        return False
    first, second = left['fields'], right['fields']
    if any(first.get(key) and second.get(key) and first[key] != second[key]
           for key in ('date', 'time', 'end_date', 'end_time', 'kind')):
        return False
    first_refs = {ref['id'] for ref in left.get('evidence', ())}
    if not first_refs.intersection(ref['id'] for ref in right.get('evidence', ())):
        return False
    first_title, second_title = (_normalize_title(row['title']) for row in (left, right))
    subject = _relay_subject(first_title)
    if subject and subject == _relay_subject(second_title):
        return True
    short, long = sorted((first_title, second_title), key=len)
    if first_title == second_title or (len(short) >= 8 and short in long):
        return True
    if SequenceMatcher(None, first_title, second_title).ratio() >= .72:
        return True
    terms = [{title[i:i + 2] for i in range(len(title) - 1)} for title in (short, long)]
    return len(short) >= 10 and len(terms[0] & terms[1]) >= .8 * len(terms[0] | terms[1])


def _relay_parts(text):
    lines = [''.join(line.split()) for line in normalize('NFKC', text or '').splitlines() if line.strip()]
    if not lines or not re.search(r'#接龙', lines[0]):
        return None
    header, entries, suffix = [], [], []
    for line in lines:
        entry = re.fullmatch(r'(\d{1,4})[.、)](.+)', line)
        if entry and int(entry[1]) == len(entries) + 1 and not suffix:
            entries.append(entry[2])
        elif entries:
            suffix.append(line)
        else:
            header.append(line)
    if len(header) < 2 or not entries:
        return None
    # Later copies append people. The notice and any text below the list still matter.
    return tuple(header), tuple(entries[:2]), tuple(suffix)


def _relay_matcher(db, account):
    @cache
    def have_sources():
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='versions'").fetchone()

    @cache
    def source(identifier, version):
        if not have_sources():
            return None
        row = db.execute('SELECT wxid,sent_at,text FROM versions WHERE account=? AND id=? AND version=?',
                         (account, identifier, version)).fetchone()
        if row and (parts := _relay_parts(row['text'])):
            return row['wxid'], row['sent_at'], *parts
        return None

    @cache
    def sources(refs):
        return [item for ref in refs if (item := source(*ref))]

    def matches(left, right):
        if (left.get('operation') != 'create' or right.get('operation') != 'create'
                or left.get('event_id') or right.get('event_id')
                or left.get('profile_key') != right.get('profile_key')):
            return False
        subject = _relay_subject(left['title'])
        if len(subject) < 4 or subject != _relay_subject(right['title']):
            return False
        first, second = left['fields'], right['fields']
        if any(first.get(key) and second.get(key) and first[key] != second[key]
               for key in ('date', 'time', 'end_date', 'end_time', 'location')):
            return False

        def relay_sources(row):
            return sources(tuple((ref['id'], ref['version']) for ref in row.get('evidence', ())))

        for chat, sent, header, entries, suffix in relay_sources(left):
            for other_chat, other_sent, other_header, other_entries, other_suffix in relay_sources(right):
                shared = min(len(entries), len(other_entries))
                if (chat == other_chat and abs(sent - other_sent) <= 2 * 86400
                        and header == other_header and suffix == other_suffix
                        and entries[:shared] == other_entries[:shared]):
                    return True
        return False

    return matches


def _pending_priority(row):
    return (bool(row.get('answer')), bool(row.get('default_ready')), bool(row.get('candidates')),
            bool(row['fields'].get('date')))


def _merge_pending(primary, related):
    best = max([primary, *related], key=_pending_priority)
    return {**best, 'id': primary['id'], 'created_at': primary.get('created_at'),
            'evidence': _evidence(ref for row in (primary, *related) for ref in row['evidence'])}


def _same_pending_for_cleanup(left, right, relay):
    if left.get('profile_key') != right.get('profile_key'):
        return False
    if left.get('answer') and right.get('answer') and left['answer'] != right['answer']:
        return False
    for key in ('date', 'time', 'end_date', 'end_time', 'location', 'kind'):
        old, new = left['fields'].get(key), right['fields'].get(key)
        if old and new and old != new:
            return False
    if relay(left, right):
        return True
    if not _same_pending(left, right):
        return False
    same_title = _normalize_title(left['title']) == _normalize_title(right['title'])
    def sources(row):
        return {(ref['id'], ref['version'], ref.get('section', ''), '' if same_title else quote)
                for ref in row['evidence']
                if same_title or len(quote := _normalize_title(ref.get('quote') or '')) >= 8}
    return bool(sources(left) & sources(right))


def _combine_pending_candidates(primary, group):
    merged = _merge_pending(primary, group)
    fields = dict(merged['fields'])
    for row in group:
        for key in ('date', 'time', 'end_date', 'end_time', 'location', 'kind'):
            if row['fields'].get(key) and not fields.get(key):
                fields[key] = row['fields'][key]
    merged['fields'] = fields
    for key in ('candidates', 'profile_questions'):
        combined = {_json(item): item for row in (primary, *group) for item in (row.get(key) or ())}
        if combined:
            merged[key] = list(combined.values())
    return merged


def _same_evidenced_item(existing, candidate, evidence):
    if any(existing[field] != candidate[field] for field in ('kind', 'time', 'end_date', 'end_time')):
        return False
    old_refs = {(ref['id'], ref['version']) for ref in existing.get('evidence', ())}
    if not any((ref['id'], ref['version']) in old_refs for ref in evidence):
        return False
    old = _normalize_title(existing['title']).replace('学生代表大会', '学代会')
    new = _normalize_title(candidate['title']).replace('学生代表大会', '学代会')
    return SequenceMatcher(None, old, new).ratio() >= 0.60


def _generic_online_location(location):
    return bool(re.fullmatch(r'(?:线上|在线)(?:[（(][^）)]*[）)])?', location))


def _possibly_same_essay(existing, candidate):
    if any(existing[field] != candidate[field] for field in ('kind', 'time', 'end_date', 'end_time')):
        return False
    subjects, numbers = [], []
    for item in (existing, candidate):
        if item['kind'] != 'deadline' or not all(word in item['title'] for word in ('批改网', '作文')):
            return False
        subjects.append(set(re.findall(r'《([^》]+)》', item['title'])))
        numbers.append(set(re.findall(r'题号\s*(\d{4,})', item['title'] + ' ' + item['details'])))
    return all(not left or not right or bool(left & right)
               for left, right in (subjects, numbers))


def _evidence(rows):
    unique = {}
    for row in rows:
        key = (str(row['id']), int(row['version']), str(row.get('field', '')), str(row.get('section') or ''))
        source = {'id': key[0], 'version': key[1], 'field': key[2]}
        if key[3]:
            source['section'] = key[3][:100]
        if row.get('quote'):
            source['quote'] = str(row['quote'])[:240]
        unique[key] = source
    return list(unique.values())


def validate_schedule_fields(values, existing=None):
    clean = {field: str(values.get(field, (existing or {}).get(field, '')) or '').strip()
             for field in _FIELDS}
    clean['kind'] = clean['kind'] or 'event'
    if not clean['title'] or clean['kind'] not in ('event', 'deadline'):
        raise ValueError('请输入事项名称并选择日程类型。')
    if not clean['date']:
        raise ValueError('请选择日期。')
    for name in ('date', 'end_date'):
        if clean[name]:
            try:
                clean[name] = date.fromisoformat(clean[name]).isoformat()
            except ValueError:
                raise ValueError('请检查日期格式。') from None
    for name in ('time', 'end_time'):
        if clean[name]:
            try:
                clean[name] = ('24:00' if clean[name] in {'24:00', '24:00:00'}
                               else time.fromisoformat(clean[name]).strftime('%H:%M'))
            except ValueError:
                raise ValueError('请输入有效时间，例如 18:30 或 24:00。') from None
    try:
        start = schedule_moment(clean['date'], clean['time'], default=time.min)
        if clean['end_date'] or clean['end_time']:
            end = schedule_moment(clean['end_date'] or clean['date'], clean['end_time'])
            if end < start:
                raise ValueError('结束时间早于开始时间。')
    except OverflowError:
        raise ValueError('请输入有效日期和时间。') from None
    return clean


class Calendar:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS calendar_events(
                    account TEXT, id TEXT, date TEXT, status TEXT, value TEXT,
                    PRIMARY KEY(account,id));
                CREATE INDEX IF NOT EXISTS calendar_date ON calendar_events(account,date);
                CREATE TABLE IF NOT EXISTS calendar_pending(
                    account TEXT, id TEXT, status TEXT, value TEXT,
                    PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS calendar_history(
                    seq INTEGER PRIMARY KEY, account TEXT, id TEXT, created_at INTEGER,
                    action TEXT, before TEXT, after TEXT, undone INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS calendar_audit ON calendar_history(account,seq);
                CREATE TABLE IF NOT EXISTS calendar_operations(
                    account TEXT, id TEXT, result TEXT, PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS personal_profile(
                    account TEXT, key TEXT, value TEXT, PRIMARY KEY(account,key));
                CREATE TABLE IF NOT EXISTS image_notes(
                    account TEXT, chat TEXT, digest TEXT, detail INTEGER, value TEXT,
                    PRIMARY KEY(account,chat,digest,detail));
            ''')
        self.memory = SchedulingMemory(self)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _transaction(self):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @staticmethod
    def _one(db, table, account, key):
        row = db.execute(f'SELECT value FROM {table} WHERE account=? AND id=?',
                         (account, key)).fetchone()
        if row is None:
            raise ValueError('找不到对应的事项。')
        return json.loads(row['value'])

    def schedule(self, account, start='', end=''):
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT value FROM calendar_events WHERE account=? AND status IN ('active','completed')
                   AND date <= ? AND (date >= ? OR json_extract(value, '$.end_date') >= ?
                   OR (status='active' AND json_extract(value, '$.kind')='deadline'))
                   ORDER BY date, json_extract(value, '$.time')""",
                (account, end or '9999-12-31', start or '0001-01-01', start or '0001-01-01'))
            return [json.loads(row[0]) for row in rows]

    def get(self, account, event_id):
        with closing(self._connect()) as db:
            return self._one(db, 'calendar_events', account, event_id)

    def has_visible_events(self, account):
        with closing(self._connect()) as db:
            return db.execute("SELECT 1 FROM calendar_events WHERE account=? AND status IN ('active','completed') LIMIT 1",
                              (account,)).fetchone() is not None

    def search(self, account, query='', start='', end='', limit=20):
        query = _normalize_title(query)
        result = []
        for row in self.schedule(account, start, end):
            if start and row['date'] < start and (row['end_date'] or row['date']) < start:
                continue
            score = max((SequenceMatcher(None, query, _normalize_title(row[key])).ratio()
                         for key in ('title', 'location')), default=0)
            if query and (query in _normalize_title(row['title']) or
                          query in _normalize_title(row['details'])):
                score = 1
            if not query or score >= 0.30:
                result.append((score, row))
        result.sort(key=lambda item: -item[0])
        return [row for _, row in result[:limit]]

    def pending(self, account):
        with closing(self._connect()) as db:
            rows = self._pending_rows(db, account)
            open_rows = [row for row in rows if row['status'] == 'pending']
            resolved_relays = [row for row in rows if row['status'] in ('accepted', 'ignored')
                               and _relay_subject(row['title'])]
            same_relay = _relay_matcher(db, account)
            unique = []
            for row in open_rows:
                if any(same_relay(row, old) for old in resolved_relays):
                    continue
                for index, other in enumerate(unique):
                    if _same_pending(row, other) or same_relay(row, other):
                        if _pending_priority(row) > _pending_priority(other):
                            unique[index] = _merge_pending(row, [other])
                        else:
                            unique[index] = _merge_pending(other, [row])
                        break
                else:
                    unique.append(row)
            return unique

    @staticmethod
    def _pending_rows(db, account):
        return [json.loads(row[0]) for row in db.execute(
            'SELECT value FROM calendar_pending WHERE account=? ORDER BY rowid DESC', (account,))]

    @staticmethod
    def _related_pending(db, account, row):
        same_relay = _relay_matcher(db, account)
        return [other for raw, in db.execute(
            "SELECT value FROM calendar_pending WHERE account=? AND status='pending' AND id<>?",
            (account, row['id'])) if (other := json.loads(raw))
            and (_same_pending(row, other) or same_relay(row, other))]

    def search_pending(self, account, query='', start='', end='', *, limit=8):
        normalized = _normalize_title(query[:160])
        result = []
        for row in self.pending(account):
            fields = row['fields']
            dates = {day for day in (fields.get('date'), *(item.get('fields', item).get('date')
                      for item in row.get('candidates', ()) if isinstance(item, dict)
                      and isinstance(item.get('fields', item), dict))) if day}
            if dates and (start or end) and not any(
                    (not start or start <= day) and (not end or day <= end) for day in dates):
                continue
            title = _normalize_title(row['title'])
            score = (1 if normalized and (normalized in title or title and title in normalized)
                     else SequenceMatcher(None, normalized, title).ratio() if normalized else .5)
            if score < .38:
                continue
            result.append((score, {
                'id': row['id'], 'title': row['title'], 'status': row['status'],
                'fields': {key: value for key, value in fields.items() if key != 'details'},
                'reason': str(row.get('reason') or '')[:220],
                'question': str(row.get('question') or '')[:180],
                'answered': bool(row.get('answer')),
                'profile_key': row.get('profile_key'),
                'candidate_dates': sorted(dates),
                'evidence': row.get('evidence', [])[:4],
            }))
        return [row for _, row in sorted(result, key=lambda item: -item[0])[:limit]]

    def get_pending(self, account, pending_id):
        with closing(self._connect()) as db:
            row = self._one(db, 'calendar_pending', account, pending_id)
            if row['status'] == 'pending':
                return _merge_pending(row, self._related_pending(db, account, row))
            return row

    def cleanup_pending(self, account, *, apply=False):
        """Find evidenced duplicates and optionally merge them in a reversible transaction."""
        connection = self._transaction() if apply else closing(self._connect())
        with connection as db:
            rows = self._pending_rows(db, account)
            relay = _relay_matcher(db, account)
            pending = [row for row in rows if row['status'] == 'pending']
            resolved = [row for row in rows if row['status'] in ('accepted', 'ignored')]
            groups = []
            for row in pending:
                terminal = next((item for item in resolved if _same_pending_for_cleanup(row, item, relay)), None)
                if terminal:
                    group = next((group for group in groups if group[0]['id'] == terminal['id']
                                  and all(_same_pending_for_cleanup(row, item, relay) for item in group)), None)
                    if group is None:
                        groups.append([terminal, row])
                    else:
                        group.append(row)
                    continue
                group = next((group for group in groups if group[0]['status'] == 'pending'
                              and all(_same_pending_for_cleanup(row, item, relay) for item in group)), None)
                if group is None:
                    groups.append([row])
                else:
                    group.append(row)
            groups = [group for group in groups if len(group) > 1]
            matched = sum(len(group) - 1 for group in groups)
            result = {'checked': len(pending), 'duplicates': matched, 'merged': 0,
                      'titles': list(dict.fromkeys(group[0]['title'] for group in groups))}
            if not (apply and groups):
                return result
            before, after = {}, {}
            for group in groups:
                leader = group[0] if group[0]['status'] != 'pending' else max(group, key=_pending_priority)
                others = [row for row in group if row['id'] != leader['id']]
                if leader['status'] == 'pending':
                    before[leader['id']] = leader
                    after[leader['id']] = _combine_pending_candidates(leader, others)
                for row in others:
                    before[row['id']] = row
                    after[row['id']] = {**row, 'status': 'merged', 'merged_into': leader['id']}
            self._write_pending_states(db, account, after)
            audit = db.execute('''INSERT INTO calendar_history(account,id,created_at,action,before,after)
                                VALUES(?,?,?,?,?,?)''',
                               (account, 'pending:' + uuid4().hex, _now(), '合并重复待定',
                                _json({'rows': before}),
                                _json({'title': f'合并 {matched} 条重复待定', 'rows': after})))
            return {**result, 'merged': matched, 'undo_id': str(audit.lastrowid)}

    @staticmethod
    def _write_pending_states(db, account, rows):
        db.executemany('UPDATE calendar_pending SET status=?,value=? WHERE account=? AND id=?',
                       [(row['status'], _json(row), account, key) for key, row in rows.items()])

    def read_profile(self, account, key=None):
        if not key:
            with closing(self._connect()) as db:
                extra = db.execute('SELECT key FROM personal_profile WHERE account=?', (account,))
                return {'fields': {**{item: profile_label(item) for item, in extra}, **PROFILE_FIELDS}}
        if not valid_profile_key(key):
            raise ValueError('画像字段请使用简短的英文标识。')
        with closing(self._connect()) as db:
            row = db.execute('SELECT value FROM personal_profile WHERE account=? AND key=?', (account, key)).fetchone()
        return {'key': key, 'label': profile_label(key), 'value': row[0] if row else ''}

    def profile(self, account):
        with closing(self._connect()) as db:
            return dict(db.execute('SELECT key,value FROM personal_profile WHERE account=?', (account,)))

    def image_note(self, account, chat, digest, detailed):
        with closing(self._connect()) as db:
            match = db.execute('''SELECT value FROM image_notes WHERE account=? AND chat=? AND digest=?
                AND detail>=? ORDER BY detail DESC LIMIT 1''', (account, chat, digest, int(detailed))).fetchone()
            return json.loads(match[0]) if match else None

    def save_image_note(self, account, chat, digest, detailed, note):
        with self._transaction() as db:
            db.execute('INSERT OR REPLACE INTO image_notes VALUES (?,?,?,?,?)',
                       (account, chat, digest, int(detailed), _json(note)))

    def save_profile(self, account, values):
        with self._transaction() as db:
            for key, value in values.items():
                if not valid_profile_key(key):
                    raise ValueError('画像字段请使用简短的英文标识。')
                value = str(value or '').strip()[:1000]
                self.memory.profile_changed(db, account, key, value)
                if value:
                    db.execute('INSERT OR REPLACE INTO personal_profile VALUES(?,?,?)', (account, key, value))
                else:
                    db.execute('DELETE FROM personal_profile WHERE account=? AND key=?', (account, key))

    def repair_week_dates(self, account, message):
        with self._transaction() as db:
            marker = 'repair:source-relative-week:v1'
            if db.execute('SELECT 1 FROM calendar_operations WHERE account=? AND id=?',
                          (account, marker)).fetchone():
                return 0
            changed = 0
            rows = db.execute("SELECT value FROM calendar_events WHERE account=? AND status='active'",
                              (account,)).fetchall()
            for row in rows:
                before = json.loads(row[0])
                refs = before.get('evidence') or []
                if not refs or set(before.get('manual_fields', ())) & {'date', 'end_date'}:
                    continue
                sources = [message(account, ref['id'], ref.get('version')) or {} for ref in refs]
                fixed = grounded_fields(before, refs, sources)
                if fixed == before:
                    continue
                try:
                    fixed.update(validate_schedule_fields(fixed))
                except ValueError:
                    continue
                fixed['version'] += 1
                self._write(db, account, fixed, before, '校准相对日期')
                changed += 1
            db.execute('INSERT INTO calendar_operations VALUES (?,?,?)', (account, marker, _json(changed)))
            return changed

    def history(self, account, limit=150):
        with closing(self._connect()) as db:
            rows = db.execute('SELECT * FROM calendar_history WHERE account=? ORDER BY seq DESC LIMIT ?',
                              (account, limit))
            return [self._history_row(row) for row in rows]

    @staticmethod
    def _history_row(row):
        before = json.loads(row['before']) if row['before'] else None
        after = json.loads(row['after'])
        return {'id': str(row['seq']), 'event_id': row['id'], 'title': after['title'],
                'action': row['action'], 'before': before, 'after': after,
                'created_at': row['created_at'], 'undone': bool(row['undone'])}

    @staticmethod
    def _write(db, account, event, before, action, *, audit=True):
        db.execute('''INSERT INTO calendar_events VALUES(?,?,?,?,?)
            ON CONFLICT(account,id) DO UPDATE SET date=excluded.date,status=excluded.status,value=excluded.value''',
                   (account, event['id'], event['date'], event['status'], _json(event)))
        if audit:
            db.execute('''INSERT INTO calendar_history(account,id,created_at,action,before,after)
                          VALUES(?,?,?,?,?,?)''', (account, event['id'], _now(), action,
                                                   _json(before) if before else None, _json(event)))
        return event

    def _save(self, db, account, values, event_id=None, evidence=(), manual=True, *, new_id=None):
        before = self._one(db, 'calendar_events', account, event_id) if event_id else None
        if before and manual and 'version' in values and values['version'] != before['version']:
            raise ValueError('事项已有新变更，请重新打开编辑后保存。')
        clean = validate_schedule_fields(values, before)
        event = {**clean, 'id': event_id or new_id or uuid4().hex, 'status': (before or {}).get('status', 'active'),
                 'version': (before or {}).get('version', 0) + 1}
        event['evidence'] = _evidence([*(before or {}).get('evidence', []), *evidence])
        locks = set((before or {}).get('manual_fields', []))
        if manual:
            locks.update(field for field in _FIELDS if field in values and
                         (before is None or before[field] != clean[field]))
        event['manual_fields'] = sorted(locks)
        if before and all(value == before.get(key) for key, value in event.items() if key != 'version'):
            return before
        return self._write(db, account, event, before, '修改' if before else '新建')

    def save(self, account, values, event_id=None):
        with self._transaction() as db:
            return self._save(db, account, values, event_id)

    def _state(self, db, account, event_id, status, evidence=(), *, visible_only=False):
        before = self._one(db, 'calendar_events', account, event_id)
        if before['status'] == status:
            return before
        if visible_only and before['status'] not in _VISIBLE:
            raise ValueError('该事项已删除或取消，可在变更记录中查看。')
        event = {**before, 'status': status, 'version': before['version'] + 1,
                 'evidence': _evidence([*before['evidence'], *evidence])}
        label = {'completed': '已完成', 'active': '恢复进行', 'deleted': '删除', 'cancelled': '取消'}[status]
        return self._write(db, account, event, before, label)

    def action(self, account, event_id, action):
        status = {'complete': 'completed', 'completed': 'completed', 'reopen': 'active',
                  'restore': 'active', 'delete': 'deleted', 'cancel': 'cancelled'}.get(action, action)
        if status not in (*_VISIBLE, 'deleted', 'cancelled'):
            raise ValueError('无法识别的日程操作。')
        with self._transaction() as db:
            return self._state(db, account, event_id, status, visible_only=action in {'complete', 'reopen', 'delete'})

    def undo(self, account, change_id):
        with self._transaction() as db:
            row = db.execute('SELECT * FROM calendar_history WHERE account=? AND seq=?',
                             (account, change_id)).fetchone()
            if row is None or row['undone']:
                raise ValueError('这条变更已撤销或不存在。')
            change = self._history_row(row)
            if change['action'] == '合并重复待定':
                for key, after in change['after']['rows'].items():
                    if self._one(db, 'calendar_pending', account, key) != after:
                        raise ValueError('待定事项已有后续变更，无法还原这次合并。')
                self._write_pending_states(db, account, change['before']['rows'])
                db.execute('UPDATE calendar_history SET undone=1 WHERE account=? AND seq=?', (account, change_id))
                return {'id': change['event_id'], 'title': '已撤销待定合并'}
            current = self._one(db, 'calendar_events', account, change['event_id'])
            # Restoration increments the version, so an earlier change can be undone if
            # its recorded result matches the restored fields.
            if any(value != current.get(key) for key, value in change['after'].items() if key != 'version'):
                raise ValueError('事项后来有新变更，请先撤销较新的变更。')
            restored = change['before'] or {**current, 'status': 'deleted'}
            restored = {**restored, 'version': current['version'] + 1}
            self._write(db, account, restored, current, '撤销')
            db.execute('UPDATE calendar_history SET undone=1 WHERE seq=?', (change_id,))
            return restored

    def _pending(self, db, account, values, evidence, reason, question='', candidates=(),
                 event_id=None, operation='create', profile_key=None, profile_questions=(), default_ready=None):
        signature = _json([_normalize_title(values.get('title', '')), values.get('date'), event_id,
                           operation, values, [(e['id'], e['version']) for e in evidence]])
        identifier = sha256(signature.encode()).hexdigest()[:32]
        row = {'id': identifier, 'status': 'pending', 'title': values.get('title') or '待确认的事项',
               'fields': values, 'event_id': event_id, 'operation': operation,
               'evidence': evidence, 'reason': reason, 'question': question,
               'candidates': candidates, 'created_at': _now()}
        if event_id:
            existing = self._one(db, 'calendar_events', account, event_id)
            row['existing_fields'] = {key: existing[key] for key in _FIELDS if key in existing}
        if profile_key:
            row['profile_key'] = profile_key
        if profile_questions:
            row['profile_questions'] = profile_questions
        if default_ready is not None:
            row['default_ready'] = bool(default_ready)
        same_relay = _relay_matcher(db, account)
        matching = [other for other in self._pending_rows(db, account) if other['status'] != 'merged'
                    if _same_pending(other, row) or same_relay(other, row)]
        for other in matching:
            if other['status'] in ('accepted', 'ignored'):
                return {'id': other['id'], 'status': 'suppressed'}
        if matching:
            primary = max(matching, key=_pending_priority)
            merged = _merge_pending(primary, [row])
            db.execute('UPDATE calendar_pending SET value=? WHERE account=? AND id=?',
                       (_json(merged), account, primary['id']))
            return merged
        db.execute('INSERT OR IGNORE INTO calendar_pending VALUES(?,?,?,?)',
                   (account, identifier, 'pending', _json(row)))
        saved = self._one(db, 'calendar_pending', account, identifier)
        if saved['status'] == 'merged':
            return {'id': saved['merged_into'], 'status': 'suppressed'}
        return saved

    def resolve(self, account, pending_id, action, fields=None):
        with self._transaction() as db:
            row = self._one(db, 'calendar_pending', account, pending_id)
            if row['status'] != 'pending':
                raise ValueError('这条待定已经处理。')
            related = self._related_pending(db, account, row)
            row = _merge_pending(row, related)
            result = row
            if action in ('add', 'accept', 'edit', 'confirm', 'resolve'):
                if row.get('operation') == 'cancel' and row['event_id']:
                    result = self._state(db, account, row['event_id'], 'cancelled', row['evidence'])
                else:
                    result = self._save(db, account, {**row['fields'], **(fields or {})},
                                        row['event_id'], row['evidence'])
                row['status'] = 'accepted'
            elif action in ('ignore', 'dismiss'):
                row['status'] = 'ignored'
            elif action == 'record_answer':
                row['answer'] = str((fields or {}).get('answer', ''))[:1000]
            elif action == 'answered':
                row['status'] = 'accepted'
            else:
                raise ValueError('无法识别的待定处理操作。')
            db.execute('UPDATE calendar_pending SET status=?,value=? WHERE account=? AND id=?',
                       (row['status'], _json(row), account, pending_id))
            if row['status'] != 'pending':
                for other in related:
                    other['status'] = row['status']
                    db.execute('UPDATE calendar_pending SET status=?,value=? WHERE account=? AND id=?',
                               (other['status'], _json(other), account, other['id']))
            return result

    def apply_ai(self, account, action, values, evidence, *, event_id=None, version=None,
                 reason='', question='', candidates=(), operation_id='', profile_key=None,
                 profile_questions=(), default_ready=None, pending_operation='create'):
        evidence = _evidence(evidence)
        if not evidence:
            raise ValueError('请提供可回查的消息版本作为依据。')
        with self._transaction() as db:
            previous = db.execute('SELECT result FROM calendar_operations WHERE account=? AND id=?',
                                  (account, operation_id)).fetchone() if operation_id else None
            if previous:
                return json.loads(previous[0])
            result = self._apply_ai(db, account, action, values, evidence, event_id, version,
                                    reason, question, candidates, profile_key, profile_questions, default_ready,
                                    pending_operation)
            if operation_id:
                db.execute('INSERT INTO calendar_operations VALUES(?,?,?)', (account, operation_id, _json(result)))
            return result

    def _apply_ai(self, db, account, action, values, evidence, event_id, version, reason,
                  question, candidates, profile_key, profile_questions, default_ready, pending_operation):
        existing = self._one(db, 'calendar_events', account, event_id) if event_id else None
        values = {key: str(val or '') for key, val in values.items() if key in _FIELDS}
        if existing:
            values.setdefault('title', existing['title'])
        if action == 'pending' and expired({**(existing or {}), **values}, candidates):
            return {'status': 'outside_calendar', 'title': values.get('title')}
        if action == 'pending':
            return self._pending(db, account, values, evidence, reason or '消息需要确认',
                                 question, candidates, event_id, pending_operation, profile_key=profile_key,
                                 profile_questions=profile_questions, default_ready=default_ready)
        if action in ('modify', 'cancel') and not existing:
            raise ValueError('请先找到对应日程。')
        if existing:
            if existing['status'] in ('deleted', 'cancelled'):
                return {'status': 'suppressed', 'id': event_id}
            changed_locks = any(key in existing['manual_fields'] and existing[key] != value
                                for key, value in values.items())
            if version != existing['version'] or changed_locks or (action == 'cancel' and existing['manual_fields']):
                return self._pending(db, account, values, evidence,
                                     '日程已有手工填写的内容或在分析期间发生变化',
                                     question, candidates, event_id, action, default_ready=False)
        if action == 'cancel':
            return self._state(db, account, event_id, 'cancelled', evidence)
        clean = validate_schedule_fields(values, existing)
        today = date.today()
        if date.fromisoformat(clean['end_date'] or clean['date']) < today:
            recent_deadline = clean['kind'] == 'deadline' and date.fromisoformat(clean['date']) >= today - timedelta(days=7)
            if not recent_deadline and not existing:
                return {'status': 'outside_calendar', 'title': clean['title']}
        if existing:
            return self._save(db, account, clean, event_id, evidence, manual=False)
        title = _normalize_title(clean['title'])
        for row in db.execute('SELECT value FROM calendar_events WHERE account=? AND date=?', (account, clean['date'])):
            match = json.loads(row[0])
            same_notice = _same_evidenced_item(match, clean, evidence)
            if _normalize_title(match['title']) != title and not same_notice:
                if match['status'] in _VISIBLE and _possibly_same_essay(match, clean):
                    return self._pending(db, account, clean, evidence, '同一平台已有同一截止时间的作文，需确认是否为同一题',
                                         '两条通知指的是同一篇作文吗？', default_ready=False)
                continue
            if match['status'] in ('deleted', 'cancelled'):
                return {'status': 'suppressed', 'id': match['id']}
            conflicting = {key: clean[key] for key in ('time', 'end_date', 'end_time', 'location')
                           if clean[key] and match[key] and clean[key] != match[key]}
            supplemental = {}
            if same_notice and 'location' in conflicting:
                old_generic = _generic_online_location(match['location'])
                new_generic = _generic_online_location(clean['location'])
                old_url = match['location'].startswith(('https://', 'http://'))
                new_url = clean['location'].startswith(('https://', 'http://'))
                if (old_generic and (new_url or new_generic)) or (new_generic and old_url):
                    conflicting.pop('location')
                    if old_generic and new_url and 'location' not in match['manual_fields']:
                        supplemental['location'] = clean['location']
            if conflicting:
                return self._pending(db, account, clean, evidence, '新通知和已有日程的时间或地点不一致',
                                     question, [conflicting], match['id'], 'modify', default_ready=False)
            return self._save(db, account, supplemental, match['id'], evidence, manual=False)
        ignored = db.execute("SELECT value FROM calendar_pending WHERE account=? AND status='ignored'", (account,))
        for row in ignored:
            old = json.loads(row[0])
            if _normalize_title(old['title']) == title and old['fields'].get('date') == clean['date']:
                return {'status': 'suppressed', 'id': old['id']}
        return self._save(db, account, clean, evidence=evidence, manual=False)
