"""Local actions that need message evidence before writing account data."""
import re


_TAG_REQUEST = re.compile(r'(?:打包|包成|归为|归到|打上|打个|添加|加上|标为).{0,14}标签|打标签')
_TASK = re.compile(r'请(?:各位|大家|同学们|务必|于|在|尽快|按时)?.{0,20}(?:完成|提交|填写|上传|签到|报名|交齐|填报)|'
                   r'(?:报名|提交|作业|缴费|问卷|填报|登记).{0,12}(?:截止|截至|时间|要求)|'
                   r'(?:截止|截至).{0,16}(?:报名|提交|填写)|布置.{0,6}作业|'
                   r'(?:务必|限时|须在|必须).{0,12}(?:提交|填写|完成|签到)|考试安排')
_HELP = re.compile(r'为什么|是什么意思|举例|举个例|会怎样|是否|会不会|有没有|高亮|标出|指给我|气泡|按钮|指引|引导|带我|怎么|如何|教程|教我|如果|假如|能不能|会不会|会怎样|先别|不要.{0,8}(?:打包|打标签|补充|写入)|只(?:列出|看看|解释|说说)|[?？]')


def local_action(text, prior, tools, window, report, named_groups, previous=None):
    # An exclusion about hobby groups constrains the search. Other negative or
    # hypothetical instructions must not trigger an account write.
    intent = re.sub(r'(?:兴趣(?:群聊?|类)?(?:之类的)?(?:不要|排除)|(?:不要|排除|不含)(?:那些)?兴趣(?:群聊?|类)?)', '', text)
    if _HELP.search(intent) or re.search(r'别|不要|不用|不必|禁止|取消|先不|不想|不要执行', intent):
        return None
    name_request = re.fullmatch(r'(?:标签(?:名)?(?:就)?(?:叫做|叫|为)|就叫|叫做|叫)\s*[「“"]?([^「」“”"，。！？,!?]{1,32})[」”"]?[。！!]*', text.strip())
    if name_request and _TAG_REQUEST.search(prior):
        return local_action(prior + '，标签叫「' + name_request[1].strip() + '」', '',
                            tools, window, report, named_groups)
    if _TAG_REQUEST.search(text):
        return _tag_request(text, tools, window, report, named_groups, previous)
    return None


def _tag_request(text, tools, window, report, named_groups, previous):
    scope = re.split(r'(?:打包|包成|归为|归到|打上|打个|添加|加上|标为|打标签)', text, maxsplit=1)[0]
    label = re.search(r'(?:标签(?:名)?(?:叫|为|命名为|是|叫做)|(?:打上|标为|名为))\s*[「“"]([^」”"]{1,32})[」”"]|[「“"]([^」”"]{1,32})[」”"](?:的)?标签', text)
    tag = next((value for value in label.groups() if value), '') if label else ''
    if not tag:
        plain = re.search(r'标签(?:名)?(?:就)?(?:叫做|叫|为|命名为)\s*([^「」“”"，。！？,!?]{1,32})(?:$|[，。！？,!?])', text)
        tag = plain[1].strip() if plain else ''
    all_groups = tools.groups()
    groups, named = named_groups(scope, all_groups)
    if named and not groups:
        return '没找到指定的群聊。请告诉我会话列表里的群名。', None
    criteria = scope
    for group in groups:
        criteria = criteria.replace(group['title'], '')
    task_filter = bool(re.search(r'任务|布置|通知|实质性|重要信息|正事', criteria))
    if not groups and not task_filter:
        return '要给哪些群打标签？可以说群名，也可以说“把布置任务的群打包成一个标签”。', None
    if groups and not task_filter and not tag:
        return '这组会话的标签叫什么？可以直接说“就叫课程”。', None
    if len({group['title'] for group in groups}) != len(groups):
        return '找到多个同名群。请在会话页勾选对应的群，再点「打包为标签」。', None
    tag = tag or '任务通知'
    excluded_ids = set()
    if task_filter:
        start, end, _, _ = window()
        candidates = groups or tools.rank_groups(all_groups, start, end, ('截止', '请大家', '作业', '报名', '提交'))
        if re.search(r'兴趣.{0,6}(?:不要|排除)|(?:排除|不含|不要).{0,5}兴趣', scope):
            excluded_ids = {item['id'] for item in candidates if re.search(r'兴趣|游戏|同好|开黑|手游|米游社', item['title'])}
            candidates = [item for item in candidates if item['id'] not in excluded_ids]
        if '已追踪' in scope:
            candidates = [item for item in candidates if item.get('tracked')]
        groups = []
        limit = 30
        checked = candidates[:limit]
        for i, group in enumerate(checked, 1):
            report(f'正在查找布置任务的群聊 {i}/{len(checked)}')
            rows, _, _ = tools.sample_messages(group, start, end, report, terms=('提交', '截止', '务必', '请大家'))
            if any(_TASK.search(str(row.get('text') or '')) for row in rows):
                groups.append(group)
        detail = f'抽查了 {len(checked)}/{len(candidates)} 个候选群的近期消息。'
    else:
        detail = ''
    ids = [item['id'] for item in groups]
    prior_ids = set(previous.get('owned', ())) if previous and tag == previous.get('tag') else set()
    remove = prior_ids & excluded_ids
    if not groups and not remove:
        return detail + '没找到明确的任务通知，未添加标签。', None
    receipt = (tools.tag_groups(ids, tag, remove) if remove
               else tools.tag_groups(ids, tag)) or {'ids': ids, 'tag': tag}
    if previous and tag == previous.get('tag') and 'owned' in receipt:
        receipt['owned'] = sorted((prior_ids - remove) | set(receipt['owned']))
    assigned = set(receipt['ids'])
    titles = [item['title'] for item in groups if item['id'] in assigned]
    answer = f"已为 {len(assigned)} 个群保存「{receipt['tag']}」标签。" if assigned else ''
    if titles:
        answer += '包括' + '、'.join(titles[:5]) + '。'
    if len(assigned) < len(ids):
        answer += f'{len(ids) - len(assigned)} 个群已达标签数量上限。'
    if receipt.get('removed'):
        answer += f"已从上轮加入的 {receipt['removed']} 个群移除这个标签。"
    return detail + answer, {'kind': 'tags_saved', 'receipt': receipt}
