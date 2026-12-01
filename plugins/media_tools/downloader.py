"""Public-link probes and downloads for the standalone media tool."""
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, getproxies

import yt_dlp
from yt_dlp.utils import DownloadError

from plugins.media_tools.file_ops import check_cancelled, ffmpeg_path, publish_file


BILI = {'bilibili.com', 'www.bilibili.com', 'm.bilibili.com', 't.bilibili.com', 'b23.tv'}
DOUYIN = {'douyin.com', 'www.douyin.com', 'v.douyin.com', 'iesdouyin.com', 'www.iesdouyin.com'}
KUAISHOU = {'kuaishou.com', 'www.kuaishou.com', 'v.kuaishou.com'}
IMAGE_TYPES = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/gif': '.gif',
               'image/avif': '.avif'}
SIZES = {'原画可用画质': None, '最高 1080p': 1080, '最高 720p': 720, '最高 480p': 480}
MAX_IMAGE_SIZE = 50 * 1024 * 1024


@dataclass(frozen=True)
class Link:
    platform: str
    kind: str
    address: str
    dynamic_id: str = ''


@dataclass(frozen=True)
class Preview:
    title: str
    platform: str
    kind: str
    detail: str


def _host(url):
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.port not in (None, 443)):
        raise ValueError('请使用平台的 HTTPS 分享链接。')
    return parts.hostname


class RedirectBoundary(HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allowed(_host(newurl)):
            raise ValueError('链接跳转到了不支持的站点。')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_public(url, allowed, *, referer=None):
    if not allowed(_host(url)):
        raise ValueError('不支持这个资源地址。')
    headers = {'User-Agent': 'Mozilla/5.0'}
    if referer:
        headers['Referer'] = referer
    request = Request(url, headers=headers)
    try:
        try:
            return build_opener(RedirectBoundary(allowed)).open(request, timeout=12)
        except URLError as error:
            if not _local_proxy_failed(error.reason):
                raise
            return build_opener(ProxyHandler({}), RedirectBoundary(allowed)).open(
                Request(url, headers=headers), timeout=12)
    except HTTPError as error:
        raise ValueError(f'站点返回 HTTP {error.code}，暂时无法获取内容。') from error
    except (URLError, TimeoutError) as error:
        raise ValueError('无法连接站点，请检查网络或稍后再试。') from error


def _local_proxy_failed(error):
    proxy = getproxies().get('https', '')
    host = urlsplit(proxy if '://' in proxy else '//' + proxy).hostname
    if host not in {'localhost', '127.0.0.1', '::1'}:
        return False
    message = str(error).casefold()
    return (isinstance(error, ConnectionRefusedError) or 'winerror 10061' in message
            or 'connection refused' in message)


def _share_url(address):
    matches = re.findall(r'https://[^\s<>"“”。，、；！？]+', address[:4000])
    if len(matches) != 1:
        raise ValueError('请粘贴一条 HTTPS 分享链接，或带这一条链接的分享文案。')
    return matches[0].rstrip('),];!')


def parse_link(address):
    address = _share_url(address)
    host = _host(address)
    if host in KUAISHOU:
        raise ValueError('快手暂未接通。')
    if host not in BILI | DOUYIN:
        raise ValueError('目前可解析 B 站和抖音公开链接。')
    if host in {'b23.tv', 'v.douyin.com'}:
        with closing(_open_public(address, (BILI if host == 'b23.tv' else DOUYIN).__contains__)) as response:
            address = response.geturl()
        host = _host(address)
    parts = urlsplit(address)
    if host in BILI:
        dynamic = re.fullmatch(r'/(?:opus/)?(\d{1,24})/?', parts.path)
        if dynamic and (host == 't.bilibili.com' or parts.path.startswith('/opus/')):
            identifier = dynamic[1]
            return Link('B 站', 'album', f'https://www.bilibili.com/opus/{identifier}', identifier)
        video = re.fullmatch(r'/video/((?:BV[0-9A-Za-z]{5,20}|av\d{1,24}))/?', parts.path, re.I)
        if video:
            part = parse_qs(parts.query).get('p', [''])[0]
            number = '?p=' + part if part.isascii() and part.isdigit() and len(part) <= 6 and part != '0' else ''
            return Link('B 站', 'video', f'https://www.bilibili.com/video/{video[1]}{number}')
        raise ValueError('请使用 B 站的普通视频或图文动态链接。')
    video = re.fullmatch(r'/(?:share/)?video/(\d{1,24})/?', parts.path)
    if video:
        return Link('抖音', 'video', 'https://www.douyin.com/video/' + video[1])
    raise ValueError('此版本的抖音入口只处理普通视频链接。')


def _image_domain(host):
    return any(host.endswith('.' + domain) for domain in ('hdslb.com', 'biliimg.com'))


def _bili_article_images(link):
    with closing(_open_public(link.address, lambda host: host == 'www.bilibili.com')) as response:
        payload = response.read(4_000_001)
    if len(payload) > 4_000_000:
        raise ValueError('图文页面过大。')
    html = payload.decode('utf-8', errors='replace')
    match = re.search(r'window\.__INITIAL_STATE__\s*=\s*', html)
    if not match:
        raise ValueError('图文页面未公开返回图片列表。')
    state, _ = json.JSONDecoder().raw_decode(html[match.end():])
    images = []
    for module in state['detail']['modules']:
        for paragraph in (module.get('module_content') or {}).get('paragraphs', ()):
            for picture in (paragraph.get('pic') or {}).get('pics', ()):
                images.append(picture['url'])
    return images


def _bili_album(link):
    address = f'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail?id={link.dynamic_id}'
    with closing(_open_public(address, lambda host: host == 'api.bilibili.com', referer=link.address)) as response:
        payload = response.read(2_000_001)
    if len(payload) > 2_000_000:
        raise ValueError('图文动态返回的数据太大。')
    try:
        result = json.loads(payload)
        if result.get('code') != 0:
            raise ValueError('站点暂未公开返回这条图文动态。')
        dynamic = result['data']['item']['modules']['module_dynamic']
        major = dynamic['major']
        if major.get('draw'):
            addresses = [item['src'] for item in major['draw']['items']]
            description = (dynamic.get('desc') or {}).get('text', '').strip()
        elif major.get('article') or major.get('opus'):
            addresses = _bili_article_images(link)
            description = ((major.get('article') or major['opus']).get('title') or '').strip()
        else:
            raise ValueError('这条动态没有图文内容。')
        urls = tuple(dict.fromkeys('https:' + address if address.startswith('//') else address
                                   for address in addresses))
    except (TypeError, KeyError, AttributeError, json.JSONDecodeError) as error:
        raise ValueError('打开的是 B 站动态，但这条动态没有可读取的原图列表。') from error
    urls = tuple('https://' + url[7:] if url.startswith('http://') else url for url in urls)
    if not 1 <= len(urls) <= 40 or not all(_image_domain(_host(url)) for url in urls):
        raise ValueError('没有可保存的 B 站原图。')
    return description[:120] or f'B 站图文动态 {link.dynamic_id}', urls


def _save_album(link, folder, directory, cancel, notify):
    _, pictures = _bili_album(link)
    completed = []
    for number, address in enumerate(pictures, 1):
        check_cancelled(cancel)
        if notify:
            notify(f'正在获取第 {number} / {len(pictures)} 张图…')
        with closing(_open_public(address, _image_domain, referer=link.address)) as response:
            content_type = response.headers.get_content_type()
            if content_type not in IMAGE_TYPES:
                raise ValueError('站点返回了不支持的图片格式。')
            filename = f'bilibili-{link.dynamic_id}-{number:02d}' + IMAGE_TYPES[content_type]
            staged = folder / filename
            with staged.open('wb') as stream:
                written = 0
                while chunk := response.read(256 * 1024):
                    check_cancelled(cancel)
                    written += len(chunk)
                    if written > MAX_IMAGE_SIZE:
                        raise ValueError('单张图片超过 50 MB。')
                    stream.write(chunk)
            if not written:
                raise ValueError('站点返回了空图片。')
            completed.append(staged)
    check_cancelled(cancel)
    return [publish_file(staged, directory, staged.name) for staged in completed]


class _Logger:
    def debug(self, message):
        pass

    warning = error = debug


def _options(link, maximum=None, folder=None, cancel=None, notify=None):
    def progress(status):
        check_cancelled(cancel)
        if notify and status.get('status') == 'downloading':
            total = status.get('total_bytes') or status.get('total_bytes_estimate')
            done = status.get('downloaded_bytes', 0)
            if total:
                notify(f'正在下载 · {min(100, done * 100 // total)}%')
        elif notify and status.get('status') == 'finished':
            notify('下载完成，正在整理文件…')

    ffmpeg = ffmpeg_path()
    height = f'[height<={maximum}]' if maximum else ''
    combined = f'best{height}'
    format_choice = f'bestvideo[ext=mp4]{height}+bestaudio[ext=m4a]/{combined}' if ffmpeg else combined
    return {'quiet': True, 'noprogress': True, 'logger': _Logger(), 'noplaylist': True,
            'socket_timeout': 12, 'retries': 1, 'fragment_retries': 1, 'windowsfilenames': True,
            'allowed_extractors': ['BiliBili'] if link.platform == 'B 站' else ['Douyin'],
            'format': format_choice, 'merge_output_format': 'mp4',
            'ffmpeg_location': str(ffmpeg) if ffmpeg else None,
            'outtmpl': str(folder / '%(title).130B [%(id)s].%(ext)s') if folder else None,
            'progress_hooks': [progress], 'postprocessor_hooks': [lambda _: check_cancelled(cancel)]}


def _extract(link, maximum=None, folder=None, cancel=None, notify=None):
    check_cancelled(cancel)
    options = {key: value for key, value in _options(link, maximum, folder, cancel, notify).items() if value is not None}
    def extract():
        with yt_dlp.YoutubeDL(options) as downloader:
            return downloader.extract_info(link.address, download=folder is not None)

    try:
        try:
            return extract()
        except DownloadError as error:
            if not _local_proxy_failed(error):
                raise
            check_cancelled(cancel)
            options['proxy'] = ''
            return extract()
    except DownloadError as error:
        check_cancelled(cancel)
        raise ValueError('站点未返回可用视频。若内容需要登录或授权，请在原平台查看。\n'
                         + (str(error).splitlines() or [''])[0][:500]) from error


def preview(address, *, maximum=None, cancel=None):
    link = parse_link(address)
    check_cancelled(cancel)
    if link.kind == 'album':
        title, pictures = _bili_album(link)
        return Preview(title, link.platform, link.kind, f'{len(pictures)} 张公开原图')
    info = _extract(link, maximum, cancel=cancel)
    return Preview(info.get('title') or '视频', link.platform, link.kind,
                   info.get('resolution') or '已找到可下载视频')


def download(address, directory, *, maximum=None, cancel=None, notify=None):
    link = parse_link(address)
    directory = Path(directory).resolve()
    if not directory.is_dir():
        raise ValueError('请选择一个存在的输出文件夹。')
    with TemporaryDirectory(prefix='.chatfolio-download-', dir=directory) as name:
        folder = Path(name)
        if link.kind == 'album':
            return _save_album(link, folder, directory, cancel, notify)
        _extract(link, maximum, folder, cancel, notify)
        check_cancelled(cancel)
        files = [entry for entry in folder.iterdir() if entry.is_file() and entry.stat().st_size
                 and entry.suffix.casefold() in ('.mp4', '.mkv', '.webm', '.mov', '.flv', '.ts', '.m4v')]
        if len(files) != 1:
            raise ValueError('站点没有返回一份完整的视频文件。')
        return [publish_file(files[0], directory, files[0].name)]
