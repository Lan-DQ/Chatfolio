"""Account-local scheduling memory and the evidence behind personal facts."""
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import re


MEMORY_KINDS = {'preference': '我的排程偏好', 'timetable': '课表', 'academic_calendar': '校历',
                'roster': '分组与场次', 'course_rule': '课程与提交规则', 'reference': '其他排程资料'}
_CLASS_CODE = re.compile(r'(?<![A-Za-z0-9])([A-Za-z]{1,4}\d{1,6})(?![A-Za-z0-9])')
_CLASS_STATEMENT = re.compile(
    r'(?:^|[。！\n])\s*我(?:的|是|在|属于)?\s*[「“《]?([\w\u3400-\u9fff ·—-]{1,50}?)'
    r'[」”》]?\s*(?:的)?\s*(?:(?:分班|班级|课程班)\s*(?:是|为|[:：])?\s*|(?:是|在|属于)\s*)'
    r'([A-Za-z]{1,4}\d{1,6})\s*班?(?=$|[\s，。！？；、,.!])', re.IGNORECASE)
_REVISION = re.compile(r'(?:以本[表版文件]为准|替代|修订|更正|更新版|新版|作废|调整后)')


def self_class_statements(row):
    if row.get('role') != 'self' or row.get('status') in ('missing', 'deleted', 'recalled') or re.search(
            r'引用消息|转发|我同学|不是|好像|大概|如果|可能|不知道|不确定|[？?]', str(row.get('text') or '')):
        return
    for match in _CLASS_STATEMENT.finditer(str(row.get('text') or '')):
        course = re.sub(r'(?:的)?(?:课程班级|课程班|班级|分班)$', '', match[1].strip(' 的')).strip()
        if course and course not in ('这个', '那个', '目前', '我们', '学校'):
            yield 'class:' + course, match[2].upper(), match[0].strip('。！\n ')


def self_profile_statements(row):
    yield from self_class_statements(row)
    text = str(row.get('text') or '').strip(' 。！')
    if row.get('role') != 'self' or row.get('status') in ('missing', 'deleted', 'recalled'):
        return
    if re.fullmatch(r'我(?:目前|现在)?(?:还是|是)?(?:一名)?(?:在读学生|本科生|研究生|大学生|本科在读|研究生在读)', text):
        yield 'student_status', '是', text
    elif re.fullmatch(r'我(?:目前|现在)?(?:不是在读学生|不是学生|已毕业|已经毕业)', text):
        yield 'student_status', '否', text
    elif match := re.fullmatch(r'我(?:目前|现在)?(?:就读于|在读于)([\w·-]{2,40}(?:大学|学院|学校))', text):
        yield 'organization', match[1], text
        yield 'student_status', '是', text
    elif match := re.fullmatch(r'我(?:目前|现在)?(?:是|在读)(大一|大二|大三|大四|研一|研二|研三)', text):
        yield 'education', match[1], text
        yield 'student_status', '是', text


def _key(*parts):
    return sha256(_json(parts).encode()).hexdigest()[:32]


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _text(value, size):
    return str(value or '').strip()[:size]


def _stamp():
    return int(datetime.now().timestamp())


def _clean_date(value):
    return date.fromisoformat(str(value)).isoformat() if value else ''


class SchedulingMemory:
    def __init__(self, calendar):
        self.calendar = calendar
        with closing(calendar._connect()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS scheduling_memory(
                    account TEXT, id TEXT, status TEXT, value TEXT,
                    PRIMARY KEY(account,id));
                CREATE INDEX IF NOT EXISTS scheduling_memory_status ON scheduling_memory(account,status);
                CREATE TABLE IF NOT EXISTS profile_fact_source(
                    account TEXT, key TEXT, value TEXT, PRIMARY KEY(account,key));
            ''')

    @staticmethod
    def _get(db, account, table, column, identifier):
        row = db.execute(f'SELECT value FROM {table} WHERE account=? AND {column}=?',
                         (account, identifier)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def profile_changed(db, account, key, value):
        old = SchedulingMemory._get(db, account, 'profile_fact_source', 'key', key) or {}
        if not value and not old:
            return
        if old.get('value') == value and old.get('status') != 'conflict':
            return
        row = {'key': key, 'value': value, 'status': 'active' if value else 'disabled',
               'origin': 'user', 'updated_at': _stamp()}
        if old.get('value') == value and old.get('source'):
            row['source'] = old['source']
        db.execute('INSERT OR REPLACE INTO profile_fact_source VALUES(?,?,?)', (account, key, _json(row)))

    def record_fact(self, account, key, value, source):
        from workspace_calendar import valid_profile_key
        is_class = valid_profile_key(key) and key.startswith('class:') and _CLASS_CODE.fullmatch(value)
        verified_field = (key == 'student_status' and value in ('是', '否')
                          or key in ('organization', 'education') and bool(value.strip()))
        if not is_class and not verified_field:
            raise ValueError('需要有原文依据的画像字段。')
        with self.calendar._transaction() as db:
            old = self._get(db, account, 'profile_fact_source', 'key', key) or {}
            current = db.execute('SELECT value FROM personal_profile WHERE account=? AND key=?',
                                 (account, key)).fetchone()
            known = current[0] if current else ''
            if old.get('status') in ('disabled', 'deleted'):
                return {'status': 'disabled'}
            if known.casefold() == value.casefold():
                return {'status': 'known'}
            if known and old.get('candidate', {}).get('value') == value:
                return {'status': 'conflict'}
            if known and old.get('dismissed') == value:
                return {'status': 'kept'}
            stamp = _stamp()
            if known:
                row = {'key': key, 'value': known, 'status': 'conflict', 'origin': old.get('origin', 'user'),
                       'source': old.get('source'), 'candidate': {'value': value, 'source': source},
                       'updated_at': stamp}
            else:
                row = {'key': key, 'value': value, 'status': 'active', 'source': source,
                       'origin': 'evidence', 'updated_at': stamp}
                db.execute('INSERT INTO personal_profile VALUES(?,?,?)', (account, key, value))
            db.execute('INSERT OR REPLACE INTO profile_fact_source VALUES(?,?,?)', (account, key, _json(row)))
            return {'status': row['status'], 'key': key}

    def fact_sources(self, account):
        with closing(self.calendar._connect()) as db:
            return {key: json.loads(value) for key, value in db.execute(
                'SELECT key,value FROM profile_fact_source WHERE account=?', (account,))}

    def use_fact(self, account, key, action):
        with self.calendar._transaction() as db:
            row = self._get(db, account, 'profile_fact_source', 'key', key)
            if not row:
                raise ValueError('找不到这条画像依据。')
            if action == 'candidate' and row.get('candidate'):
                candidate = row.pop('candidate')
                row.update(candidate, origin='user', status='active')
            elif action == 'keep':
                dismissed = row.pop('candidate', {})
                row.update(origin='user', status='active', dismissed=dismissed.get('value'))
            elif action == 'enable':
                row.update(status='active')
            elif action in ('disable', 'delete'):
                row.pop('candidate', None)
                row.update(status='disabled' if action == 'disable' else 'deleted')
                if action == 'delete':
                    row = {'key': key, 'status': 'deleted'}
            else:
                raise ValueError('这条画像当前不能执行此操作。')
            row['updated_at'] = _stamp()
            if row['status'] == 'active':
                db.execute('INSERT OR REPLACE INTO personal_profile VALUES(?,?,?)', (account, key, row['value']))
            else:
                db.execute('DELETE FROM personal_profile WHERE account=? AND key=?', (account, key))
            db.execute('INSERT OR REPLACE INTO profile_fact_source VALUES(?,?,?)', (account, key, _json(row)))
            return row

    def save(self, account, values, sources, *, scope_verified=False):
        kind = values.get('kind')
        if kind not in MEMORY_KINDS or kind == 'preference':
            raise ValueError('请选择有效的排程资料类型。')
        title = _text(values.get('title'), 120)
        summary = _text(values.get('summary'), 1000)
        scope = _text(values.get('scope'), 150)
        scope_key = _text(values.get('scope_key'), 100)
        start, end = _clean_date(values.get('valid_from')), _clean_date(values.get('valid_to'))
        if not title or not summary or not scope or not sources or (end and start > end):
            raise ValueError('资料需要名称、摘要、适用范围、有效期顺序及可定位来源。')
        schedule = []
        for item in (values.get('schedule') or [])[:60]:
            course = _text(item.get('course'), 100)
            weekday = int(item.get('weekday') or 0)
            begin = _text(item.get('start_time'), 5)
            finish = _text(item.get('end_time'), 5)
            if not course or not 1 <= weekday <= 7:
                raise ValueError('课表条目需要课程名及星期 1–7。')
            if begin:
                begin = time.fromisoformat(begin).strftime('%H:%M')
            if finish:
                finish = time.fromisoformat(finish).strftime('%H:%M')
            if finish and begin and finish < begin:
                raise ValueError('课表中的结束时间应晚于开始时间。')
            weeks = sorted({int(week) for week in item.get('weeks') or []})
            if any(not 1 <= week <= 60 for week in weeks):
                raise ValueError('请检查课表的有效周次。')
            schedule.append({'course': course, 'weekday': weekday, 'start_time': begin, 'end_time': finish,
                             'period': _text(item.get('period'), 30), 'weeks': weeks,
                             'location': _text(item.get('location'), 100),
                             'except_dates': sorted({_clean_date(value) for value in item.get('except_dates') or [] if value})})
        week_one = _clean_date(values.get('week_one'))
        if week_one and date.fromisoformat(week_one).weekday():
            raise ValueError('教学周起点应填写第一教学周的周一。')
        if kind == 'timetable' and not schedule:
            raise ValueError('请提供至少一条有据可查的课程条目。')
        body = {'kind': kind, 'title': title, 'summary': summary, 'scope': scope, 'scope_key': scope_key,
                'valid_from': start, 'valid_to': end, 'term': _text(values.get('term'), 60),
                'schedule': schedule, 'week_one': week_one, 'sources': sources,
                'scope_verified': scope_verified, 'scope_options': [_text(option, 60) for option in
                                                                    (values.get('scope_options') or [])[:8]]}
        family = _key(kind, title.casefold(), scope.casefold(), body['term'] or start)
        identifier = _key(family, summary, schedule, body['week_one'], start, end)
        with self.calendar._transaction() as db:
            old = self._get(db, account, 'scheduling_memory', 'id', identifier)
            status = 'check_scope' if kind == 'timetable' and not scope_verified else 'active'
            if old:
                if old['status'] == 'check_scope' and scope_verified:
                    old.update(status='active', scope_verified=True, updated_at=_stamp())
                    self._write(db, account, old)
                return {'status': old['status'], 'id': identifier}
            row = {**body, 'id': identifier, 'family': family, 'status': status, 'updated_at': _stamp(),
                   'version': 1}
            latest = db.execute('''SELECT value FROM scheduling_memory WHERE account=? AND status IN
                ('active','check_scope') AND json_extract(value, '$.family')=?
                ORDER BY json_extract(value, '$.version') DESC LIMIT 1''', (account, family)).fetchone()
            if latest:
                prior = json.loads(latest[0])
                row.update(previous=prior['id'], version=prior['version'] + 1)
                if (status == 'active' and values.get('revises')
                        and _REVISION.search(' '.join(src.get('quote', '') for src in sources))):
                    self._write(db, account, {**prior, 'status': 'superseded'})
                else:
                    row['status'] = 'check_revision'
            self._write(db, account, row)
            return {'status': row['status'], 'id': identifier}

    @staticmethod
    def _write(db, account, row):
        db.execute('INSERT OR REPLACE INTO scheduling_memory VALUES(?,?,?,?)',
                   (account, row['id'], row['status'], _json(row)))

    def get(self, account, identifier):
        with closing(self.calendar._connect()) as db:
            row = self._get(db, account, 'scheduling_memory', 'id', identifier)
        if not row or row['status'] == 'deleted':
            raise ValueError('这条记忆已不可用。')
        return row

    def list(self, account):
        with closing(self.calendar._connect()) as db:
            rows = db.execute('''SELECT value FROM scheduling_memory WHERE account=? AND status<>'deleted'
                              ORDER BY CAST(json_extract(value, '$.updated_at') AS INTEGER) DESC, id''', (account,))
            return [json.loads(value) for value, in rows]

    def search(self, account, query='', on='', kind=''):
        moment = _clean_date(on) or date.today().isoformat()
        words = re.split(r'[\s,，/]+', str(query).casefold().strip()[:100]) if query else []
        scored = []
        for row in self.list(account):
            if row['status'] != 'active' or (kind and row['kind'] != kind):
                continue
            if (row['valid_from'] and moment < row['valid_from']) or (row['valid_to'] and moment > row['valid_to']):
                continue
            title = ' '.join(row[key] for key in ('title', 'scope', 'summary', 'term')).casefold()
            if on and not words:
                day = date.fromisoformat(moment)
                week_one = date.fromisoformat(row['week_one']) if row['week_one'] else None
                week = (day - week_one).days // 7 + 1 if week_one else None
                matched = [entry for entry in row['schedule'] if entry['weekday'] == day.isoweekday()
                           and moment not in entry['except_dates']
                           and (not entry['weeks'] or week in entry['weeks'])]
            else:
                matched = [entry for entry in row['schedule'] if any(word in entry['course'].casefold() for word in words)]
            score = sum(word in title for word in words) + len(matched)
            if words and not score:
                continue
            fields = {key: row[key] for key in ('id', 'title', 'summary', 'scope', 'term', 'valid_from',
                                                'valid_to', 'kind', 'week_one', 'sources')}
            fields['summary'] = fields['summary'][:400]
            fields['sources'] = [{**src, 'quote': src['quote'][:180]} for src in fields['sources'][:3]]
            fields['schedule'] = matched[:8]
            scored.append((score, row['updated_at'], fields))
        return [row for _, _, row in sorted(scored, key=lambda item: item[:2], reverse=True)[:5]]

    def add_preference(self, account, summary):
        summary = _text(summary, 1000)
        if not summary:
            raise ValueError('请填写要记住的排程偏好。')
        identifier = _key('manual-preference', summary)
        row = {'id': identifier, 'family': identifier, 'kind': 'preference', 'title': '我的排程偏好',
               'summary': summary, 'scope': '本人', 'scope_key': '', 'term': '', 'week_one': '',
               'valid_from': '', 'valid_to': '', 'schedule': [], 'sources': [], 'scope_options': [],
               'scope_verified': True, 'origin': 'user', 'status': 'active', 'version': 1,
               'updated_at': _stamp()}
        with self.calendar._transaction() as db:
            self._write(db, account, row)
        return row

    def preferences(self, account):
        return [row['summary'] for row in self.list(account)
                if row['kind'] == 'preference' and row['status'] == 'active'][:20]

    def action(self, account, identifier, action, changes=None):
        with self.calendar._transaction() as db:
            row = self._get(db, account, 'scheduling_memory', 'id', identifier)
            if not row or row['status'] == 'deleted':
                raise ValueError('这条记忆已不可用。')
            if action == 'delete':
                row = {'id': identifier, 'status': 'deleted', 'updated_at': _stamp()}
            elif action == 'disable':
                row.update(status='disabled', previous_status=row.get('status'))
            elif action == 'enable' and row['status'] == 'disabled':
                row['status'] = row.pop('previous_status', 'active')
            elif action == 'confirm' and row['status'] in ('check_scope', 'check_revision'):
                if row['status'] == 'check_revision' and row.get('previous'):
                    prior = self._get(db, account, 'scheduling_memory', 'id', row['previous'])
                    if prior and prior['status'] != 'deleted':
                        self._write(db, account, {**prior, 'status': 'superseded'})
                row.update(status='active', scope_verified=True)
            elif action == 'edit':
                changes = changes or {}
                start, end = _clean_date(changes.get('valid_from')), _clean_date(changes.get('valid_to'))
                if start and end and start > end:
                    raise ValueError('有效结束日期不能早于起始日期。')
                row.update(title=_text(changes.get('title'), 120) or row['title'],
                           scope=_text(changes.get('scope'), 150) or row['scope'],
                           summary=_text(changes.get('summary'), 1000) or row['summary'],
                           valid_from=start, valid_to=end, origin='user')
            else:
                raise ValueError('这条记忆当前不能执行此操作。')
            row['updated_at'] = _stamp()
            self._write(db, account, row)
            return row

    def timetable_preview(self, account, identifier):
        row = self.get(account, identifier)
        occurrences = self._occurrences(row)
        with closing(self.calendar._connect()) as db:
            pending = self._new_lessons(db, account, occurrences)
        by_day = {}
        for event in self.calendar.schedule(account, min(item['date'] for item in occurrences),
                                            max(item['date'] for item in occurrences)) if occurrences else ():
            by_day.setdefault(event['date'], []).append(event)
        overlaps = []
        for item in pending:
            for event in by_day.get(item['date'], ()):
                if event.get('kind') == 'deadline' or not event.get('time') or not item['time']:
                    continue
                first, second = item['time'], event['time']
                if first == second or first < second < (item['end_time'] or first) or (
                        second < first < (event.get('end_time') or second)):
                    overlaps.append({'lesson': item, 'event': event})
        return {'total': len(pending), 'start': row['valid_from'], 'end': row['valid_to'],
                'overlaps': overlaps, 'lessons': pending[:10]}

    @staticmethod
    def _occurrences(row):
        if row['kind'] != 'timetable' or row['status'] != 'active' or not row.get('scope_verified'):
            raise ValueError('请先确认这份课表适用于你。')
        if not row['valid_from'] or not row['valid_to']:
            raise ValueError('加入月历前请补充课表的有效日期。')
        start, end = date.fromisoformat(row['valid_from']), date.fromisoformat(row['valid_to'])
        if (end - start).days > 366:
            raise ValueError('一次只能加入一年以内的课程。')
        week_one = date.fromisoformat(row['week_one']) if row['week_one'] else None
        if not week_one and any(rule['weeks'] for rule in row['schedule']):
            raise ValueError('这份课表缺少第一教学周的日期。')
        result = {}
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            day_text = day.isoformat()
            week = (day - week_one).days // 7 + 1 if week_one else None
            for rule in row['schedule']:
                if rule['weekday'] != day.isoweekday() or day_text in rule['except_dates'] or (
                        rule['weeks'] and week not in rule['weeks']):
                    continue
                identifier = 'lesson-' + _key(day_text, rule['course'].casefold(),
                                               rule['period'] or rule['start_time'])
                result[identifier] = {'id': identifier, 'title': rule['course'], 'date': day_text,
                                      'kind': 'event', 'time': rule['start_time'], 'end_time': rule['end_time'],
                                      'location': rule['location'], 'details': rule['period']}
        return list(result.values())

    @staticmethod
    def _new_lessons(db, account, occurrences):
        if not occurrences:
            return []
        existing = db.execute('''SELECT id,value FROM calendar_events WHERE account=? AND date BETWEEN ? AND ?''',
                              (account, occurrences[0]['date'], occurrences[-1]['date']))
        identifiers, slots = set(), set()
        for identifier, value in existing:
            identifiers.add(identifier)
            event = json.loads(value)
            if event['status'] in ('active', 'completed'):
                slots.add((event['date'], event['title'].casefold(), event.get('time', '')))
        return [item for item in occurrences if item['id'] not in identifiers and
                (item['date'], item['title'].casefold(), item['time']) not in slots]

    def timetable_import(self, account, identifier):
        with self.calendar._transaction() as db:
            row = self._get(db, account, 'scheduling_memory', 'id', identifier)
            if not row or row['status'] == 'deleted':
                raise ValueError('这条记忆已不可用。')
            pending = self._new_lessons(db, account, self._occurrences(row))
            for item in pending:
                self.calendar._save(db, account, item, evidence=row['sources'], new_id=item['id'])
            return len(pending)
