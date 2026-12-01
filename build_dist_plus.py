# -*- coding: utf-8 -*-
"""构建发布包：dist/Chatfolio/（双击 Chatfolio.exe 即可运行）。

与上游 build_dist.py 的区别：
  - 入口为 windows_app.py，桌面运行库和程序文件一起解压；
  - 运行时（node.exe / dll / resources / node_modules）从本机已有的
    原版 WeChatExport 目录复制，避免依赖作者机器上的绝对路径；
  - 复制前会校验必需文件都在，缺一个就直接报错退出，不产出半成品发布包。

用法：
    python build_dist_plus.py                # 自动探测内核目录
    python build_dist_plus.py --kernel <原版WeChatExport目录>
"""
import argparse
import json
from hashlib import file_digest, sha256
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from workspace_ocr import MODEL_ASSETS, MODEL_BASE_URL

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, 'dist', 'Chatfolio')
BUILD = os.path.join(ROOT, 'build')
APP_NAME = 'Chatfolio'

# 本机原版安装位置的候选（用于取运行时文件）
KERNEL_CANDIDATES = [
    ROOT,
    os.path.join(ROOT, '..', 'grab', 'WeChatExport'),
]

# 发布包里必须存在的运行时文件（相对发布目录）
REQUIRED = [
    'runtime/node.exe',
    'dll/WCDB.dll',
    'dll/wcdb_api.dll',
    'dll/SDL2.dll',
    'dll/wx_key.dll',
    'scripts/wcdb_server.js',
    'scripts/wcdb_server.py',
    'scripts/wx_db_reader.py',
    'scripts/get_key.js',
    'scripts/decrypt_image.js',
    'scripts/node_modules/koffi',
    'scripts/node_modules/fzstd',
    'resources/native/weflow-image-native-win32-x64.node',
    '_internal/rapidocr/config.yaml',
    '_internal/rapidocr/default_models.yaml',
    '_internal/chatfolio_assistant/wxp-plugin.json',
    *(f'resources/ocr/{Path(name).name}' for name, _ in MODEL_ASSETS.values()),
]

HIDDEN_IMPORTS = [
    'wcdb_server', 'scripts.wx_db_reader', 'media_resolver', 'image_decoder', 'packed_info_parser',
    'logger', 'html_exporter', 'pdf_exporter', 'csv_exporter', 'excel_exporter',
    'message_content', 'batch_export', 'index_exporter', 'ai_exporter', 'md_exporter',
    'incremental_export', 'file_attachments', 'ai_prompt',
    'fpdf', 'fpdf.fonts', 'openpyxl', 'PIL', 'Crypto.Cipher.AES',
]


def log(msg):
    print(msg, flush=True)


def find_kernel(explicit):
    if explicit:
        if not os.path.isdir(explicit):
            raise SystemExit(f'指定的内核目录不存在: {explicit}')
        return explicit
    for c in KERNEL_CANDIDATES:
        c = os.path.abspath(c)
        if os.path.isdir(os.path.join(c, 'runtime')) or os.path.isdir(os.path.join(c, 'dll')):
            return c
    raise SystemExit(
        '找不到原版 WeChatExport 目录（需要它的 runtime/dll/resources）。\n'
        '请用 --kernel 指定，例如:\n'
        r'  python build_dist_plus.py --kernel "C:\Tools\WeChatExport"')


def copy_runtime(kernel):
    log('\n[2] 复制运行时（node / dll / resources）...')
    os.makedirs(DIST, exist_ok=True)

    # node.exe
    src = os.path.join(kernel, 'runtime', 'node.exe')
    if not os.path.exists(src):
        raise SystemExit(f'缺少 node.exe: {src}')
    dst_dir = os.path.join(DIST, 'runtime')
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copy2(src, dst_dir)
    log('  [OK] runtime/node.exe')
    for f in ('msvcp140.dll', 'msvcp140_1.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'):
        p = os.path.join(kernel, 'runtime', f)
        if os.path.exists(p):
            shutil.copy2(p, dst_dir)

    # dll
    dll_dst = os.path.join(DIST, 'dll')
    os.makedirs(dll_dst, exist_ok=True)
    for f in ('WCDB.dll', 'wcdb_api.dll', 'SDL2.dll', 'wx_key.dll'):
        p = os.path.join(kernel, 'dll', f)
        if not os.path.exists(p):
            raise SystemExit(f'缺少内核 DLL: {p}')
        shutil.copy2(p, dll_dst)
    log('  [OK] dll/ (WCDB, wcdb_api, SDL2, wx_key)')

    # resources（原生图片解密模块 + ffmpeg）
    res_src = os.path.join(kernel, 'resources')
    res_dst = os.path.join(DIST, 'resources')
    if os.path.isdir(res_src):
        if os.path.isdir(res_dst):
            shutil.rmtree(res_dst)
        shutil.copytree(res_src, res_dst)
        log('  [OK] resources/')
    else:
        raise SystemExit(f'缺少 resources 目录: {res_src}')



def copy_ocr_models():
    log('  [OCR] 添加本机识别模型...')
    bundled = Path(DIST) / 'resources' / 'ocr'
    bundled.mkdir(parents=True, exist_ok=True)
    cache = Path(BUILD) / 'ocr-models'
    cache.mkdir(parents=True, exist_ok=True)
    local = os.environ.get('WXP_OCR_MODEL_DIR')

    def verified(path, digest):
        if not path.is_file():
            return False
        with path.open('rb') as stream:
            return file_digest(stream, sha256).hexdigest() == digest

    for relative, digest in MODEL_ASSETS.values():
        name = Path(relative).name
        source = Path(local) / name if local else cache / name
        if not verified(source, digest):
            source = cache / name
        if not verified(source, digest):
            for opener in (build_opener(), build_opener(ProxyHandler({}))):
                temporary = None
                try:
                    with opener.open(MODEL_BASE_URL + relative, timeout=25) as response, NamedTemporaryFile(
                        dir=cache, prefix='.ocr-', delete=False
                    ) as stream:
                        temporary = Path(stream.name)
                        shutil.copyfileobj(response, stream)
                    if not verified(temporary, digest):
                        raise ValueError(f'OCR 模型 SHA256 不匹配：{name}')
                    temporary.replace(source)
                    break
                except (URLError, OSError):
                    continue
                finally:
                    if temporary:
                        temporary.unlink(missing_ok=True)
            else:
                raise SystemExit(f'无法下载 OCR 模型 {name}，可用 WXP_OCR_MODEL_DIR 指定已下载的模型目录。')
        shutil.copy2(source, bundled / name)
    log('  [OK] PP-OCRv5 mobile（离线）')


def copy_scripts():
    log('\n[3] 复制内核脚本与 node 依赖...')
    dst = os.path.join(DIST, 'scripts')
    os.makedirs(dst, exist_ok=True)
    for f in ('wcdb_server.js', 'wcdb_server.py', 'wx_db_reader.py', 'wechat_locations.py',
              'get_key.js', 'decrypt_image.js'):
        src = os.path.join(ROOT, 'scripts', f)
        if os.path.exists(src):
            shutil.copy2(src, dst)
    # node_modules（koffi / fzstd / @koromix）
    nm_src = os.path.join(ROOT, 'scripts', 'node_modules')
    nm_dst = os.path.join(dst, 'node_modules')
    if os.path.isdir(nm_src):
        if os.path.isdir(nm_dst):
            shutil.rmtree(nm_dst)
        shutil.copytree(nm_src, nm_dst)
        log('  [OK] scripts/ + node_modules/')
    else:
        raise SystemExit(
            f'缺少 node_modules: {nm_src}\n'
            '请先从原版发布包复制：\n'
            r'  xcopy /E /I "C:\Tools\WeChatExport\scripts\node_modules" '
            r'"scripts\node_modules"')


def copy_exporters():
    log('\n[4] 复制导出器源码（便于排查问题/二次修改）...')
    src = os.path.join(ROOT, 'exporters')
    dst = os.path.join(DIST, 'exporters')
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    log('  [OK] exporters/')


def copy_ofm_runtime(directory):
    root = Path(directory).resolve()
    paths = ('node.exe', 'LICENSE-node', 'LICENSE', 'package.json', 'src',
             'scripts/standalone-third-party.txt', 'packages/standalone/package.json',
             'packages/standalone/service.mjs', 'packages/standalone/management.mjs',
             'packages/standalone/login-terminal.mjs', 'packages/standalone/open-external.mjs',
             'packages/standalone/eac.mjs', 'packages/standalone/channels',
             'packages/standalone/web', 'vendor/channel-pack/LICENSE',
             'vendor/channel-pack/NOTICE.md', 'vendor/channel-pack/qoder-auth-wasm.wasm')
    missing = [name for name in paths if not (root / name).exists()]
    if missing:
        raise SystemExit(f'内置 OFM 发布组件不完整：{", ".join(missing)}')
    manifest = json.loads((root / 'packages/standalone/package.json').read_text(encoding='utf-8'))
    if manifest.get('version') != '2.5.4':
        raise SystemExit('内置 OFM 需要经过验证的 2.5.4 独立版运行文件。')
    runtime = Path(DIST) / 'runtime' / 'ofm'
    for name in paths:
        source, target = root / name, runtime / name
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    log('  [OK] OFM 独立服务及 Node 运行组件')


def verify_dist():
    log('\n[6] 校验发布包完整性...')
    required = [*REQUIRED, f'{APP_NAME}.exe', '_internal/PySide6/Qt6Widgets.dll',
                '_internal/support/LICENSE-upstream-GPLv3']
    legacy_root = {'启动工具.bat', '使用说明.md', 'AI提示词.txt', 'icon.ico', 'LICENSE-upstream-GPLv3'}
    if legacy_root.intersection(os.listdir(DIST)):
        raise SystemExit('请为精简版指定一个全新的输出目录。')
    missing = [r for r in required if not os.path.exists(os.path.join(DIST, r))]
    if missing:
        for m in missing:
            log(f'  [缺失] {m}')
        raise SystemExit('发布包不完整，缺少上面的文件。')
    log(f'  [OK] 必需文件齐全（{len(required)} 项）')

    # 发布包只包含程序文件。
    for junk, why in (('.ui_settings', '用户设置（含私人路径）'),
                      ('会话标签.json', '用户自己打的会话标签'),
                      ('data', '用户导出内容'),
                      ('.boot.log', '启动期插桩日志')):
        p = os.path.join(DIST, junk)
        if os.path.exists(p):
            raise SystemExit(f'发布包里残留 {junk}（{why}）。请指定一个全新的输出目录。')

    total = 0
    for dp, _dn, fns in os.walk(DIST):
        for f in fns:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    log(f'  发布包大小: {total // 1024 // 1024} MB')
    log(f'  发布包路径: {DIST}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--kernel', default='', help='原版 WeChatExport 目录（取运行时用）')
    ap.add_argument('--ofm-runtime', default='', help='已验证的 OFM 2.5.4 和 Node 运行组件目录')
    ap.add_argument('--assistant-source', type=Path, default=Path(ROOT).parent / 'Chatfolio-Chat-Assistant',
                    help='群聊助手仓库目录，默认查找同级的 Chatfolio-Chat-Assistant')
    ap.add_argument('--skip-build', action='store_true', help='跳过 PyInstaller，只组装目录')
    ap.add_argument('--out', default='',
                    help='输出目录（默认 dist\\Chatfolio）。'
                         '旧版本的程序还开着时 exe 会被锁住，用这个打到别处')
    ap.add_argument('--console', action='store_true',
                    help='打成带控制台的 exe（排查"窗口不出现"这类问题时用，'
                         '能直接看到 Python 的报错）')
    args = ap.parse_args()
    assistant_source = args.assistant_source.resolve()
    assistant_package = assistant_source / 'chatfolio_assistant'
    if not args.skip_build and not all((assistant_package / name).is_file() for name in
                                       ('__init__.py', 'engine.py', 'wxp-plugin.json')):
        ap.error('未找到完整的群聊助手源码，请用 --assistant-source 指定助手仓库目录。')

    # 输出目录可以整体搬走：旧 exe 正在运行（用户还在测）时不能原地覆盖
    global DIST
    if args.out:
        DIST = os.path.abspath(args.out)
    BUILD = os.path.join(os.path.dirname(DIST), '_build_' + os.path.basename(DIST))

    kernel = find_kernel(args.kernel)
    log('=' * 60)
    log(f'构建 {APP_NAME}')
    log(f'内核目录: {kernel}')
    log(f'输出目录: {DIST}')
    log('=' * 60)

    # 清理：build 目录和旧的 dist exe 都必须删干净。
    # 曾经因为没删旧 exe + PyInstaller 复用缓存，产出一个"能启动但界面是上一版"
    # 的包（表现为：窗口一直不出现、进程却活着），排查了很久。
    for d in (BUILD,):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
    old_exe = os.path.join(DIST, f'{APP_NAME}.exe')
    if os.path.exists(old_exe):
        try:
            os.remove(old_exe)
            log(f'  [清理] 删除旧 exe')
        except OSError as e:
            raise SystemExit(
                f'无法删除旧 exe（可能程序还在运行）：{old_exe}\n{e}\n'
                '请先关闭正在运行的 WeChatExportPlus 再重新构建，'
                '或者用 --out 打到另一个目录。')

    if not args.skip_build:
        log('\n[1] PyInstaller 打包 GUI...')
        stage = os.path.join(BUILD, 'bundle')
        cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir']
        # ⚠️ --windowed 是正式形态；排查"窗口不出现"这类问题时用 --console，
        #    报错才会出现在控制台上（windowered 版会把 traceback 吞掉）。
        updater_dir = Path(BUILD) / 'updater'
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
                        '--name', 'Chatfolio-Update-Windows', '--distpath', str(updater_dir),
                        '--workpath', str(updater_dir / 'build'), '--specpath', str(updater_dir),
                        os.path.join(ROOT, 'chatfolio_update_tool.py')], cwd=ROOT, check=True)
        cmd += ['--console'] if args.console else ['--windowed']
        cmd += ['--name', APP_NAME,
                '--distpath', stage,
                '--workpath', BUILD,
                '--specpath', BUILD,
                '--paths', ROOT,
                '--paths', str(assistant_source),
                '--paths', os.path.join(ROOT, 'scripts'),
                '--paths', os.path.join(ROOT, 'runtime', 'python'),
                '--paths', os.path.join(ROOT, 'exporters'),
                '--paths', os.path.join(ROOT, 'gui'),
                '--icon', os.path.join(ROOT, 'gui', 'theme_assets', 'cream', 'app.ico'),
                '--add-data', f"{Path(ROOT) / 'gui' / 'desktop_icon.ico'}:gui",
                '--add-data', f"{updater_dir / 'Chatfolio-Update-Windows.exe'}:update",
                '--add-data', f"{assistant_package / 'wxp-plugin.json'}:chatfolio_assistant",
                '--add-data', f"{Path(ROOT) / 'gui' / 'theme_assets'}:gui/theme_assets"]
        # 开发期 ROOT 下可能有指向内核大目录的 junction（runtime/dll/electron/resources），
        # 明确排除掉，避免 PyInstaller 顺着链接把几百 MB 的二进制塞进 exe。
        for name in ('runtime', 'dll', 'electron', 'resources', 'tests', 'tasks', 'tkinter',
                     'cryptography', 'torch', 'paddle', 'openvino', 'MNN', 'tensorrt',
                     'scipy', 'pandas', 'matplotlib', 'sklearn', 'transformers', 'sqlalchemy',
                     'numba', 'llvmlite', 'pyarrow',
                     *(f'rapidocr.inference_engine.{engine}' for engine in
                       ('pytorch', 'paddle', 'openvino', 'mnn', 'tensorrt'))):
            cmd += ['--exclude-module', name]
        rapidocr = find_spec('rapidocr')
        if not rapidocr or not rapidocr.origin or not find_spec('onnxruntime'):
            raise SystemExit('缺少 OCR 依赖。请先执行 python -m pip install -r requirements.txt。')
        for h in HIDDEN_IMPORTS:
            cmd += ['--hidden-import', h]
        for name in ('config.yaml', 'default_models.yaml'):
            cmd += ['--add-data', f'{Path(rapidocr.origin).parent / name}:rapidocr']
        cmd += ['--copy-metadata', 'rapidocr', '--copy-metadata', 'onnxruntime']
        cmd.append(os.path.join(ROOT, 'windows_app.py'))
        subprocess.run(cmd, cwd=ROOT, check=True)
        shutil.copytree(os.path.join(stage, APP_NAME), DIST, dirs_exist_ok=True)
        # OCR uses still images; OpenCV's optional FFmpeg video plug-ins are unused.
        for plugin in (Path(DIST) / '_internal' / 'cv2').glob('opencv_videoio_ffmpeg*_64.dll'):
            plugin.unlink()
        log('  [OK] exe 打包完成')
    else:
        log('\n[1] 跳过 PyInstaller')

    copy_runtime(kernel)
    if args.ofm_runtime:
        copy_ofm_runtime(args.ofm_runtime)
    copy_ocr_models()
    copy_scripts()
    copy_exporters()
    log('\n[5] 整理随附文档与导出模板...')
    support = Path(DIST) / '_internal' / 'support'
    support.mkdir(parents=True, exist_ok=True)
    for filename in ('使用说明.md', 'LICENSE-upstream-GPLv3', 'AI提示词.txt'):
        source = Path(ROOT) / filename
        if source.is_file():
            shutil.copy2(source, support / filename)
    verify_dist()

    log('\n完成。可以把整个输出文件夹拷到任意位置，')
    log(f'双击 {APP_NAME}.exe 即可运行。')


if __name__ == '__main__':
    main()
