"""Read-only comparison of calendar dates and times with their saved source messages."""
import re

from workspace_dates import inferred_dates


def check_entries(events, tools):
    if not events:
        return '这个范围内没有可核对的日程。', []
    issues, uncertain, sources = [], [], {}
    matched = 0
    for event in events:
        title = event.get('title') or '未命名日程'
        refs = event.get('evidence') or ()
        messages = tools.calendar_evidence(refs) if refs else []
        if not messages:
            uncertain.append(f'「{title}」' + ('的原消息已变更或不可读' if refs else '没有关联原文'))
            continue
        dates, clocks = set(), set()
        for message in messages:
            body = message.get('text') or ''
            quote = message.get('quote')
            if quote and quote in body:
                body = quote
            dates.update(inferred_dates([{**message, 'text': body}]))
            clocks.update(f'{int(h):02}:{m}' for h, m in re.findall(
                r'(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)', body))
            if message.get('session_id') and message.get('id'):
                sources[(message['id'], message.get('version'))] = message
        day, clock = event.get('date'), event.get('time')
        if day and dates and day not in dates:
            issues.append(f'「{title}」记在 {day}，原文提到的日期是 {"、".join(sorted(dates))}')
        elif clock and clocks and clock not in clocks:
            issues.append(f'「{title}」记为 {clock}，原文提到的时间是 {"、".join(sorted(clocks))}')
        elif (day and dates == {day} and (not clock or clocks == {clock})
              and len(messages) == len(refs) and not event.get('end_date') and not event.get('end_time')):
            matched += 1
        else:
            uncertain.append(f'「{title}」的原文未能唯一确认所填日期和时间')

    lines = [f'按关联原文比对了 {len(events)} 项日程的日期和时间。']
    if issues:
        lines.append(f'{len(issues)} 项值得再看。' + '；'.join(issues[:4]) + '。')
    if uncertain:
        lines.append(f'{len(uncertain)} 项暂时无法确认。' + '；'.join(uncertain[:3]) + '。')
    if matched:
        lines.append(f'{matched} 项的日期和所填时间能在原文中对应上。')
    return '\n'.join(lines), list(sources.values())[:24]
