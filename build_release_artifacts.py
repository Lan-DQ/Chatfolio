"""Build a portable Windows release and its verified offline installer."""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from workspace_updates import APP_VERSION


ROOT = Path(__file__).resolve().parent
APP = f'Chatfolio-v{APP_VERSION}'
PORTABLE = f'{APP}-win64.zip'
SETUP = f'{APP}-Setup'
PROGRAM = {'Chatfolio.exe', '_internal', 'dll', 'exporters', 'resources', 'runtime', 'scripts'}
PRIVATE_NAMES = {'settings.json', 'channel-credentials.json', 'plugins.json', 'plugin-catalog-cache.json', 'service.lock'}


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def package(root, destination):
    files = []
    required = {'Chatfolio.exe', '_internal/update/Chatfolio-Update-Windows.exe',
                '_internal/support/使用说明.md', '_internal/support/LICENSE-upstream-GPLv3'}
    for item in sorted(root.rglob('*')):
        relative = item.relative_to(root)
        if relative.parts[0] == 'data':
            continue
        if item.is_symlink() or item.is_junction():
            raise ValueError(f'Release cannot contain a symlink or junction: {relative}')
        if item.is_dir():
            continue
        name = item.name.casefold()
        if (relative.parts[0] not in PROGRAM or name in PRIVATE_NAMES
                or name.startswith('.env') or '.token' in name
                or name.endswith(('.db', '.sqlite', '.sqlite3', '-wal', '-shm', '.jsonl'))):
            raise ValueError(f'Unexpected file in release: {relative}')
        files.append((item, relative.as_posix()))
    actual = {relative for _, relative in files}
    if not required <= actual:
        raise ValueError(f'Incomplete Windows build, missing {sorted(required - actual)}')
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / PORTABLE
    with TemporaryDirectory(dir=destination) as temporary:
        staged = Path(temporary) / PORTABLE
        with ZipFile(staged, 'w', ZIP_DEFLATED, compresslevel=4) as archive:
            for file, relative in files:
                archive.write(file, f'Chatfolio/{relative}')
        with ZipFile(staged) as archive:
            corrupt = archive.testzip()
            if corrupt:
                raise ValueError(f'Damaged ZIP entry: {corrupt}')
        staged.replace(target)
    return target


def setup(portable, destination):
    from PyInstaller.archive.readers import CArchiveReader

    checksum = digest(portable)
    installer, count = re.subn(r"(?m)^ARCHIVE_SHA256 = '[a-f0-9]{64}'$",
                               f"ARCHIVE_SHA256 = '{checksum}'",
                               (ROOT / 'chatfolio_offline_installer.py').read_text(encoding='utf8'))
    if count != 1:
        raise ValueError('Installer has no unique archive checksum field')
    with TemporaryDirectory(dir=destination) as temporary:
        stage = Path(temporary)
        entry = stage / 'chatfolio_offline_installer.py'
        entry.write_text(installer, encoding='utf8')
        icon = ROOT / 'gui' / 'theme_assets' / 'cream' / 'app.ico'
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
                        '--name', SETUP, '--paths', str(ROOT), '--icon', str(icon),
                        '--specpath', str(stage), '--workpath', str(stage / 'build'),
                        '--distpath', str(stage / 'dist'), '--add-data', f'{portable}:.', str(entry)],
                       cwd=stage, check=True)
        built = stage / 'dist' / f'{SETUP}.exe'
        archive = CArchiveReader(str(built))
        if (sha256(archive.extract(portable.name)).hexdigest() != checksum
                or checksum.encode() not in archive.extract(entry.stem)):
            raise ValueError('Installer does not contain the verified portable package')
        target = destination / built.name
        built.replace(target)
    return target


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='The Chatfolio directory produced by build_dist_plus.py')
    parser.add_argument('--out', default=Path.cwd(), type=Path)
    parser.add_argument('--skip-setup', action='store_true')
    args = parser.parse_args()
    output = args.out.resolve()
    portable = package(args.bundle.resolve(strict=True), output)
    print(portable, portable.stat().st_size, digest(portable), flush=True)
    if not args.skip_setup:
        installer = setup(portable, output)
        print(installer, installer.stat().st_size, digest(installer), flush=True)
