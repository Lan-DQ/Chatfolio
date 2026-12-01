"""Small standalone Windows updater for GitHub-distributed Chatfolio."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
import hashlib
from http.client import HTTPException
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, getproxies
from uuid import uuid4
import webbrowser
from zipfile import BadZipFile, ZipFile

from workspace_updates import (LATEST_RELEASE_API, MIRROR_RELEASE_API, RELEASES_URL, REPOSITORY, UPDATE_MIRROR_BASE,
                               release_tag_from_redirect, version_number)


RELEASE_HOSTS = {'github.com', 'api.github.com', 'release-assets.githubusercontent.com',
                 'objects.githubusercontent.com', 'github-releases.githubusercontent.com'}
PROGRAM_ENTRIES = {'Chatfolio.exe', '_internal', 'dll', 'exporters', 'resources', 'runtime', 'scripts'}
MAX_PACKAGE = 600 * 1024 * 1024
MAX_EXPANDED = 2 * 1024 * 1024 * 1024


class ReleaseRedirect(HTTPRedirectHandler):
    def __init__(self, follow=True):
        self.follow = follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != 'https' or target.netloc not in RELEASE_HOSTS:
            raise ValueError('GitHub 返回了未知的下载地址。')
        if self.follow:
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def get(url, *, direct=False, binary=False, web=False, byte_range=None, timeout=28, follow=True):
    handlers = [ReleaseRedirect(follow)]
    if direct:
        handlers.insert(0, ProxyHandler({}))
    headers = {'User-Agent': 'Chatfolio-Windows-Updater', 'Cache-Control': 'no-cache',
               'Accept': 'application/octet-stream' if binary else 'text/html' if web else 'application/vnd.github+json'}
    if byte_range:
        headers['Range'] = byte_range
    return build_opener(*handlers).open(Request(url, headers=headers), timeout=timeout)


def release_get(url, **kwargs):
    try:
        return get(url, **kwargs)
    except URLError as exc:
        proxy = getproxies().get('https', '')
        local = urlsplit(proxy if '://' in proxy else '//' + proxy).hostname
        if local not in ('127.0.0.1', '::1', 'localhost') or not isinstance(exc.reason, ConnectionRefusedError):
            raise
        return get(url, direct=True, **kwargs)


def asset_url(url, expected_size=None):
    with release_get(url, binary=True, byte_range='bytes=0-0') as response:
        interval = re.fullmatch(r'bytes 0-0/([0-9]+)', response.headers.get('Content-Range', ''))
        size = int(interval[1]) if interval and response.status == 206 else 0
        if not 0 < size <= MAX_PACKAGE or (expected_size is not None and size != expected_size):
            raise ValueError('GitHub 返回的更新文件大小与发布信息不符。')
        address = urlsplit(response.geturl())
        if address.scheme != 'https' or address.hostname not in RELEASE_HOSTS - {'api.github.com', 'github.com'}:
            raise ValueError('GitHub 未返回可用的文件下载地址。')
        return response.geturl(), size


def resolve_asset_download(url):
    """Resolve the CDN redirect without waiting for the first bytes there."""
    try:
        with release_get(url, binary=True, byte_range='bytes=0-0', timeout=12, follow=False) as response:
            return response.geturl()
    except HTTPError as exc:
        with exc:
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            target = exc.headers.get('Location', '')
        address = urlsplit(target)
        if address.scheme != 'https' or address.netloc not in RELEASE_HOSTS - {'github.com', 'api.github.com'}:
            raise ValueError('GitHub 未返回可用的文件下载地址。') from exc
        return target


def public_asset(tag, name):
    url = f'{RELEASES_URL}/download/{tag}/{name}'
    path = urlsplit(url).path.encode()
    with release_get(f'{RELEASES_URL}/expanded_assets/{tag}', web=True, timeout=10) as response:
        body = response.read(1 << 20)
    for row in re.findall(rb'<li\b[^>]*>.*?</li>', body, flags=re.S):
        if b'href="' + path + b'"' not in row:
            continue
        hashes = set(re.findall(rb'sha256:([a-f0-9]{64})', row))
        if len(hashes) == 1:
            address, size = asset_url(url)
            return tag, address, size, hashes.pop().decode('ascii')
        break
    raise ValueError('GitHub 发布页没有提供此更新包的校验值。')


def github_asset(tag, name):
    version_number(tag)
    expected_url = f'{RELEASES_URL}/download/{tag}/{name}'
    try:
        url = f'https://api.github.com/repos/{REPOSITORY}/releases/tags/{tag}'
        with release_get(url, timeout=8) as response:
            release = json.loads(response.read(1 << 20))
        if release.get('tag_name') != tag or release.get('draft'):
            raise ValueError('GitHub 返回了其他版本。')
        for asset in release.get('assets', ()):
            size, digest, identifier = asset.get('size'), asset.get('digest') or '', asset.get('id')
            if (asset.get('name') == name and asset.get('browser_download_url') == expected_url
                    and type(identifier) is int and identifier > 0 and type(size) is int
                    and 0 < size <= MAX_PACKAGE and re.fullmatch(r'sha256:[a-f0-9]{64}', digest)):
                cdn = resolve_asset_download(f'https://api.github.com/repos/{REPOSITORY}/releases/assets/{identifier}')
                return tag, cdn, size, digest[7:]
    except (OSError, HTTPException, ValueError, TypeError, AttributeError):
        pass
    return public_asset(tag, name)


def public_package(tag=None):
    if tag is None:
        with release_get(f'{RELEASES_URL}/latest', web=True) as response:
            tag = release_tag_from_redirect(response.geturl())
    return public_asset(tag, f'Chatfolio-{tag}-win64.zip')


def delta_name(tag, current):
    target = '.'.join(map(str, version_number(tag)))
    installed = '.'.join(map(str, version_number(current)))
    return f'Chatfolio-v{target}-from-v{installed}-win64.zip'


def mirror_release():
    with release_get(MIRROR_RELEASE_API, timeout=12, follow=False) as response:
        manifest = json.loads(response.read(64 * 1024))
    tag = manifest['tag_name']
    version_number(tag)
    return manifest


def mirror_asset(manifest, name):
    details = manifest['packages'].get(name)
    if not isinstance(details, dict):
        raise ValueError('备用服务器没有对应的更新包。')
    size, digest = details.get('size'), details.get('sha256')
    if type(size) is not int or not 0 < size <= MAX_PACKAGE or not re.fullmatch(r'[a-f0-9]{64}', digest or ''):
        raise ValueError('备用服务器的文件信息无效。')
    return f'{UPDATE_MIRROR_BASE}/{name}', size, digest


def latest_package():
    try:
        response = release_get(LATEST_RELEASE_API)
    except HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        return public_package()
    with response:
        release = json.loads(response.read(1 << 20))
    tag = release['tag_name']
    version_number(tag)
    if release.get('draft') or release.get('prerelease'):
        raise ValueError('当前没有可安装的正式版。')
    name = f'Chatfolio-{tag}-win64.zip'
    url = f'{RELEASES_URL}/download/{tag}/{name}'
    for asset in release['assets']:
        size, identifier = asset.get('size'), asset.get('id')
        digest = asset.get('digest') or ''
        if (asset.get('name') == name and asset.get('browser_download_url') == url
                and type(identifier) is int and identifier > 0
                and isinstance(size, int) and 0 < size <= MAX_PACKAGE
                and re.fullmatch(r'sha256:[a-f0-9]{64}', digest)):
            asset_api = f'https://api.github.com/repos/{REPOSITORY}/releases/assets/{identifier}'
            try:
                address = resolve_asset_download(asset_api)
            except (OSError, HTTPException):
                address = url
            return tag, address, size, digest[7:]
    raise ValueError('此版本没有可校验的 Windows 更新包。')


PART_BYTES = 2 * 1024 * 1024
PARALLEL_DOWNLOADS = 6
WORKING_ERRORS = (OSError, HTTPException, ValueError)


class RangeUnsupported(ValueError):
    pass


class DownloadInterrupted(ValueError):
    pass


def fetch_part(url, first, last, total, canceled):
    data = bytearray()
    for _ in range(2):
        try:
            if canceled.is_set():
                return None
            offset = first + len(data)
            started = monotonic()
            with release_get(url, binary=True, byte_range=f'bytes={offset}-{last}', timeout=12) as response:
                if response.status == 200:
                    canceled.set()
                    raise RangeUnsupported('下载服务器不支持分段。')
                if (response.status != 206
                        or response.headers.get('Content-Range') != f'bytes {offset}-{last}/{total}'):
                    raise ValueError('服务器返回的文件范围与请求不符。')
                while first + len(data) <= last:
                    if canceled.is_set():
                        return None
                    block = response.read1(min(256 * 1024, last + 1 - first - len(data)))
                    if not block:
                        raise OSError('分段下载中断。')
                    data.extend(block)
                    if first + len(data) <= last and monotonic() - started > 60:
                        raise TimeoutError('分段下载超时。')
            return data
        except RangeUnsupported:
            raise
        except WORKING_ERRORS:
            if canceled.is_set():
                return None
    return None


@contextmanager
def download_cache(root, digest):
    import msvcrt

    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('更新包校验值格式错误。')
    cache = root / digest
    for folder in (root, cache):
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or folder.is_junction():
            raise ValueError('下载缓存目录不是普通目录。')
    lock_path = cache / 'active.lock'
    if lock_path.is_symlink() or lock_path.is_junction():
        raise ValueError('下载缓存锁不是普通文件。')
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError('另一个更新进程正在下载此版本。') from exc
        try:
            yield cache
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def keep_downloaded_part(cache, offset, data):
    digest = hashlib.sha256(data).hexdigest()
    part = cache / f'{offset}-{digest}.part'
    with tempfile.NamedTemporaryFile(dir=cache, suffix='.pending', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(part)
    finally:
        temp.unlink(missing_ok=True)


def clear_download_parts(cache):
    for part in cache.iterdir():
        if re.fullmatch(r'[0-9]+-[a-f0-9]{64}\.part', part.name) and part.is_file():
            part.unlink(missing_ok=True)


def download_ranges(path, url, size, progress, mirror, on_mirror, cache=None):
    pending = {offset: min(offset + PART_BYTES, size) - 1 for offset in range(0, size, PART_BYTES)}
    received = 0
    unsupported = False
    with path.open('wb') as output:
        def save(begin, data):
            nonlocal received
            output.seek(begin)
            output.write(data)
            received += len(data)
            del pending[begin]
            progress(received, size)

        if cache:
            for part in cache.iterdir():
                match = re.fullmatch(r'([0-9]+)-([a-f0-9]{64})\.part', part.name)
                if not match or part.is_symlink() or not part.is_file():
                    continue
                begin, digest = int(match[1]), match[2]
                if begin not in pending or part.stat().st_size != pending[begin] - begin + 1:
                    continue
                data = part.read_bytes()
                if hashlib.sha256(data).hexdigest() == digest:
                    save(begin, data)
        for address in (url, mirror):
            if not pending or not address:
                continue
            is_mirror = address == mirror
            if is_mirror and on_mirror:
                on_mirror()
            if urlsplit(address).hostname in {'api.github.com', 'github.com'}:
                try:
                    address = resolve_asset_download(address)
                except WORKING_ERRORS:
                    continue
                if urlsplit(address).hostname in {'api.github.com', 'github.com'}:
                    continue  # Never fan out requests on the GitHub API or redirect page.
            canceled = Event()
            with ThreadPoolExecutor(max_workers=PARALLEL_DOWNLOADS) as pool:
                jobs = {pool.submit(fetch_part, address, begin, end, size, canceled): begin
                        for begin, end in pending.items()}
                failures = 0
                for job in as_completed(jobs):
                    begin = jobs.pop(job)
                    try:
                        data = job.result()
                    except RangeUnsupported:
                        unsupported = True
                        canceled.set()
                        break
                    if data is None:
                        failures += 1
                        if failures >= PARALLEL_DOWNLOADS:
                            canceled.set()
                            break
                        continue
                    failures = 0
                    if cache:
                        keep_downloaded_part(cache, begin, data)
                    save(begin, data)
                if canceled.is_set():
                    for remaining in jobs:
                        remaining.cancel()
    return not pending, unsupported


def download(path, url, size, digest, progress, *, mirror=None, on_mirror=None, cache_root=None):
    if mirror == url:
        mirror = None
    if size <= PART_BYTES:
        download_stream(path, url, size, digest, progress, mirror=mirror, on_mirror=on_mirror)
        return
    context = download_cache(cache_root, digest) if cache_root else nullcontext()
    with context as cache:
        complete, unsupported = download_ranges(path, url, size, progress, mirror, on_mirror, cache)
        if not complete:
            if unsupported or not cache:
                progress(0, size)
                download_stream(path, url, size, digest, progress, mirror=mirror, on_mirror=on_mirror)
            else:
                raise DownloadInterrupted('下载中断，已保存完成的分段。点击「更新」继续。')
        else:
            with path.open('rb') as output:
                verified = hashlib.file_digest(output, 'sha256').hexdigest() == digest
            if not verified:
                if cache:
                    clear_download_parts(cache)
                raise ValueError('下载校验失败，原程序未更改。')
        if cache:
            clear_download_parts(cache)


def download_stream(path, url, size, digest, progress, *, mirror=None, on_mirror=None):
    """Stream to disk and resume at the last successfully written byte."""
    received = 0
    error = None
    checksum = hashlib.sha256()
    sources = [(url, 2)] if not mirror else [(url, 1), (mirror, 2)]
    with path.open('wb') as output:
        for index, (address, attempts) in enumerate(sources):
            if index and on_mirror:
                on_mirror()
            for _ in range(attempts):
                started = monotonic()
                at_start = received
                try:
                    with release_get(address, binary=True, byte_range=f'bytes={received}-{size - 1}',
                                     timeout=15) as response:
                        if response.status == 206:
                            expected = f'bytes {received}-{size - 1}/{size}'
                            if response.headers.get('Content-Range') != expected:
                                raise ValueError('服务器返回的文件范围与请求不符。')
                        elif response.status == 200:
                            if response.headers.get('Content-Length') != str(size):
                                raise ValueError('服务器返回的文件大小与发布信息不符。')
                            if received:
                                output.seek(0)
                                output.truncate()
                                checksum = hashlib.sha256()
                                received = at_start = 0
                                progress(0, size)
                        else:
                            raise ValueError('服务器不支持从当前进度继续下载。')

                        while received < size:
                            block = response.read1(min(256 * 1024, size - received))
                            if not block:
                                raise OSError('连接关闭，尚未收到完整更新包。')
                            output.write(block)
                            checksum.update(block)
                            received += len(block)
                            progress(received, size)
                            if mirror and not index and monotonic() - started >= 25:
                                if received - at_start < 512 * 1024 and received < size:
                                    raise OSError('GitHub 下载速度过低。')
                                started, at_start = monotonic(), received
                except (OSError, HTTPException, ValueError) as exc:
                    error = exc
                if received == size:
                    break
            if received == size:
                break
    if received != size:
        raise ValueError('更新包下载未完成，原程序未更改。') from error
    if checksum.hexdigest() != digest:
        raise ValueError('下载校验失败，原程序未更改。')


def unpack_package(archive, stage, *, delta=False):
    seen = set()
    expanded = 0
    with ZipFile(archive) as package:
        for entry in package.infolist():
            name = entry.filename
            if delta and name == 'chatfolio-delta.json':
                continue
            parts = PurePosixPath(name).parts
            if (len(parts) < 2 or parts[0] != 'Chatfolio' or parts[1] not in PROGRAM_ENTRIES
                    or any(part in ('.', '..') or part.rstrip(' .') != part for part in name.split('/') if part)
                    or any(char in name for char in ('\\', ':', '\x00'))
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError('安装包中有不支持的路径。')
            key = '/'.join(parts).casefold()
            if key in seen:
                raise ValueError('安装包中有重复路径。')
            seen.add(key)
            expanded += entry.file_size
            if expanded > MAX_EXPANDED:
                raise ValueError('安装包解压体积异常。')
            if entry.is_dir():
                (stage.joinpath(*parts[1:])).mkdir(parents=True, exist_ok=True)
                continue
            output = stage.joinpath(*parts[1:])
            output.parent.mkdir(parents=True, exist_ok=True)
            with package.open(entry) as source, output.open('xb') as target:
                shutil.copyfileobj(source, target)
    if not delta and (not (stage / 'Chatfolio.exe').is_file() or not (stage / '_internal').is_dir()):
        raise ValueError('安装包缺少启动程序或运行组件。')


def unpack_delta(archive, stage, root, current, target):
    with ZipFile(archive) as package:
        manifests = [item for item in package.infolist() if item.filename == 'chatfolio-delta.json']
        if len(manifests) != 1 or manifests[0].file_size > 1024 * 1024:
            raise ValueError('小更新包缺少有效的文件清单。')
        plan = json.loads(package.read(manifests[0]))
    if (version_number(plan['from']) != version_number(current)
            or version_number(plan['to']) != version_number(target)):
        raise ValueError('小更新包的版本与当前安装不符。')
    unpack_package(archive, stage, delta=True)
    checked = set()
    size_total = 0
    for name, size, digest in plan['files']:
        parts = PurePosixPath(name).parts
        if (not parts or parts[0] not in PROGRAM_ENTRIES or name != '/'.join(parts)
                or any(part in ('.', '..') or part.rstrip(' .') != part for part in parts)
                or any(char in name for char in ('\\', ':', '\x00'))
                or type(size) is not int or size < 0 or not re.fullmatch(r'[a-f0-9]{64}', digest)):
            raise ValueError('小更新包的文件清单有无效路径或校验值。')
        key = name.casefold()
        size_total += size
        if key in checked or size_total > MAX_EXPANDED:
            raise ValueError('小更新包的文件清单无效。')
        checked.add(key)
        dest = stage.joinpath(*parts)
        if not dest.exists():
            source = root.joinpath(*parts)
            if any(p.is_symlink() or p.is_junction() for p in (source, *source.parents) if p != root and root in p.parents):
                raise ValueError('当前安装有重解析路径，需要完整更新。')
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        with dest.open('rb') as content:
            if dest.stat().st_size != size or hashlib.file_digest(content, 'sha256').hexdigest() != digest:
                raise ValueError('当前程序文件与小更新包不匹配，需要完整更新。')
    staged = {p.relative_to(stage).as_posix().casefold() for p in stage.rglob('*') if p.is_file()}
    if checked != staged or not (stage / 'Chatfolio.exe').is_file() or not (stage / '_internal').is_dir():
        raise ValueError('小更新包未能构成完整程序。')


def rename_program(source, target):
    for attempt in range(5):
        try:
            source.rename(target)
            return
        except OSError as exc:
            if attempt == 4 or getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            sleep(.15 * (attempt + 1))


def apply_program(root, stage):
    backup_root = root / '.chatfolio-backup'
    if backup_root.is_symlink() or backup_root.is_junction():
        raise ValueError('程序备份目录不是普通目录。')
    backup = backup_root / uuid4().hex
    backup.mkdir(parents=True)
    entries = sorted(stage.iterdir(), key=lambda path: (path.name != 'Chatfolio.exe', path.name))
    previous, installed = [], []
    try:
        for item in entries:
            target = root / item.name
            if target.exists():
                rename_program(target, backup / item.name)
                previous.append(item.name)
            rename_program(item, target)
            installed.append(item.name)
    except OSError as exc:
        try:
            for name in reversed(installed):
                rename_program(root / name, stage / name)
            for name in reversed(previous):
                rename_program(backup / name, root / name)
        except OSError as rollback:
            raise RuntimeError(f'更新回退未完成。旧程序备份保存在 {backup}') from rollback
        raise RuntimeError('程序文件无法替换，请退出 Chatfolio，再重试。') from exc
    return backup


def wait_for_parent(parent_pid, control):
    """Signal the desktop only after extraction, then wait for a clean exit."""
    import psutil

    try:
        parent = psutil.Process(parent_pid)
    except psutil.NoSuchProcess:
        return
    (control / 'ready').touch(exist_ok=True)
    try:
        parent.wait(timeout=120)
    except psutil.TimeoutExpired as exc:
        (control / 'ready').unlink(missing_ok=True)
        raise ValueError('Chatfolio 尚未退出。关闭程序后可重新尝试。') from exc


def open_installed(root):
    import os
    subprocess.Popen([str(root / 'Chatfolio.exe')], cwd=root,
                     env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})


class Updater:
    def __init__(self, window, *, app_update=None):
        self.window = window
        self.app_update = app_update
        self.release_tag = None
        window.title('Chatfolio 软件更新')
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=20)
        frame.grid(sticky='nsew')
        ttk.Label(frame, text='从 GitHub 更新 Chatfolio', font=('Microsoft YaHei UI', 14, 'bold')).grid(
            row=0, column=0, columnspan=2, sticky='w')
        intro = ('已定位正在使用的 Chatfolio。下载和校验完成后会自动关闭程序，覆盖更新并重启。'
                 if app_update else '选择正在使用的 Chatfolio.exe 所在目录，退出 Chatfolio 后开始更新。')
        ttk.Label(frame, text=intro,
                  wraplength=475).grid(row=1, column=0, columnspan=2, sticky='w', pady=(10, 8))
        cwd = Path.cwd()
        folder = app_update[0] if app_update else cwd
        self.path = tk.StringVar(value=str(folder) if (folder / 'Chatfolio.exe').is_file() else '')
        self.entry = ttk.Entry(frame, textvariable=self.path, width=55)
        self.entry.grid(row=2, column=0, sticky='ew')
        self.browse = ttk.Button(frame, text='选择目录', command=self.choose)
        self.browse.grid(row=2, column=1, padx=(8, 0))
        self.package = tk.StringVar()
        self.pick_package = ttk.Button(frame, text='选用已下载的 ZIP（可选）', command=self.choose_package)
        self.pick_package.grid(row=3, column=0, sticky='w', pady=(8, 0))
        self.browser_download = ttk.Button(frame, text='浏览器下载整包', command=self.open_browser_download)
        self.browser_download.grid(row=3, column=1, sticky='e', pady=(8, 0))
        self.browser_download.grid_remove()
        self.progress = ttk.Progressbar(frame, maximum=100)
        self.progress.grid(row=4, column=0, columnspan=2, sticky='ew', pady=(15, 7))
        self.status = ttk.Label(frame, text='会保留原目录的 data 文件夹和程序备份。', wraplength=475)
        self.status.grid(row=5, column=0, columnspan=2, sticky='w')
        self.action = ttk.Button(frame, text='更新', command=self.start)
        self.action.grid(row=6, column=1, sticky='e', pady=(14, 0))
        self.busy = False
        window.protocol('WM_DELETE_WINDOW', lambda: None if self.busy else window.destroy())
        if app_update:
            self.browse.grid_remove()
            self.pick_package.grid_remove()
            window.after(100, self.start)

    def choose(self):
        path = filedialog.askdirectory(title='选择 Chatfolio 安装目录')
        if path:
            self.path.set(path)

    def open_browser_download(self):
        tag = self.release_tag
        url = (f'{RELEASES_URL}/download/{tag}/Chatfolio-{tag}-win64.zip'
               if tag else f'{RELEASES_URL}/latest')
        webbrowser.open(url)
        self.status.configure(text='下载完成后点「选用已下载的 ZIP」，再点「更新」。')

    def choose_package(self):
        selected = filedialog.askopenfilename(title='选择从 GitHub 或镜像下载的 Chatfolio 压缩包',
                                              filetypes=[('Chatfolio ZIP', '*.zip')])
        if selected:
            self.package.set(selected)
            self.status.configure(text=f'将验证并使用 {Path(selected).name}。')

    def start(self):
        location = self.path.get().strip()
        root = Path(location).expanduser().resolve()
        if not location or not (root / 'Chatfolio.exe').is_file() or not (root / '_internal').is_dir():
            messagebox.showerror('Chatfolio', '请选择已有 Chatfolio.exe 和 _internal 的程序目录。')
            return
        self.busy = True
        for widget in (self.action, self.entry, self.browse, self.pick_package, self.browser_download):
            widget.configure(state='disabled')
        self.status.configure(text='正在检查 GitHub 正式版本…')
        Thread(target=self.install, args=(root, self.package.get()), daemon=True).start()

    def install(self, root, local_package):
        try:
            mirror_metadata = None
            try:
                tag, url, size, digest = latest_package()
            except (OSError, ValueError, KeyError, TypeError, HTTPException):
                mirror_metadata = mirror_release()
                tag = mirror_metadata['tag_name']
                url, size, digest = mirror_asset(mirror_metadata, f'Chatfolio-{tag}-win64.zip')
                self.window.after(0, self.status.configure, {'text': 'GitHub 暂不可用，已连接备用服务器。'})
            self.release_tag = tag
            if self.app_update and version_number(tag) <= version_number(self.app_update[3]):
                raise ValueError('当前已经是最新版本。')
            with tempfile.TemporaryDirectory(prefix='.chatfolio-stage-', dir=root) as work:
                work = Path(work)
                self.window.after(0, self.status.configure, {'text': f'正在下载 {tag}…'})
                last = -1
                def progress(received, total):
                    nonlocal last
                    percent = received * 100 // total
                    if percent != last:
                        last = percent
                        self.window.after(0, self.progress.configure, {'value': percent})
                cache_root = root / '.chatfolio-update-cache'
                archive, stage = work / 'release.zip', work / 'program'
                delta_ready = False
                if local_package:
                    selected = Path(local_package)
                    if selected.stat().st_size != size:
                        raise ValueError(f'请选择 {tag} 对应的完整 Windows 压缩包。')
                    shutil.copyfile(selected, archive)
                    with archive.open('rb') as data:
                        if hashlib.file_digest(data, 'sha256').hexdigest() != digest:
                            raise ValueError('压缩包校验失败，原程序未更改。')
                else:
                    if self.app_update:
                        current = self.app_update[3]
                        filename = delta_name(tag, current)
                        try:
                            if mirror_metadata:
                                delta_url, delta_size, delta_digest = mirror_asset(mirror_metadata, filename)
                            else:
                                try:
                                    _, delta_url, delta_size, delta_digest = github_asset(tag, filename)
                                except (OSError, ValueError, HTTPException):
                                    candidate = mirror_release()
                                    if candidate['tag_name'] != tag:
                                        raise ValueError('镜像与 GitHub 发布版本不一致。')
                                    delta_url, delta_size, delta_digest = mirror_asset(candidate, filename)
                            self.window.after(0, self.status.configure, {'text': f'正在下载小更新包 {tag}…'})
                            download(archive, delta_url, delta_size, delta_digest, progress,
                                     mirror=self.mirror_for(filename), cache_root=cache_root,
                                     on_mirror=lambda: self.window.after(
                                         0, self.status.configure, {'text': f'正在从备用服务器继续下载小包 {tag}…'}))
                            unpack_delta(archive, stage, root, current, tag)
                            delta_ready = True
                        except DownloadInterrupted:
                            raise
                        except (OSError, RuntimeError, ValueError, KeyError, TypeError, BadZipFile, HTTPException):
                            if stage.exists():
                                shutil.rmtree(stage)
                            last = -1
                            self.window.after(0, self.progress.configure, {'value': 0})
                    if not delta_ready:
                        self.window.after(0, self.status.configure, {'text': f'正在下载完整更新包 {tag}…'})
                        filename = f'Chatfolio-{tag}-win64.zip'
                        download(archive, url, size, digest, progress, mirror=self.mirror_for(filename), cache_root=cache_root,
                                 on_mirror=lambda: self.window.after(
                                     0, self.status.configure, {'text': f'正在从备用服务器继续下载 {tag}…'}))
                self.window.after(0, self.status.configure, {'text': '正在校验安装包并准备程序文件…'})
                if not delta_ready:
                    unpack_package(archive, stage)
                lock = root / '.chatfolio-update-lock'
                lock.mkdir()
                try:
                    if self.app_update:
                        self.window.after(0, self.status.configure, {'text': '校验完成，正在等待 Chatfolio 保存并退出…'})
                        wait_for_parent(self.app_update[1], self.app_update[2])
                    import psutil
                    for process in psutil.process_iter(['name', 'exe']):
                        info = process.info
                        if ((info.get('name') or '').casefold() == 'chatfolio.exe' and info.get('exe')
                                and Path(info['exe']).parent.resolve() == root):
                            raise ValueError('这个目录仍有 Chatfolio 在运行，请关闭后重试。')
                    self.window.after(0, self.status.configure, {'text': '正在覆盖程序文件…'})
                    apply_program(root, stage)
                finally:
                    lock.rmdir()
        except HTTPError as exc:
            detail = 'GitHub 暂时限制了更新请求，请稍后再试。' if exc.code in (403, 429) else f'GitHub 更新请求失败（HTTP {exc.code}）。'
            self.window.after(0, self.failed, detail)
            return
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, BadZipFile, HTTPException) as exc:
            self.window.after(0, self.failed, str(exc))
            return
        self.window.after(0, self.finished, root, tag)

    @staticmethod
    def mirror_for(filename):
        return f'{UPDATE_MIRROR_BASE}/{filename}' if UPDATE_MIRROR_BASE else None

    def failed(self, text):
        self.busy = False
        self.pick_package.grid()
        self.browser_download.grid()
        self.status.configure(text=text)
        for widget in (self.action, self.entry, self.browse, self.pick_package, self.browser_download):
            widget.configure(state='normal')

    def finished(self, root, tag):
        self.busy = False
        self.status.configure(text=f'已更新到 {tag}。')
        def open_app():
            try:
                open_installed(root)
            except OSError as exc:
                self.status.configure(text=f'更新已完成。请直接打开 Chatfolio.exe。{exc}')
                return
            self.window.destroy()
        self.action.configure(text='打开 Chatfolio', state='normal', command=open_app)
        if self.app_update:
            self.window.after(700, open_app)


def main():
    parser = ArgumentParser()
    parser.add_argument('--install-dir', type=Path)
    parser.add_argument('--parent-pid', type=int)
    parser.add_argument('--control-dir', type=Path)
    parser.add_argument('--current-version')
    args = parser.parse_args()
    update = None
    if args.install_dir and args.parent_pid and args.control_dir and args.current_version:
        update = args.install_dir.resolve(), args.parent_pid, args.control_dir, args.current_version
    window = tk.Tk()
    Updater(window, app_update=update)
    window.mainloop()


if __name__ == '__main__':
    main()
