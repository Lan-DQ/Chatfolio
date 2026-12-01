"""Evidence filters for reminders that do not describe a schedulable event."""
from datetime import date
import re
from workspace_dates import inferred_dates

_REMIND = re.compile(r'^(?:大家|同学们|各位|你们|你)?[，, ]*(?:别忘了|不要忘记|记得|请记得|提醒一下|注意|务必)(?:要)?(?:带|拿|取|关|锁|看|收|领|把)')
_FUTURE_EVENT = re.compile(r'考试|面试|考核|开会|会议|比赛|报到|体检|答辩|活动|集合|出发|提交|办证|签到|预约|上课|截止')
_IMAGE_CONTEXT = {'image', 'file'}
_INQUIRY = re.compile(r'[？?]|有没有|什么时候|啥时候|有通知吗|还没通知')


def routine_reminder_only(rows):
    texts = [str(row.get('text') or '').strip() for row in rows
             if row and row.get('kind') not in ('system', 'recalled')]
    if not texts or not any(_REMIND.match(text) and len(text) <= 80 for text in texts):
        return False
    for row in rows:
        body = str(row.get('text') or '')
        has_date = any(day >= date.today().isoformat() for day in inferred_dates([row]))
        if has_date and _FUTURE_EVENT.search(body):
            return False
    return not any(row.get('kind') in _IMAGE_CONTEXT for row in rows)


def unsupported_inquiry(rows):
    substantive = [row for row in rows if row and str(row.get('text') or '').strip()
                   and row.get('kind') not in ('system', 'recalled', 'sticker')]
    return bool(substantive) and all(
        row.get('kind') not in _IMAGE_CONTEXT
        and len(row['text']) <= 110
        and _INQUIRY.search(row['text'])
        and not inferred_dates([row])
        for row in substantive
    )
