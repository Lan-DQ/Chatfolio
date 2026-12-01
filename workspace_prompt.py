"""Compact, referenceable model input for tracked conversations."""
from collections import defaultdict
import json
import re


_SIGNAL = re.compile(
    r'截止|截至|提交|作业|交作业|上交|填写|报名|报到|上课|停课|考试|测验|体测|会议|答辩|面试|'
    r'讲座|通知|公告|集合|记得|必须|务必|请.{0,10}(?:完成|参加|领取|回复)|改[到为至期]|延期|提前|'
    r'取消|作废|恢复|重开|补交|顺延|点名|签[到退]|接种|投票|安排|详见|见[图表]|见附件|'
    r'(?:今天|明天|后天).{0,12}(?:开始|结束|来|到|去|交|带|领取|点|见)|周[一二三四五六日天1-7]|星期[一二三四五六日天1-7]|'
    r'\d{1,2}\s*[月日号点时]|\b\d{1,2}[:：]\d{2}\b|\b\d{1,2}[./-]\d{1,2}\b'
)
_PROTECT = re.compile(
    r'班级|班次|批次|仅限|只限|全体|同学|本人|必须|不[用要得再参加能需]|并非|无需|无须|'
    r'自愿|可选|已报名|有意|有兴趣|自由|改[到为至期]|取消|作废|不变|延[期长]|在.{0,10}之前|'
    r'(?<![A-Za-z])[A-Za-z]{1,4}\d{1,5}(?![A-Za-z0-9])'
)
_CALL_FOLLOWUPS = re.compile(r'^(?:我(?:去|会去|参加|报了|已报|已经报名|报名)|算我一个|我确认参加|已报名)')
_URGENT_UPDATE = re.compile(r'照旧|见图|如图|到时候|提前|改了|晚点|延后|补充|更正|换了|别去了')
_PHOTO_CUE = re.compile(r'见图|如图|截图|表格|图片|时间表|名单|附件|海报')
# Only omit standalone acknowledgements when they are outside a notice's context.
_CHAT_NOISE = re.compile(r'(?:哈{2,}|呵呵|嗯+|哦+|好的?|收到|谢谢|辛苦啦|辛苦了|\[表情\])[呀啦了～~！!。．.]*')
_CHANGE = {'edit', 'edited', 'modify', 'update', 'updated', 'recalled', 'missing', 'restored', 'recall'}
_OPTIONAL = re.compile(r'自愿(?:参加|报名|接种|参与|前往|选择)?|自费(?:接种|参加)|有[意兴趣][^。！\n]{0,14}(?:者|可|报名)|'
                       r'感兴趣[^。！\n]{0,12}(?:可|报名)|可自[由行](?:选择|报名|参加|接种)|按需(?:报名|参加|接种)|'
                       r'不强制|愿意[^。！\n]{0,12}(?:参加|接种|可报)')
_REQUIRED = re.compile(r'必须|务必|全体.{0,8}(?:须|需|必)|统一(?:参加|接种|安排)|必修|不得缺席')
_SELF = {'self', 'me', 'mine', 'outgoing', '本人'}
_COMMIT = re.compile(
    r'(?:^|[，。！；：、\s])(?:我(?:今天|明天|后天)?(?:已经|已|确定|确认|会|要|打算)?'
    r'(?:报(?:名了?|了)|参加|去(?:接种|打疫苗|参会)?|确认参加)|算我一个|我已报名|已报名|报名成功)'
    r'(?=[，。！；：、\s]|$)'
)
_NO_COMMIT = re.compile(r'还没|还未|没有|未(?:报|去)|不(?:去|参加|准备|打算)|取消报名|退报|想去|要不要|问一下|吗[？?。]?$')
_CLASS = re.compile(r'(?<![A-Za-z0-9])([A-Za-z]{1,3}\d{1,5})(?![A-Za-z0-9])')


def text_of(row):
    return str(row.get('text') or '')


def recognized_class_options(rows):
    text = '\n'.join(map(text_of, rows))
    if not re.search(r'班级|班次|分班|批次|口语|教学班', text):
        return []
    options = list(dict.fromkeys(value.upper() for value in _CLASS.findall(text)))
    return options if 2 <= len(options) <= 8 else []


def optional_without_commitment(rows, fields):
    """Reject strong volunteer language when there is no first-person evidence."""
    title = str(fields.get('title') or '')
    relevant = [text_of(row) for row in rows if _OPTIONAL.search(text_of(row))]
    if not (_OPTIONAL.search(title) or relevant) or (relevant and all(_REQUIRED.search(text) for text in relevant)):
        return False
    return not any(str(row.get('role') or '').lower() in _SELF
                   and _COMMIT.search(text_of(row)) and not _NO_COMMIT.search(text_of(row))
                   for row in rows)


def index_excerpt(row):
    text = text_of(row) or str(row.get('ocr') or '')
    if len(text) <= 72:
        return text
    signal = list(_SIGNAL.finditer(text))
    if not signal:
        return text[:68] + '…'
    pivot = signal[-1].start()
    start = max(0, pivot - 30)
    return ('…' if start else '') + text[start:start + 70] + ('…' if start + 70 < len(text) else '')


def extract_sentences(text):
    if len(text) <= 125:
        return text
    parts = [s for s in re.split(r'(?<=[。！？；\n])', text) if s.strip()]
    matches = {i for i, part in enumerate(parts) if _SIGNAL.search(part) or _PROTECT.search(part)}
    if not matches or len(parts) < 4:
        return text
    keep = {0, *matches}
    for index in matches:
        keep.update((index - 1, index + 1))
    if len(keep.intersection(range(len(parts)))) == len(parts):
        return text
    lines = []
    for i, part in enumerate(parts):
        if i in keep:
            lines.append(part.strip())
        elif not lines or lines[-1] != '[…]':
            lines.append('[…]')
    result = ' '.join(lines)
    return result if len(result) < len(text) else text


def select_rows(rows, *, ocr=None, remembered=(), notice_senders=()):
    keep = set()
    reasons = {}
    anchors = set()
    for i, row in enumerate(rows):
        text = text_of(row)
        identity = (row['id'], row['version'])
        learned_notice = (len(text) >= 110 and
                          (row.get('wxid'), row.get('sender_id') or row.get('sender')) in notice_senders)
        if (learned_notice or row.get('action') in _CHANGE or row.get('attachment') or row.get('kind') == 'file'
                or _SIGNAL.search(text) or _URGENT_UPDATE.search(text) or _CALL_FOLLOWUPS.search(text)
                or _PROTECT.search(text)):
            anchors.add(i)
        elif (row.get('kind', 'text') == 'text' and text.strip()
              and not _CHAT_NOISE.fullmatch(text.strip())):
            keep.add(i)
        elif identity in remembered:
            reasons[i] = '上次已筛过相同版本'
    for i in anchors:
        keep.update(j for j in range(max(0, i - 1), min(len(rows), i + 2))
                    if rows[j].get('wxid') == rows[i].get('wxid'))
    image_seen = set()
    unknown_images = []
    image_quota = 14
    available = ocr is not None
    for i, row in enumerate(rows):
        if row.get('kind') != 'image':
            continue
        digest = row.get('image_group') or row['id']
        if digest in image_seen:
            keep.discard(i)
            reasons[i] = '重复图片'
            continue
        image_seen.add(digest)
        near = [text_of(other) for other in rows[max(0, i - 2):i + 3] if other.get('wxid') == row.get('wxid')]
        cue = any(_PHOTO_CUE.search(text) for text in near)
        if image_quota and available and (i not in reasons or cue or i in keep):
            image_quota -= 1
            note = ocr(row)
            if note and note.get('status') == 'read':
                transcription = note.get('text') or ''
                if transcription and (_SIGNAL.search(transcription) or _PROTECT.search(transcription)
                                      or cue or i in keep or note.get('low_confidence')):
                    row['ocr'] = extract_sentences(transcription)
                    if note.get('low_confidence'):
                        row['ocr_uncertain'] = True
                    keep.add(i)
                elif not cue and i not in anchors:
                    keep.discard(i)
                    reasons[i] = '图片未识别到日程线索'
                continue
        if cue:
            keep.add(i)
        elif i not in keep:
            if i not in reasons:
                unknown_images.append(i)
            reasons[i] = '图片无相关上下文'
    # Retain one useful unknown image as a fallback for a pure-image batch.
    if not keep and unknown_images:
        keep.add(unknown_images[0])
    selected, dropped = [], []
    for i, row in enumerate(rows):
        if i in keep:
            body = extract_sentences(text_of(row)) if i in anchors else text_of(row)
            selected.append({**row, 'text': body, **({'excerpt': True} if body != text_of(row) else {})})
        else:
            dropped.append((row['id'], row['version'], reasons.get(i, '没有日程线索')))
            for other in row.get('also', ()):
                dropped.append((other['id'], other['version'], reasons.get(i, '没有日程线索')))
    return selected, dropped


class MessageReferences:
    def __init__(self):
        self.entries = {}
        self.labels = {}

    def label(self, message_id, version):
        key = (str(message_id), version)
        if key not in self.labels:
            label = 'm' + str(len(self.labels) + 1)
            self.labels[key] = label
            self.entries[label] = key
        return self.labels[key]

    def expand(self, value):
        if isinstance(value, list):
            return [self.expand(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {k: self.expand(v) for k, v in value.items()}
        for field in ('id', 'message_id'):
            reference = result.get(field)
            if isinstance(reference, str) and reference in self.entries:
                result[field], version = self.entries[reference]
                if field == 'id' and version is not None:
                    result['version'] = version
        return result

    def table(self, rows):
        groups = defaultdict(list)
        for row in rows:
            original = row['id']
            version = row['version']
            sent = row.get('time') or ''
            group = (row.get('wxid'), row.get('title'), sent[:10])
            other_ids = [{
                'id': self.label(other['id'], other['version']), 'version': other['version'],
                'wxid': other.get('wxid'), 'date_time': other.get('time'), 'sender': other.get('sender'),
            } for other in row.get('also', ())]
            labels = {
                'file': row.get('attachment'), 'more': row.get('next_text_offset'),
                'image_group': row.get('image_group'), 'excerpt': row.get('excerpt'),
                'ocr': row.get('ocr'), 'ocr_uncertain': row.get('ocr_uncertain'), 'also': other_ids,
            }
            groups[group].append([self.label(original, version), version, sent[11:], row.get('sender'),
                                  row.get('role'), row.get('kind'), row.get('action'), row.get('status'),
                                  text_of(row), {k: v for k, v in labels.items() if v}])
        return {
            'columns': ['id', 'version', 'time', 'sender', 'role', 'kind', 'change', 'status', 'text', 'extra'],
            'groups': [[wxid, title, day, values] for (wxid, title, day), values in groups.items()],
        }
