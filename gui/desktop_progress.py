from datetime import datetime
from time import monotonic
from workspace_dashboard import NAMES, provider_model
from workspace_ofm_standalone import CHANNELS, display_model


ANALYSIS_PHASE = {
    'syncing': '同步微信消息', 'analyzing': '正在分析', 'continuing': '正在续跑',
    'reviewing': '准备复核', 'committed': '已保存本段结果', 'waiting': '等待供应商恢复',
    'retrying': '正在重试模型', 'preparing': '准备分析资料', 'filtering': '筛选本批消息',
    'received': '已收到模型回复', 'checking': '正在核对资料', 'candidate': '整理日程候选',
    'saving': '正在保存日程结果', 'completed': '批次已完成', 'request_failed': '本次请求失败', 'request_timeout': '本次模型请求超时',
    'paused': '分析已暂停', 'held': '有批次已挂起', 'unconfigured': '等待配置 AI 服务', 'failed': '有批次待重试',
}


def batch_counts(counts):
    if not counts:
        return ''
    total = f" / {counts['total']}" if counts['total'] else ''
    parts = [f"已完成 {counts['done']}{total} 批"]
    for key, caption in (('processing', '处理中'), ('queued', '排队'), ('waiting', '冷却等待'),
                         ('paused', '暂停'), ('held', '已挂起'), ('dependent', '等待同会话前批'),
                         ('failed', '失败待重试')):
        if counts.get(key):
            parts.append(f'{caption} {counts[key]} 批')
    return ' · '.join(parts)


def batch_context(counts):
    parts = []
    for origin, label in (('recent', '近期'), ('historical', '历史'), ('incremental', '增量'), ('recheck', '复查')):
        group = counts.get(origin) or {}
        if group.get('total'):
            parts.append(f"{label} {group['done']}/{group['total']} 批")
    if counts.get('history_pending'):
        parts.append('正在同步历史，批次数随同步更新')
    elif counts.get('history_added'):
        messages = counts.get('history_messages')
        suffix = f'（{messages:,} 条消息）' if messages else ''
        parts.append(f"历史同步新增 {counts['history_added']} 批{suffix}")
    return ' · '.join(parts)


_REQUEST_STAGE = {'analysis': '分析', 'review': '复核', 'image': '读图'}
_TOOL_DETAIL = {
    'search_schedule': '核对已有日程', 'schedule_evidence': '读取日程依据',
    'schedule_history': '核对日程变更', 'search_history': '搜索历史消息',
    'read_source': '读取消息原文', 'resolve_dates': '核对日期',
    'read_profile': '核对个人画像', 'search_memory': '查询排程记忆',
    'compare_sources': '对比来源', 'find_attachments': '查找附件',
    'read_attachment': '读取附件', 'read_image': '检查图片',
}


def phase_caption(phase, stage=None, detail=''):
    label = _REQUEST_STAGE.get(stage, '模型')
    if phase == 'awaiting':
        return f'等待{label}响应'
    if phase == 'received':
        return f'已收到{label}回复'
    if phase == 'checking':
        return _TOOL_DETAIL.get(detail, '核对资料')
    if phase == 'completed':
        return f'本批完成 · {detail} 条日程操作' if detail else '本批完成 · 日程无变更'
    if phase == 'saving' and detail:
        return f'正在保存 {detail} 项结果'
    if phase == 'switching':
        return f'切换路由 · {detail}'
    if phase == 'held' and detail:
        return detail
    return ANALYSIS_PHASE.get(phase, '准备分析资料')


def lane_stage(lane):
    phase, stage = lane.get('phase'), lane.get('stage')
    if lane.get('inflight') is not None:
        return 'waiting', phase_caption('awaiting', stage), 'clock'
    caption = phase_caption(phase, stage, lane.get('detail'))
    if phase in ('received', 'candidate', 'reviewing', 'completed', 'committed'):
        return 'review', caption, 'check'
    if phase in ('retrying', 'waiting', 'held', 'request_failed', 'request_timeout'):
        return 'waiting', caption, 'clock'
    return 'analysis', caption, 'search' if phase == 'checking' else 'folder'


def lane_caption(lane):
    inflight = lane.get('inflight')
    retry = lane.get('retry') or {}
    caption = lane_stage(lane)[1]
    parts = [caption]
    if inflight is not None:
        parts[0] = f'{caption} {max(0, int(monotonic() - inflight))} 秒'
    if retry:
        parts.append(f"第 {retry['attempt']} / {retry['total']} 次尝试")
    return ' · '.join(parts)


def lane_batch_caption(lane):
    captions = {'recent': '近期批次', 'historical': '历史补读', 'incremental': '增量批次', 'recheck': '复查批次'}
    caption = captions.get(lane.get('origin'))
    parts = [caption] if caption else []
    if lane.get('request_count'):
        parts.append(f"本批已发 {lane['request_count']} 次请求")
    if lane.get('batch_started') is not None:
        seconds = max(0, int(monotonic() - lane['batch_started']))
        minutes, seconds = divmod(seconds, 60)
        duration = f'{minutes} 分 {seconds} 秒' if minutes else f'{seconds} 秒'
        parts.append(f'本批用时 {duration}')
    return ' · '.join(parts)


def analysis_timeline(state):
    lines = []
    for item in reversed(state.get('timeline', ())):
        stamp = datetime.fromtimestamp(item['at']).strftime('%H:%M:%S')
        detail = item.get('detail')
        phase = item['phase']
        text = phase_caption(phase, item.get('stage'), detail)
        if phase in ('received', 'request_failed', 'request_timeout'):
            text += f' · {detail:.1f} 秒'
        elif phase == 'awaiting' and detail:
            text = f'发出第 {detail} 次请求 · {text}'
        title = item.get('title')
        lines.append(' · '.join(filter(None, (stamp, title, text))))
    return '\n'.join(lines)


def analysis_model_text(state, names=None):
    model = state.get('model') or ''
    if not model:
        return '正在选择模型'
    provider, _ = provider_model(state.get('provider') or 'ofm_standalone', model)
    provider_name = NAMES.get(provider) if state.get('provider') or provider in CHANNELS else None
    caption = display_model(model, names) if provider in CHANNELS else model
    return ' · '.join(filter(None, (provider_name, caption)))


def last_request_caption(request, names=None):
    status = '限流' if request.get('limited') else '已返回回复' if request.get('success') else '请求超时' if request.get('timed_out') else '请求失败'
    return f"{analysis_model_text(request, names)} · {status} · {request['seconds']:.1f} 秒"
