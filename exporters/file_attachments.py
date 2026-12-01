"""定位微信已落盘的普通文件，并为导出生成可追溯的路径。"""
from hashlib import file_digest, sha256
import os
from pathlib import Path, PureWindowsPath
import re
import shutil

from export_paths import display_path, filesystem_path


class FileAttachments:
    def __init__(self, source_dir, copy):
        self.copy = copy
        self.account = Path(filesystem_path(source_dir)).resolve() if source_dir else None
        self.roots = self._roots(self.account)
        if self.account and self.account.is_dir() and not self.roots:
            accounts = [p for p in self.account.iterdir() if p.is_dir() and
                        ((p / 'db_storage').is_dir() or (p / 'FileStorage').is_dir())]
            if len(accounts) == 1:
                self.account = accounts[0]
                self.roots = self._roots(self.account)
        self.folders = {}
        self.hashes = {}

    @staticmethod
    def _roots(account):
        if account is None:
            return []
        return [p.resolve() for p in (account / 'msg' / 'file',
                                      account / 'FileStorage' / 'File') if p.is_dir()]

    def _files(self, folder):
        if folder not in self.folders:
            self.folders[folder] = tuple(p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else ()
        return self.folders[folder]

    def _digest(self, path, algorithm):
        stat = path.stat()
        key = (path, algorithm, stat.st_size, stat.st_mtime_ns)
        if key not in self.hashes:
            with path.open('rb') as stream:
                self.hashes[key] = file_digest(stream, algorithm).hexdigest()
        return self.hashes[key]

    def _find(self, row, name, extra):
        path = extra.get('local_path')
        if path and self.account:
            candidate = Path(path)
            if not candidate.is_absolute():
                candidate = self.account / candidate
            candidate = Path(filesystem_path(candidate)).resolve()
            if any(candidate.is_relative_to(root) for root in self.roots) and candidate.is_file():
                return candidate, 'available'

        if not name or name != PureWindowsPath(name).name or name in {'.', '..', '未知文件'}:
            return None, 'missing'
        month = row.get('time_str', '')[:7]
        if not re.fullmatch(r'\d{4}-\d{2}', month):
            month = ''
        stem, suffix = os.path.splitext(name)
        pattern = re.compile(re.escape(stem) + r'(?:\s*\(\d+\))?' +
                             re.escape(suffix), re.IGNORECASE)
        size = extra.get('size_bytes')
        matches = set()
        for root in self.roots:
            for folder in ((root / month, root) if month else (root,)):
                for p in self._files(folder):
                    if pattern.fullmatch(p.name):
                        candidate = p.resolve()
                        if (candidate.is_relative_to(root.resolve()) and candidate.is_file()
                                and (not size or candidate.stat().st_size == size)):
                            matches.add(candidate)
        digest = extra.get('file_md5', '').lower()
        if re.fullmatch(r'[a-f0-9]{32}', digest):
            matches = {path for path in matches if self._digest(path, 'md5') == digest}
        if not matches:
            return None, 'missing'

        ordered = sorted(matches, key=lambda path: (path.name.casefold() != name.casefold(), path))
        source = ordered[0]
        if len(ordered) > 1:
            content = self._digest(source, 'sha256')
            if any(self._digest(path, 'sha256') != content for path in ordered[1:]):
                return None, 'ambiguous'
        return source, 'available'

    def update(self, row, stage, archive, folder_name):
        """更新附件元数据。复制写到暂存目录，随会话一起提交。"""
        if row.get('kind') != 'file':
            return False
        extra = row.get('extra') or {}
        name = extra.get('filename', '')
        previous = row.get('attachment') or {}
        mode = 'copy' if self.copy else 'reference'
        if (self.copy and previous.get('mode') == mode and previous.get('path')
                and (archive / previous['path']).is_file()):
            return False
        info = {'name': name, 'mode': mode}
        if previous.get('source_path'):
            info['source_path'] = previous['source_path']
        if extra.get('size_bytes'):
            info['size_bytes'] = extra['size_bytes']
        try:
            source, status = self._find(row, name, extra)
            info['status'] = status
            if source:
                info['source_path'] = display_path(source)
                if self.copy:
                    stat = source.stat()
                    identity = f'{display_path(source)}\0{stat.st_size}\0{stat.st_mtime_ns}'
                    file_id = sha256(identity.encode('utf-8')).hexdigest()[:16]
                    path = Path(folder_name) / file_id / source.name
                    target = stage / path
                    if not (archive / path).is_file() and not target.is_file():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            shutil.copy2(source, target)
                        except OSError:
                            target.unlink(missing_ok=True)
                            raise
                    info['path'] = path.as_posix()
        except OSError:
            info['status'] = 'error'
        row['attachment'] = info
        return info != previous


def attachment_text(info):
    if not info:
        return ''
    lines = []
    if info.get('path'):
        lines.append('附件路径：' + info['path'])
    if info.get('source_path'):
        lines.append('微信原始路径：' + info['source_path'])
    status = {'missing': '微信本地未找到',
              'ambiguous': '微信本地有多个同名候选，无法确认',
              'error': '读取或复制失败'}
    if info.get('status') in status:
        lines.append('附件状态：' + status[info['status']])
    return '\n'.join(lines)
