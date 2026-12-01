from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import subprocess
from threading import Event
from wave import open as wave_open

from PIL import Image
import pytest

from plugins.media_tools import converter, downloader
from plugins.media_tools.file_ops import Cancelled, ffmpeg_path


def test_image_alpha_cancellation_and_neighboring_names(tmp_path):
    source = tmp_path / '输入.png'
    Image.new('RGBA', (12, 8), (255, 0, 0, 0)).save(source)
    checksum = source.read_bytes()
    destination = converter.convert(source, tmp_path, 'jpg')
    alternate = converter.convert(source, tmp_path, 'jpg')
    assert (destination.name, alternate.name) == ('输入.jpg', '输入 (2).jpg')
    with Image.open(destination) as result:
        assert result.mode == 'RGB' and result.size == (12, 8)
        assert result.getpixel((0, 0)) == (255, 255, 255)
    cancel = Event()
    cancel.set()
    with pytest.raises(Cancelled):
        converter.convert(source, tmp_path, 'webp', cancel=cancel)
    assert source.read_bytes() == checksum
    assert len(list(tmp_path.iterdir())) == 3


@pytest.mark.skipif(not ffmpeg_path(), reason='ffmpeg unavailable')
def test_ffmpeg_video_audio_and_remux(tmp_path):
    source = tmp_path / 'sample.mp4'
    subprocess.run([str(ffmpeg_path()), '-hide_banner', '-loglevel', 'error',
                    '-f', 'lavfi', '-i', 'color=s=32x32:r=5:d=1', '-f', 'lavfi', '-i',
                    'sine=frequency=700:duration=1', '-c:v', 'libx264', '-c:a', 'aac',
                    str(source)], check=True)
    wave = converter.convert(source, tmp_path, 'wav')
    with wave_open(str(wave), 'rb') as audio:
        assert audio.getnframes() > 40_000
    assert converter.convert(source, tmp_path, 'mp3').stat().st_size > 0
    assert converter.convert(source, tmp_path, 'mkv').read_bytes().startswith(b'\x1aE\xdf\xa3')
    assert converter.convert(source, tmp_path, 'mp4').read_bytes()[4:8] == b'ftyp'


def test_parse_public_platform_urls():
    bilibili = downloader.parse_link('打开 https://www.bilibili.com/video/BV1xK4y1m7kA?p=2&tracking=x 好看')
    douyin = downloader.parse_link('https://www.iesdouyin.com/share/video/6961737553342991651')
    assert bilibili.address.endswith('BV1xK4y1m7kA?p=2')
    assert douyin.address == 'https://www.douyin.com/video/6961737553342991651'
    with pytest.raises(ValueError, match='快手暂未接通'):
        downloader.parse_link('https://www.kuaishou.com/short-video/123')
    with pytest.raises(ValueError):
        downloader.parse_link('https://www.bilibili.com@other.example/video/BV1xK4y1m7kA')


def test_bilibili_gallery_saves_exact_contents(tmp_path, monkeypatch):
    picture = 'https://i0.hdslb.com/bfs/new.png'
    raw = BytesIO()
    Image.new('RGB', (4, 2), 'blue').save(raw, format='PNG')
    image = raw.getvalue()
    data = {'code': 0, 'data': {'item': {'modules': {'module_dynamic': {
        'desc': {'text': 'Test gallery'}, 'major': {'draw': {'items': [{'src': picture}]}}
    }}}}}

    def open_public(address, allowed, **_):
        assert allowed(downloader._host(address))
        body = BytesIO(image if address == picture else json.dumps(data).encode())
        body.headers = Message()
        body.headers['Content-Type'] = 'image/png'
        return body

    monkeypatch.setattr(downloader, '_open_public', open_public)
    address = 'https://t.bilibili.com/12345'
    preview = downloader.preview(address)
    assert preview.title == 'Test gallery' and preview.kind == 'album'
    files = downloader.download(address, tmp_path)
    assert files == [tmp_path / 'bilibili-12345-01.png']
    assert files[0].read_bytes() == image


def test_bilibili_article_lists_body_pictures_instead_of_the_cover(monkeypatch):
    cover = 'https://i0.hdslb.com/bfs/article/cover.png'
    picture = 'http://i0.hdslb.com/bfs/article/picture.png'
    payload = {'code': 0, 'data': {'item': {'modules': {'module_dynamic': {
        'major': {'article': {'title': 'Fixture', 'covers': [cover]}}
    }}}}}
    page = {'detail': {'modules': [{'module_content': {'paragraphs': [
        {'pic': {'pics': [{'url': picture}]}}
    ]}}]}}

    def open_public(address, allowed, **_):
        assert allowed(downloader._host(address))
        body = (json.dumps(payload) if 'api.bilibili.com' in address
                else '<script>window.__INITIAL_STATE__=' + json.dumps(page) + ';</script>')
        return BytesIO(body.encode())

    monkeypatch.setattr(downloader, '_open_public', open_public)
    title, images = downloader._bili_album(downloader.parse_link('https://www.bilibili.com/opus/12345'))
    assert title == 'Fixture' and images == (picture.replace('http:', 'https:'),)


def test_video_stays_temporary_on_cancel_and_leaves_one_file_on_success(tmp_path, monkeypatch):
    address = 'https://www.bilibili.com/video/BV13x41117TL'
    cancel = Event()

    def extract(link, maximum=None, folder=None, cancel=None, notify=None):
        (Path(folder) / 'clip.mp4').write_bytes(b'fixture')
        if cancel is not None:
            cancel.set()

    monkeypatch.setattr(downloader, '_extract', extract)
    with pytest.raises(Cancelled):
        downloader.download(address, tmp_path, cancel=cancel)
    assert list(tmp_path.iterdir()) == []
    output, = downloader.download(address, tmp_path)
    assert output.read_bytes() == b'fixture'
