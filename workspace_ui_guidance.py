"""Stable and bounded names for targets in Chatfolio's native desktop guide."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    page: str
    label: str
    selector: str = ''
    aliases: tuple[str, ...] = ()
    invoke: bool = False


# Selectors refer only to host-owned widgets. The model never supplies one.
TARGETS = {
    'chats': Target('chats', '会话', 'nav.0', ('会话页', '会话列表'), True),
    'tracking': Target('tracking', '数据', 'nav.1', ('数据页', '追踪页'), True),
    'archive': Target('archive', '普通导出', 'data_page.tabs.1', ('导出页',), True),
    'calendar': Target('calendar', '日程', 'nav.2', ('日程页', '月历页'), True),
    'pending': Target('pending', '待定', 'calendar.tabs.1', ('待定页',), True),
    'history': Target('history', '变更记录', 'calendar.tabs.2', ('日程历史',), True),
    'api': Target('api', 'AI 与接口', 'api_nav', ('AI设置', 'AI配置', '接入AI', '配置AI'), True),
    'connection': Target('connection', '微信连接', 'rail:微信连接', ('连接微信', '连接设置'), True),
    'profile': Target('profile', '画像与记忆', 'profile_nav', ('画像页', '个人资料'), True),
    'appearance': Target('appearance', '主题与动效', 'rail:主题与动效', ('外观', '换主题'), True),
    'plugins': Target('plugins', '插件中心', 'rail:插件中心', ('插件市场',), True),
    'help': Target('help', '使用指南', 'rail:使用指南', ('帮助页', '软件帮助'), True),
    'updates': Target('updates', '软件更新', 'update_button', ('更新页',), True),
    'assistant': Target('assistant', '群聊助手', 'assistant_launcher', ('AI助手', '右侧助手')),
    'usage': Target('usage', '用量与路由', 'active:刷新指标', ('Token统计', '用量页面', '用量页')),
    'backups': Target('backups', '备用路由管理', 'active:保存顺序', ('打开备用路由页面',)),
    'accounts': Target('accounts', '账号池管理', 'active:启用 / 停用', ('打开账号池页面',)),
    'activity': Target('activity', 'AI 分析状态', 'analysis_indicator', ('进度详情', '实时状态'), True),
    'chats.search': Target('chats', '搜索会话或标签', 'chats.search', ('搜群', '搜索会话')),
    'chats.list': Target('chats', '会话列表', 'chats.session_list', ('勾选会话', '方框')),
    'chats.groups': Target('chats', '群聊筛选', 'chats.categories.group', ('只显示群聊',), True),
    'chats.private': Target('chats', '私聊筛选', 'chats.categories.private', ('只显示私聊',), True),
    'chats.tags': Target('chats', '标签管理', 'chats:标签管理', ('管理标签',)),
    'chats.tag_pack': Target('chats', '打包为标签', 'chats:打包为标签', ('新建标签',)),
    'chats.all': Target('chats', '选中当前结果', 'chats:选中当前结果', ('选择搜索结果',)),
    'chats.clear': Target('chats', '清空所选', 'chats:清空所选', ('取消勾选',)),
    'chats.track': Target('chats', '追踪会话', 'chats.track_button', ('追踪这个群',)),
    'chats.export': Target('chats', '导出', 'chats.archive_button', ('会话导出',)),
    'chats.older': Target('chats', '加载更早消息', 'chats.more', ('往前翻',), True),
    'chats.latest': Target('chats', '回到最新', 'chats.latest', ('跳到最新消息',), True),
    'tracking.tab': Target('tracking', '追踪', 'data_page.tabs.0', ('追踪标签页',), True),
    'tracking.select': Target('tracking', '选择会话', 'data_page.tour_select', ('选追踪会话',), True),
    'tracking.scope': Target('tracking', '首次读取范围', 'data_page.track_scope.mode', ('最近几天', '从哪天读')),
    'tracking.start': Target('tracking', '开启追踪', 'data_page.start_button', ('开始追踪',)),
    'tracking.refresh': Target('tracking', '全部刷新', 'data_page.tour_refresh', ('刷新全部追踪', '刷新所有群'), True),
    'tracking.estimate': Target('tracking', '估算用量', 'data_page.estimate_button', ('追踪用量估算',), True),
    'tracking.recheck': Target('tracking', '全部复查', 'active:全部复查', ('复查已分析',)),
    'tracking.recheck_scope': Target('tracking', '复查范围', 'data_page.recheck_range', ('全部已分析',)),
    'tracking.recheck_estimate': Target('tracking', '估算复查用量', 'active:估算复查用量', ('复查用量估算',), True),
    'tracking.review': Target('tracking', 'AI 复核', 'data_page.review_check', ('写入前核对',)),
    'tracking.economy': Target('tracking', '极省 Token', 'data_page.economy_check', ('极省模式', '节省Token')),
    'tracking.parallel': Target('tracking', '并行路数', 'data_page.parallel_choice', ('并行设置',)),
    'tracking.pause': Target('tracking', '暂停分析', 'data_page.analysis_action', ('继续分析',)),
    'tracking.resume': Target('tracking', '继续挂起批次', 'data_page.analysis_held_action', ('恢复挂起',)),
    'tracking.search': Target('tracking', '搜索追踪会话', 'data_page.track_search', ('找追踪任务',)),
    'tracking.filter': Target('tracking', '全部状态', 'data_page.track_filter', ('筛选追踪状态',)),
    'tracking.usage': Target('tracking', '用量与路由', 'active:用量与路由', ('查看Token',), True),
    'tracking.steps': Target('tracking', '查看步骤', 'active:查看步骤', ('看分析流程',), True),
    'tracking.folder': Target('tracking', '打开数据目录', 'active:打开数据目录', ('数据存储位置',)),
    'archive.select': Target('archive', '选择会话', 'active:选择会话', ('选导出会话',), True),
    'archive.scope': Target('archive', '读取范围', 'data_page.archive_scope.mode', ('导出时间',)),
    'archive.mode': Target('archive', '更新方式', 'data_page.archive_mode', ('独立滚动快照', '持续累积')),
    'archive.format': Target('archive', '归档格式', 'data_page.archive_format', ('导出格式', 'Markdown', 'Excel')),
    'archive.folder': Target('archive', '导出目录', 'data_page.archive_folder', ('导出位置',)),
    'archive.attachments': Target('archive', '另存附件副本', 'data_page.copy_files', ('复制附件',)),
    'archive.export': Target('archive', '导出归档', 'data_page.export_button', ('开始导出',)),
    'calendar.tab': Target('calendar', '月历', 'calendar.tabs.0', ('月历标签页',), True),
    'calendar.today': Target('calendar', '今天', 'active:今天', ('回到今天',), True),
    'calendar.previous': Target('calendar', '上个月', 'active:上个月', ('前一月',), True),
    'calendar.next': Target('calendar', '下个月', 'active:下个月', ('后一月',), True),
    'calendar.new': Target('calendar', '新建事项', 'calendar.new_event', ('添加日程', '新建日程'), True),
    'calendar.evidence': Target('calendar', '查看依据', 'active:查看依据', ('打开原通知',)),
    'pending.defaults': Target('pending', '采用默认方案', 'active:采用默认方案', ('默认安排',)),
    'pending.answer': Target('pending', '回答问题', 'active:回答问题', ('待定问题',)),
    'pending.evidence': Target('pending', '查看依据', 'active:查看依据', ('核对原消息',)),
    'history.undo': Target('history', '撤销此项', 'active:撤销此项', ('撤销修改',)),
    'api.third_party': Target('api', '第三方应用模型', 'active.channels.ofm_standalone', ('网页登录', '第三方平台'), True),
    'api.deepseek': Target('api', 'DeepSeek 官方 API', 'active.channels.deepseek', ('官方API', 'DeepSeek官方'), True),
    'api.custom': Target('api', '自定义兼容接口', 'active.channels.custom', ('兼容接口',), True),
    'api.platform': Target('api', '登录平台', 'active.ofm_channel', ('选择平台', 'WorkBuddy', 'TRAE', 'QoderCN')),
    'api.account_model': Target('api', '账号模型', 'active.ofm_model', ('第三方模型', '选择模型')),
    'api.login': Target('api', '登录账号', 'active.login', ('添加账号', '网页授权')),
    'api.cancel_login': Target('api', '取消等待', 'active.cancel_login', ('取消登录',), True),
    'api.models': Target('api', '刷新模型清单', 'active.refresh_ofm', ('重新获取模型',), True),
    'api.accounts': Target('api', '账号池', 'active.manage_accounts', ('账号管理',), True),
    'api.endpoint': Target('api', '接口地址', 'active.url', ('Base URL', 'API地址')),
    'api.model': Target('api', '模型名称', 'active.model', ('模型ID',)),
    'api.key': Target('api', '访问凭证', 'active.key', ('API Key', '填密钥')),
    'api.test': Target('api', '测试连接', 'active.check', ('测试模型', '验证连接'), True),
    'api.set_primary': Target('api', '设为首位响应', 'active.save', ('设为首选', '保存AI配置', '首选模型')),
    'api.add_backup': Target('api', '加入备用', 'active.add_backup', ('添加备用路由',)),
    'api.backups': Target('api', '备用路由', 'active.route_button', ('管理备用', '路由顺序'), True),
    'api.use_usage': Target('api', '用量与路由', 'active.usage_button', ('模型用量',), True),
    'backups.up': Target('backups', '上移', 'active:上移', ('提高备用顺序',)),
    'backups.down': Target('backups', '下移', 'active:下移', ('降低备用顺序',)),
    'backups.remove': Target('backups', '移出备用', 'active:移出备用', ('删除备用路由',)),
    'backups.save': Target('backups', '保存顺序', 'active:保存顺序', ('保存备用路由',)),
    'accounts.toggle': Target('accounts', '启用 / 停用', 'active:启用 / 停用', ('启用账号', '停用账号')),
    'connection.directory': Target('connection', '微信数据目录', 'active.directory', ('微信文件位置',)),
    'connection.detect': Target('connection', '检测', 'active.detect', ('检测微信', '检测账号'), True),
    'connection.user': Target('connection', '微信账号', 'active.accounts', ('切换微信号',)),
    'connection.capture': Target('connection', '捕获密钥', 'active.capture', ('获取微信密钥',)),
    'connection.connect': Target('connection', '连接数据库', 'active.connect', ('连微信数据库',)),
    'profile.details': Target('profile', '个人画像', 'active:个人画像', ('填写画像',), True),
    'profile.memory': Target('profile', '排程记忆', 'active:排程记忆', ('查看记忆',), True),
    'profile.add_preference': Target('profile', '添加偏好', 'active:添加偏好', ('记住偏好',), True),
    'profile.save': Target('profile', '保存画像', 'active:保存画像'),
    'profile.save_preference': Target('profile', '保存偏好', 'active.preference_save'),
    'appearance.theme': Target('appearance', '选择主题', 'active.theme', ('主题列表',)),
    'appearance.motion': Target('appearance', '减少动态效果', 'active.reduced', ('减少动效',)),
    'appearance.apply': Target('appearance', '应用主题', 'active:应用主题'),
    'plugins.search': Target('plugins', '搜索插件', 'active.search', ('搜插件',)),
    'plugins.refresh': Target('plugins', '刷新目录', 'active.reload_button', ('获取新插件',), True),
    'plugins.discover': Target('plugins', '发现插件', 'active:发现插件', ('插件列表',), True),
    'plugins.installed': Target('plugins', '已安装', 'active:已安装', ('管理插件',), True),
    'plugins.from_file': Target('plugins', '从文件安装', 'active:从文件安装', ('安装本地插件',)),
    'plugins.update': Target('plugins', '更新插件', 'active:更新', ('插件更新',)),
    'help.search': Target('help', '搜索指南', 'active.query', ('搜索教程',)),
    'help.restart': Target('help', '重开新手教程', 'active:重开新手教程', ('重新看教程', '新手教程'), True),
    'updates.check': Target('updates', '检查更新', 'active.check_again', ('检查新版',), True),
    'updates.install': Target('updates', '下载并更新', 'active.install_button', ('安装新版',)),
    'usage.reload': Target('usage', '刷新指标', 'active.reload_button', ('刷新用量',), True),
    'usage.date': Target('usage', '用量日期', 'active.date', ('历史用量',)),
}


def _describe(key, target):
    return {'id': key, 'label': target.label, 'page': target.page,
            'invoke': target.invoke, 'aliases': target.aliases}


def catalog():
    return tuple(_describe(key, target) for key, target in TARGETS.items())


def normalize_text(text):
    return ''.join(str(text or '').casefold().split())


def matching_targets(prompt, current_page='', limit=8):
    query = normalize_text(prompt)
    ranked = []
    for index, (key, target) in enumerate(TARGETS.items()):
        labels = (target.label, *target.aliases, key)
        specificity = max((len(word) for label in labels
                           if len(word := normalize_text(label)) >= 2 and word in query), default=0)
        on_page = target.page == current_page
        if specificity or on_page:
            ranked.append((-specificity, not on_page, index, key, target))
    return tuple(_describe(key, target) for _, _, _, key, target in sorted(ranked)[:max(0, limit)])


def parse_action(action):
    if not isinstance(action, dict) or action.get('kind') != 'ui_guide':
        return None
    operation = action.get('operation')
    key = action.get('target')
    if operation == 'clear':
        return {'kind': 'ui_guide', 'operation': 'clear', 'target': '', 'message': ''}
    if operation not in ('open', 'highlight', 'callout', 'invoke') or not isinstance(key, str):
        return None
    target = TARGETS.get(key)
    if not target or (operation == 'invoke' and not target.invoke):
        return None
    message = action.get('message', '')
    message = ' '.join(message.split())[:120] if isinstance(message, str) else ''
    return {'kind': 'ui_guide', 'operation': operation, 'target': key, 'message': message}
