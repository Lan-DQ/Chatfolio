"""WCDB 服务客户端 - 自动检测路径"""
import subprocess, json, os, socket, time, http.client, shutil, sys
from pathlib import Path

# ⚠️ 起**控制台程序**（taskkill 这类）必须带这个标志，否则每次调用都闪一个黑框。
# 用户实测反馈"关闭后跳出来一堆黑框（可能是 cmd）"—— 退出时这里会 taskkill 两次
# （一次按树杀、一次补刀），每次一个黑框。`capture_output=True` 只管管道，
# **不阻止控制台窗口出现**。
_NO_WINDOW = {'creationflags': 0x08000000} if os.name == 'nt' else {}

def _script_dir():
    if getattr(sys, 'frozen', False):
        return os.path.join(os.path.dirname(sys.executable), 'scripts')
    return os.path.dirname(os.path.abspath(__file__))


def find_session_db(directory):
    if not directory or not os.path.isdir(directory):
        return ''
    root = Path(directory)
    for rel in ('db_storage/session/session.db', 'session/session.db', 'session.db'):
        candidate = root / rel
        if candidate.is_file():
            return str(candidate)
    for current, subdirs, files in os.walk(root):
        if 'session.db' in files:
            return os.path.join(current, 'session.db')
        if len(Path(current).relative_to(root).parts) >= 4:
            subdirs.clear()
    return ''


class WCDBClient:
    def __init__(self):
        self.proc = None
        self.port = None
        self.source_dir = ''
        self._reader = None

    def _find_runtime(self, base):
        candidates = [
            os.path.join(base, 'runtime', 'node.exe'),
            os.path.join(base, 'electron', 'electron.exe'),
            os.path.join(base, 'APP', 'WeChatExport', 'runtime', 'node.exe'),
            os.path.join(base, 'APP', 'WeChatExport', 'electron', 'electron.exe'),
        ]
        for c in candidates:
            if os.path.exists(c): return c
        return shutil.which('node') or shutil.which('node.exe') or ''

    def start(self, key, data_dir='', timeout=45, account_dir=''):
        """启动内核服务；指定账号时传入已核实的 session.db。"""
        base = os.path.dirname(_script_dir())
        server = os.path.join(_script_dir(), 'wcdb_server.js')
        search_root = account_dir or data_dir
        database = find_session_db(account_dir)
        if account_dir and not database:
            raise RuntimeError('所选微信账号目录下没有找到 session.db')
        if database:
            source_packages = os.path.join(base, 'runtime', 'python')
            if os.path.isdir(source_packages) and source_packages not in sys.path:
                sys.path.append(source_packages)
            try:
                from scripts.wx_db_reader import WeChatDatabase
            except ImportError:
                pass
            else:
                try:
                    self._reader = WeChatDatabase(database, key)
                except Exception as exc:
                    raise RuntimeError('已找到数据库，但无法读取，请确认密钥与账号匹配') from exc
                self.source_dir = os.path.abspath(search_root)
                return True

        runtime = self._find_runtime(base)
        if not runtime:
            raise RuntimeError('Electron/Node.js 运行时未找到')
        if not os.path.isfile(server):
            raise RuntimeError('缺少 scripts/wcdb_server.js，请完整解压程序')

        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        self.port = s.getsockname()[1]
        s.close()

        args = [runtime, server, key, str(self.port)]
        if database:
            args.append(database)
        elif search_root:
            args.append(search_root)

        self.proc = subprocess.Popen(
            args, cwd=_script_dir(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **_NO_WINDOW
        )

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                out = (self.proc.stdout.read1(1000).decode('utf-8', errors='replace').strip()
                       if self.proc.stdout else '')
                self.stop()
                raise RuntimeError(self._startup_error(out))
            c = http.client.HTTPConnection('127.0.0.1', self.port,
                                           timeout=min(1, max(0.1, deadline - time.monotonic())))
            try:
                c.request('GET', '/ping')
                r = c.getresponse()
                if r.read().decode() == 'pong':
                    self.source_dir = os.path.abspath(search_root) if search_root else ''
                    return True
            except (OSError, http.client.HTTPException):
                pass
            finally:
                c.close()
            time.sleep(0.1)
        self.stop()
        raise RuntimeError('数据库组件启动超时，请重试')

    @staticmethod
    def _startup_error(output):
        if 'DB_NOT_FOUND' in output:
            return '所选目录下没有找到 session.db'
        if 'OPEN_FAIL' in output:
            return '已找到数据库，但无法打开，请确认密钥与账号匹配'
        if 'INIT_FAIL' in output:
            return '原生数据库组件初始化失败（' + output.splitlines()[-1][:75] + '）'
        if 'DLL_LOAD_FAIL' in output:
            return '数据库组件加载失败，请确认完整解压并检查运行库'
        if 'BAD_KEY' in output:
            return '密钥无效，请输入 64 位十六进制密钥'
        return '数据库服务异常退出'

    def _get(self, path):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=120)
        c.request('GET', '/' + path)
        r = c.getresponse()
        d = r.read().decode('utf-8')
        c.close()
        return d

    def get_sessions(self):
        if self._reader is not None:
            return self._reader.get_sessions()
        sessions = json.loads(self._get('sessions'))
        if not isinstance(sessions, list):
            raise ValueError('数据库已打开，但读取会话列表失败')
        return sessions
    def get_messages(self, wxid, limit=500, offset=0):
        if self._reader is not None:
            return self._reader.get_messages(wxid, limit, offset)
        rows = json.loads(self._get(f'messages/{wxid}/{limit}/{offset}'))
        if not isinstance(rows, list):
            detail = rows.get('error') if isinstance(rows, dict) else None
            raise ValueError(detail or 'WCDB 返回了无效的消息列表')
        return rows
    def get_count(self, wxid):
        if self._reader is not None:
            return self._reader.get_count(wxid)
        return int(self._get(f'count/{wxid}'))

    def get_message_range(self, wxid, start, end):
        if self._reader is not None:
            yield from self._reader.get_message_range(wxid, start, end)
            return
        offset = 0
        while True:
            page = self.get_messages(wxid, 500, offset)
            rows = [m for m in page if start <= int(m.get('create_time') or 0) < end]
            if rows:
                yield rows
            if len(page) < 500 or int(page[-1].get('create_time') or 0) < start:
                return
            offset += len(page)

    @property
    def message_range_complete(self):
        return self._reader is not None

    def count_message_range(self, wxid, start, end):
        if self._reader is not None:
            return self._reader.count_message_range(wxid, start, end)
        return sum(len(page) for page in self.get_message_range(wxid, start, end))

    def get_recent_messages(self, wxid, limit, before=None):
        if self._reader is not None:
            return self._reader.get_recent_messages(wxid, limit, before)
        if before is None:
            return self.get_messages(wxid, limit)
        end = before[0] if isinstance(before, (tuple, list)) else before
        return next(self.get_message_range(wxid, 0, int(end)), [])[:limit]
    def get_display_names(self, wxids):
        if self._reader is not None:
            return self._reader.get_display_names(wxids)
        import http.client as hc
        c = hc.HTTPConnection('127.0.0.1', self.port, timeout=30)
        c.request('POST', '/displaynames', json.dumps(wxids), {'Content-Type': 'application/json'})
        r = c.getresponse()
        d = r.read().decode('utf-8')
        c.close()
        return json.loads(d)

    def get_contacts(self, wxids):
        if self._reader is not None:
            return self._reader.get_contacts(wxids)
        return {wxid: {'title': name} for wxid, name in self.get_display_names(wxids).items()}

    def get_avatar(self, wxid):
        return self._reader.get_avatar(wxid) if self._reader is not None else b''

    # v1.2: 媒体 API
    def scan_media(self, session_id, media_type=1, begin=0, end=4102444800, limit=200, offset=0):
        if self._reader is not None:
            return {'messages': [], 'has_more': False}
        return json.loads(self._get(f'scan_media/{session_id}/{media_type}/{begin}/{end}/{limit}/{offset}'))

    def resolve_image(self, md5):
        if self._reader is not None:
            return {}
        return json.loads(self._get(f'resolve_image/{md5}'))

    def resolve_image_batch(self, requests):
        if self._reader is not None:
            return []
        import http.client as hc
        c = hc.HTTPConnection('127.0.0.1', self.port, timeout=60)
        c.request('POST', '/resolve_image_batch', json.dumps(requests), {'Content-Type': 'application/json'})
        r = c.getresponse(); d = r.read().decode('utf-8'); c.close()
        return json.loads(d)

    def stop(self):
        """关闭 WCDB 服务。

        [WeChatExportPlus 改动] 原实现只 terminate 直接子进程。当 runtime 是
        electron.exe 时，它会再派生子进程，terminate 父进程后子进程会变成孤儿，
        持续占用发布包目录（表现为「文件夹被占用、无法删除/重命名/压缩」）。

        ⚠️ 2026-09-15 修：原先这里**顺序错了** —— 先 terminate 再 taskkill /T。
        主进程一死，进程树就断了，`taskkill /T` 只能看到一个已经不存在的父进程，
        子进程照样活下来（用户报的"退出后 node/electron 还在"就是这个）。
        正确顺序是**趁主进程还活着时按树杀**。
        """
        self._reader = None
        if not self.proc:
            return
        pid = self.proc.pid
        alive = self.proc.poll() is None
        # ★ 第一步必须是"趁活着按树杀"：这一步才能连 electron 派生的子进程一起收掉
        if os.name == 'nt' and alive:
            try:
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)],
                               capture_output=True, timeout=10, **_NO_WINDOW)
            except Exception:
                pass
        # 第二步：兜底，确保主进程自己也没了
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    self.proc.kill()
        except Exception:
            pass
        # 第三步：再补一次树杀（万一第一步漏了、或进程在两步之间又派生了子进程）
        if os.name == 'nt':
            try:
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)],
                               capture_output=True, timeout=10, **_NO_WINDOW)
            except Exception:
                pass
        # 第四步：确认没有残留，有就记下来（用户报过"退出后 node 还在"）
        try:
            self._verify_no_residue(pid)
        except Exception:
            pass
        self.proc = None

    @staticmethod
    def _verify_no_residue(pid):
        """确认该 pid 及其子进程都没了；有残留就打日志（不抛异常）。"""
        import subprocess as _sp
        try:
            r = _sp.run(['tasklist', '/FI', 'PID eq %d' % pid],
                        capture_output=True, timeout=10)
            txt = (r.stdout or b'').decode('utf-8', errors='replace')
            if str(pid) in txt:
                print('[wcdb] 警告：关闭后仍能看到 PID %d 残留' % pid)
        except Exception:
            pass

