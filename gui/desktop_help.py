"""Searchable, on-demand help for the desktop workspace."""
from dataclasses import dataclass

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QLineEdit, QWidget

from gui.desktop_appearance import Mascot, theme_key
from gui.desktop_widgets import box, button, card, empty_layout, label, scroll


@dataclass(frozen=True)
class Topic:
    name: str
    lead: str
    sections: tuple
    action: str = ''
    destination: str = ''


TOPICS = (
    Topic('AI 模型与账号', '已有 WorkBuddy、TRAE 或 QoderCN 账号的话，可以先试网页登录。有供应商 API Key 时，也可以直接连接。', (
        ('1. 选配置方式和平台', '在「AI 与接口」点「第三方应用模型」，从下拉框选择 WorkBuddy 国内版、TRAE 或 QoderCN。已有授权的账号会显示在「账号池」。'),
        ('2. 完成网页登录', '点「登录账号」，按系统浏览器的提示完成授权，再回到工作台。如果未看到模型，可以点「刷新模型清单」。'),
        ('3. 选模型并测试', '在「账号模型」选一个模型，点「测试连接」，等页面显示已验证工具调用。若失败，查看页面提示，再检查登录、额度或换模型。'),
        ('4. 设为首位响应', '测试通过后点「设为首位响应」。你会留在当前页，可以继续配置备用。'),
        ('5. 加入备用并排序', '切换到另一个平台或模型，先点「测试连接」，再点「加入备用」。打开「备用路由」，选中一项后用「上移」或「下移」，最后点「保存顺序」。'),
        ('用 API Key', '选「DeepSeek 官方 API」填 Key。兼容接口还要填地址和支持工具调用的模型。建议先测试连接，再设为首位响应。'),
        ('选免费额度还是官方接口', '第三方用免费额度时通常几乎没有额外支出，但可能响应慢或不稳定，建议搭配多个路由。DeepSeek 官方接口通常更快，按 Token 收费，少量使用的费用通常不高。先用数据页的用量估算对照 DeepSeek 官方价格。'),
        ('账号池、启用与停用', '用「账号池」查看该平台已授权的账号。点「启用 / 停用」控制该账号能否参与调度。网页登录未完成时，可点「取消等待」再换平台。'),
        ('主模型和备用路由', '「已设为首选」是下一轮优先尝试的模型。加入备用后可调整顺序。发生限流或连续无响应时，工作台会尝试下一可用节点，分析状态显示实际使用的模型。'),
        ('看看哪些内容会发送', '打开 AI 追踪后，所选会话的增量和必要依据会交给实际使用的供应商。启用备用路由时也可能交给备用供应商。普通导出可以单独使用。'),
    ), '打开 AI 与接口', 'api'),
    Topic('连接微信', '如果会话列表还是空的，先到这里把本机微信数据库连上。', (
        ('检测账号', '打开「微信连接」后点「检测」。找不到时，在桌面微信的设置里查看文件存储位置，再回到工作台用「浏览」选择对应目录。'),
        ('获取密钥', '已有密钥就粘贴到输入框。需要捕获时，按提示完整退出微信，再重新打开并登录所选账号。捕获成功后会自动尝试连接。'),
        ('一台电脑有多个微信账号', '在账号下拉框里选择要用的账号。标签、追踪进度、日程和画像会随账号切换，各自保存。'),
    ), '打开微信连接', 'connection'),
    Topic('会话与标签', '用左侧复选框勾选要处理的聊天，再决定追踪还是导出。', (
        ('找到聊天', '可用搜索框查群名、联系人或标签，也可按群聊、私聊和订阅服务筛选。点会话名称预览消息，点复选框把它加入所选列表。'),
        ('刷新列表、加载更早消息、回到最新', '会话列表右上的刷新只重新读取列表。聊天区点「加载更早消息」往前翻，点「回到最新」恢复跟随。'),
        ('选中当前结果和清空所选', '前者勾选当前搜索或筛选下的会话，后者取消全部勾选。标签管理里的「切换勾选」可以快速切换一组，「从所选移除」可取消该组的选择。'),
        ('追踪会话与导出', '聊天区右上的「追踪会话」打开追踪设置，「导出」打开普通导出。两者都可在数据页再核对所选会话。'),
        ('固定一组常用会话', '勾选后用「打包为标签」。以后点标签可追加整组，再点一次可取消该组。整理或删除旧标签可打开「标签管理」。'),
    ), '打开会话页', 'chats'),
    Topic('持续追踪与刷新', '想让某个群聊的新通知自动出现在日程里，就把它加入追踪。', (
        ('开始追踪', '勾选会话后，打开「数据 → 追踪」，选择首次读取范围，再点「开启追踪」。首次范围较大时，工作台先处理近期消息，再补齐历史。'),
        ('自动和手动怎么更新', '应用运行且微信连接正常时，每个追踪会话每 12 小时同步一次。关着时错过的同步，会在下次打开并连接后补上。想马上更新，用「全部刷新」或在某条追踪卡上点「刷新」。该会话同步成功后会重新计时。'),
        ('刷新还是复查', '日常有新消息请点「全部刷新」或单会话「刷新」，只处理新增、变更及可继续的批次。怀疑旧消息漏了日程时才点「全部复查」，它会再次分析已分析内容，通常用量比日常刷新大。'),
        ('全部复查、范围与估算', '默认选「全部已分析」。需要时可改为近 7、30 或 90 天。先点「估算复查用量」看消息数及预计 Token，再决定是否勾选极省 Token 或 AI 复核。估算只在本地计算。'),
        ('追踪卡与过滤', '「搜索追踪会话」按名称筛选，「全部状态」可切换追踪中、已暂停和待处理。「打开文件」查看归档，「读取范围」调整历史边界，「暂停」停止该会话的追踪。'),
        ('估算用量和首次读取范围', '「估算用量」针对首次读取范围。选择最近 N 天时可用加减按钮调整天数。单会话「读取范围」中的「开始补读」用于扩大历史。'),
        ('恢复追踪', '暂停了某个会话后，「恢复并补读」会接上暂停期间的消息；「从现在恢复」从此刻开始读。'),
        ('打开数据目录与展开结果', '页顶「打开数据目录」定位本地文件。「展开结果」检查最近一轮的模型切换、分析用量与结果。'),
        ('AI 一般看什么', '后续先看新增和变更的消息。有改期、冲突或信息不全时，才按需查记忆、原消息或附件。没有变化时，刷新可以结束而不发起 AI 请求。'),
    ), '打开追踪页', 'tracking'),
    Topic('用量与运行状态', '数据页能看批次进度，右下角的 AI 状态可看实时请求。', (
        ('判断是不是正在处理', '分析卡会显示完成数、排队数和各路实际模型。首轮补读历史时总批次会增加。正在等模型响应或进入冷却时，界面会给出相应状态。'),
        ('暂停、继续和查看步骤', '「暂停分析」保留进度，点「继续分析」后继续。连续无进展的批次单独挂起，用「继续挂起批次」恢复。「查看步骤」区分已发请求、已收到回复、超时、核对和保存。'),
        ('控制用量', 'AI 复核会在写入前再核对候选，会增加请求。极省 Token 会先筛去低相关消息，有时会漏掉线索较弱的通知。并行默认 3 路，可调为 1–5 路。'),
        ('日期、今天与刷新指标', '用日期选择器或左右箭头查看其他日期，「今天」返回当天，「刷新指标」立即重读当前统计及平台积分。'),
        ('看模型用量和额度', '「用量与路由」可按日查看 Token、请求和耗时。平台积分使用自己的计量方式，以平台回报为准。有些平台不会提供全部指标。'),
    ), '查看追踪和用量入口', 'tracking'),
    Topic('月历、待定与依据', '打开月历点某一天，右侧就能看到当天的安排和操作。', (
        ('查看原通知', '先打开一个由 AI 创建的事项，再点「查看依据」。来源卡会显示群名、发送者和对应原句。遇到改期或需要补充细节，可展开上下文。'),
        ('处理待定', '班级、场次或适用条件仍不清楚时，事项会进入「待定」。可以选择已有方案、手动编辑，或点「不加入日程」。重复使用的班级等答案可以保存到画像。'),
        ('日历翻页与到期提醒', '月历上的左右箭头切换月份，「今天」回到当前日期。点某一天选中日期，「在这天新建」会预填所选日期。点到期提醒可打开相应事项。'),
        ('默认、候选与回答问题', '「采用默认方案」会直接用已有的明确依据。多个方案按钮分别对应各自的日期或场次。仍需核对资格时，用「回答问题」或「一次回答画像问题」，也可「编辑后加入」或「不加入日程」。'),
        ('重新核对和重读图片', '待定卡出现「重新核对」时可再次查看已知资料；出现「重读图片」时可重新处理图中的通知。用「查看依据」核对原文。'),
        ('完成、删除和撤销', '日程可手工添加、标记完成或删除。误删或误改后，可在「变更记录」里找到该项并尝试撤销。'),
    ), '打开日程页', 'calendar'),
    Topic('画像与排程记忆', '常用的班级和课程规则可以留在这里，省得每次又从头核对。', (
        ('画像可以留空', '可以先填写你愿意提供的信息。日程需要确认资格或班级时，工作台也会提问。同样的画像答案可供后续事项复用。'),
        ('保存画像与管理依据', '填写后点「保存画像」。自动提取的明确自述可查看来源；遇到冲突可以保留原值或采用候选，旧依据也可停用或删除。'),
        ('添加或删除偏好', '在「排程记忆」点「添加偏好」，填写例如「我一般不订自愿购买的资料」，再点「保存偏好」。直接点记录上的「删除」可移除。'),
        ('查看资料、对照上一版与确认适用', '点「查看资料」核对摘要和原消息。「对照上一版」用于比对变更；遇到适用范围或版本待确认时，可用「确认适用于我」或「采用此版」。'),
        ('编辑资料、停用与加入月历', '「编辑资料」可修摘要和有效期；「停用」暂时停止给模型使用，「恢复使用」重新启用。课表可点「一键加入月历」，检查预览后再点「确认加入」。'),
        ('管理保存的资料', '课表、校历和课程规则可以作为记忆供 AI 按需查找。保留原文依据，有变化时可核对、修改或停用。课表平时留在记忆里，要放进月历时可以先预览。'),
    ), '打开画像与记忆', 'profile'),
    Topic('AI 助手', '先到「AI 与接口」测试连接并设为首位响应。接通后，在主窗口底部点「AI 助手」打开右侧对话。', (
        ('新手教程与助手', '「重开新手教程」随时可用。接通 AI 后，可以从教程直接问助手，或继续按原步骤操作。问完可点右侧「回到新手教程」接着学。'),
        ('请助手在界面上指给你看', '例如「用箭头指一下在哪里设置备用路由」。助手能打开相关页面、标出按钮，也能执行已支持的界面操作。登录、填写凭证和确认关键变更由你完成。'),
        ('从群消息里找答案', '先打开一个群，试问「最近群里有什么通知」。也可以直接写群名、日期或问题。看完回答，可以点引用跳回原消息。'),
        ('直接办一件事', '可以请助手刷新已追踪的群，或导出某个群指定日期的消息。合并重复待定后，可在回复下方撤销。'),
        ('回答来自哪里', '查找先在本机进行。需要模型总结时，助手会使用已配置的 AI，将相关消息片段交给选用的模型。'),
    ), '打开 AI 助手', 'assistant'),
    Topic('插件中心', '在侧栏打开插件中心，按需给工作台加一个实用工具。', (
        ('安装并试用', '在「发现插件」安装或更新「文本整理台」。到「已安装」点「打开」，或从页面底部的「本页工具」打开右栏。粘贴几行内容，就能试去重、列表整理或字数统计。拖动分隔线可以调整宽度。'),
        ('搜索和刷新目录', '在「发现插件」搜索名称或说明。「刷新目录」向 GitHub 目录重新查询；新版兼容插件会显示「更新」。'),
        ('打开、运行与复制结果', '「已安装」可打开、停用、重新启用或卸载插件。文本工具选好动作并输入内容后点「运行」，需要带走结果时点「复制结果」。'),
        ('右栏工具', '右栏工具在当前页面旁边打开。外部程序型插件会先列出发布者和所需权限，点「启动插件」才会运行。用完可以在右栏点「停止插件」。'),
        ('安装文件与维护', '用「从文件安装」选择工作台插件 ZIP，查看名称、版本和说明后再安装。同一插件可安装更高版本，也可以随时停用或卸载。'),
    ), '打开插件中心', 'plugins'),
    Topic('普通导出', '只需要聊天归档、附件或一份给别的工具使用的资料时，用普通导出。', (
        ('导出步骤', '勾选会话，打开「数据 → 普通导出」，选择时间范围、格式和目录。导出的文件可以在本机查看。'),
        ('导出范围和附件', '范围决定读取多少聊天。「独立快照」适合保存一份单独的归档。需要原附件时选中复制附件，再点导出或打开输出目录查看。'),
        ('浏览、打开与导出归档', '「浏览」更改输出位置，「打开」查看当前目录。检查所选会话、格式和范围后点「导出归档」；完成后用「打开归档位置」直达结果。'),
        ('再次导出同一组会话', '同一份标签归档或完全匹配的会话组合可以继续增量更新，其他组合单独保存。在导出页可更改位置或打开对应目录。'),
    ), '打开普通导出', 'archive'),
    Topic('主题、动效与软件更新', '这些设置可以随时从左侧入口或本指南打开。', (
        ('主题与动效', '在「主题与动效」选择主题，按需要开启减少动效，再确认应用。日程、会话和数据页会按同一选择更新。'),
        ('检查更新与重新学习', '从侧栏「软件更新」查看当前版本，点「检查更新」可立即查询，发现新版本后点「下载并更新」；校验后自动覆盖并重启。升级后首次启动会显示新版新手教程；也可点「重开新手教程」随时回看。'),
    )),
)


class HelpDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle('使用指南')
        screen = self.screen().availableGeometry()
        self.resize(min(920, screen.width() - 32), min(670, screen.height() - 42))
        self.destination = ''
        self.current = 0
        root = box(self, margins=(19, 16, 19, 15), spacing=12)
        hero = QWidget()
        hero.setObjectName('helpHeader')
        header = box(hero, horizontal=True, margins=(4, 0, 8, 0), spacing=12)
        title = box(spacing=4)
        title.addWidget(label('使用指南', 'large'))
        title.addWidget(label('找一个功能，照着做就行。', 'muted', True))
        header.addLayout(title, 1)
        header.addWidget(Mascot('guide', height=93 if theme_key() == 'miku' else 60))
        root.addWidget(hero)
        self.query = QLineEdit()
        self.query.setPlaceholderText('搜索功能，例如：如何登录、多久刷新、查看依据')
        self.query.setClearButtonEnabled(True)
        root.addWidget(self.query)
        columns = box(horizontal=True, spacing=12)
        menu = QWidget()
        nav = box(menu, margins=(0, 0, 4, 1), spacing=5)
        self.items = []
        for index, topic in enumerate(TOPICS):
            item = button(topic.name, lambda _, n=index: self.select(n), 'chip')
            item.setCheckable(True)
            nav.addWidget(item)
            self.items.append(item)
        nav.addStretch()
        rail = scroll(menu)
        rail.setFixedWidth(145)
        columns.addWidget(rail)
        content = QWidget()
        self.sections = box(content, margins=(2, 0, 5, 2), spacing=8)
        self.reading = scroll(content)
        columns.addWidget(self.reading, 1)
        root.addLayout(columns, 1)
        controls = box(horizontal=True)
        self.count = label('全部功能', 'small')
        controls.addWidget(self.count, 1)
        controls.addWidget(button('重开新手教程', lambda: (self.reject(), window.show_onboarding()), 'quiet'))
        controls.addWidget(button('检查更新', lambda: window.show_updates(parent=self), 'quiet'))
        self.action = button('', self._open, 'primary')
        controls.addWidget(button('关闭', self.close, 'quiet'))
        controls.addWidget(self.action)
        root.addLayout(controls)
        self.query.textChanged.connect(self._search)
        self.select(0)

    def _search(self, text):
        text = text.casefold().strip().replace('多久刷新', '刷新').replace('怎样', '如何')
        words = [word.removeprefix('如何').removeprefix('怎么') for word in text.split()]
        words = [word for word in words if word]
        matches = []
        for i, topic in enumerate(TOPICS):
            contents = ' '.join((topic.name, topic.lead, *(value for pair in topic.sections for value in pair))).casefold()
            match = all(word in contents for word in words)
            self.items[i].setVisible(match)
            if match:
                matches.append(i)
        self.count.setText(f'找到 {len(matches)} 个主题' if words else '全部功能')
        self.select(self.current if self.current in matches else matches[0] if matches else None)

    def select(self, index):
        self.current = index
        for i, item in enumerate(self.items):
            item.setChecked(i == index)
        empty_layout(self.sections)
        if index is None:
            empty, body = card('intro')
            body.addWidget(label('暂时没找到', 'section'))
            body.addWidget(label('试试「登录」「额度」或「日程」这样的词。', 'muted', True))
            self.sections.addWidget(empty)
            self.action.hide()
        else:
            topic = TOPICS[index]
            intro, lead = card('intro')
            lead.addWidget(label(topic.name, 'large'))
            lead.addWidget(label(topic.lead, 'muted', True))
            self.sections.addWidget(intro)
            for heading, text in topic.sections:
                frame, body = card(margins=(12, 10, 12, 10), spacing=5)
                body.addWidget(label(heading, 'section', True))
                body.addWidget(label(text, '', True))
                self.sections.addWidget(frame)
            if topic.destination == 'api':
                self.sections.addWidget(button('DeepSeek 官方价格', lambda: QDesktopServices.openUrl(
                    QUrl('https://api-docs.deepseek.com/zh-cn/quick_start/pricing/')), 'quiet'))
            self.action.setText(topic.action)
            self.action.setVisible(bool(topic.destination))
        self.sections.addStretch()
        self.reading.verticalScrollBar().setValue(0)

    def _open(self):
        self.destination = TOPICS[self.current].destination
        self.accept()
