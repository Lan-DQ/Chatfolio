"""Read-only discovery of local WeChat account directories."""
import os
import re


def _documents_dirs():
    """可能的「文档」目录。

    不能只会拼 `%USERPROFILE%\\Documents` —— 很多人把「文档」重定向到了 OneDrive
    （`%USERPROFILE%\\OneDrive\\Documents` 或 `OneDrive - 公司名\\Documents`），
    这时老写法那个路径根本不存在。
    """
    home = os.environ.get('USERPROFILE', 'C:')
    out = [os.path.join(home, 'Documents')]
    try:
        import glob as _glob
        out += _glob.glob(os.path.join(home, 'OneDrive*', 'Documents'))
    except Exception:
        pass
    return out


def _wechat_configured_dirs():
    """微信**自己记录**的数据存储位置（用户改过位置时，只有这里是对的）。

    - 微信 3.x：注册表 `HKCU\\Software\\Tencent\\WeChat\\FileSavePath`
    - 微信 4.x：`%APPDATA%\\Tencent\\xwechat\\config\\*.ini`
      （实测内容就是 `MyDocument:`，和 3.x 同一套约定；改过位置就是自定义路径）

    `MyDocument:` / `MyDocuments:` 都表示"文档"目录。
    读注册表/文件失败一律忽略，绝不影响主流程。
    """
    raw = []
    try:
        import winreg
        for sub in (r'Software\Tencent\WeChat', r'Software\Tencent\Weixin',
                    r'Software\Tencent\WeChat4'):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                    for name in ('FileSavePath', 'DataSavePath', 'SavePath'):
                        try:
                            v, _t = winreg.QueryValueEx(k, name)
                            if isinstance(v, str) and v.strip():
                                raw.append(v.strip())
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass
    try:
        cfg = os.path.join(os.environ.get('APPDATA', ''), 'Tencent', 'xwechat', 'config')
        if os.path.isdir(cfg):
            for fn in os.listdir(cfg):
                if not fn.lower().endswith('.ini'):
                    continue
                try:
                    with open(os.path.join(cfg, fn), encoding='utf-8',
                              errors='ignore') as f:
                        v = f.read().strip()
                except OSError:
                    continue
                if v:
                    raw.append(v)
    except Exception:
        pass

    out = []
    for v in raw:
        v = str(v).strip().strip('"').strip()
        if not v:
            continue
        low = v.lower().rstrip('\\/')
        if low in ('mydocument:', 'mydocument', 'mydocuments:', 'mydocuments'):
            out.extend(_documents_dirs())
        elif re.match(r'^[a-zA-Z]:', v) or v.startswith('\\\\'):
            out.append(os.path.expandvars(v))
    return out


def _is_wechat_data_dir(d):
    """判定标准：里面有 `wxid_xxx` 子文件夹（老规矩，避免误选到别的目录）。"""
    try:
        for e in os.listdir(d):
            if e.startswith('wxid_') and os.path.isdir(os.path.join(d, e)):
                return True
    except OSError:
        pass
    return False


def find_account_dirs(data_dir):
    """列出数据目录下的**账号目录**（`wxid_xxx`，且里面确实有 session.db）。

    ⚠️ 为什么需要它（对应 GitHub issue #2）：`wcdb_server.js` 找 session.db 是
    "**递归找到第一个就用**"，不校验密钥属于哪个账号。用户在这台电脑上登录过
    多个微信、旧账号的记录还在时，就会拿**别的账号的库**去开 → 开不了 → 连接超时。
    （图片解密那条路已经修成"按路径 wxid 精确匹配"，但**数据库这条没修**。）
    修法：把"具体账号目录"交给用户选（我无法判断密钥属于哪个账号，猜不如让他选），
    选中后直接把那个目录交给服务端，`find()` 就只会在它里面找。
    """
    from scripts.wcdb_server import find_session_db

    out = []
    if not data_dir or not os.path.isdir(data_dir):
        return out
    try:
        for e in sorted(os.listdir(data_dir)):
            p = os.path.join(data_dir, e)
            if not (e.startswith('wxid_') and os.path.isdir(p)):
                continue
            out.append((e, p, bool(find_session_db(p))))
    except OSError:
        pass
    return out


def _resolve_wechat_data(root):
    """在 root 或它的下一层找微信数据目录；找不到返回 ''。"""
    if root and os.path.isdir(root):
        if _is_wechat_data_dir(root):
            return root
        for sub in ('xwechat_files', 'WeChat Files'):
            p = os.path.join(root, sub)
            if os.path.isdir(p) and _is_wechat_data_dir(p):
                return p
    return ''


def _resolve_data_selection(path):
    """接受数据总目录、它的父目录，或账户及其数据库子目录。"""
    original = os.path.abspath(path)
    directory = original
    for _ in range(5):
        if os.path.basename(directory).lower().startswith('wxid_'):
            from scripts.wcdb_server import find_session_db
            if find_session_db(directory):
                return os.path.dirname(directory), directory
            break
        directory = os.path.dirname(directory)
    return _resolve_wechat_data(original), ''


def find_xwechat_dirs(extra_roots=()):
    """找微信数据目录（返回"含 wxid_xxx 子文件夹"的那一层），找不到返回 ''。

    查找顺序（越靠前越可信）：
      1. **微信自己记录的位置**（注册表 / `%APPDATA%\\Tencent\\xwechat\\config\\*.ini`）
         —— 用户把数据挪到自定义目录时，只有这里能对上；
      2. 「文档」目录（含 OneDrive 重定向那几种）；
      3. 各盘符根目录**及其下一层**（覆盖 `D:\\我的资料\\xwechat_files` 这类）。

    以前只查几个固定位置、且只认 C~H 盘的根目录，所以用户一改存储位置就得手动点
    「浏览」——issue #1 就是这个原因。
    """
    fallback = ''
    checked = set()

    def with_database(candidate):
        nonlocal fallback
        if not candidate:
            return False
        key = os.path.normcase(os.path.abspath(candidate))
        if key in checked:
            return False
        checked.add(key)
        fallback = fallback or candidate
        return any(has for _, _, has in find_account_dirs(candidate))

    for r in list(extra_roots) + _wechat_configured_dirs():
        hit = _resolve_wechat_data(r)
        if with_database(hit):
            return hit

    for d in _documents_dirs():
        for sub in ('xwechat_files', 'WeChat Files'):
            p = os.path.join(d, sub)
            if _is_wechat_data_dir(p) and with_database(p):
                return p

    # 各盘符：根目录 + 下一层（下一层能覆盖"我自己建了个文件夹放微信数据"）
    skip = {'windows', 'program files', 'program files (x86)', 'programdata',
            '$recycle.bin', 'system volume information', 'recovery',
            'perflogs', 'users', 'appdata'}
    for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        drive = f'{letter}:\\'
        if not os.path.isdir(drive):
            continue
        for name in ('xwechat_files', 'WeChat Files',
                     r'wxxinxi\xwechat_files', r'储存信息\xwechat_files'):
            p = os.path.join(drive, name)
            if _is_wechat_data_dir(p) and with_database(p):
                return p
        try:
            entries = list(os.scandir(drive))
        except OSError:
            continue
        for ent in entries:
            try:
                if not ent.is_dir() or ent.name.lower() in skip:
                    continue
            except OSError:
                continue
            for name in ('xwechat_files', 'WeChat Files'):
                p = os.path.join(ent.path, name)
                if _is_wechat_data_dir(p) and with_database(p):
                    return p
    return fallback


