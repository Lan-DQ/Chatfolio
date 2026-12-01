"""Load locally stored WeChat photos on demand and prepare bounded vision inputs."""
from base64 import b64decode, b64encode
from hashlib import md5
from io import BytesIO
from math import ceil, floor
import re


def image_identity(row):
    from exporters.packed_info_parser import parse_image_info
    try:
        info = parse_image_info(row.get('media') or {})
    except (TypeError, ValueError, AttributeError):
        info = {}
    value = info.get('alt_md5') or info.get('md5') or ''
    return value.lower() if re.fullmatch(r'[a-fA-F0-9]{32}', value) else ''


def preview_bytes(data, detailed=False, region=None):
    from PIL import Image, ImageOps
    with Image.open(BytesIO(data)) as source:
        image = ImageOps.exif_transpose(source)
        if region:
            left, top, right, bottom = region
            width, height = image.size
            image = image.crop((floor(left * width), floor(top * height), ceil(right * width), ceil(bottom * height)))
        image.thumbnail((1536, 1536) if detailed else (512, 512), Image.Resampling.LANCZOS)
        if 'A' in image.getbands() or 'transparency' in image.info:
            rgba = image.convert('RGBA')
            background = Image.new('RGB', rgba.size, 'white')
            background.paste(rgba, mask=rgba.getchannel('A'))
            image = background
        else:
            image = image.convert('RGB')
        stream = BytesIO()
        image.save(stream, 'JPEG', quality=86 if detailed else 72, optimize=True)
        return stream.getvalue(), image.size


class ImageSource:
    def __init__(self, client, data_dir):
        from exporters.media_resolver import MediaResolver
        self.resolver = MediaResolver(client, '', data_dir=data_dir)

    def load(self, row):
        if row.get('kind') != 'image':
            raise ValueError('指定消息不是图片。')
        inline = row.get('media') or {}
        if not inline:
            raise ValueError('索引没有图片定位信息。')
        raw = {**inline, 'local_type': 3, 'create_time': row.get('sent_at')}
        if not raw.get('table_name'):
            raw['table_name'] = 'Msg_' + md5(row['wxid'].encode(), usedforsecurity=False).hexdigest()
        resolved, = self.resolver.resolve_images([raw], row['wxid'])
        content = resolved.get('image_data')
        if not content:
            raise ValueError('未能读取微信本地图片。可在微信中打开或下载该图后重试。')
        return b64decode(content, validate=True)


def image_part(data, detailed=False, region=None):
    payload, size = preview_bytes(data, detailed, region)
    return {'type': 'image_url', 'image_url': {
        'url': 'data:image/jpeg;base64,' + b64encode(payload).decode('ascii'),
        'detail': 'high' if detailed else 'low'}}, size
