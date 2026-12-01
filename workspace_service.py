"""The desktop application's local service. Qt callers run I/O in a worker."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from datetime import date, datetime, time as wall_time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, RLock
from time import monotonic, time
from uuid import uuid4

_CODE = Path(__file__).resolve().parent
_APP = Path(sys.executable).parent if getattr(sys, 'frozen', False) else _CODE
# Transitional import route for the original exporters, which use sibling imports.
for _relative in ('exporters', 'scripts'):
    _path = str(_APP / _relative)
    if _path not in sys.path:
        sys.path.insert(0, _path)

from exporters.file_attachments import FileAttachments
from exporters.message_content import prepare
from gui.session_tags import TagStore, clean_tag
from scripts.wcdb_server import WCDBClient, find_session_db
from scripts.wechat_locations import find_account_dirs, find_xwechat_dirs, _resolve_data_selection
from workspace_ai import (AnalysisHeld, AnalysisPaused, Analyzer, ChatProvider, ProviderReplyError, ProviderUnavailable, normalize_questions,
                          required_eligibility, scoped_class_question, split_messages, usage_totals, _cost)
from workspace_calendar import Calendar, ELIGIBILITY_QUESTIONS, profile_boolean, validate_schedule_fields
from workspace_dates import (expired, grounded_fields, has_extension, inferred_dates,
                             pending_date_options, stale_without_future)
from workspace_pending_rules import routine_reminder_only, unsupported_inquiry
from workspace_vision import ImageSource, image_identity
from workspace_capture import capture_attempt
from workspace_data import Workspace
from workspace_data.workspace import RECENT_ANALYSIS_SECONDS
from workspace_preferences import Preferences
from workspace_progress import AnalysisProgress
from workspace_ofm_standalone import CHANNELS as OFM_CHANNELS, StandaloneOFM
from workspace_prompt import optional_without_commitment
from workspace_usage import UsageLedger, input_baseline


_DEFAULT_URL = 'https://api.deepseek.com'
_DEFAULT_MODEL = 'deepseek-flash'
_KEY = re.compile(r'[a-fA-F0-9]{64}')
_SERVICE_IDS = {'filehelper', 'fmessage', 'newsapp', 'weixin', 'medianote',
                'brandsessionholder', 'notification_messages', 'qqmail', 'floatbottle',
                'notifymessage', 'shakeapp', 'masssendapp', 'messageholder'}


def scope_start(scope):
    if isinstance(scope, dict):
        mode = scope.get('mode')
        today = datetime.now()
        if mode == 'all':
            return 0
        if mode == 'days':
            days = int(scope.get('days', 0))
            if 1 <= days <= 36500:
                return max(0, int((today - timedelta(days=days)).timestamp()))
        if mode == 'date':
            start = datetime.combine(date.fromisoformat(scope['date']), wall_time.min)
            if start <= today:
                return max(0, int(start.timestamp()))
    raise ValueError('请先选择需要读取的时间范围。')


def _account_id(path):
    name = Path(path).name.casefold()
    return re.sub(r'(?<=.)_[0-9a-f]{4}$', '', name) if name.startswith('wxid_') else name


def _preview_text(value):
    text = str(value or '')
    known = {'微笑': '🙂', '撇嘴': '😕', '色': '😍', '呲牙': '😁', '哭': '😢',
             '大哭': '😭', '笑哭': '😂', '捂脸': '🤦', '破涕为笑': '😂',
             '点赞': '👍', '强': '👍', '拥抱': '🤗', '握手': '🤝', '玫瑰': '🌹',
             '咖啡': '☕', '爱心': '❤️', '心': '❤️', '太阳': '☀️', '鼓掌': '👏',
             '庆祝': '🎉', '微笑脸': '🙂', '偷笑': '🤭', '汗': '😅', '疑问': '❓',
             '惊讶': '😯', '得意': '😎', '再见': '👋', '合十': '🙏', '加油': '💪',
             '吃瓜': '🍉', '666': '🙌', '耶': '✌️', '奸笑': '😏'}
    return re.sub(r'\[([^\[\]\n]{1,8})\]', lambda match: known.get(match[1], match[0]), text)


class WorkspaceService:
    def __init__(self, data_root=None, *, client_factory=WCDBClient,
                 provider_factory=ChatProvider, preferences=None):
        self.data_root = Path(data_root or _APP / 'data').resolve()
        local_app_data = os.environ.get('LOCALAPPDATA')
        self._tag_root = self.data_root
        if data_root is None and getattr(sys, 'frozen', False) and os.name == 'nt' and local_app_data:
            self._tag_root = Path(local_app_data) / 'WeChatExportPlus' / 'tags'
        self.workspace = Workspace(self.data_root)
        self.calendar = Calendar(self.data_root / 'workspace.sqlite3')
        self.usage = UsageLedger(self.calendar.path)
        self.preferences = preferences or Preferences(self.data_root)
        self._assistant_verification_lock = Lock()
        self.ofm_standalone = StandaloneOFM(_APP, self.data_root / "ofm-standalone")
        self._client_factory = client_factory
        self._provider_factory = provider_factory
        self._gate = RLock()
        self._refresh_lock = Lock()
        self._analysis_live = {'phase': 'idle'}
        self._pending_followups = {}
        self._unfinished_analysis = {}
        self._analysis_state_lock = RLock()
        self._calendar_commit_lock = RLock()
        self._capture_lock = Lock()
        self._capture_cancel = Event()
        self._closed = Event()
        self._client = None
        self._data_dir = self.preferences.get('data_dir', '')
        self._accounts = []
        self._account = self.preferences.get('account', '')
        self._path = self.preferences.get('account_path', '')
        self._session_cache = []
        self._session_at = 0
        self._live_sessions = None
        self.capture_stage = ''
        with closing(sqlite3.connect(self.calendar.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS analysis_chunks(
                       account TEXT, batch TEXT, position INTEGER, result TEXT,
                       PRIMARY KEY(account,batch,position))''')
            db.execute('''CREATE TABLE IF NOT EXISTS analysis_review_drafts(
                       account TEXT, batch TEXT, position INTEGER, state TEXT,
                       PRIMARY KEY(account,batch,position))''')

    def connection_info(self):
        accounts = [{**item, 'has_key': bool(self._saved_key(item['id']))} for item in self._accounts]
        return {'data_dir': self._data_dir, 'accounts': accounts,
                'account': self._path, 'account_id': self._account, 'account_path': self._path,
                'has_key': bool(self._saved_key(self._account) or (self._path and self._legacy_key())),
                'connected': self._client is not None,
                'data_root': str(self.data_root)}

    def discover(self, path=''):
        with self._gate:
            root, wanted = _resolve_data_selection(path) if path else (
                find_xwechat_dirs([self._data_dir] if self._data_dir else []), '')
            if path and not root:
                selected = Path(path)
                if selected.is_file():
                    selected = selected.parent
                account = next((p for p in (selected, *list(selected.parents)[:3])
                                if (p / 'db_storage' / 'session' / 'session.db').is_file()
                                or (p / 'session' / 'session.db').is_file()
                                or (p / 'session.db').is_file()), None)
                if account:
                    root, wanted = str(account.parent), str(account)
                else:
                    raise ValueError('这里没有发现微信会话数据库。请选择微信数据目录或该账号的文件夹。')
            self._data_dir = root or self._data_dir
            accounts = [(label, folder) for label, folder, valid in find_account_dirs(root) if valid]
            if wanted and not any(Path(folder) == Path(wanted) for _, folder in accounts):
                accounts.append((Path(wanted).name, wanted))
            self._accounts = [{'id': _account_id(folder), 'label': label, 'path': folder}
                              for label, folder in accounts]
            if not self._client:
                prior = (next((item for item in self._accounts if item['id'] == self._account), None)
                         or next(iter(self._accounts), None))
                if wanted:
                    prior = next((item for item in self._accounts if Path(item['path']) == Path(wanted)), prior)
                if prior:
                    self._account, self._path = prior['id'], prior['path']
            return self.connection_info()

    def _saved_key(self, account):
        if not account:
            return ''
        return self.preferences.secret('wechat:' + account)

    def _legacy_key(self):
        legacy_out = ''
        try:
            for line in (_APP / '.ui_settings').read_text(encoding='utf-8').splitlines():
                name, _, value = line.partition('=')
                if name == 'out_root':
                    legacy_out = value
                    break
        except OSError:
            pass
        home = Path(os.environ.get('USERPROFILE', _APP))
        roots = [home / 'Desktop' / 'wx_export', home / 'Desktop' / 'wechat_export' / 'WeChat']
        if legacy_out:
            roots.insert(0, Path(legacy_out))
        for root in roots:
            try:
                candidate = (root / 'key.txt').read_text(encoding='utf-8').strip()
            except (OSError, ValueError):
                continue
            if _KEY.fullmatch(candidate):
                return candidate
        return ''

    def capture_key(self, account_path=''):
        if self._closed.is_set():
            raise RuntimeError('应用正在关闭。')
        if not self._capture_lock.acquire(blocking=False):
            raise RuntimeError('正在捕获密钥。')
        try:
            self._capture_cancel.clear()
            node = _APP / 'runtime' / 'node.exe'
            runtime = str(node) if node.is_file() else shutil.which('node')
            script = _APP / 'scripts' / 'get_key.js'
            if not runtime or not script.is_file():
                raise RuntimeError('密钥组件缺失，请完整解压软件。')
            account_path = account_path or self._path
            if not account_path or not find_session_db(account_path):
                raise ValueError('请先选择一个可检测到数据库的微信账号。')
            self.capture_stage = '等待关闭并重新打开微信'
            status_text = {
                'waiting_close': '请完全退出微信后重新打开', 'waiting_start': '请启动微信',
                'polling': '等待微信完成登录', 'hook_failed': '捕获组件未能连接微信',
                'timeout_close': '等待退出微信超时', 'timeout_start': '等待启动微信超时',
                'timeout_poll': '等待登录超时', 'dll_not_found': '缺少密钥组件',
            }
            def observe(status):
                self.capture_stage = status_text.get(status, self.capture_stage)

            with TemporaryDirectory(dir=self.data_root, prefix='.key-capture-') as directory:
                status, key = capture_attempt(runtime, script, directory, self._capture_cancel, observe)
                if not key and status == 'hook_failed':
                    self.capture_stage = '需要 Windows 权限，请确认后关闭微信再重新打开'
                    status, key = capture_attempt(runtime, script, directory, self._capture_cancel,
                                                  observe, elevated=True)
                if not _KEY.fullmatch(key):
                    observe(status)
                    raise RuntimeError(self.capture_stage + '。可重试或粘贴已有密钥。')
                self.capture_stage = '密钥已捕获，连接后保存'
                return key
        finally:
            self._capture_lock.release()

    def cancel_capture(self):
        self._capture_cancel.set()

    def connect(self, account_path, key=''):
        with self._gate:
            account_path = account_path or self._path
            match = next((item for item in self._accounts if item['id'] == account_path), {})
            account_path = match.get('path', account_path)
            if not account_path or not find_session_db(account_path):
                raise ValueError('该目录下没有找到微信会话数据库。请重新选择账号。')
            account_path = str(Path(account_path).resolve())
            account = _account_id(account_path)
            credential = str(key).strip() or self._saved_key(account) or self._legacy_key()
            if not _KEY.fullmatch(credential):
                raise ValueError('请先捕获密钥，或粘贴 64 位十六进制密钥。')
            client = self._client_factory()
            try:
                client.start(credential, self._data_dir, account_dir=account_path)
                raw = client.get_sessions()
                self.preferences.update(account=account, account_path=account_path,
                                        data_dir=self._data_dir or str(Path(account_path).parent),
                                        **{'wechat:' + account: self.preferences.encode_secret(credential)})
            except Exception:
                client.stop()
                raise
            previous = self._client
            self._client, self._account, self._path = client, account, account_path
            self._data_dir = self._data_dir or str(Path(account_path).parent)
            if not self._accounts:
                self._accounts = [{'id': _account_id(folder), 'label': label, 'path': folder}
                                  for label, folder, valid in find_account_dirs(self._data_dir) if valid]
                if not any(item['id'] == account for item in self._accounts):
                    self._accounts.append({'id': account, 'label': Path(account_path).name, 'path': account_path})
            self._session_cache = self._make_sessions(client, raw)
            self._session_at = monotonic()
            if previous is not None:
                previous.stop()
            self.calendar.repair_week_dates(account, self.workspace.message)
            return self.connection_info()

    def disconnect(self):
        with self._gate:
            if self._client is not None:
                self._client.stop()
                self._client = None
            self._session_cache = []

    def close(self):
        self.request_stop()
        self.disconnect()
        self.ofm_standalone.close()

    def request_stop(self):
        self._closed.set()
        self.cancel_capture()

    def _require_client(self):
        client = self._client
        if client is None:
            raise ValueError('请先连接微信数据库。')
        return client

    def _make_sessions(self, client, raw):
        ids = [str(row['username']) for row in raw if row.get('username')]
        try:
            contacts = client.get_contacts(ids) if hasattr(client, 'get_contacts') else {
                key: {'title': name} for key, name in client.get_display_names(ids).items()}
        except Exception:
            contacts = {}
        items = []
        for row in raw:
            wxid = str(row.get('username') or '')
            if not wxid or wxid.casefold().startswith('@placeholder_'):
                continue
            account = contacts.get(wxid, {})
            category = ('service' if (wxid.startswith(('gh_', 'brand')) or wxid in _SERVICE_IDS
                                      or account.get('service')) else
                        'group' if wxid.endswith('@chatroom') else 'private')
            if row.get('is_hidden') and category != 'service':
                continue
            message_type = str(row.get('last_msg_type') or '')
            summary = '[表情包]' if message_type == '47' else _preview_text(row.get('summary'))
            items.append({'id': wxid, 'title': account.get('title') or row.get('nickname') or
                          row.get('displayName') or wxid,
                          'summary': summary,
                          'timestamp': int(row.get('last_timestamp') or row.get('sort_timestamp') or 0),
                          '_sort': int(row.get('sort_timestamp') or row.get('last_timestamp') or 0),
                          'pinned': bool(row.get('pinned') or row.get('is_top') or row.get('is_pinned')),
                          'unread': int(row.get('unread_count') or 0), 'category': category})
        return sorted(items, key=lambda item: (not item['pinned'], -item['_sort']))

    @contextmanager
    def _tag_lock(self, account):
        if self._tag_root == self.data_root:
            with self._gate:
                yield self._tag_root / self._tag_filename(account)
            return

        # Different versions can be open at once. Hold the same per-account
        # lock for migration and for the full read-modify-write in each process.
        import msvcrt
        self._tag_root.mkdir(parents=True, exist_ok=True)
        path = self._tag_root / self._tag_filename(account)
        with path.with_suffix('.lock').open('a+b') as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            yield path

    @staticmethod
    def _tag_filename(account):
        key = sha256(account.encode()).hexdigest()[:16]
        return f'tags-{key}.json'

    def _tags(self, account, path):
        store = TagStore(path)
        if path.is_file():
            return store

        local = self.data_root / path.name
        if local.is_file():
            migrated = TagStore(local)
            if migrated.load_error:
                return migrated
        elif account == self.preferences.get('account', ''):
            marker = self.preferences.get('legacy_tags_account')
            legacy = _APP / '会话标签.json'
            if (not marker or marker == account) and legacy.is_file():
                migrated = TagStore(legacy)
                if migrated.load_error:
                    store.load_error = migrated.load_error
                    return store
                self.preferences.update(legacy_tags_account=account)
            else:
                return store
        else:
            return store

        store.sessions, store.order = migrated.sessions, migrated.order
        if not store.save():
            store.load_error = '旧标签迁移失败。'
        return store

    def active_tags(self):
        return self.preferences.get(f'active-tags:{self._account}', [])

    def save_active_tags(self, tags):
        self.preferences.update(**{f'active-tags:{self._account}': sorted(set(tags))})

    def set_tag(self, session_ids, tag, remove=False):
        tag = clean_tag(tag)
        if not tag:
            raise ValueError('请输入标签名称。')
        with self._gate, self._tag_lock(self._account) as path:
            items = self._tags(self._account, path)
            if items.load_error:
                raise OSError(f'标签读取失败。{items.load_error}')
            if remove:
                items.untag(session_ids, tag)
            else:
                items.assign(session_ids, tag)
            if not items.save():
                raise OSError('标签保存失败。')
        return self.sessions()

    def sessions(self):
        client = self._client
        if client is None:
            return []
        account = self._account
        if monotonic() - self._session_at >= 25:
            try:
                items = self._make_sessions(client, client.get_sessions())
                if self._client is client:
                    self._session_cache, self._session_at = items, monotonic()
            except Exception:
                if not self._session_cache:
                    raise
        if self._client is not client:
            return []
        tracked = {row['wxid'] for row in self.workspace.tracking(account)}
        with self._tag_lock(account) as path:
            tags = self._tags(account, path)
        return [{**row, 'tracked': row['id'] in tracked, 'tags': tags.tags_of(row['id'])}
                for row in self._session_cache]

    def poll_live_sessions(self):
        if not self._gate.acquire(blocking=False):
            return None
        try:
            client, account = self._client, self._account
            if not client or self._closed.is_set():
                return None
            raw = client.get_sessions()
            flags = {str(row['username']): (
                int(row.get('last_timestamp') or row.get('sort_timestamp') or 0),
                row.get('sort_timestamp'), row.get('summary'), row.get('unread_count'),
                row.get('last_msg_type'), row.get('last_msg_locald_id'),
                row.get('pinned'), row.get('is_top'), row.get('is_pinned'), row.get('is_hidden'),
            ) for row in raw if row.get('username')}
            previous = self._live_sessions[1] if self._live_sessions and self._live_sessions[0] is client else {}
            changed = flags != previous
            if changed:
                self._session_cache = self._make_sessions(client, raw)
            self._session_at = monotonic()
            now = int(time())
            for track in self.workspace.tracking(account):
                wxid = track['wxid']
                mark = flags.get(wxid)
                if (mark and previous.get(wxid) != mark and not track['paused']
                        and track['cursor'] is not None and track['backfill_before'] is None
                        and (wxid in previous or mark[0] >= (track['last_sync'] or 0))):
                    try:
                        self.workspace.refresh_live_tail(account, client, track, now,
                                                         should_cancel=self._closed.is_set)
                    except Exception:
                        if wxid in previous:
                            flags[wxid] = previous[wxid]
                        else:
                            flags.pop(wxid)
            self._live_sessions = client, flags
            return self.sessions() if changed else None
        finally:
            self._gate.release()

    def avatar(self, session_id):
        client = self._client
        if client is None:
            return b''
        try:
            return client.get_avatar(session_id)
        except Exception:
            return b''

    def preview(self, session_id, limit=60, before=None):
        client = self._require_client()
        limit = max(1, min(int(limit), 150))
        if hasattr(client, 'get_recent_messages'):
            raw = client.get_recent_messages(session_id, limit, before)
        else:
            raw = client.get_messages(session_id, limit)
        user_ids = list({msg.get('sender_username') for msg in raw if msg.get('sender_username')})
        names = client.get_display_names(user_ids) if user_ids else {}
        items = prepare(raw, names, my_wxid=self._account)
        attachment_finder = FileAttachments(client.source_dir, copy=False)
        output = []
        for row in items:
            if row['kind'] == 'file':
                attachment_finder.update(row, self.data_root, self.data_root, '')
            image = self._sticker(client.source_dir, row)
            cursor = (int(row.get('create_time') or 0), int(row.get('sort_seq') or 0),
                      int(row.get('local_id') or 0), str(row.get('shard_name') or ''))
            output.append({'text': _preview_text(row.get('text')), 'sender': row.get('sender_display'),
                           'timestamp': int(row.get('create_time') or 0), 'kind': row.get('kind'),
                           'attachment': row.get('attachment'), 'id': ':'.join(map(str, cursor)),
                           'role': 'self' if row.get('is_mine') else 'other',
                           'time': row.get('time_str'), 'image': image, 'cursor': cursor})
        return sorted(output, key=lambda row: row['cursor'])

    @staticmethod
    def _sticker(source_dir, row):
        digest = (row.get('extra') or {}).get('sticker_md5', '')
        if not re.fullmatch(r'[0-9a-f]{32}', digest):
            return ''
        account = Path(source_dir)
        base = account / 'business' / 'emoticon'
        ym = row.get('time_str', '')[:7]
        candidates = [base / 'Thumb' / digest[:2] / (digest + '.thumb'),
                      base / 'ThumbStore' / digest[:2] / (digest + '.thumb'),
                      account / 'cache' / ym / 'Emoticon' / digest[:2] / digest,
                      base / 'Persist' / digest[:2] / digest]
        return next((str(p) for p in candidates if p.is_file()), '')

    def _selection(self, ids):
        names = {row['id']: row['title'] for row in self._session_cache}
        ids = [item.get('id', item.get('wxid', '')) if isinstance(item, dict) else item for item in ids]
        return [{'wxid': wxid, 'title': names.get(wxid, wxid)} for wxid in dict.fromkeys(ids) if wxid]

    def export_archive(self, session_ids, scope, folder='', format='md', label='', snapshot=False,
                       copy_attachments=False):
        with self._gate:
            client = self._require_client()
            result = self.workspace.export(self._account, client, self._selection(session_ids),
                                           scope_start(scope), format=format, root=folder or None,
                                           tag=str(label).strip(), snapshot=snapshot,
                                           copy_attachments=copy_attachments,
                                           should_cancel=self._closed.is_set)
            if isinstance(result, dict):
                result.setdefault('folder', result.get('root') or result.get('path'))
            return result

    def start_tracking(self, session_ids, scope, progress=None):
        with self._gate:
            self._require_client()
            self.workspace.begin_tracking(self._account, self._selection(session_ids), scope_start(scope))
        return self.refresh(session_ids, force=False, progress=progress)

    def estimate_tracking(self, session_ids, scope):
        client = self._require_client()
        start, end = scope_start(scope), int(time()) + 1
        count, tokens = 0, 0
        for item in self._selection(session_ids):
            wxid = item['wxid']
            size = client.count_message_range(wxid, start, end)
            if not size:
                continue
            sample = client.get_recent_messages(wxid, min(size, 36), end)
            body = [min(1600, len(row.get('message_content') or '')) for row in sample
                    if int(row.get('local_type') or 0) == 1]
            average = sum(body) / max(1, len(sample))
            count += size
            tokens += size * input_baseline(average)
        api, options = self.api_settings(), self.analysis_options()
        channel = self._usage_channel(api['provider'])
        (low, high), samples = self.usage.multipliers(self._account, channel, api['model'],
                                                       options['economy'], options['review'])
        return {'messages': count, 'input_low': int(tokens * 0.7), 'input_high': int(tokens * 1.4),
                'total_low': round(tokens * low), 'total_high': round(tokens * high),
                'factor_low': low, 'factor_high': high, 'samples': samples,
                'from': datetime.fromtimestamp(start).strftime('%Y-%m-%d %H:%M') if start else '全部可读',
                'to': datetime.fromtimestamp(end - 1).strftime('%Y-%m-%d %H:%M')}

    def tracks(self):
        return [{**row, 'id': row['wxid'], 'next_run': row['next_due'],
                 'last_analyzed': row['analyzed_through'], 'error': row.get('last_error') or
                 ('' if self._legacy_batch_limit(row.get('analysis_error')) else row.get('analysis_error')),
                 'analysis_waiting': row['pending_batches'],
                 'analysis_held': (row.get('analysis_error') or '').startswith(AnalysisHeld.prefix)}
                for row in self.workspace.tracking(self._account)]

    @staticmethod
    def _legacy_batch_limit(error):
        return '达到单批处理上限' in (error or '')

    def pause_tracking(self, session_id):
        with self._gate:
            self.workspace.set_paused(self._account, session_id, True)
        return self.tracks()

    def resume_tracking(self, session_id, from_now=False, progress=None):
        with self._gate:
            self.workspace.set_paused(self._account, session_id, False, from_now)
        return self.refresh([session_id], force=False, progress=progress)

    @staticmethod
    def _sum_analysis(target, result):
        target['analyzed'] += result.get('analyzed', 0)
        target['operations'].extend(result.get('operations') or [])
        for key, value in result.get('usage', {}).items():
            target['usage'][key] = target['usage'].get(key, 0) + value
        for key, value in result.get('review', {}).items():
            target['review'][key] = target['review'].get(key, 0) + value
        for key in ('submitted', 'filtered', 'baseline'):
            target[key] = target.get(key, 0) + result.get(key, 0)

    def analysis_options(self):
        try:
            parallel = min(5, max(1, int(self.preferences.get('analysis_parallel', 3))))
        except (TypeError, ValueError, OverflowError):
            parallel = 3
        return {'review': bool(self.preferences.get('review_enabled', True)),
                'economy': bool(self.preferences.get('economy_mode', False)), 'parallel': parallel}

    def save_analysis_options(self, review, economy, parallel=None):
        values = {'review_enabled': bool(review), 'economy_mode': bool(economy)}
        if parallel is not None:
            values['analysis_parallel'] = min(5, max(1, int(parallel)))
        self.preferences.update(**values)
        return self.analysis_options()

    def usage_history(self):
        return self.usage.summary(self._account, provider=self._usage_channel(self.api_settings()['provider']))

    def _usage_channel(self, provider, key=''):
        if not key and provider in ('deepseek', 'custom'):
            _, _, key = self._classic_api(provider)
        return provider + ':' + sha256(key.encode()).hexdigest()[:20] if key else provider

    def analysis_paused(self):
        return bool(self.preferences.get(f'analysis-paused:{self._account}', False))

    def set_analysis_paused(self, paused):
        self.preferences.update(**{f'analysis-paused:{self._account}': bool(paused)})

    def _unfinished_progress(self, account):
        if account not in self._unfinished_analysis:
            data = self.preferences.get(f'analysis-progress:{account}')
            try:
                self._unfinished_analysis[account] = AnalysisProgress.restore(account, data)
            except (ValueError, KeyError, TypeError, AttributeError):
                self._unfinished_analysis[account] = None
        return self._unfinished_analysis[account]

    def _checkpoint_progress(self, account, tracker):
        self._unfinished_analysis[account] = tracker
        key = f'analysis-progress:{account}'
        checkpoint = tracker.checkpoint() if tracker else None
        if checkpoint != self.preferences.get(key):
            try:
                self.preferences.update(**{key: checkpoint})
            except OSError:
                pass

    def resume_analysis(self, progress=None, *, include_held=False):
        tracker = self._unfinished_progress(self._account)
        chosen = tracker.scope[1] if tracker is not None else None
        return self.refresh(chosen, force=False, progress=progress, retry_now=True, include_held=include_held)

    def analysis_activity(self):
        with self._analysis_state_lock:
            account = self._account
            state = self._analysis_live
            followups = [dict(item) for owner, item in self._pending_followups.values() if owner == account]
            if state.get('account') != account:
                tracker = self._unfinished_progress(account)
                counts = tracker.snapshot() if tracker else {}
                waiting = tracker.wait if tracker and tracker.wait and tracker.wait['until'] > time() else None
                phase = ('paused' if self.analysis_paused() else 'waiting' if waiting
                         else 'held' if counts.get('held') else 'failed' if counts.get('failed') else 'idle')
                return {'phase': phase, 'lanes': [], 'batch_progress': counts, 'wait': waiting, 'followups': followups}
            return {**state, 'lanes': list(state.get('lanes', {}).values()), 'followups': followups}

    def _publish_analysis_progress(self, tracker, progress, **changes):
        with self._analysis_state_lock:
            self._analysis_live.update(changes, batch_progress=tracker.snapshot())
            if changes.get('phase') == 'syncing':
                self._analysis_event(self._analysis_live, {}, 'syncing')
            if progress and tracker.scope[0] == self._account:
                progress(self.analysis_activity())

    def _analysis_request(self, stage, model, started, reply, *, slot=None, progress=None):
        with self._analysis_state_lock:
            self._record_analysis_request(stage, model, started, reply, slot)
            if progress and self._analysis_live.get('account') == self._account:
                progress(self.analysis_activity())

    @staticmethod
    def _analysis_event(state, lane, phase, detail=''):
        events = state.get('timeline', ())
        event = {'at': time(), 'title': lane.get('title', ''), 'lane': lane.get('lane'),
                 'phase': phase, 'stage': lane.get('stage'), 'detail': detail}
        if not events or any(events[-1].get(key) != value for key, value in event.items() if key != 'at'):
            state['timeline'] = (*events[-23:], event)

    def _record_analysis_request(self, stage, model, started, reply, slot):
        state = self._analysis_live
        lanes = dict(state.get('lanes', {}))
        if slot is not None:
            lanes[slot] = {**lanes.get(slot, {}), 'inflight': started if reply is None else None,
                           'stage': stage, 'model': model}
        active = sorted((lane for lane in lanes.values() if lane.get('inflight') is not None),
                        key=lambda lane: lane['inflight'])
        if reply is None:
            phase = 'reviewing' if stage == 'review' else 'analyzing'
            if slot is not None:
                lane = lanes[slot]
                lane['phase'] = phase
                lane['detail'] = ''
                lane['request_count'] = lane.get('request_count', 0) + 1
                self._analysis_event(state, lane, 'awaiting', lane['request_count'])
            self._analysis_live = {**state, 'inflight': started, 'stage': stage, 'model': model,
                                   'requests': state.get('requests', 0) + 1, 'lanes': lanes, 'phase': phase}
            return
        success, usage = reply
        tokens = usage_totals([usage])
        elapsed = monotonic() - started
        request = {'stage': stage, 'model': model, 'seconds': elapsed, 'success': success,
                   'provider': lanes.get(slot, {}).get('provider'), 'limited': bool(usage.get('_limited')), 'timed_out': bool(usage.get('_timed_out'))}
        phase = 'received' if success else 'request_timeout' if request['timed_out'] else 'request_failed'
        if slot is not None:
            lane = lanes[slot]
            lane.update(phase=phase, detail='', last_reply=request)
            self._analysis_event(state, lane, phase, round(elapsed, 1))
        self._analysis_live = {
            **state, 'inflight': active[0]['inflight'] if active else None,
            'stage': active[0]['stage'] if active else stage, 'lanes': lanes, 'phase': phase,
            'last_seconds': elapsed, 'last_request': request,
            'replies': state.get('replies', 0) + int(success),
            'failed': state.get('failed', 0) + int(not success),
            'reported': state.get('reported', 0) + int('prompt_tokens' in usage or 'completion_tokens' in usage),
            'input_tokens': state.get('input_tokens', 0) + tokens['input_tokens'],
            'output_tokens': state.get('output_tokens', 0) + tokens['output_tokens'],
        }

    def _provider_cooldown(self, key, error):
        delay = 300
        if error.code in (400, 401, 403, 404, 413, 415, 422):
            reason, delay = '供应商需要重新授权或检查模型权限', 900
        elif error.code == 402:
            reason = '供应商余额或额度不足'
        elif error.code == 429:
            reason = {'supplier': '供应商限流', 'model': '模型当前繁忙'}.get(error.scope, '模型请求受限')
        elif error.code in (408, 504):
            reason = '模型响应超时'
        else:
            reason = '供应商暂时无法响应'
        now = int(time())
        until = now + (error.retry_after or delay)
        waiting = {'until': until, 'cooldown_until': until, 'reason': reason,
                   'server_until': until if error.retry_after else 0}
        self.preferences.update(**{key: waiting})
        return waiting

    @staticmethod
    def _request_attempts(error):
        if error.retry_after:
            return 1
        if error.code is None or error.code in (408, 409, 425) or 500 <= error.code < 600:
            return 2
        return 1

    def _analyze_batch(self, account, batch, provider, continuing=lambda: None,
                       *, run='', channel='', options=None, reviewing=lambda: None,
                       route_request=None, handoff=None, route_channel=None, committed=lambda: None,
                       status=None, progress=None):
        batch_id = batch['id']
        aggregate = {'analyzed': 0, 'operations': [], 'usage': {}, 'review': {}}
        options = options or self.analysis_options()
        def record(stage, model, usage, cost):
            self.usage.record(account, run, route_channel() if route_channel else channel,
                              model, stage, batch.get('attempts', 0), usage, cost)
        analyzer = self._analyzer(account, provider, options=options, record=record)
        def activity(stage, model, started, reply):
            self._analysis_request(stage, model, started, reply, slot=batch_id, progress=progress)
            if reply is not None:
                ok, usage = reply
                outcome = 'ok' if ok else 'limit' if usage.get('_limited') else 'error'
                try:
                    self.usage.timing(account, route_channel() if route_channel else channel, model,
                                      monotonic() - started, outcome, int(usage.get('completion_tokens') or 0))
                except (sqlite3.Error, ValueError, TypeError):
                    pass
        analyzer.activity = activity
        analyzer.status = status
        analyzer.route_request = route_request
        analyzer.handoff = handoff
        analyzer.commit_lock = self._calendar_commit_lock
        offset = 0
        for rows in self.workspace.batch_pages(account, batch_id, page_size=150):
            for position, chunk in enumerate(split_messages(rows, packed_layout=bool(batch.get('packed_layout')))):
                if self.analysis_paused():
                    return None
                if self._closed.is_set() or self._account != account:
                    raise RuntimeError('应用正在关闭，保留剩余批次。')
                checkpoint = offset * 1000 + position
                with closing(sqlite3.connect(self.calendar.path, timeout=15)) as db, db:
                    cached = db.execute('SELECT result FROM analysis_chunks WHERE account=? AND batch=? AND position=?',
                                        (account, batch_id, checkpoint)).fetchone()
                    if cached:
                        result = json.loads(cached[0])
                    else:
                        saved = db.execute('SELECT state FROM analysis_review_drafts WHERE account=? AND batch=? AND position=?',
                                           (account, batch_id, checkpoint)).fetchone()

                        saved_state = json.loads(saved[0]) if saved else {}
                        def save_review(state):
                            with db:
                                db.execute('INSERT OR REPLACE INTO analysis_review_drafts VALUES(?,?,?,?)',
                                           (account, batch_id, checkpoint, json.dumps(state, ensure_ascii=False)))

                        try:
                            result = analyzer.run([chunk], batch_id,
                                                  context_note="recheck" if batch.get("origin") == "recheck" else "",
                                                  active=lambda: not self._closed.is_set() and self._account == account,
                                                  continuing=continuing, paused=self.analysis_paused, reviewing=reviewing,
                                                  cached_review=saved_state if saved_state and 'analysis' not in saved_state else None,
                                                  cached_analysis=saved_state.get('analysis'),
                                                  save_review=save_review,
                                                  save_analysis=lambda state: save_review({'analysis': state}))
                        except AnalysisPaused:
                            return None
                        db.execute('INSERT INTO analysis_chunks VALUES(?,?,?,?)',
                                   (account, batch_id, checkpoint, json.dumps(result, ensure_ascii=False)))
                        db.execute('DELETE FROM analysis_review_drafts WHERE account=? AND batch=? AND position=?',
                                   (account, batch_id, checkpoint))
                if not cached and result['operations']:
                    committed()
                self._sum_analysis(aggregate, result)
            offset += len(rows)
        self.workspace.finish_batch(account, batch_id, aggregate)
        used = aggregate['usage']
        if aggregate.get('baseline') and (not used.get('requests') or
                                             used.get('input_tokens') or used.get('output_tokens')):
            self.usage.measurement(account, channel, provider.model, options['economy'], options['review'],
                                   aggregate['baseline'], used.get('input_tokens', 0) + used.get('output_tokens', 0))
        with closing(sqlite3.connect(self.calendar.path, timeout=15)) as db, db:
            db.execute('DELETE FROM analysis_chunks WHERE account=? AND batch=?', (account, batch_id))
        return aggregate

    def _route_cooldown(self, route):
        channel = self._usage_channel(route['provider'])
        platform = route['model'].partition('/')[0] if route['provider'] == 'ofm_standalone' else route['base_url']
        supplier = sha256(f'{channel}:{platform}'.encode()).hexdigest()[:32]
        model = sha256(f"{channel}:{route['base_url']}:{route['model']}".encode()).hexdigest()[:32]
        return channel, 'ai-route-cooldown:' + model, 'ai-supplier-cooldown:' + supplier

    def _batch_worker(self, account, batch, routes, *, lane_index, run, options, progress):
        waits = []
        switches = []
        slot = batch['id']
        batch_started = monotonic()
        stop = lambda: self._closed.is_set() or self._account != account

        def report(phase, switch=None, retry=None, detail=''):
            with self._analysis_state_lock:
                state = {'phase': phase, 'batch_id': slot, 'lane': lane_index, 'title': batch['title'],
                         'model': route['model'], 'route': position, 'route_total': len(routes),
                         'provider': route['provider'],
                         'origin': batch.get('origin') or ('recent' if batch['preview'] else None),
                         'batch_started': batch_started}
                live = self._analysis_live
                previous = live.get('lanes', {}).get(slot, {})
                if previous.get('route') != position:
                    previous = {'request_count': previous.get('request_count', 0)}
                lane = {**previous, **state, 'detail': detail}
                if retry:
                    lane['retry'] = retry
                else:
                    lane.pop('retry', None)
                lanes = {**live.get('lanes', {}), slot: lane}
                self._analysis_live = {**live, **state, 'lanes': lanes}
                self._analysis_event(self._analysis_live, lane, 'switching' if switch else phase,
                                     switch['reason'] if switch else detail)
                if switch:
                    self._analysis_live['route_switch'] = switch
                if progress and account == self._account:
                    progress(self.analysis_activity())

        position, route, provider = 0, None, None
        channel, route_key, supplier_key = '', '', ''

        def blocking(*keys):
            now = time()
            applicable = []
            for key in keys:
                record = self.preferences.get(key) or {}
                until = max(record.get('server_until', 0), record.get('limit_until', 0), record.get('cooldown_until', 0))
                if record.get('run') == run:
                    until = max(until, record.get('until', 0))
                if until > now:
                    applicable.append({**record, 'until': until})
            return max(applicable, key=lambda item: item['until'], default=None)

        def remember_failure(model_key, service_key, error):
            limited = error.code in (402, 429)
            key = service_key if limited and error.scope == 'supplier' else model_key
            with self._analysis_state_lock:
                active = blocking(key)
                retry_until = int(time()) + error.retry_after if error.retry_after else 0
                if active and (not retry_until or active.get('server_until', 0) >= retry_until):
                    return active
                return self._provider_cooldown(key, error)

        def activate(reason=None):
            nonlocal position, route, provider, channel, route_key, supplier_key
            for index in range(position, len(routes)):
                if stop() or self.analysis_paused():
                    raise AnalysisPaused()
                candidate = routes[index]
                candidate_channel, model_key, service_key = self._route_cooldown(candidate)
                if limit := blocking(service_key, model_key):
                    waits.append(limit)
                    if reason is None:
                        reason = {**limit, 'from': candidate['model']}
                    continue
                try:
                    selected = self._make_provider(candidate['base_url'], candidate['model'],
                                                   provider=candidate['provider'])
                except (RuntimeError, ValueError, OSError) as exc:
                    limit = remember_failure(model_key, service_key, ProviderUnavailable(str(exc)))
                    waits.append(limit)
                    if reason is None:
                        reason = {**limit, 'from': candidate['model']}
                    continue
                position, route, provider = index + 1, candidate, selected
                channel, route_key, supplier_key = candidate_channel, model_key, service_key
                switch = {**reason, 'to': route['model']} if reason else None
                if switch:
                    switches.append(switch)
                report('preparing', switch)
                return True
            return False

        def handoff(reason):
            return activate({'reason': reason, 'from': route['model']})

        def execute(call):
            attempts = 0
            while not stop() and not self.analysis_paused():
                limit = blocking(supplier_key, route_key)
                if not limit:
                    attempts += 1
                    try:
                        output = call(provider)
                    except (ProviderUnavailable, ProviderReplyError) as error:
                        exc = error if isinstance(error, ProviderUnavailable) else ProviderUnavailable(
                            '供应商返回无法处理的响应', code=502)
                        maximum = self._request_attempts(exc)
                        # A configured standby can take over a stalled third-party request
                        # without paying a second full timeout on the same route.
                        if (route['provider'] == 'ofm_standalone' and exc.code in (408, 504)
                                and any(not blocking(*self._route_cooldown(candidate)[1:])
                                        for candidate in routes[position:])):
                            maximum = 1
                        if attempts < maximum:
                            report('retrying', retry={'attempt': attempts + 1, 'total': maximum})
                            self._closed.wait(.35 * attempts)
                            continue
                        limit = remember_failure(route_key, supplier_key, exc)
                    else:
                        with self._analysis_state_lock:
                            self._analysis_live.get('lanes', {}).get(slot, {}).pop('retry', None)
                        return output
                waits.append(limit)
                if not activate({**limit, 'from': route['model']}):
                    raise ProviderUnavailable('可用 AI 渠道已进入冷却，当前批次已保留。')
                attempts = 0
            raise AnalysisPaused()

        def waiting():
            return {'wait': min(waits, key=lambda item: item['until']), 'switches': switches}

        try:
            if not activate():
                return waiting()
            analyzed = self._analyze_batch(account, batch, provider, lambda: report('continuing'),
                                           run=run, channel=channel, options=options,
                                           reviewing=lambda: report('reviewing'), route_request=execute,
                                           handoff=handoff, route_channel=lambda: channel,
                                           committed=lambda: report('committed'),
                                           status=lambda phase, detail: report(phase, detail=detail), progress=progress)
            if analyzed is None:
                return {'paused': True, 'switches': switches}
            with self._analysis_state_lock:
                for key in (route_key, supplier_key):
                    saved = self.preferences.get(key)
                    if saved and saved['until'] <= time():
                        self.preferences.update(**{key: None})
            report('completed', detail=len(analyzed['operations']))
            return {'analysis': analyzed, 'switches': switches}
        except AnalysisPaused:
            return {'paused': self.analysis_paused(), 'switches': switches}
        except AnalysisHeld as exc:
            self.workspace.fail_batch(account, slot, str(exc))
            report('held', detail=str(exc))
            return {'held': str(exc), 'switches': switches}
        except ProviderUnavailable as exc:
            if stop():
                return {}
            if not waits:
                waits.append(remember_failure(route_key, supplier_key, exc))
            report('waiting', detail=min(waits, key=lambda item: item['until'])['reason'])
            return waiting()
        except Exception as exc:
            if stop():
                return {}
            self.workspace.fail_batch(account, slot, str(exc))
            self._defer_analysis(account, slot)
            return {'error': f"{batch['title']}：{exc}", 'switches': switches}
        finally:
            with self._analysis_state_lock:
                self._analysis_live.get('lanes', {}).pop(slot, None)

    def _run_analysis_wave(self, pool, account, batches, routes, *, result, run, options, force, progress,
                           tracker, include_held=False, sync_jobs=None, load_batches=None):
        if not routes and (batches or sync_jobs):
            result['analysis_unconfigured'] = True
            return
        by_chat, seen, blocked_chats = {}, set(), set()
        active = {}
        sync_jobs = sync_jobs or {}
        parallel = options['parallel']

        def key(batch):
            return (batch.get('origin') != 'recent' and not batch['preview'], -batch['through'], batch['id'])

        def admit(rows):
            # The workspace lists pending IDs in order; only a conversation's
            # first batch may be considered for cross-conversation priority.
            for batch in rows:
                identifier, wxid = batch['id'], batch['wxid']
                if identifier in seen:
                    continue
                seen.add(identifier)
                by_chat.setdefault(wxid, deque()).append(batch)
                if wxid in blocked_chats:
                    tracker.set(identifier, 'dependent')
                elif (batch.get('error') or '').startswith(AnalysisHeld.prefix):
                    tracker.set(identifier, 'held')

        def block_chat(wxid):
            blocked_chats.add(wxid)
            for batch in by_chat[wxid]:
                tracker.set(batch['id'], 'dependent')

        admit(batches)
        while True:
            finished_syncs = {future for future in sync_jobs if future.done()}
            if finished_syncs:
                for future in finished_syncs:
                    future.result()
                    sync_jobs.pop(future)
                pending = load_batches()
                tracker.discover(pending, syncing=True)
                if not any(sync_jobs.values()):
                    tracker.history_pending = False
                admit(pending)
                self._publish_analysis_progress(tracker, progress)
            busy = {item[1] for item in active.values()}
            stopping = self._closed.is_set() or self._account != account or self.analysis_paused()
            while len(active) < parallel and not stopping:
                available = (group for wxid, group in by_chat.items()
                             if group and wxid not in busy and wxid not in blocked_chats)
                group = min(available, key=lambda rows: key(rows[0]), default=None)
                if group is None:
                    break
                batch = group.popleft()
                identifier, wxid = batch['id'], batch['wxid']
                error = batch.get('error') or ''
                was_held = error.startswith(AnalysisHeld.prefix)
                if was_held and not include_held:
                    block_chat(wxid)
                    continue
                if (not force and error and not was_held
                        and not self._legacy_batch_limit(error) and self._analysis_deferred(account, identifier)):
                    tracker.set(identifier, 'failed')
                    block_chat(wxid)
                    continue
                tracker.set(identifier, 'processing')
                self._publish_analysis_progress(tracker, progress, phase='analyzing')
                occupied = {item[2] for item in active.values()}
                lane_index = next(index for index in range(parallel) if index not in occupied)
                future = pool.submit(self._batch_worker, account, batch, routes,
                                     lane_index=lane_index, run=run, options=options, progress=progress)
                active[future] = identifier, wxid, lane_index, was_held
                busy.add(wxid)
                stopping = self._closed.is_set() or self._account != account or self.analysis_paused()
            futures = active.keys() | sync_jobs.keys()
            if not futures:
                break
            completed, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in completed:
                if future in sync_jobs:
                    continue
                identifier, wxid, _, was_held = active.pop(future)
                outcome = future.result()
                if outcome.get('switches'):
                    result.setdefault('route_switches', []).extend(outcome['switches'])
                if outcome.get('analysis') is not None:
                    self._sum_analysis(result, outcome['analysis'])
                    tracker.complete(identifier, outcome['analysis'].get('operations') or ())
                elif outcome.get('held'):
                    block_chat(wxid)
                    tracker.set(identifier, 'held')
                elif outcome.get('error'):
                    block_chat(wxid)
                    tracker.set(identifier, 'failed')
                    result['errors'].append(outcome['error'])
                elif outcome.get('paused'):
                    tracker.set(identifier, 'held' if was_held else 'paused')
                    if was_held:
                        block_chat(wxid)
                    result['analysis_paused'] = True
                elif blocked := outcome.get('wait'):
                    tracker.set(identifier, 'held' if was_held else 'waiting')
                    block_chat(wxid)
                    existing = result.get('analysis_wait')
                    if not existing or blocked['until'] < existing['until']:
                        result['analysis_wait'] = blocked
                else:
                    tracker.set(identifier, 'queued')
                self._publish_analysis_progress(tracker, progress, wait=result.get('analysis_wait'))

    def estimate_recheck(self, days=0):
        if days not in (0, 7, 30, 90):
            raise ValueError('请选择有效的复查范围。')
        self._require_client()
        count = self.workspace.recheck_estimate(self._account, int(time()) - days * 86400 if days else 0)
        api, options = self.api_settings(), self.analysis_options()
        channel = self._usage_channel(api['provider'])
        (low, high), samples = self.usage.multipliers(self._account, channel, api['model'],
                                                       options['economy'], options['review'])
        return {**count, 'total_low': round(count['baseline'] * low),
                'total_high': round(count['baseline'] * high), 'samples': samples}

    def recheck(self, days=0, progress=None):
        if days not in (0, 7, 30, 90):
            raise ValueError('请选择有效的复查范围。')
        return self.refresh(force=False, progress=progress, retry_now=True, include_held=True,
                            recheck_days=days)

    def refresh(self, session_ids=None, force=True, progress=None, *, retry_now=False,
                include_held=False, recheck_days=None):
        result = {'synced': 0, 'added': 0, 'events': 0, 'analyzed': 0, 'operations': [],
                  'errors': [], 'usage': {}, 'review': {}, 'pending_batches': 0}
        if not self._refresh_lock.acquire(blocking=False):
            return {**result, 'coalesced': True}
        run, channel, account = uuid4().hex, '', self._account
        started = monotonic()
        options = self.analysis_options()
        previous_activity = self._analysis_live
        self._analysis_live = {'phase': 'syncing', 'account': account}
        tracker = None
        try:
            with self._gate:
                client, account = self._client, self._account
                with self._analysis_state_lock:
                    self._analysis_live['account'] = account
                if not client:
                    if force:
                        raise ValueError('请先连接微信数据库。')
                    return result
                chosen = set(session_ids) if session_ids is not None else None
                now = int(time())
                targets = [row for row in self.workspace.tracking(account)
                           if not row['paused'] and (chosen is None or row['wxid'] in chosen)
                           and (force or row['next_due'] <= now)]
                previous = self._unfinished_progress(account)
                if recheck_days is not None:
                    targets = []
                    result['recheck_batches'] = self.workspace.queue_recheck(
                        account, now - recheck_days * 86400 if recheck_days else 0, now)
                    previous = None
                if not force and chosen is None and not targets and previous:
                    chosen = previous.scope[1]
                    if not retry_now and previous.wait and previous.wait['until'] > now:
                        tracker = previous
                        result['analysis_wait'] = previous.wait
                        return result
            routes = self.analysis_routes()
            if routes:
                channel = self._usage_channel(routes[0]['provider'])

            def sync(target, recent_only=False):
                with self._gate:
                    if self._account != account or self._client is not client or self._closed.is_set():
                        return
                    try:
                        stats = self.workspace.refresh(account, client, target['wxid'], force=force, now=now,
                                                       should_cancel=self._closed.is_set, recent_only=recent_only)
                        result['synced'] += int(not recent_only and not stats.get('skipped'))
                        result['added'] += stats.get('added', 0)
                        result['events'] += stats.get('events', 0)
                    except Exception as exc:
                        if not recent_only:
                            result['errors'].append(str(exc))

            def batches():
                return [row for row in self.workspace.list_batches(account, limit=None)
                        if (chosen is None or row['wxid'] in chosen)
                        and (recheck_days is None or row.get('origin') == 'recheck')]

            scope = account, None if chosen is None else frozenset(chosen)
            tracker = previous
            if tracker is None or tracker.scope != scope:
                tracker = AnalysisProgress(scope)
            available = batches()
            tracker.resume({row['id'] for row in available})
            with (ThreadPoolExecutor(max_workers=options['parallel'], thread_name_prefix='wechat-analysis') as pool,
                  ThreadPoolExecutor(max_workers=1, thread_name_prefix='wechat-history') as reader):
                history_targets = {
                    row['wxid'] for row in targets
                    if row['backfill_before'] is not None
                    or (row['cursor'] is None and row['start'] < now - RECENT_ANALYSIS_SECONDS)
                }
                tracker.history_pending = bool(history_targets)
                if tracker.history_pending:
                    tracker.history_added = 0
                    tracker.history_messages = 0
                if targets:
                    self._publish_analysis_progress(tracker, progress, phase='syncing')
                prefer_recent = bool(routes) and not self.analysis_paused()
                if prefer_recent:
                    for target in targets:
                        if target['cursor'] is None and target['wxid'] in history_targets:
                            sync(target, recent_only=True)
                    first = batches()
                    tracker.discover(first)
                    # Scan through a single reader. Each completed conversation is
                    # eligible immediately, even while another scan is still running.
                    sync_jobs = {reader.submit(sync, target): target['wxid'] in history_targets
                                 for target in targets}
                else:
                    for target in targets:
                        sync(target)
                    first = batches()
                    tracker.discover(first, syncing=True)
                    tracker.history_pending = False
                    sync_jobs = {}
                if not self._closed.is_set() and self._account == account:
                    self._run_analysis_wave(pool, account, first, routes, result=result, run=run,
                                            options=options, force=force, progress=progress, tracker=tracker,
                                            include_held=include_held, sync_jobs=sync_jobs, load_batches=batches)
                if self.analysis_paused() and any(status != 'done' for status in tracker.states.values()):
                    result['analysis_paused'] = True
                    tracker.pause()
            return result
        finally:
            try:
                if channel:
                    result['usage'] = self.usage.summary(account, run=run)
                    result['usage_30_days'] = self.usage.summary(account, provider=channel)
                    if self._analysis_live.get('requests'):
                        try:
                            self.usage.run_timing(account, run, monotonic() - started)
                        except sqlite3.Error:
                            pass
            finally:
                if tracker is not None and tracker.states:
                    tracker.wait = result.get('analysis_wait')
                    counts = result['batch_progress'] = tracker.snapshot()
                    result['pending_batches'] = counts['total'] - counts['done']
                    if recheck_days is None:
                        self._checkpoint_progress(account, tracker if result['pending_batches'] else None)
                elif recheck_days is None and tracker is self._unfinished_analysis.get(account):
                    self._checkpoint_progress(account, None)
                phase = ('waiting' if result.get('analysis_wait') else 'paused' if result.get('analysis_paused')
                         else 'unconfigured' if result.get('analysis_unconfigured') else 'failed'
                         if result['errors'] or result.get('batch_progress', {}).get('failed')
                         else 'held' if result.get('batch_progress', {}).get('held') else 'idle')
                with self._analysis_state_lock:
                    if phase == 'idle' and not self._analysis_live.get('requests') and previous_activity.get('phase') == 'idle' and not result.get('batch_progress'):
                        self._analysis_live = previous_activity
                    if tracker is not None and tracker.states:
                        self._analysis_live['batch_progress'] = result['batch_progress']
                    self._analysis_live.update(phase=phase, inflight=None, lanes={},
                                               remaining=result['pending_batches'], wait=result.get('analysis_wait'))
                self._refresh_lock.release()

    def _analysis_deferred(self, account, batch):
        return int(self.preferences.get(f'retry:{account}:{batch}', 0)) > int(time())

    def _defer_analysis(self, account, batch):
        self.preferences.update(**{f'retry:{account}:{batch}': int(time()) + 15 * 60})

    def schedule(self, start='', end=''):
        return self.calendar.schedule(self._account, start, end)

    def _profile_questions(self, row, sources):
        questions = normalize_questions(row.get('profile_questions') or [])
        key, question = row.get('profile_key'), row.get('question')
        if key and question and not any(item['key'] == key for item in questions):
            questions.extend(normalize_questions([{'key': key, 'question': question}]))
        if not any(item['key'].startswith('class:') for item in questions):
            scoped = scoped_class_question([item for item in sources if item], row.get('fields') or {})
            if scoped and not row.get('event_id'):
                questions.append(scoped)
        for item in questions:
            if item['key'] in ELIGIBILITY_QUESTIONS and not item['options']:
                item['options'] = ['是', '否']
            if item['key'].startswith('class:') and not item['options']:
                scoped = scoped_class_question(sources, row.get('fields') or {})
                if scoped:
                    item['options'] = scoped['options']
        return questions

    def _message_evidence_text(self, account, message):
        if message.get('kind') != 'image':
            return message
        identity = image_identity(message) or f"{message['id']}:{message['version']}"
        seen = self.calendar.image_note(account, message['wxid'], identity, False)
        if seen:
            return {**message, 'text': '[图片解读] ' + seen['transcription']}
        local = self._local_ocr(account).cached(message)
        if local and local.get('text'):
            return {**message, 'text': '[本地 OCR] ' + local['text']}
        return message

    def pending(self):
        account = self._account
        profile = self.calendar.profile(account)
        asked = set()
        return [item for row in self.calendar.pending(account)
                if (item := self._pending_item(account, row, profile, asked)) is not None]

    def _pending_item(self, account, row, profile, asked):
        if row.get('status') != 'pending':
            return None
        refs = row.get('evidence') or []
        sources = [self._message_evidence_text(account, self.workspace.message(account, ref['id'], ref.get('version')) or {})
                   for ref in refs]
        if not row.get('event_id') and (routine_reminder_only(sources) or unsupported_inquiry(sources)):
            return None
        fields = grounded_fields(row.get('fields') or {}, refs, sources)
        if not row.get('event_id') and optional_without_commitment(sources, fields):
            return None
        questions = self._profile_questions(row, sources)
        candidates = []
        for item in row.get('candidates') or ():
            if isinstance(item, dict):
                choice = item.get('fields', item)
                if isinstance(choice, dict):
                    candidates.append(grounded_fields({**choice, 'label': item.get('label') or ''}, refs, sources))
        base = {'title': row.get('title') or '', **(row.get('existing_fields') or {}), **fields}
        dates, corrected = ([], None)
        if row.get('operation') != 'cancel' and not questions and not row.get('profile_key'):
            dates, corrected = pending_date_options(base['title'], base, refs, sources,
                                                    str(row.get('reason') or '') + ' ' + str(row.get('question') or ''))
        if corrected:
            chosen = next((candidate for candidate in candidates if candidate.get('date') == corrected), {})
            fields = {**fields, 'date': corrected}
            if base.get('date') != corrected:
                fields.update(time='', end_time='', location='')
            fields.update({key: value for key, value in chosen.items() if key != 'label'})
            candidates = []
        elif dates:
            provided = {candidate.get('date') for candidate in candidates}
            for day in dates:
                if day not in provided:
                    candidate = {'date': day, 'label': day}
                    if base.get('date') != day:
                        candidate.update(time='', end_time='', location='')
                    candidates.append(candidate)
            candidates.sort(key=lambda candidate: candidate.get('date') or '')
        if (stale_without_future(sources, refs) and not dates or expired(fields, candidates)
                or (expired(fields, candidates, inferred_dates(sources)) and not has_extension(sources))):
            return None
        required = required_eligibility(sources) if not row.get('event_id') else None
        key = required or row.get('profile_key')
        question = ELIGIBILITY_QUESTIONS[required] if required else ('' if corrected else row.get('question'))
        answer = profile.get(key) or (profile.get('role') if key == 'student_status' else None)
        eligibility = profile_boolean(key, answer) if key in ELIGIBILITY_QUESTIONS else None
        if eligibility is False:
            return None
        first_question = not key or key not in asked
        if key:
            asked.add(key)
        if key in ELIGIBILITY_QUESTIONS and eligibility is not True and not any(
                item['key'] == key for item in questions):
            questions.append({'key': key, 'question': ELIGIBILITY_QUESTIONS[key], 'options': ['是', '否']})
        for item in questions:
            identity = item['key']
            item['answer'] = (answer if identity == key else profile.get(identity)) or ''
            item['primary'] = identity not in asked or (identity == key and first_question)
            asked.add(identity)
        ready = True if corrected else row.get('default_ready')
        # An old pending row may have a model question about a date the source already states.
        date_only = bool(question and re.search(r'日期|哪天|几号|哪一日|哪一天|截止日', question)
                         and not re.search(r'参加|资格|姓名|场次|班|地点|几点|时间段|是否|哪[组项]|哪些|[？?].+',
                                           question.rstrip('？?')))
        if (row.get('operation') == 'create' and not key and not questions and not candidates
                and (not question or date_only) and not re.search(r'冲突|互相矛盾|改期|不一致|推迟', row.get('reason') or '')):
            title = base['title']
            direct = [item for ref, item in zip(refs, sources)
                      if item.get('status') not in ('missing', 'deleted', 'recalled')
                      and (ref.get('field') == 'date' or len(title) >= 3 and title in (item.get('text') or ''))
                      and not re.search(r'拟定|可能|暂定|待定|如果|[？?]', item.get('text') or '')]
            days = set(inferred_dates(direct))
            if len(days) == 1 and (not fields.get('date') or fields.get('date') in days):
                day, = days
                try:
                    validate_schedule_fields({**base, **fields, 'date': day})
                except (ValueError, TypeError, KeyError):
                    pass
                else:
                    fields = {**fields, 'date': day}
                    ready, question = True, ''
        if len(candidates) == 1 and not key and not questions and not question:
            proposal = {**fields, **{k: v for k, v in candidates[0].items() if k != 'label'}}
            if proposal.get('date') in inferred_dates(sources):
                try:
                    validate_schedule_fields({**base, **proposal})
                except (ValueError, TypeError, KeyError):
                    pass
                else:
                    fields, ready = proposal, True
        unanswered = [item for item in questions if not item.get('answer')]
        missing = ''
        if unanswered:
            missing = '确认适用的班级或资格后，才会提供对应方案。'
        elif len(candidates) > 1:
            missing = '有多个有依据的方案，请选适合你的一个。'
        elif questions and ready is False:
            missing = '已保存画像，仍需核对该组对应的时间或场次。'
        elif question and (key and not answer or not key and not row.get('answer')):
            missing = '这项安排还有需核对的条件。'
        if missing:
            ready = False
        if ready is not False:
            try:
                validate_schedule_fields({**base, **fields})
            except (ValueError, TypeError, KeyError):
                ready = False
                missing = '还缺少能写入月历的确定日期或场次。'
        if ready is False and not missing:
            missing = ('还缺少能写入月历的确定日期或场次。' if not fields.get('date')
                       else '目前的依据不足以确认这份安排，可查看依据或编辑后加入。')
        return {**row, 'fields': fields, 'candidates': candidates, 'profile_answer': answer,
                       'profile_questions': questions, 'default_ready': ready, 'default_reason': missing,
                       'profile_key': key, 'question': question,
                       'image_review': any(item.get('kind') == 'image' for item in sources)
                                       or '图片' in str(row.get('reason') or ''),
                       'eligibility': eligibility, 'profile_question_primary': first_question}

    def profile(self):
        return self.calendar.profile(self._account)

    def save_profile(self, values):
        self.calendar.save_profile(self._account, values)

    def profile_workspace(self, account=None):
        account = self._account if account is None else account
        return {'values': self.calendar.profile(account), 'facts': self.calendar.memory.fact_sources(account),
                'memories': self.calendar.memory.list(account)}

    def profile_workspace_action(self, account, category, identifier, action, values=None):
        if not account or self._account != account:
            raise ValueError('账号已切换，请在对应账号下操作。')
        memory = self.calendar.memory
        if category == 'fact':
            return memory.use_fact(account, identifier, action)
        if action == 'add':
            return memory.add_preference(account, (values or {}).get('summary'))
        if action == 'preview':
            return memory.timetable_preview(account, identifier)
        if action == 'import':
            return memory.timetable_import(account, identifier)
        return memory.action(account, identifier, action, values)

    def history(self):
        return self.calendar.history(self._account)

    def evidence_for_refs(self, references, *, account=None):
        account = self._account if account is None else account
        found = []
        for ref in references:
            message = self.workspace.message(account, ref['id'], ref.get('version'))
            if message is None:
                found.append({**ref, 'title': '来源不可读', 'text': '', 'context': []})
                continue
            current = self.workspace.message(account, ref['id'])
            message = self._message_evidence_text(account, message)
            found.append({**message, **ref, 'status': (current or message).get('status'),
                          'context': self.workspace.context(account, ref['id'], limit=7)})
        return found

    def evidence(self, event_id):
        return self.evidence_for_refs(self.calendar.get(self._account, event_id)['evidence'])

    def _calendar_account(self, expected_account):
        account = self._account
        if expected_account is not None and expected_account != account:
            raise ValueError('账号已切换，请在原账号修改日程。')
        return account

    def save_event(self, fields, event_id=None, *, expected_account=None):
        return self.calendar.save(self._calendar_account(expected_account), fields, event_id)

    def event_action(self, event_id, action, *, expected_account=None):
        return self.calendar.action(self._calendar_account(expected_account), event_id, action)

    def _analyzer(self, account, provider, *, options=None, record=None):
        client = self._client
        directory = client.source_dir if client and self._account == account else ''
        source = ImageSource(client, directory) if directory else None
        options = options or self.analysis_options()
        ocr = self._local_ocr(account, source)
        return Analyzer(self.workspace, self.calendar, account, provider, source,
                        staged=True, review=options['review'], economy=options['economy'],
                        ocr=ocr, ledger=self.usage, record=record)

    def _local_ocr(self, account, source=None):
        from workspace_ocr import LocalOCR
        return LocalOCR(self.calendar, account, source)

    def resolve_pending(self, pending_id, action, fields=None, *, defer_review=False):
        if action == 'answer':
            return self._answer_pending(pending_id, fields or {}, defer_review)
        if action in ('add', 'accept', 'edit', 'confirm', 'resolve'):
            row = self.calendar.get_pending(self._account, pending_id)
            if action != 'edit':
                visible = self._pending_item(self._account, row, self.calendar.profile(self._account), set())
                confirming_cancel = action == 'confirm' and row.get('operation') == 'cancel'
                if not visible or (visible.get('default_ready') is False and not fields and not confirming_cancel):
                    raise ValueError('默认方案还缺少依据，请先回答相关问题或编辑后加入。')
                if fields and any(not item.get('answer') for item in visible.get('profile_questions') or ()):
                    raise ValueError('请先确认适用班级或资格，也可自行编辑后加入。')
                fields = {**visible['fields'], **(fields or {})}
            else:
                refs = row.get('evidence') or []
                sources = [self.workspace.message(self._account, ref['id'], ref.get('version')) or {} for ref in refs]
                fields = {**grounded_fields(row.get('fields') or {}, refs, sources), **(fields or {})}
        return self.calendar.resolve(self._account, pending_id, action, fields)

    def _answer_pending(self, pending_id, fields, defer_review=False):
        if isinstance(fields.get('answers'), dict):
            account = self._account
            with self._gate:
                cards = self.pending()
                allowed = {item['key']: item for card in cards for item in card.get('profile_questions') or ()
                           if not item.get('answer')}
                answers = {}
                for key, value in fields['answers'].items():
                    question = allowed.get(key)
                    answer = str(value or '').strip()[:1000]
                    if not question or not answer:
                        raise ValueError('该画像问题已回答或当前不可用。')
                    choices = question.get('options') or []
                    if choices:
                        answer = next((choice for choice in choices if choice.casefold() == answer.casefold()), answer)
                    if key.startswith('class:'):
                        code = re.match(r'^([A-Za-z]{1,3}\d{1,5})(?=$|[班\s(（])', answer)
                        if code:
                            answer = code[1].upper()
                    answers[key] = answer
                if not answers:
                    raise ValueError('请输入回复。')
                matching = []
                self.calendar.save_profile(account, answers)
                profile = self.calendar.profile(account)
                for card in cards:
                    questions = card.get('profile_questions') or []
                    if not any(item['key'] in answers for item in questions):
                        continue
                    if any(profile_boolean(item['key'], profile.get(item['key'])) is False
                           for item in questions if item['key'] in ELIGIBILITY_QUESTIONS):
                        self.calendar.resolve(account, card['id'], 'answered')
                    elif all(profile.get(item['key']) for item in questions):
                        matching.append(card['id'])
                ready = self.api_settings()['has_key']
            if defer_review or not ready:
                return {'status': 'profile_saved', 'review_ids': matching if ready else []}
            return self.review_pending_many(matching)
        answer = str(fields.get('answer', '')).strip()[:1000]
        if not answer:
            raise ValueError('请输入回复。')
        account = self._account
        row = self.calendar.get_pending(account, pending_id)
        sources = [self.workspace.message(account, ref['id'], ref.get('version')) or {} for ref in row['evidence']]
        key = row.get('profile_key') or (required_eligibility(sources) if not row.get('event_id') else None)
        if key:
            self.calendar.save_profile(account, {key: answer})
            if key in ELIGIBILITY_QUESTIONS:
                self.calendar.resolve(account, pending_id, 'record_answer', {'answer': answer})
                return {'status': 'profile_saved'}
        self.calendar.resolve(account, pending_id, 'record_answer', {'answer': answer})
        if defer_review:
            return {'status': 'answer_saved', 'review': self.api_settings()['has_key']}
        return self.review_pending(pending_id)

    def review_pending_many(self, pending_ids):
        account = self._account
        results, errors = [], []
        for pending_id in dict.fromkeys(pending_ids):
            if self._closed.is_set() or self._account != account:
                break
            try:
                results.append(self.review_pending(pending_id))
            except (ValueError, RuntimeError, OSError) as exc:
                errors.append(str(exc))
        return {'status': 'reviewed', 'results': results, 'errors': errors}

    def review_pending(self, pending_id, image_review=False):
        account = self._account
        row = self.calendar.get_pending(account, pending_id)
        if row['status'] != 'pending':
            return {'status': row['status']}
        api = self.api_settings()
        if not api['has_key']:
            if row.get('profile_key'):
                return {'status': 'profile_saved'}
            raise ValueError('请先设置 AI 接口，也可直接编辑并确认。')
        run = uuid4().hex
        state = {'phase': 'reviewing', 'title': row.get('title') or '待定事项',
                 'provider': api['provider'], 'model': api['model'], 'batch_started': monotonic(),
                 'request_count': 0}
        with self._analysis_state_lock:
            self._pending_followups[run] = account, state
        try:
            return self._run_pending_review(account, pending_id, row, image_review, api, run, state)
        finally:
            with self._analysis_state_lock:
                self._pending_followups.pop(run, None)

    def _run_pending_review(self, account, pending_id, row, image_review, api, run, state):
        source_rows = [self.workspace.message(account, ref['id'], ref['version']) for ref in row['evidence']]
        if image_review:
            nearby = {item['id']: item for item in source_rows if item}
            for ref in row['evidence'][:6]:
                for item in self.workspace.context(account, ref['id'], limit=4):
                    nearby.setdefault(item['id'], item)
            source_rows = sorted(nearby.values(), key=lambda item: item.get('sent_at') or 0)
        channel = self._usage_channel(api['provider'])
        provider = self._make_provider(api['base_url'], api['model'], provider=api['provider'])
        def record(stage, model, usage, cost):
            self.usage.record(account, run, channel, model, 'followup' if stage == 'analysis' else stage,
                              False, usage, cost)
        options = {**self.analysis_options(), 'economy': False}
        analyzer = self._analyzer(account, provider, options=options, record=record)

        def report(phase, detail=''):
            with self._analysis_state_lock:
                state.update(phase=phase, detail=detail)

        def request(stage, model, started, reply):
            with self._analysis_state_lock:
                state.update(stage=stage, model=model)
                if reply is None:
                    state.update(phase='reviewing', inflight=started)
                    state['request_count'] += 1
                else:
                    state.update(phase='received' if reply[0] else 'request_failed', inflight=None)

        analyzer.status = report
        analyzer.activity = request
        profile = self.calendar.profile(account)
        questions = self._profile_questions(row, [self._message_evidence_text(account, item)
                                                  for item in source_rows if item])
        note = json.dumps({'question': row.get('question'), 'answer': row.get('answer'),
                           'profile_answers': {item['key']: profile[item['key']] for item in questions
                                               if item['key'] in profile},
                           'candidate': row['fields'], 'event_id': row['event_id'],
                           'image_review': image_review}, ensure_ascii=False)
        def active():
            return (not self._closed.is_set() and self._account == account
                    and self.calendar.get_pending(account, pending_id)['status'] == 'pending')
        try:
            result = analyzer.run(split_messages(row for row in source_rows if row), 'answer:' + pending_id,
                                  context_note=note, active=active)
        except RuntimeError:
            if not active():
                return {'status': 'closed'}
            raise
        outcomes = {op['status'] for op in result['operations'] if op['id'] and op['id'] != pending_id}
        scheduled = bool(outcomes & {'active', 'completed', 'cancelled'})
        if scheduled or 'pending' in outcomes:
            self.calendar.resolve(account, pending_id, 'answered')
        return {**result, 'scheduled': scheduled}

    def undo(self, change_id, *, expected_account=None):
        return self.calendar.undo(self._calendar_account(expected_account), change_id)

    def _api_channel(self):
        legacy = self.preferences.get('api_base_url', _DEFAULT_URL)
        provider = self.preferences.get('api_provider',
                                        'deepseek' if legacy.rstrip('/') == _DEFAULT_URL else 'custom')
        if provider in ('ofm', 'trae', 'qodercn', 'workbuddy'):
            return 'ofm_standalone'
        return provider if provider in ('deepseek', 'custom', 'ofm_standalone') else 'deepseek'

    def _classic_api(self, channel):
        legacy_url = self.preferences.get('api_base_url', _DEFAULT_URL)
        legacy_channel = 'deepseek' if legacy_url.rstrip('/') == _DEFAULT_URL else 'custom'
        base_url = _DEFAULT_URL if channel == 'deepseek' else self.preferences.get(
            'api_custom_url', legacy_url if legacy_channel == 'custom' else '')
        model = self.preferences.get(f'api_{channel}_model',
                                     self.preferences.get('api_model', _DEFAULT_MODEL)
                                     if channel == legacy_channel else _DEFAULT_MODEL if channel == 'deepseek' else '')
        key = self.preferences.secret(f'api_{channel}_key')
        if not key and channel == legacy_channel and base_url.rstrip('/') == legacy_url.rstrip('/'):
            key = self.preferences.secret('api_key')
        return base_url, model, key

    def api_settings(self):
        channel = self._api_channel()
        if channel == 'ofm_standalone':
            base_url = ''
            previous = self.preferences.get('api_provider', '')
            model = self.preferences.get('api_ofm_standalone_model', '') if previous == channel else ''
            platform, _, name = model.partition('/') if isinstance(model, str) else ('', '', '')
            ready = platform in OFM_CHANNELS and bool(name)
            if not ready:
                model = ''
        else:
            base_url, model, key = self._classic_api(channel)
            ready = bool(key)
        classic = {}
        for provider in ('deepseek', 'custom'):
            url, configured_model, configured_key = self._classic_api(provider)
            classic[provider] = {'base_url': url, 'model': configured_model, 'has_key': bool(configured_key)}
        return {'provider': channel, 'base_url': base_url, 'model': model, 'has_key': ready,
                'ofm_platform': self.preferences.get('ofm_platform', ''), 'configured': classic}

    def remember_ofm_platform(self, platform):
        if platform in OFM_CHANNELS and self.preferences.get('ofm_platform') != platform:
            self.preferences.update(ofm_platform=platform)

    def backup_routes(self):
        return self.preferences.get('api_backup_routes', []) or []

    def analysis_routes(self):
        primary = self.api_settings()
        if not primary['has_key']:
            return []
        routes = [primary]
        seen = {(route['provider'], route['model']) for route in routes}
        for item in self.backup_routes():
            provider, model = item['provider'], item['model']
            if (provider, model) in seen:
                continue
            url = ''
            if provider != 'ofm_standalone':
                url, _, key = self._classic_api(provider)
                if not key or not url:
                    continue
            routes.append({'provider': provider, 'model': model, 'base_url': url})
            seen.add((provider, model))
        return routes

    def _assistant_route_proof(self, provider, base_url, model, key=None):
        if provider == 'ofm_standalone':
            platform = model.partition('/')[0].strip()
            key = self.preferences.get(f'assistant_ofm_revision:{platform}', '')
            base_url = ''
        else:
            base_url = (_DEFAULT_URL if provider == 'deepseek' else base_url).rstrip('/')
            if key is None:
                key = self._saved_key_for_url(provider, base_url)
        return sha256(json.dumps([provider, base_url, model.strip(), key]).encode()).hexdigest()

    def assistant_ready(self):
        proofs = self._assistant_tested_routes()
        return any(self._assistant_route_proof(route['provider'], route['base_url'], route['model']) in proofs
                   for route in self.analysis_routes())

    def _assistant_tested_routes(self):
        routes = self.preferences.get('assistant_tested_routes', [])
        return routes if isinstance(routes, list) else []

    def _mark_assistant_route(self, proof, verified):
        with self._assistant_verification_lock:
            previous = self._assistant_tested_routes()
            if verified and proof not in previous:
                self.preferences.update(assistant_tested_routes=[*previous[-15:], proof])
            elif not verified and proof in previous:
                self.preferences.update(assistant_tested_routes=[entry for entry in previous if entry != proof])

    def invalidate_assistant_platform(self, platform):
        if platform in OFM_CHANNELS:
            self.preferences.update(**{f'assistant_ofm_revision:{platform}': uuid4().hex})

    def verify_assistant_connection(self):
        if self.assistant_ready():
            return True
        for route in self.analysis_routes()[:2]:
            try:
                self.test_api(route['base_url'], route['model'], provider=route['provider'])
            except (RuntimeError, ValueError, OSError):
                continue
            if self.assistant_ready():
                return True
        return False

    def save_backup_routes(self, routes):
        configured = {(item['provider'], item['model']) for item in self.backup_routes()}
        keys = [(item['provider'], item['model']) for item in routes]
        if len(set(keys)) != len(keys) or any(key not in configured for key in keys):
            raise ValueError('备用路由已变更，请重新打开设置。')
        self.preferences.update(api_backup_routes=routes)

    def add_backup_api(self, base_url, model, key='', *, provider):
        model, key, base_url = model.strip(), key.strip(), base_url.rstrip('/')
        primary = self.api_settings()
        if not primary['has_key']:
            raise ValueError('请先设定首选分析服务。')
        if primary['has_key'] and (provider, model) == (primary['provider'], primary['model']):
            raise ValueError('这个模型已经是首选服务。')
        routes = self.backup_routes()
        candidate = {'provider': provider, 'model': model}
        if candidate in routes:
            raise ValueError('此模型已经在备用路由中。')
        if len(routes) >= 12:
            raise ValueError('最多可配置 12 个备用模型。')
        fields = {}
        client = self._make_provider(base_url, model, key, provider=provider)
        if provider == 'ofm_standalone':
            client.check_catalog()
        else:
            saved_url, _, saved_key = self._classic_api(provider)
            if provider == 'custom':
                if saved_key and saved_url.rstrip('/') != base_url:
                    raise ValueError('自定义兼容模型共用已保存的接口地址。')
                fields['api_custom_url'] = base_url
            if key:
                fields[f'api_{provider}_key'] = self.preferences.encode_secret(key)
        self.preferences.update(api_backup_routes=[*routes, candidate], **fields)

    def _make_provider(self, base_url, model, key='', *, provider=None):
        provider = provider or ('deepseek' if base_url.rstrip('/') == _DEFAULT_URL else 'custom')
        if provider == 'ofm_standalone':
            return self.ofm_standalone.provider(model.strip())
        if provider not in ('deepseek', 'custom'):
            raise ValueError('请选择可用的 AI 服务。')
        url = _DEFAULT_URL if provider == 'deepseek' else base_url.rstrip('/')
        return self._provider_factory(url, model.strip(), key.strip() or self._saved_key_for_url(provider, url))

    def _saved_key_for_url(self, provider, url):
        old_url, _, saved_key = self._classic_api(provider)
        return saved_key.strip() if old_url.rstrip('/') == url.rstrip('/') else ''

    def save_api(self, base_url, model, key='', *, provider=None):
        provider = provider or ('deepseek' if base_url.rstrip('/') == _DEFAULT_URL else 'custom')
        client = self._make_provider(base_url, model, key, provider=provider)
        fields = {'api_provider': provider}
        if provider == 'ofm_standalone':
            client.check_catalog()
            fields['api_ofm_standalone_model'] = model.strip()
            fields['ofm_platform'] = model.partition('/')[0].strip()
        else:
            fields[f'api_{provider}_model'] = model.strip()
            if provider == 'custom':
                fields['api_custom_url'] = base_url.rstrip('/')
            if key:
                fields[f'api_{provider}_key'] = self.preferences.encode_secret(key.strip())
        fields['api_backup_routes'] = [item for item in self.backup_routes()
                                      if (item['provider'], item['model']) != (provider, model.strip())]
        self.preferences.update(**fields)
        return self.api_settings()

    def test_api(self, base_url, model, key='', *, provider=None):
        provider = provider or ('deepseek' if base_url.rstrip('/') == _DEFAULT_URL else 'custom')
        key = key.strip()
        if not key and provider in ('deepseek', 'custom'):
            key = self._saved_key_for_url(provider, _DEFAULT_URL if provider == 'deepseek' else base_url)
        proof = self._assistant_route_proof(provider, base_url, model, key)
        client = self._make_provider(base_url, model, key, provider=provider)
        channel = self._usage_channel(provider, key.strip())
        def record(usage):
            self.usage.record(self._account, uuid4().hex, channel, client.model, 'test', False,
                              usage, _cost(client, usage_totals([usage]), client.model) if usage else None)
        try:
            result = client.test()
        except ProviderReplyError as exc:
            record(exc.usage)
            raise
        except ProviderUnavailable as exc:
            if exc.code in (401, 403, 404):
                self._mark_assistant_route(proof, False)
            raise
        if result.get('usage') is not None:
            record(result['usage'])
        if result.get('ok') is True:
            self._mark_assistant_route(proof, True)
        return result
