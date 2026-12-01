"""Locally convert individual files. The UI runs this operation for each selection."""
from pathlib import Path
from tempfile import TemporaryDirectory
import warnings

from PIL import Image, ImageOps

from plugins.media_tools.file_ops import check_cancelled, ffmpeg_path, publish_file, run_ffmpeg


FORMATS = {
    '图片转 JPG': 'jpg', '图片转 PNG': 'png', '图片转 WebP': 'webp',
    '视频转 MP4': 'mp4', '封装成 MKV（原始音视频）': 'mkv',
    '提取 MP3 音频': 'mp3', '提取 WAV 音频': 'wav',
}
IMAGE_MODES = {'jpg': 'JPEG', 'png': 'PNG', 'webp': 'WEBP'}
MEDIA_EXTENSIONS = {'.mp4', '.mkv', '.webm', '.avi', '.wmv', '.mov', '.m4v', '.m4a',
                    '.mp3', '.wav', '.flac', '.ogg', '.opus', '.aac', '.mpeg', '.mpg', '.flv'}
MEDIA_OPTIONS = {
    'mp4': ('-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
            '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2', '-c:a', 'aac', '-movflags', '+faststart'),
    'mkv': ('-map', '0:v:0', '-map', '0:a?', '-c', 'copy'),
    'mp3': ('-map', '0:a:0', '-vn', '-c:a', 'libmp3lame', '-q:a', '2'),
    'wav': ('-map', '0:a:0', '-vn', '-c:a', 'pcm_s16le'),
}


def save_image(source, target, mode):
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(source) as original:
            if original.format not in IMAGE_MODES.values():
                raise ValueError('图片输入请选 JPG、PNG 或 WebP。')
            if original.n_frames != 1:
                raise ValueError('请选单帧图片。')
            image = ImageOps.exif_transpose(original)
            if mode == 'JPEG':
                if 'A' in image.getbands() or 'transparency' in image.info:
                    rgba = image.convert('RGBA')
                    image = Image.new('RGB', rgba.size, 'white')
                    image.paste(rgba, mask=rgba.getchannel('A'))
                image = image.convert('RGB')
            elif mode == 'WEBP':
                image = image.convert('RGBA' if ('A' in image.getbands() or 'transparency' in image.info) else 'RGB')
            options = {'quality': 92} if mode == 'JPEG' else {'lossless': True} if mode == 'WEBP' else {}
            image.save(target, format=mode, **options)


def convert(source, directory, extension, *, cancel=None):
    source, directory = Path(source).resolve(), Path(directory).resolve()
    if not source.is_file() or not directory.is_dir():
        raise ValueError('请检查输入文件和输出文件夹。')
    if extension not in (*IMAGE_MODES, *MEDIA_OPTIONS):
        raise ValueError('不支持这种输出格式。')
    check_cancelled(cancel)
    with TemporaryDirectory(prefix='.chatfolio-convert-', dir=directory) as folder:
        pending = Path(folder) / ('output.' + extension)
        if extension in IMAGE_MODES:
            save_image(source, pending, IMAGE_MODES[extension])
        else:
            if source.suffix.casefold() not in MEDIA_EXTENSIONS:
                raise ValueError('请选择本地视频或音频文件。')
            ffmpeg = ffmpeg_path()
            if not ffmpeg:
                raise ValueError('找不到 FFmpeg，请从 Chatfolio 插件中心打开，或安装 FFmpeg 并加入 PATH。')
            run_ffmpeg([str(ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-protocol_whitelist', 'file,pipe', '-i', str(source),
                        *MEDIA_OPTIONS[extension], str(pending)], cancel)
        check_cancelled(cancel)
        return publish_file(pending, directory, source.stem + '.' + extension)
