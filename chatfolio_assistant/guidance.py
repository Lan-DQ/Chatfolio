"""Resolve app help using the installed UI registry and small guide excerpts."""
import json
import re
from unicodedata import normalize

from workspace_ai import _tool
from workspace_ui_guidance import TARGETS, matching_targets, parse_action


_HELP = re.compile(r'怎么|如何|教我|指引|引导|在哪|哪里|位置|找不到|下一步|有什么区别|什么意思|'
                   r'为什么|什么是|有什么用|有啥用|教程|快捷键|该点|要点|能不能|会不会|能否')
_POINT = re.compile(r'指给我|指一下|指哪|高亮|标出|标亮|标一下|圈出来|圈一下|画箭头|气泡')
_OPEN = re.compile(r'^(?:请|帮我|给我|先|直接|现在|能不能)*\s*(?:打开|跳到|切换到|切到|去)')
_CLICK = re.compile(r'^(?:请|帮我|给我|先|直接|现在)*\s*(?:点击|点一下|按一下|点|按)')
_CAUTION = re.compile(r'不用|不要|不点|别|不必|无需|禁止|仅查看|只查看|会怎样|会发生|要不要|'
                      r'还是|或者|可能|如果|假如|就能|是不是|测试过|[？?]')
_NO_GUIDANCE_ACTION = re.compile(r'(?:不要|先别|不用|不必|无需|禁止|别).{0,12}(?:高亮|气泡|箭头|'
                                 r'打开|跳转|切换|操作|动|执行|点|指引)|(?:只|仅)(?:想知道|告诉我|解释|说明|回答|说说)')
_FEATURE = re.compile(r'Chatfolio|软件|新手教程|使用指南|助手|备用路由|AI\s*与\s*接口|'
                      r'测试连接|首位响应|深度求索|DeepSeek|WorkBuddy|QoderCN|TRAE', re.IGNORECASE)
_FOLLOW_UP = re.compile(r'下一步|然后呢|接下来|刚才那个|那我现在|这个在哪|那个在哪|没(?:有)?打开|'
                        r'点了没反应|软件内的|软件里的|(?:我说的是|你说的).{0,12}(?:里面|里边|[里的])', re.IGNORECASE)
_GUIDE_FOLLOW_UP = re.compile(r'(?:(?:可以|能|能不能|能否|那|好|请|再|继续|帮我|给我|我|你)[，,、]*)*'
                             r'(?:引导(?:我)?|指引(?:我)?|(?:一步一步)?带(?:着)?我(?:做|操作|走|试)?|教(?:教)?我|演示|一步一步(?:走|来)?|'
                             r'标(?:出来|给我看)|指给我看|(?:这一?|下一)步(?:该|要|现在)?(?:点|按)(?:什么|哪[里儿]?|哪个)|'
                             r'现在(?:该|要)(?:点|按)(?:什么|哪[里儿]?|哪个)|(?:这一步|下一步)(?:怎么做|怎么办)|'
                             r'继续(?:一下|引导)?|下一步|接下来|然后呢)'
                             r'(?:一下|一下子|看看)?[吧啊呀呢吗嘛。！？!?]*')
_CLARIFICATION = re.compile(r'(?:我说的是|是|指的是|就是)?(?:Chatfolio|软件|应用|AI(?:与接口)?)'
                            r'(?:内|里面|里边|里)(?:的|那个)?[，。？！?!]*$', re.IGNORECASE)
_RETRY = re.compile(r'^(?:怎么|为什么)?(?:还是)?(?:没(?:有)?打开|点了没反应)[啊呀呢吗。？！?!]*$')
_ROUTE_WORD = re.compile(r'(?<!用量与)路由|首选(?:AI|模型|服务)|主(?:用)?模型|首位响应|(?:备用|后备)(?:模型|服务|节点)|加入备用', re.IGNORECASE)
_SETUP_TEACH = re.compile(r'(?:怎么|如何|教我|带我).{0,12}(?:配置|接入|接通|设置)AI|'
                          r'(?:AI与接口|AI设置|WorkBuddy|TRAE|QoderCN|第三方平台).{0,12}(?:怎么|如何)(?:配置|登入|登录|授权|接入)|'
                          r'(?:教我|带我|怎么|如何).{0,8}(?:登录|授权)(?:第三方平台|WorkBuddy|TRAE|QoderCN)', re.IGNORECASE)
_NETWORK_ROUTE = re.compile(r'代理服务器|代理地址|代理配置|代理路由|代理怎么|网络代理|网络路由|路由器|子网|默认网关')
_ROUTE_MANAGEMENT = re.compile(r'顺序|排序|上移|下移|管理备|移出|删除备用|(?:打开|进入|查看|找|在哪).{0,8}备用路由|备用路由.{0,8}在哪')
_ROUTE_EXPLANATION = re.compile(r'什么是|是什么|意思|原理|区别|怎么切换|何时切换|什么时候切换|什么时候用|什么情况')
_ACTION_CLAIM = re.compile(r'(?:已(?:经)?|刚刚|刚才)(?:为你|帮你|替你|成功){0,2}'
                           r'(?:打开|切换|定位|标出|高亮|点击|点了|保存|设置|跳转|选中|配置|加入|完成)|'
                           r'(?:我来|我将|我会|我(?:现在|这就|马上|先|把|为你|帮你|替你))'
                           r'.{0,32}(?:打开|切换|定位|标出|高亮|点击|保存|跳转|选中|带你进入)|'
                           r'(?:你|您)(?:现在|目前)(?:已经)?(?:在|处于)')
_NAMED_CONTROL = re.compile(r'(?:点击|打开|切到|选择|找到|进入|点|按|到|叫做|名为)\s*[「『“]([^」』”]{2,40})[」』”]')
_CURRENT = re.compile(r'^(?:请问|告诉我)?(?:我|现在|当前)*(?:在|打开了|显示)?(?:哪一?个|哪个|什么)页面[？?。]?$')
_MODEL_CHECK = re.compile(r'模型.{0,16}(?:确认|验证|测试)|(?:确认|验证|测试).{0,8}(?:可用|能用)')
_GROUP_SEPARATE = re.compile(r'(?:怎么|如何|教我).{0,6}(?:选中|选择|勾选|搜索|筛选)\s*群聊')
_PLUGIN_INSTALL = re.compile(r'插件市场|插件中心|插件包|插件|从文件安装|发现插件', re.IGNORECASE)
_PLUGIN_TASK = re.compile(r'安装|下载|装个|怎么装|如何装|导入|从文件|插件包|Zip|怎么加|如何加|加个|怎么找插件|怎么搜插件', re.IGNORECASE)
_PLUGIN_OTHER = re.compile(r'卸载|删除|停用|启用|升级|兼容|什么权限|安全吗|会不会|支持.*吗|'
                           r'没装成功|安装失败|装不上|安装卡住|(?:安装|下载).{0,10}后.{0,10}更新软件')
_PLUGIN_FILE = re.compile(r'Zip|本地|文件|插件包|别人发的|有人发的', re.IGNORECASE)
_PLUGIN_CATALOG = re.compile(r'发现插件|插件市场|目录|在线|文本整理台', re.IGNORECASE)
_STANDARD_CONTROL = (
    (r'标签管理|给群.{0,5}标签|新建标签', 'chats.tag_pack'),
    (r'群聊筛选|只显示群聊', 'chats.groups'),
    (r'加载更早|往前翻', 'chats.older'),
    (r'估算复查用量|复查用量估算', 'tracking.recheck_estimate'),
    (r'估算用量|用量估算', 'tracking.estimate'),
    (r'继续挂起|恢复挂起', 'tracking.resume'),
    (r'极省|省\s*Token', 'tracking.economy'),
    (r'导出|归档', 'archive.select'),
    (r'添加.{0,5}偏好|添加.{0,5}记忆|排程记忆', 'profile.memory'),
    (r'更新软件|检查更新|新版本|软件更新', 'updates.check'),
    (r'换主题|主题设置|应用主题|修改主题', 'appearance.theme'),
    (r'重开.{0,7}教程|重新.{0,7}教程', 'help.restart'),
)
_STANDARD_CONTROL = tuple((re.compile(pattern, re.IGNORECASE), target) for pattern, target in _STANDARD_CONTROL)
_CREDENTIAL = re.compile(r'\b(?:sk|ghp|gho|github_pat)[-_][A-Za-z0-9_-]{12,}'
                         r'|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}'
                         r'|(?:API\s*Key|访问凭证|密钥|密码|令牌)\s*(?:是|为|[=：:])\s*[「“"\']?'
                         r'[A-Za-z0-9._~+/=-]{8,}', re.IGNORECASE)
_PRODUCT_DOMAINS = (
    ('AI 模型与账号', ('api', 'accounts', 'backups'),
     r'AI\s*与\s*接口|AI\s*设置|接(?:通|入)\s*AI|登录平台|账号池|测试连接|访问凭证|API\s*Key|'
     r'登录账号|第三方平台|模型列表|模型清单|换(?:个)?模型|DeepSeek|WorkBuddy|QoderCN|TRAE'),
    ('用量与运行状态', ('usage', 'activity'),
     r'用量与路由|平台积分|Token\s*统计|用量统计|查看用量|请求耗时|冷却'),
    ('连接微信', ('connection',), r'微信连接|连接微信|检测账号|数据库密钥|读取微信|连接数据库|捕获密钥'),
    ('会话与标签', ('chats',), r'标签管理|打包为标签|搜索会话|会话列表|勾选会话|给群.{0,5}标签|搜群|加载更早消息|回到最新'),
    ('持续追踪与刷新', ('tracking',), r'追踪|全部刷新|全部复查|极省\s*Token|省\s*Token|AI\s*复核|估算.{0,4}用量|首次读取|挂起批次'),
    ('月历、待定与依据', ('calendar', 'pending', 'history'), r'日程|月历|查看依据|待定|时间冲突|变更记录|撤销此项'),
    ('画像与排程记忆', ('profile',), r'排程记忆|个人画像|画像与记忆|偏好|添加记忆'),
    ('AI 助手', ('assistant',), r'AI\s*助手|助手会话|群聊助手|右侧助手|流式回复'),
    ('插件中心', ('plugins',), r'插件|市场'),
    ('普通导出', ('archive', 'chats'), r'导出|归档|另存附件'),
    ('主题、动效与软件更新', ('appearance', 'updates'), r'主题|动效|外观|软件更新|更新软件|覆盖更新|检查更新'),
    ('使用指南', ('help',), r'使用指南|软件帮助|重新.{0,4}新手教程|退出新手教程'),
)
_PRODUCT_DOMAINS = tuple((topic, pages, re.compile(pattern, re.IGNORECASE))
                         for topic, pages, pattern in _PRODUCT_DOMAINS)


def _normalize(text):
    return ''.join(ch for ch in normalize('NFKC', text).casefold() if ch.isalnum())


def _explicit(text, targets):
    query = _normalize(text)
    labels = [(len(name), target) for target in targets
              for alias in (target['label'], *target.get('aliases', ()))
              if len(name := _normalize(alias)) >= 2 and name in query]
    if not labels:
        return None
    score = max(size for size, _ in labels)
    best = {target['id']: target for size, target in labels if size == score}
    return next(iter(best.values())) if len(best) == 1 else None


def _trusted_click(text, targets):
    if _HELP.search(text) or _CAUTION.search(text):
        return None
    verb = _CLICK.match(text)
    if not verb:
        return None
    name = re.sub(r'[「」“”《》\s。！!]', '', text[verb.end():])
    name = re.sub(r'(?:这个|那个|的)?按钮$', '', name)
    name = _normalize(re.sub(r'^(?:一下|那个|这个)', '', name))
    candidates = {target['id']: target for target in targets
                  if name in {_normalize(alias) for alias in (target['label'], *target.get('aliases', ()))}}
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _terms(text):
    words = re.findall(r'[a-zA-Z0-9]{2,}|[\u4e00-\u9fff]{2,}', text.casefold())
    return {part for word in words
            for part in ((word,) if word.isascii() else
                         (word[i:i + 2] for i in range(len(word) - 1)))}


def _facts(text, topics, targets, topic=None):
    words = _terms(text + ' ' + ' '.join(t['label'] for t in targets[:2]))
    ranked = []
    for name, lead, sections in topics:
        if topic and name != topic:
            continue
        lead_score = len(words & _terms(name))
        if lead_score:
            ranked.append((lead_score * 3, f'{name}：{lead}'))
        for title, detail in sections:
            score = lead_score + 4 * len(words & _terms(title)) + len(words & _terms(detail))
            if score:
                ranked.append((score, f'{name} · {title}：{detail}'))
    return [item for _, item in sorted(ranked, key=lambda item: -item[0])[:4]]


def _unsupported_control(text, facts, targets):
    if not text:
        return False
    verified = [_normalize(fragment) for fragment in facts]
    verified.extend(_normalize(label) for target in targets for label in (target['label'], *target['aliases']))
    return any(not any(_normalize(name) in field for field in verified) for name in _NAMED_CONTROL.findall(text))


def _prior(history):
    for item in reversed(history[-8:]):
        if item.get('role') != 'user':
            continue
        if item.get('chat_retrieval') or item.get('chat_scope') or item.get('has_chat_sources') or item.get('session_id'):
            return ''
        text = str(item.get('content', ''))[:180].strip()
        if credential_in_text(text):
            return ''
        compact = re.sub(r'\s+', '', text)
        if (text and not _CLARIFICATION.fullmatch(compact) and not _RETRY.fullmatch(compact)
                and not _FOLLOW_UP.fullmatch(compact.rstrip('。！？?!')) and not _GUIDE_FOLLOW_UP.fullmatch(compact)):
            return text
    return ''


def credential_in_text(text):
    return bool(_CREDENTIAL.search(text))


def tutorial_context(state):
    task = (state or {}).get('live_tutorial')
    if not isinstance(task, dict):
        return {}
    return {'界面步骤': str(task.get('步骤') or '')[:80], '操作提示': str(task.get('当前提示') or '')[:240],
            '已勾选会话数': state.get('tracking_selected', 0),
            '首次读取范围已选': bool(state.get('tracking_scope_ready'))}


def model_history(history):
    """Bound the last consecutive shareable turns. A local/private turn ends that context."""
    messages = []
    budget = 4000
    for entry in reversed(history[-24:]):
        text = entry.get('content', '')
        if (entry.get('session_id') or entry.get('chat_scope') or entry.get('chat_retrieval')
                or entry.get('has_chat_sources') or entry.get('local_only') or entry.get('tag_receipt')
                or (entry.get('profile_task') or {}).get('stage') == 'checked'
                or not isinstance(text, str) or credential_in_text(text) or '[已隐藏访问凭证]' in text):
            break
        role = entry.get('role')
        if role not in ('user', 'assistant') or not text:
            continue
        excerpt = text[:800]
        if len(excerpt) > budget:
            break
        budget -= len(excerpt)
        messages.append({'role': role, 'content': excerpt})
    messages.reverse()
    return messages[1:] if messages and messages[0]['role'] == 'assistant' else messages


def continuation_request(text, history):
    """Find the prior user topic only for a standalone request for coaching."""
    if _GUIDE_FOLLOW_UP.fullmatch(re.sub(r'\s+', '', text)):
        return _prior(history)
    return ''


def _domain(text):
    matches = [(len(match.group()), topic, pages)
               for topic, pages, pattern in _PRODUCT_DOMAINS if (match := pattern.search(text))]
    return max(matches, key=lambda item: item[0])[1:] if matches else (None, ())


def _plugin_help(text, prior, wants_guide):
    original = bool(_PLUGIN_INSTALL.search(text) and _PLUGIN_TASK.search(text))
    clarification = bool(_PLUGIN_FILE.search(text) or _PLUGIN_CATALOG.search(text))
    contextual = bool((wants_guide or clarification) and _PLUGIN_INSTALL.search(prior) and _PLUGIN_TASK.search(prior))
    if not (original or contextual):
        return None
    scope = text if original or clarification else prior
    if _PLUGIN_OTHER.search(scope):
        return None
    # A file and the online catalog can both be mentioned in a comparison.
    file_requested = bool(_PLUGIN_FILE.search(scope))
    catalog_requested = bool(_PLUGIN_CATALOG.search(scope))
    mode = 'choose' if file_requested == catalog_requested else ('file' if file_requested else 'catalog')
    if not _NO_GUIDANCE_ACTION.search(text) and (wants_guide or re.search(r'带我|教我|引导|指给我|一步一步', text)):
        overview = {
            'choose': '我们先打开插件中心，确定从目录还是安装文件添加。接下来会在页面上标出第一步。',
            'catalog': '我们先在插件目录找到想装的工具。接下来会在页面上标出第一步。',
            'file': '我们先选择本机的插件 ZIP，核对信息后再决定是否安装。接下来会在页面上标出第一步。',
        }
        return overview[mode], {'kind': 'plugin_tour', 'mode': mode}
    online = '从左侧打开「插件中心」，在「发现插件」搜索名称，再点对应插件旁的「安装」。'
    local = '如果手上已有插件 ZIP，打开「插件中心」点「从文件安装」，选 ZIP 并核对信息。'
    return {'choose': online + local, 'catalog': online, 'file': local}[mode], None


def _route_help(text, prior, state, history):
    command = re.sub(r'\s+', '', text)
    setup_requested = bool(_SETUP_TEACH.search(command))
    route_named = bool(_ROUTE_WORD.search(command))
    topic, _ = _domain(command)
    follow_up = (topic in (None, 'AI 模型与账号') and
                 bool(_CLARIFICATION.fullmatch(command) or _FOLLOW_UP.search(command) or _GUIDE_FOLLOW_UP.fullmatch(command)))
    last_mode = None
    if follow_up and (not prior or _ROUTE_WORD.search(prior) or _domain(prior)[0] == 'AI 模型与账号'):
        last_mode = next((item.get('guide_mode') for item in reversed(history[-8:])
                          if item.get('guide_subject') == 'api-routes'), None)
    # An explicit network question belongs to general help. Unqualified "route" means
    # Chatfolio's primary/backup model routing inside this application.
    if _NETWORK_ROUTE.search(command) and not re.search(r'Chatfolio|AI与接口|软件内|软件里', command, re.IGNORECASE):
        return None
    if not (route_named or setup_requested or (follow_up and (
            _ROUTE_WORD.search(prior) or last_mode in {'primary', 'backup', 'manage'}))):
        return None
    if '用量与路由' in command and not re.search(r'备用|首选|首位', command):
        return None
    detail = ('在 Chatfolio 的「AI 与接口」里，首位响应是优先调用的模型。'
              '如果首位暂时不可用，会按「备用路由」里的顺序尝试其他已配置模型。')
    steps = ('在「AI 与接口」选择另一个可用模型，先点「测试连接」，再点「加入备用」。'
             '打开「备用路由」可以调整并保存顺序。')
    if _NO_GUIDANCE_ACTION.search(command):
        if setup_requested and not re.search(r'备用|后备', command):
            return ('打开「AI 与接口」，选择一种配置方式并提供对应凭证。第三方平台通过浏览器授权；'
                    '官方或兼容接口使用 API Key。选择模型并测试连接后，可设为首位响应。'), None
        return detail + steps, None
    if _ROUTE_EXPLANATION.search(command) and not re.search(r'配置|设置|加入|带我|帮我打开', command):
        return detail, None
    scope = prior if follow_up and not route_named else command
    if _ROUTE_MANAGEMENT.search(scope) or (not route_named and last_mode == 'manage'):
        mode = 'manage'
        answer = '我们去核对备用模型的顺序。我会标出当前需要操作的位置。'
    elif (((setup_requested or re.search(r'首选|首位|主(?:用)?模型', scope)) and not re.search(r'备用|后备', scope))
          or (not route_named and last_mode == 'primary') or not state.get('ai_ready')):
        mode = 'primary'
        answer = '我们先测试模型能否使用，再把它设为首位响应。我会标出当前需要操作的位置。'
    else:
        mode = 'backup'
        answer = '我们选一条可用的备用线路并测试它。我会标出当前需要操作的位置。'
    return answer, {'kind': 'api_route_guide', 'mode': mode}


def _grounded_reply(tools, messages, function, report):
    """Keep provisional model words out of the UI until its proposal is validated."""
    stream = getattr(tools, 'on_stream', None)
    if not callable(stream):
        return tools.guide(messages, function, report) or {}
    tools.on_stream = lambda kind, value='': stream(kind, value) if kind != 'output' else None
    try:
        return tools.guide(messages, function, report) or {}
    finally:
        tools.on_stream = stream


def _payload(operation, target, message=''):
    action = {'kind': 'ui_guide', 'operation': operation, 'target': target, 'message': message}
    return parse_action(action)


def guidance(tools, text, command, state, history, report):
    """A guide reply may propose one UI action. Only a literal user click can invoke a button."""
    page = state.get('page', '')
    if (re.search(r'数据库', command) and re.search(r'连[接结]|链接', command)
            and re.search(r'怎么|如何|引导|教我', command)
            and not re.search(r'路由|插件|服务器|MySQL|PostgreSQL|SQLite|只解释|不要打开|先别', command, re.I)):
        if state.get('wechat_connected'):
            return ('当前微信已连接。如果要重新核对账号或目录，我带你打开「微信连接」查看。',
                    _payload('open', 'connection'))
        return '从「微信连接」开始，先检测本机微信目录，再选择账号并验证连接。', {'kind': 'guided_workflow', 'workflow': 'connect'}
    prior = _prior(history)
    wants_guide = bool(_GUIDE_FOLLOW_UP.fullmatch(re.sub(r'\s+', '', text)))
    topic, pages = _domain(text)
    prior_topic, prior_pages = _domain(prior)
    follow_up = (topic in (None, prior_topic) and
                 bool(wants_guide or _FOLLOW_UP.search(text) or _CLARIFICATION.fullmatch(re.sub(r'\s+', '', text))))
    expanded = ' '.join((text, prior)) if prior and follow_up else text
    check_model = bool(_MODEL_CHECK.search(command))
    if check_model:
        expanded += ' 测试连接'
    select_group = bool(_GROUP_SEPARATE.search(command))
    if select_group:
        expanded += ' 搜索会话 勾选会话 群聊筛选'
    if _CURRENT.fullmatch(text):
        current = TARGETS.get(page)
        return (f'你现在在「{current.label}」。' if current else '当前页面切换中。'), None
    if not topic and follow_up:
        topic, pages = prior_topic, prior_pages
    # Expose only actual named controls, never a list of unrelated buttons that
    # happen to be in the currently open page.
    targets = matching_targets(expanded, limit=20)
    if pages:
        matching = tuple(target for target in targets if target['page'] in pages)
        if matching:
            targets = matching
    targets = targets[:8]
    specific = _explicit(text, targets)
    if button := _trusted_click(text, targets):
        operation = 'invoke' if button.get('invoke') else 'callout'
        message = f"核对后，点这里：「{button['label']}」。" if operation == 'callout' else ''
        if action := _payload(operation, button['id'], message):
            return '', action
    if specific and not _CAUTION.search(command):
        if _POINT.search(command):
            message = f"点击「{specific['label']}」。"
            operation = 'highlight' if '高亮' in command and not re.search(r'箭头|气泡', command) else 'callout'
            if action := _payload(operation, specific['id'], message if operation == 'callout' else ''):
                return '', action
        if _OPEN.match(command) and not _HELP.search(command) and specific['id'] == specific['page']:
            if action := _payload('open', specific['id']):
                return '', action
    if plugin := _plugin_help(text, prior, wants_guide):
        return plugin
    theme_request = re.search(r'(?:换|选择|设置|修改|应用).{0,5}主题|主题.{0,5}(?:换|选|设置|修改|应用)',
                              prior if wants_guide else text)
    if theme_request and not _NO_GUIDANCE_ACTION.search(text) and (
            wants_guide or re.search(r'带我换|教我换|引导我|陪我换|一步一步', text)):
        return '我们先选一个主题，看过预览后，再把它应用到工作台。', {'kind': 'theme_tour'}
    if theme_request and re.search(r'怎么|怎样|如何', text) and not re.search(r'影响|丢|出错|不能|失败', text):
        return '打开左侧「主题与动效」，在下拉框选择主题。看好预览后，点「应用主题」保存。', None
    if route := _route_help(text, prior, state, history):
        return route
    if (_CLARIFICATION.fullmatch(re.sub(r'\s+', '', text))
            and re.search(r'AI\s*与\s*接口', text, re.IGNORECASE)
            and not _NO_GUIDANCE_ACTION.search(command)):
        return '「AI 与接口」是设置模型、测试连接和管理备用路由的入口。', _payload('open', 'api')
    clear = re.fullmatch(r'[请帮我]*\s*(?:关闭|取消|清除|隐藏)(?:这个|那个)?(?:高亮|气泡|箭头|指引)[。！!]?\s*', command)
    if clear:
        return '', _payload('clear', '')
    if wants_guide:
        if not prior or not topic:
            return '你想让我引导哪个功能？说一下操作名称，比如「安装插件」或「新建日程」。', None
        target = next((key for pattern, key in _STANDARD_CONTROL if pattern.search(prior)
                       and TARGETS[key].page in pages), None)
        if not target:
            specific = _explicit(prior, targets)
            target = specific['id'] if specific else pages[0]
        label = TARGETS[target].label
        if action := _payload('callout', target, f'先找到这里的「{label}」。'):
            return f'我会给你标出「{label}」的位置。', action
    if not (_POINT.search(command) or _FEATURE.search(command) or check_model or select_group or
            (_HELP.search(command) and (specific or topic)) or (follow_up and (topic or prior))):
        return None

    facts = _facts(expanded, state.get('topics', ()), targets, topic)
    if _POINT.search(command) and not targets:
        return '请告诉我你想定位的页面或按钮名称。', None
    if not (facts or targets):
        return '我还没定位到 Chatfolio 的对应功能。告诉我你在哪个页面，或发给我按钮上的文字，我可以按实际界面帮你找。', None
    if facts and not targets:
        return facts[0], None
    context = {
        '当前位置': page,
        '相关功能': topic,
        'AI 已配置': bool(state.get('ai_ready')),
        '微信已连接': bool(state.get('wechat_connected')),
        '指南片段': facts,
    }
    if tutorial := tutorial_context(state):
        context['当前操作引导'] = tutorial
    visible = set(state.get('visible', ()))
    visible_matches = [target['id'] for target in targets if target['id'] in visible][:4]
    if visible_matches:
        context['当前可见控件'] = visible_matches
    if prior and follow_up:
        context['用户上一条相关请求'] = prior
    instructions = (
        '你是 Chatfolio 内置操作助手。按当前问题给出简短步骤，优先说明下一步。'
        '指南片段、可见控件和当前位置是软件操作的事实来源。不得编造入口、依赖、按钮、设置或运行状态。'
        '参考本次会话里用户已经给出的条件和你刚解释过的内容，例子要对应当前任务。用户在找按钮或要求气泡时，可以调用界面工具。'
        '调用工具时仍要用一两句向用户解释当前要做什么、完成后会看到什么。'
        '你不能代点按钮、填写密钥或替用户登录。工具未执行前，勿声称打开成功。'
    )
    messages = [{'role': 'system', 'content': instructions}, *model_history(history),
                {'role': 'user', 'content': json.dumps({'问题': text, **context}, ensure_ascii=False, separators=(',', ':'))}]
    function = None
    if targets and not _NO_GUIDANCE_ACTION.search(command):
        controls = '\n'.join(f"{target['id']}={target['label']}" for target in targets)
        function = _tool('show_control', '打开页面或在实际控件旁指引。控件编号：\n' + controls,
                         {'operation': {'type': 'string', 'enum': ['open', 'highlight', 'callout']},
                          'target': {'type': 'string', 'enum': [target['id'] for target in targets]},
                          'message': {'type': 'string', 'description': '一句话说明要点哪里、接着做什么。'}},
                         ('operation', 'target'))
    reply = _grounded_reply(tools, messages, function, report)
    answer = reply.get('content')
    answer = answer.strip()[:1800] if isinstance(answer, str) else ''
    answer = ''.join(part for part in re.findall(r'[^。！？\n]+[。！？]?|\n', answer)
                     if not _ACTION_CLAIM.search(part)).strip() if answer else ''
    if _unsupported_control(answer, facts, targets):
        answer = ''
    calls = reply.get('tool_calls')
    if isinstance(calls, list) and len(calls) == 1 and isinstance(calls[0], dict):
        call = calls[0].get('function')
        if function and isinstance(call, dict) and call.get('name') == 'show_control':
            raw = call.get('arguments')
            if isinstance(raw, str) and len(raw) <= 800:
                try:
                    args = json.loads(raw)
                except ValueError:
                    args = None
                if isinstance(args, dict) and not args.keys() - {'operation', 'target', 'message'}:
                    target = next((item for item in targets if item['id'] == args.get('target')), None)
                    operation = args.get('operation')
                    message = args.get('message', '')
                    if target and operation in ('open', 'highlight', 'callout') and isinstance(message, str):
                        if action := _payload(operation, target['id'], message[:120]):
                            instruction = message.strip()[:120]
                            if (not instruction or _ACTION_CLAIM.search(instruction)
                                    or _unsupported_control(instruction, facts, targets)):
                                instruction = f"请找到「{target['label']}」，然后按界面提示继续。"
                                if operation == 'callout':
                                    action = _payload(operation, target['id'], instruction)
                            return answer or instruction, action
    if answer:
        return answer, None
    if facts:
        return '可以先照使用指南的这一步操作：\n' + facts[0], None
    return '暂时没有收到 AI 回复。你可以在「使用指南」查找操作步骤。', None
