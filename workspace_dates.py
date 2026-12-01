"""Resolve Chinese week-relative dates against the source message's date."""
from datetime import date, datetime, time, timedelta
import re

_WEEKDAY = '一二三四五六日'
_PATTERN = re.compile(r'(下下|下|本|这)(?:个)?(?:周|星期|礼拜)([一二三四五六日天1-7])')
_ATTACHED_DATE = re.compile(r'\s*[（(]?\s*(\d{1,2})\s*[./月]\s*(\d{1,2})(?!\d)(?:日|号)?')
_EXTENSION = re.compile(r'延[期长至到]|顺延|改[到为至]|重新开放|补报|补交|截止时间.{0,8}调整')


def relative_dates(text, anchor):
    result = []
    monday = anchor - timedelta(days=anchor.weekday())
    for match in _PATTERN.finditer(text):
        week, weekday = match.groups()
        day = int(weekday) - 1 if weekday.isdigit() else _WEEKDAY.index(weekday.replace('天', '日'))
        shift = {'下下': 2, '下': 1, '本': 0, '这': 0}[week]
        target = monday + timedelta(weeks=shift, days=day)
        phrase = match[0]
        if explicit := _ATTACHED_DATE.match(text, match.end()):
            month, day = map(int, explicit.groups())
            candidates = []
            for year in (anchor.year - 1, anchor.year, anchor.year + 1):
                try:
                    candidates.append(date(year, month, day))
                except ValueError:
                    continue
            if candidates:
                target = min(candidates, key=lambda value: abs((value - anchor).days))
                phrase += explicit[0]
        result.append({'phrase': phrase, 'date': target.isoformat()})
    return result


def source_dates(row, quote=''):
    sent = row.get('sent_at')
    if not sent:
        return []
    anchor = datetime.fromtimestamp(sent).date()
    body = row.get('text') or ''
    if quote and quote in body:
        start = body.index(quote)
        end = start + len(quote)
        if suffix := _ATTACHED_DATE.match(body, end):
            end = suffix.end()
        text = body[start:end]
    else:
        text = body
    return relative_dates(text, anchor)


def inferred_dates(rows):
    dates = []
    for row in rows:
        dates.extend(item['date'] for item in source_dates(row))
        if not row.get('sent_at'):
            continue
        anchor = datetime.fromtimestamp(row['sent_at']).date()
        text = row.get('text') or ''
        for phrase, offset in (('明天', 1), ('后天', 2), ('今天', 0)):
            if phrase in text:
                dates.append((anchor + timedelta(days=offset)).isoformat())
        for stamp in re.findall(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', text):
            try:
                dates.append(date.fromisoformat(stamp).isoformat())
            except ValueError:
                continue
        for match in re.finditer(r'(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]', text):
            year, month, day = match.groups()
            try:
                value = date(int(year or anchor.year), int(month), int(day))
                if not year and (value - anchor).days < -180:
                    value = value.replace(year=value.year + 1)
                if not year and (value - anchor).days > 180:
                    value = value.replace(year=value.year - 1)
                dates.append(value.isoformat())
            except ValueError:
                continue
    return dates


def stale_without_future(rows, refs=(), now=None):
    now = now or datetime.now()
    stamps = [row['sent_at'] for row in rows if row.get('sent_at')]
    if not stamps or datetime.fromtimestamp(max(stamps)) >= now - timedelta(days=30):
        return False
    dated = list(inferred_dates(rows))
    for ref in refs:
        if ref.get('section') and ref.get('quote'):
            dated.extend(inferred_dates([{'text': ref['quote'], 'sent_at': max(stamps)}]))
    return not any(stamp >= now.date().isoformat() for stamp in dated)


def grounded_fields(fields, refs, rows):
    result = dict(fields)
    for field in ('date', 'end_date'):
        options = set()
        for ref, row in zip(refs, rows):
            if ref.get('field') not in (None, '', field):
                continue
            hits = {item['date'] for item in source_dates(row, ref.get('quote', ''))}
            if len(hits) == 1:
                options.update(hits)
        if len(options) != 1 or not result.get(field):
            continue
        grounded, = options
        try:
            distance = abs((date.fromisoformat(grounded) - date.fromisoformat(result[field])).days)
        except ValueError:
            continue
        if distance and distance % 7 == 0:
            result[field] = grounded
    return result


def schedule_moment(day, clock='', *, default=time.max):
    day = date.fromisoformat(day) if isinstance(day, str) else day
    if clock in ('24:00', '24:00:00'):
        return datetime.combine(day + timedelta(days=1), time.min)
    return datetime.combine(day, time.fromisoformat(clock) if clock else default)


def expired(fields, candidates=(), inferred=(), now=None):
    """Any supported viable option keeps an otherwise uncertain decision open."""
    now = now or datetime.now()
    normalized = []
    for item in (fields, *candidates):
        if not isinstance(item, dict):
            continue
        day = item.get('end_date') or item.get('date')
        clock = item.get('end_time') if item.get('end_date') else item.get('end_time') or item.get('time')
        if day:
            try:
                normalized.append(schedule_moment(day, clock))
            except ValueError:
                continue
    if not normalized:
        normalized = [datetime.combine(date.fromisoformat(day), datetime.max.time())
                      for day in set(inferred)]
    return bool(normalized) and max(normalized) < now


def has_extension(rows):
    return any(_EXTENSION.search(row.get('text') or '') for row in rows)


_DATE_CONFLICT = re.compile(r'冲突|矛盾|不一致|反复|不同说法|说法不一|有的说|两个版本|有两种|不统一|不确定|未确认|尚未确定|待确认')
_DATE_REFERENCE = re.compile(r'日期|哪天|几号|时间|[0-9]{1,2}\s*[日号]')
_CHOICE_DAY = re.compile(r'(?<![0-9])([0-9]{1,2})\s*[日号](?!楼|馆|门|厅|桌|线|房|排|座|站|班|窗口|教室|宿舍|考场)')
_CORRECTION = re.compile(r'现(?:已)?改[为至到]|现(?:已)?调整[为至到]|(?:最终|正式)(?:确定|通知)(?:为|是|[:：])')
_DATE_RANGE = re.compile(r'[日号]\s*(?:至|到|[-–—~～])\s*(?=[0-9下本这])|[日号].{0,12}(?:开始|起).{0,24}(?:结束|截止)')


def pending_date_options(title, fields, refs, rows, reason):
    """Recover choices for one-off events when referenced announcements disagree."""
    if fields.get('end_date'):
        return [], None
    if not _DATE_CONFLICT.search(reason) or not _DATE_REFERENCE.search(reason):
        return [], None
    name = re.split(r'[（(]', title, maxsplit=1)[0].strip()
    options, corrections = {}, []
    for ref, row in zip(refs, rows):
        text = str(row.get('text') or '')
        quote = str(ref.get('quote') or '').strip()
        sent = row.get('sent_at')
        if not sent or not text or row.get('status') in {'missing', 'deleted', 'recalled'}:
            continue
        if not (len(name) >= 3 and name in text or ref.get('field') == 'date'):
            continue
        excerpt = quote if quote and quote in text else text
        if _DATE_RANGE.search(excerpt):
            continue
        anchor = datetime.fromtimestamp(sent).date()
        dates = _announcement_days(excerpt, anchor)
        for day in dates:
            options[day] = max(options.get(day, 0), sent)
        if marker := _CORRECTION.search(excerpt):
            update = re.split(r'[。！；;\n]', excerpt[marker.end():], maxsplit=1)[0]
            revised = _announcement_days(update, anchor)
            if len(revised) == 1 and not re.search(r'可能|拟|待定|是否|[？?]', update):
                corrections.append((sent, next(iter(revised))))
    if corrections:
        last_stamp, last_day = max(corrections)
        conflicting = any(day != last_day and sent > last_stamp for day, sent in options.items())
        tied = any(sent == last_stamp and day != last_day for sent, day in corrections)
        if not conflicting and not tied:
            return sorted(options), last_day
    return (sorted(options) if 2 <= len(options) <= 3 else []), None


def _announcement_days(text, anchor):
    dates = set(inferred_dates([{'text': text, 'sent_at': datetime.combine(anchor, time.min).timestamp()}]))
    months = {(item[:4], item[5:7]) for item in dates}
    for match in _CHOICE_DAY.finditer(text):
        if re.search(r'月\s*$', text[:match.start()]):
            continue
        day = int(match[1])
        if len(months) == 1:
            year, month = next(iter(months))
            months_to_check = [(int(year), int(month))]
        elif months:
            continue
        else:
            following_month = (anchor.replace(day=28) + timedelta(days=4)).replace(day=1)
            months_to_check = [(anchor.year, anchor.month), (following_month.year, following_month.month)]
        for year, month in months_to_check:
            try:
                proposed = date(year, month, day)
            except ValueError:
                continue
            if months or proposed >= anchor:
                dates.add(proposed.isoformat())
                break
    return dates
