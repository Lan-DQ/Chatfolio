"""Store assistant conversations under Chatfolio's data directory, per WeChat account."""

from hashlib import sha256
import json

from PySide6.QtCore import QIODevice, QSaveFile


MAX_CONVERSATIONS = 50
MAX_TURNS = 80
MAX_HISTORY_BYTES = 64 * 1024 * 1024


def _path(root, account):
    key = sha256(str(account or '').encode()).hexdigest() if account else 'local'
    return root / 'assistant-conversations' / f'{key}.json'


def _persisted_turn(turn):
    # A reopened chat can show its transcript and source links, but never replay an operation.
    if not isinstance(turn, dict) or not isinstance(turn.get('prompt'), str) or 'answer' not in turn:
        return None
    saved = {'prompt': turn['prompt'][:2500]}
    for key, limit in (('answer', 6000), ('note', 1000), ('coverage', 400), ('session_id', 200), ('next_question', 80)):
        if isinstance(turn.get(key), str):
            saved[key] = turn[key][:limit]
    if isinstance(turn.get('guide_exchanges'), list):
        saved['guide_exchanges'] = [
            {'prompt': row['prompt'][:128], 'answer': row['answer'][:600]}
            for row in turn['guide_exchanges'][-12:] if isinstance(row, dict)
            and isinstance(row.get('prompt'), str) and isinstance(row.get('answer'), str)]
    saved.setdefault('answer', '')
    if turn.get('model_status') in ('local', 'received', 'attempted'):
        saved['model_status'] = turn['model_status']
    saved['guide'] = turn.get('guide') is True
    saved['interrupted'] = turn.get('interrupted') is True
    from chatfolio_assistant.profile_task import restore_profile_task
    if task := restore_profile_task(turn.get('profile_task')):
        saved['profile_task'] = task
    if turn.get('calendar_verification'):
        saved['calendar_verification'] = True
    if turn.get('chat_retrieval') is True:
        saved['chat_retrieval'] = True
        if turn.get('local_only') is True:
            saved['local_only'] = True
        scope = turn.get('chat_scope')
        if isinstance(scope, (list, tuple)):
            saved['chat_scope'] = [key[:200] for key in scope[:16] if isinstance(key, str) and key]
    if type(step := turn.get('overview_step')) is int and -1 <= step < 100:
        saved['overview_step'] = step
    if turn.get('guide_subject') == 'api-routes' and turn.get('guide_mode') in ('primary', 'backup', 'manage'):
        saved.update(guide_subject='api-routes', guide_mode=turn['guide_mode'])
    elif turn.get('guide_subject') == 'plugin-install':
        saved['guide_subject'] = 'plugin-install'
    elif turn.get('guide_subject') == 'tracking' and turn.get('tracking_stage') in ('select', 'scope', 'start', 'waiting', 'submitted', 'done', 'cancelled'):
        saved.update(guide_subject='tracking', tracking_stage=turn['tracking_stage'])
    elif turn.get('guide_subject') == 'theme':
        saved.update(guide_subject='theme', theme_ended=turn.get('theme_ended') is True)
    receipt = turn.get('tag_receipt')
    if isinstance(receipt, dict) and isinstance(receipt.get('tag'), str) and isinstance(receipt.get('owned'), list):
        saved['tag_receipt'] = {'tag': receipt['tag'][:20], 'owned': [
            key[:200] for key in receipt['owned'][:30] if isinstance(key, str)]}
    sources = turn.get('sources')
    if isinstance(sources, (list, tuple)):
        saved['sources'] = [{key: value[:450] if isinstance(value, str) else value
                             for key in ('session_id', 'wxid', 'id', 'version', 'title', 'time', 'text')
                             if isinstance(value := ref.get(key), (str, int))}
                            for ref in sources[:24] if isinstance(ref, dict)]
    return saved


def read_conversations(root, account):
    path = _path(root, account)
    try:
        if path.stat().st_size > MAX_HISTORY_BYTES:
            return [], ''
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return [], ''
    if not isinstance(data, dict) or not isinstance(data.get('conversations'), list):
        return [], ''
    rows = []
    identifiers = set()
    for item in data['conversations'][:MAX_CONVERSATIONS]:
        if not isinstance(item, dict):
            continue
        identifier = item.get('id')
        if (not isinstance(identifier, str) or len(identifier) != 32
                or any(letter not in '0123456789abcdef' for letter in identifier) or identifier in identifiers):
            continue
        identifiers.add(identifier)
        title = item.get('title')
        draft = item.get('draft')
        days = item.get('days')
        turns = item.get('turns')
        rows.append({'id': identifier, 'title': title[:48] if isinstance(title, str) else '',
                     'draft': draft[:2000] if isinstance(draft, str) else '',
                     'days': days if days in (7, 14, 30, 90) else 14,
                     'turns': [turn for raw in turns[-MAX_TURNS:] if (turn := _persisted_turn(raw))]
                              if isinstance(turns, list) else []})
    active = data.get('active', '')
    return rows, active if isinstance(active, str) else ''


def write_conversations(root, account, active, conversations):
    path = _path(root, account)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {'active': active, 'conversations': [
        {**row, 'turns': [turn for raw in row['turns'][-MAX_TURNS:] if (turn := _persisted_turn(raw))]}
        for row in conversations
    ]}
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > MAX_HISTORY_BYTES:
        raise OSError('助手会话记录达到存储上限')
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(payload) != len(payload) or not file.commit():
        raise OSError(file.errorString())
