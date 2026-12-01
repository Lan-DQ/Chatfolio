"""Local file operations used by both standalone tools."""
import os
from pathlib import Path
import shutil
import subprocess
import sys


class Cancelled(Exception):
    pass


def check_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled


def ffmpeg_path():
    configured = os.environ.get('CHATFOLIO_FFMPEG')
    if configured and Path(configured).is_file():
        return Path(configured).resolve()
    if getattr(sys, 'frozen', False):
        for parent in Path(sys.executable).resolve().parents[:5]:
            bundled = parent / 'resources' / 'bin' / 'ffmpeg.exe'
            if (parent / 'Chatfolio.exe').is_file() and bundled.is_file():
                return bundled
    installed = shutil.which('ffmpeg')
    return Path(installed).resolve() if installed else None


def publish_file(source, directory, filename):
    """Move a finished file into place, reserving the name before replacing it."""
    if not filename or Path(filename).name != filename:
        raise ValueError('输出文件名无效。')
    original = Path(filename)
    for number in range(1, 10_001):
        stem = original.stem if number == 1 else f'{original.stem} ({number})'
        target = directory / (stem + original.suffix)
        try:
            with target.open('xb'):
                pass
        except FileExistsError:
            continue
        try:
            source.replace(target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target
    raise ValueError('同名文件太多，请换一个输出文件夹。')


def run_ffmpeg(command, cancel):
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        while True:
            try:
                _, error = process.communicate(timeout=.2)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    process.kill()
                    process.communicate()
                    raise Cancelled
        check_cancelled(cancel)
        if process.returncode:
            reason = error.decode('utf-8', errors='replace').strip().splitlines()
            raise ValueError('FFmpeg 处理失败。' + ('\n' + reason[-1][:500] if reason else ''))
