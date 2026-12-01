"""Carry an explicitly requested profile task across a conversation's short follow-ups."""
import re

from chatfolio_assistant.guidance import credential_in_text
from workspace_memory import self_profile_statements


_WRITE = re.compile(r'(?:补充|补全|完善|填写|填入|更新|写入|保存到|填到).{0,10}画像|画像.{0,8}(?:补充|补全|完善|填好)')
_EXPLANATION = re.compile(r'举.{0,7}(?:例|例子)|来个例子|比如呢|怎么判断|哪些(?:信息|字段)|为什么|具体说说|'
                          r'什么意思|能补什么|支持哪些|怎么看出|凭什么|依据是什么|说清楚')
_REFER_BACK = re.compile(r'刚才|上面|查完|查好|读完|之前查|这些|补充到|填回|写回|保存进去')
_DENY = re.compile(r'不(?:想|必|要|用)|别|取消|先不|仅解释|只(?:是问|解释|想知道|想了解)|假如|如果')
_ONLY_LOCAL = re.compile(r'只用本地|(?:仅|只)在本[机地]|本地处理|不(?:要|用)(?:把.{0,12})?(?:发给|传给|上传)')
# A plain request to consult messages can supply a source for a pending goal. A
# question about a group or about a new subject must keep its own meaning.
_SOURCE = re.compile(r'^(?:好[的吧]?|那|就|你|可以|请|帮我|直接|现在|先|再|去|从|用|按|根据|就用|我同意|麻烦|那就)*'
                     r'(?:查(?:一?下|看)?|看看?|翻(?:一翻)?|读(?:取)?|搜索|找找?|分析|导出|提取|按)?'
                     r'(?:我(?:的|加入的|参加的|所在的)?|本人(?:的)?|各个|所有|全部|之前的|这些|那几个|近期的|最近的)?'
                     r'(?:群聊?|聊天|会话)(?:里(?:面)?|中|记录|消息|我的|本人|发过的|发的|内容|之类的|来|自由|手动|导出|分析|找|查|看)*'
                     r'(?:吧|啊|呀|即可|就行|好了)?[。！!]*$')
_ACK = re.compile(r'^(?:那|好[的吧]?|对|行|可以|嗯|那就|直接|请|你|继续|就|按你说的|照你说的|麻烦你)*'
                  r'(?:去查|查一下|查吧|开始查|照做|开始吧|这么做|继续|补充吧|帮我补上|填进去|保存进去)[啊吧呢。！!]*$')
_RESCOPE = re.compile(r'重新|再查|再扫|改查|换个群|上周|本周|这周|今天|昨天|上月|最近\s*\d+|近\s*\d+|\d{4}-\d{2}-\d{2}')
_QUESTION = re.compile(r'为什么|怎么|如何|如果|假如|可以.{0,12}吗|怎么办|有没有|会不会|[?？]')
_NAMED_SOURCE = re.compile(r'^(?:那|你|就|请|帮我|去|再|现在|先)*'
                           r'(?:(?:查(?:看|一下)?|看看|读取|翻翻)\s*[「“"]?[\w· -]{1,32}群[」”"]?'
                           r'(?:里(?:面)?|中|的|聊天|消息|记录)*|'
                           r'(?:从|在|用)\s*[「“"]?[\w· -]{1,32}群[」”"]?'
                           r'(?:里(?:面)?|中|的|聊天|消息|记录)*(?:查|看|找|读)(?:查|看|一下)?)'
                           r'[吧啊呀。！!]*$')


def _profile_explanation(text):
    if not _EXPLANATION.search(text):
        return False
    if re.search(r'画像|我的身份|本人资料|这(?:个|些)字段|你刚才.{0,5}例子|年级|在读状态', text):
        return True
    return bool(re.fullmatch(
        r'(?:那|你|能不能|能|可以|再|给我|请|帮我|说说|具体|详细)*'
        r'(?:举.{0,6}(?:例|例子)|来个例子|比如呢|怎么判断|为什么(?:没(?:有)?补(?:上|充)?)?|具体说说|'
        r'什么意思|说清楚|凭什么|依据是什么|哪些字段|能补什么|支持哪些)'
        r'(?:给我看|一下|吗|呢|吧|啊|呀|。|！|？|[?!])*', text))


def restore_profile_task(raw):
    if not isinstance(raw, dict) or raw.get('stage') not in ('awaiting_source', 'checked'):
        return None
    task = {'stage': raw['stage'], 'local_only': raw.get('local_only') is True}
    if task['stage'] == 'checked':
        for name in ('checked', 'examined', 'own', 'matched', 'saved', 'conflicts', 'partial'):
            value = raw.get(name)
            task[name] = value if type(value) is int and 0 <= value <= 10000000 else 0
    ids = raw.get('group_ids')
    if isinstance(ids, (list, tuple)):
        task['group_ids'] = [value[:200] for value in ids[:30] if isinstance(value, str) and value]
    return task


def _previous(history):
    """Read the latest turn's task, or reconstruct this one journey from older transcripts."""
    scope = []
    for item in reversed(history):
        if item.get('role') != 'user':
            continue
        if saved := restore_profile_task(item.get('profile_task')):
            return saved
        prompt = str(item.get('content', '')).strip()
        if _WRITE.search(prompt) and not _DENY.search(prompt) and not _QUESTION.search(prompt):
            task = {'stage': 'awaiting_source'}
            if scope:
                task['group_ids'] = scope
            return task
        if _SOURCE.fullmatch(prompt):
            scope = item.get('chat_scope') or scope
        elif not _profile_explanation(prompt):
            break
    return None


def _summary(task):
    if task['saved']:
        answer = f"已补充 {task['saved']} 项个人画像。"
    elif task['matched']:
        answer = '这次没有新增画像字段。'
    else:
        answer = '这次没有找到能直接填入画像的本人陈述。'
    if task['conflicts']:
        answer += f"有 {task['conflicts']} 项与已存资料冲突，可在「画像与记忆」核对。"
    if not task['checked']:
        return '当前范围内没有可读取的群聊，画像没有改动。'
    answer += f"查看了 {task['checked']} 个群的近期消息，其中 {task['own']} 条由你发出。"
    if task['partial']:
        answer += f"有 {task['partial']} 个群只查到了部分消息。"
    return answer


def _explain(text, task, history, tools, report):
    example = '比如你在群里说过“我是研二”，可以补充年级和在读状态。'
    status = _summary(task) if task['stage'] == 'checked' else '这项画像任务还没有读取消息或保存字段。'
    local_reply = status + example if task['stage'] == 'checked' else example + '你可以让我从群消息里查。'
    if task.get('local_only'):
        return local_reply, task
    facts = ('用户正在 Chatfolio 中补充自己的画像。只根据产品实际能力回答本轮追问，简短自然。'
             '工具能从本人发的明确陈述补充学校、年级、在读状态，以及本人明确给出的课程与班级编号。'
             '可用示例：“我就读于星河大学”可补充学校，“我是研二”可补充年级。'
             '示例必须标为假设，不能当作实际查到的个人信息。其他群友的话不能写成用户画像。'
             '当前任务状态：' + status)
    # Include nearby explanatory prompts, never group excerpts, even when a
    # pre-upgrade conversation is being continued.
    recent = []
    for item in reversed(history):
        content = str(item.get('content') or '')
        role = item.get('role')
        if role == 'user' and not (item.get('profile_task') or _WRITE.search(content)
                                   or _EXPLANATION.search(content) or _SOURCE.fullmatch(content)):
            break
        if (role not in ('user', 'assistant') or (role == 'assistant' and not item.get('profile_task'))
                or item.get('chat_retrieval') or item.get('has_chat_sources') or item.get('local_only')
                or not content or credential_in_text(content)):
            continue
        recent.append({'role': role, 'content': content[:360]})
        if len(recent) == 6:
            break
    recent.reverse()
    answer = tools.answer([{'role': 'system', 'content': facts}, *recent,
                           {'role': 'user', 'content': text}], report)
    return answer or local_reply, task


def profile_turn(text, history, tools, window, report, named_groups):
    task = _previous(history)
    requested = _WRITE.search(text)
    # An explicit local-only modifier does not cancel a request to read locally.
    intent = _ONLY_LOCAL.sub('', text).strip(' ，,。')
    if _DENY.search(intent):
        return None
    local_only = bool(_ONLY_LOCAL.search(text) or task and task.get('local_only'))
    if task and _profile_explanation(intent):
        task['local_only'] = local_only
        return _explain(text, task, history, tools, report)
    if _QUESTION.search(intent):
        return None
    plain_source = _SOURCE.fullmatch(intent) or _ACK.fullmatch(intent)
    named_source = _NAMED_SOURCE.fullmatch(intent)
    if task and task['stage'] == 'awaiting_source' and re.fullmatch(r'好[的啊吧]?|行|可以|开始吧', intent.rstrip('。！!')):
        plain_source = True
    reads = bool(re.search(r'群|聊天|会话', intent))
    if not requested and not (task and (plain_source or named_source)):
        return None
    if task and task['stage'] == 'checked' and not (_RESCOPE.search(intent) or (reads and not plain_source)):
        return _summary(task), task
    if not reads and not (task and (plain_source or _REFER_BACK.search(intent) or _RESCOPE.search(intent))):
        return ('可以根据你本人发过的群消息补充学校、年级和班级。要我现在从群里查吗？',
                {'stage': 'awaiting_source', 'local_only': local_only})
    start, end, _, _ = window()
    available = tools.groups()
    search = re.sub(r'(?:从|在)(?:我的|我加入的|我参加的|我所在的)(?=群聊|群里|群中|群之类)', '从各个', intent)
    groups, named = named_groups(search, available)
    if named_source and not groups and not plain_source and not requested:
        named = True
    if named and not groups:
        return '没找到指定的群聊。请告诉我会话列表里的群名。', {'stage': 'awaiting_source', 'local_only': local_only}
    if not named and task and task.get('group_ids') and not re.search(r'所有群|全部群|各个群', intent):
        groups = [group for group in available if group['id'] in task['group_ids']]
    else:
        groups = groups or available
    groups = groups[:30]
    facts = []
    examined = own = partial = 0
    for i, group in enumerate(groups, 1):
        report(f'正在查找本人填写过的画像信息 {i}/{len(groups)}')
        rows, missing, clipped = tools.sample_messages(group, start, end, report, terms=('我目前', '我就读于', '我的', '我是'))
        examined += len(rows)
        partial += bool(missing or clipped)
        for row in rows:
            own += row.get('role') == 'self'
            for key, value, quote in self_profile_statements(row):
                facts.append((row, key, value, quote))
    saved, conflicts = tools.save_profile_evidence(facts) if facts else (0, 0)
    task = {'stage': 'checked', 'local_only': local_only, 'group_ids': [item['id'] for item in groups],
            'checked': len(groups), 'examined': examined, 'own': own, 'matched': len(facts),
            'saved': saved, 'conflicts': conflicts, 'partial': partial}
    return _summary(task), task
