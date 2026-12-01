"""The public GitHub plugin index and verified release assets."""
from hashlib import file_digest, sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, getproxies

from workspace_plugins import MAX_MANIFEST, PLUGIN_SCHEMAS, PROGRAM_SCHEMAS, read_package, validate
from workspace_updates import REPOSITORY

REPO = REPOSITORY
INDEX_URL = f'https://api.github.com/repos/{REPO}/contents/plugin-catalog.json?ref=main'
RAW_INDEX_URL = f'https://raw.githubusercontent.com/{REPO}/main/plugin-catalog.json'
RELEASE_URL = f'https://github.com/{REPO}/releases/download'
RELEASE_API = f'https://api.github.com/repos/{REPO}/releases'
MAX_INDEX = 256 * 1024
MAX_PROGRAM = 512 * 1024 * 1024
CACHE_FILE = 'plugin-catalog-cache-chatfolio.json'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,119}')


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (target.scheme != 'https' or target.username or target.password
                or target.netloc not in ('github.com', 'api.github.com', 'raw.githubusercontent.com',
                                         'release-assets.githubusercontent.com', 'objects.githubusercontent.com')):
            raise ValueError('GitHub 返回了未知的下载地址。')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    headers = {'User-Agent': 'WeChatExportPlus-Plugins/1', 'Cache-Control': 'no-cache'}
    if url == INDEX_URL:
        headers['Accept'] = 'application/vnd.github.raw+json'
    elif url.startswith(RELEASE_API + '/assets/'):
        headers['Accept'] = 'application/octet-stream'
    request = Request(url, headers=headers)
    try:
        return build_opener(GitHubRedirect()).open(request, timeout=12)
    except URLError as exc:
        # A stopped local proxy cannot carry the request. Retry the fixed GitHub
        # endpoint directly while honoring normal working/remote proxy settings.
        proxy = getproxies().get('https', '')
        local_proxy = urlsplit(proxy if '://' in proxy else '//' + proxy).hostname
        if not isinstance(exc.reason, ConnectionRefusedError) or local_proxy not in ('127.0.0.1', '::1', 'localhost'):
            raise
        return build_opener(ProxyHandler({}), GitHubRedirect()).open(Request(url, headers=headers), timeout=12)


def parse_index(raw):
    if len(raw) > MAX_INDEX:
        raise ValueError('插件目录太大。')
    try:
        document = json.loads(raw.decode('utf-8-sig'))
        if (not isinstance(document, dict) or type(document.get('schema')) is not int
                or document['schema'] != 1 or not isinstance(document.get('plugins'), list)
                or len(document['plugins']) > 128):
            raise ValueError
        entries = {}
        for item in document['plugins']:
            # An older client can still display other entries when new capabilities are published.
            if not isinstance(item, dict) or not isinstance(item.get('manifest'), dict):
                raise ValueError
            manifest = item['manifest']
            if type(manifest.get('schema')) is not int or manifest['schema'] not in PLUGIN_SCHEMAS:
                continue
            manifest = validate(manifest)
            tag, filename, digest = item['tag'], item['asset'], item['sha256']
            executable = manifest['schema'] in PROGRAM_SCHEMAS
            suffix = '.exe' if executable else '.zip'
            if (not isinstance(tag, str) or not NAME.fullmatch(tag)
                    or not isinstance(filename, str) or not NAME.fullmatch(filename) or not filename.endswith(suffix)
                    or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
                    or executable and manifest['sha256'] != digest
                    or manifest['id'] in entries):
                raise ValueError
            entries[manifest['id']] = dict(manifest=manifest, tag=tag, asset=filename, sha256=digest)
        return entries
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError('GitHub 插件目录格式有误。请稍后重试。') from exc


def cached_index(data_root):
    path = Path(data_root) / CACHE_FILE
    try:
        with path.open('rb') as stream:
            return parse_index(stream.read(MAX_INDEX + 1))
    except (OSError, ValueError):
        return {}


def refresh_index(data_root, *, opener=None):
    opener = opener or _open
    try:
        try:
            with opener(INDEX_URL) as response:
                raw = response.read(MAX_INDEX + 1)
        except OSError as exc:
            if isinstance(exc, HTTPError) and exc.code not in (403, 429):
                raise
            with opener(RAW_INDEX_URL) as response:
                raw = response.read(MAX_INDEX + 1)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError('GitHub 插件目录尚未发布。内置插件和本地安装仍可使用。') from exc
        raise ValueError(f'无法刷新 GitHub 插件目录（HTTP {exc.code}）。') from exc
    except (URLError, OSError) as exc:
        raise ValueError('无法连接 GitHub，已保留上一次的目录。') from exc
    entries = parse_index(raw)
    root = Path(data_root)
    root.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=root, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
        temp.replace(root / CACHE_FILE)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return entries


def program_path(data_root, manifest):
    return Path(data_root) / 'plugin-tools' / f"{manifest['sha256']}.exe"


def check_program(data_root, manifest):
    program = program_path(data_root, manifest)
    with program.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != manifest['sha256']:
            raise ValueError('插件文件校验失败，请重新下载。')
    return program.resolve()


def _download_asset(opener, url, stream, limit):
    digest = sha256()
    size = 0
    with opener(url) as response:
        while chunk := response.read(256 * 1024):
            size += len(chunk)
            if size > limit:
                raise ValueError('插件文件超过大小上限。')
            stream.write(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _asset_api_url(opener, item, download_url):
    with opener(f"{RELEASE_API}/tags/{item['tag']}") as response:
        release = json.loads(response.read(MAX_INDEX + 1))
    if not isinstance(release, dict) or release.get('tag_name') != item['tag'] or release.get('draft'):
        raise ValueError('插件发布版本不匹配，请刷新目录后重试。')
    for asset in release.get('assets', ()):
        identifier = asset.get('id')
        digest = asset.get('digest')
        if (asset.get('name') == item['asset'] and asset.get('browser_download_url') == download_url
                and type(identifier) is int and identifier > 0
                and (not digest or digest == f"sha256:{item['sha256']}")):
            return f'{RELEASE_API}/assets/{identifier}'
    raise ValueError('GitHub 发布页缺少目录中的插件文件。')


def download_plugin(data_root, item, *, opener=None):
    opener = opener or _open
    manifest = item['manifest']
    program = manifest['schema'] in PROGRAM_SCHEMAS
    limit = MAX_PROGRAM if program else 2 * MAX_MANIFEST
    root = Path(data_root) / 'plugin-tools'
    root.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        url = f"{RELEASE_URL}/{item['tag']}/{item['asset']}"
        with NamedTemporaryFile(dir=root, suffix='.download', delete=False) as stream:
            temp = Path(stream.name)
            try:
                size, digest = _download_asset(opener, url, stream, limit)
            except (OSError, HTTPException):
                stream.seek(0)
                stream.truncate()
                size, digest = _download_asset(opener, _asset_api_url(opener, item, url), stream, limit)
        if digest != item['sha256']:
            raise ValueError('插件文件校验失败，请刷新目录后重试。')
        if not program:
            if read_package(temp) != manifest:
                raise ValueError('插件包和目录中的介绍不一致。')
        else:
            with temp.open('rb') as stream:
                if size < 64 or stream.read(2) != b'MZ':
                    raise ValueError('此插件需要 Windows 可执行程序。')
            temp.replace(program_path(data_root, manifest))
        return manifest
    except (OSError, HTTPException) as exc:
        raise ValueError('插件下载失败，请检查连接后重试。') from exc
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
