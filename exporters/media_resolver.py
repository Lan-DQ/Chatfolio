# -*- coding: utf-8 -*-
"""媒体解析编排器"""
import base64
import os
import sys
from datetime import datetime
from packed_info_parser import parse_image_info
from image_decoder import decrypt_dat
from logger import info as log_info


class MediaResolver:
    def __init__(self, wcdb_client, cache_dir: str, xor_key: int = 0, aes_key: str = "",
                 data_dir: str = '', log_func=None):
        self.wcdb = wcdb_client
        self.cache_dir = cache_dir
        self.xor_key = xor_key
        self.aes_key = aes_key
        self.data_dir = data_dir
        self.log = log_func or (lambda msg: None)
        # 批量原生解密的缓存：{dat_path: (ext, b64)}。命中就完全不起 node 进程。
        self._native_cache = {}
        # 已经对哪些目录做过批量解密（避免同一目录反复批处理）
        self._native_batch_tried = set()

    def resolve_images(self, messages: list, session_wxid: str, try_native: bool = True) -> list:
        """Resolve only requested messages, with one native pass per bounded batch."""
        enriched = list(messages)
        image_indices = (i for i, msg in enumerate(messages) if int(msg.get('local_type', 0) or 0) == 3)
        from itertools import islice
        img_count = ok = 0
        while indices := list(islice(image_indices, 12)):
            native = {}
            for i in indices:
                msg = enriched[i]
                try:
                    path, key = self._image_location(msg)
                    if not path:
                        continue
                    try:
                        ext, data = decrypt_dat(path, self.xor_key, key)
                    except (ValueError, OSError):
                        if try_native:
                            native.setdefault(path, []).append(i)
                    else:
                        enriched[i] = self._record(msg, ext, base64.b64encode(data).decode('ascii'))
                        ok += 1
                except (ValueError, OSError) as exc:
                    self.log(f"图片路径或解密失败 {type(exc).__name__}")
            if native:
                resolved = self._decrypt_paths(list(native))
                for path, indices_for_path in native.items():
                    ext, b64 = resolved.get(path, ('', ''))
                    if ext and b64:
                        for i in indices_for_path:
                            enriched[i] = self._record(enriched[i], ext, b64)
                            ok += 1
            img_count += len(indices)
        self.log(f"图片: {img_count} 张, 成功 {ok} 张")
        log_info("图片", f"{img_count} 张, 成功 {ok} 张")
        return enriched

    @staticmethod
    def _record(msg, ext, b64):
        return {**msg, 'image_data': b64, 'image_ext': ext}

    def _image_location(self, msg):
        info = parse_image_info(msg)
        md5, alt = info.get('md5') or '', info.get('alt_md5') or ''
        filename = info.get('dat_name') or ''
        if not md5 and not filename and not alt:
            return '', ''
        table = msg.get('table_name') or ''
        table_hash = table[4:] if table.startswith('Msg_') else ''
        timestamp = msg.get('create_time', '')
        path = self._find_dat(md5, filename, table_hash, timestamp) if md5 or filename else ''
        if not path and alt and alt != md5:
            path = self._find_dat(alt, alt + '.dat', table_hash, timestamp)
        return path, info.get('aeskey') or self.aes_key

    def _find_dat(self, md5: str, dat_name: str, table_hash: str, create_time: str) -> str:
        base = os.path.splitext(os.path.basename(dat_name or md5 or ''))[0].lower()
        if not base or not all(c in '0123456789abcdef_' for c in base):
            return ''

        # 1. WCDB API
        if md5:
            try:
                r = self.wcdb.resolve_image(md5)
                self.log(f"图片: WCDB resolve_image({md5[:12]}...) 返回 {type(r).__name__}: {str(r)[:200]}")
                for p in [r.get('path','') if isinstance(r,dict) else '',
                          r[0].get('path','') if isinstance(r,list) and len(r)>0 and isinstance(r[0],dict) else '']:
                    if p and os.path.exists(p):
                        self.log(f"图片: WCDB 返回的路径存在: {p}")
                        return p
            except Exception as e:
                self.log(f"图片: WCDB resolve_image 异常: {e}")

        # 2. 文件系统: 微信 v4 路径 msg/attach/{hash}/{date}/Img/{md5}.dat
        if self.data_dir and base:
            path = self._search_v4(self.data_dir, base, table_hash, create_time)
            if path: return path

            # 3. 兜底: 递归搜索整个 account 目录
            path = self._search_bruteforce(self.data_dir, base)
            if path: return path

        return ''

    def _search_v4(self, data_dir: str, name_base: str, table_hash: str, create_time: str) -> str:
        """按微信 v4 目录结构搜索"""
        account_dirs = []
        if os.path.basename(data_dir).startswith('wxid_'):
            account_dirs = [data_dir]
        elif os.path.isdir(data_dir):
            try:
                for e in os.listdir(data_dir):
                    if e.startswith('wxid_') and os.path.isdir(os.path.join(data_dir, e)):
                        account_dirs.append(os.path.join(data_dir, e))
            except: pass

        for ad in account_dirs:
            attach_dir = os.path.join(ad, 'msg', 'attach')
            if not os.path.isdir(attach_dir):
                self.log(f"图片: {attach_dir} 不存在")
                continue

            self.log(f"图片: 搜索目录 {attach_dir}")

            if table_hash:
                hash_dir = os.path.join(attach_dir, table_hash)
                self.log(f"图片: 搜索 table_hash={table_hash} -> {hash_dir}")
                if os.path.isdir(hash_dir):
                    if create_time:
                        try:
                            month = datetime.fromtimestamp(int(create_time)).strftime('%Y-%m')
                        except (ValueError, OverflowError, OSError):
                            month = ''
                        if month:
                            for suffix in ('_h.dat', '.dat', '_t.dat'):
                                candidate = os.path.join(hash_dir, month, 'Img', name_base + suffix)
                                if os.path.isfile(candidate):
                                    return candidate
                    p = self._find_in_attach(hash_dir, name_base)
                    if p: return p
                else:
                    self.log(f"图片: {hash_dir} 不存在")

            # 兜底: 搜所有子目录
            try:
                for h in os.listdir(attach_dir):
                    if len(h) == 32:
                        self.log(f"图片: 尝试 hash={h}")
                        p = self._find_in_attach(os.path.join(attach_dir, h), name_base)
                        if p: return p
            except: pass

        return ''

    def _find_in_attach(self, hash_dir: str, name_base: str) -> str:
        try:
            for month_dir in os.listdir(hash_dir):
                img_dir = os.path.join(hash_dir, month_dir, 'Img')
                if not os.path.isdir(img_dir):
                    continue

                # 只匹配 name_base 的文件，按优先级: HD > 完整文件 > 缩略图
                hd_path = full_path = thumb_path = None
                for f in os.listdir(img_dir):
                    fl = f.lower()
                    if not fl.endswith('.dat') or fl[:-4].removesuffix('_h').removesuffix('_t') != name_base:
                        continue
                    f_base = fl[:-4]
                    if any(f_base.endswith(s) for s in ['_b', '_w', '_l', '_c']):
                        continue
                    fp = os.path.join(img_dir, f)
                    # 按后缀判断，兼容 _h.dat 和 .dat (无后缀=完整文件)
                    if f_base.endswith('_h'):
                        hd_path = fp
                    elif f_base.endswith('_t'):
                        thumb_path = fp
                    elif len(f_base) == 32 or not any(f_base.endswith(s) for s in ['_h','_t']):
                        full_path = fp
                    else:
                        full_path = fp  # 兜底

                best = hd_path or full_path or thumb_path
                if best:
                    self.log(f"图片: 匹配 {os.path.basename(best)} ({os.path.getsize(best)}B)")
                    return best
        except: pass
        return ''

    def _decrypt_with_native(self, filepath: str) -> tuple:
        """解密 .dat 文件（Rust 原生模块，经 node）。

        ⚠️ 2026-09-15 改成**批量**：旧实现是"一张图起一个 node 进程"，每次都重新
        require koffi、重新加载原生模块、重新 load(wx_key.dll) 取 code —— 用户实测
        400 张图要十几分钟。现在首次调用会把这个目录（及其子目录）里的 .dat **一次
        批处理掉**，之后全部命中缓存；一次 node 调用只付一次启动开销。
        另一个好处：不再一图一进程，孤儿进程风险一起消掉。
        """
        # 1) 先查批量缓存
        try:
            hit = self._native_cache.get(filepath)
        except Exception:
            hit = None
        if hit is not None:
            return hit
        # 2) 没命中 → 对这个目录做一次批量解密，再查
        if not getattr(self, '_native_batch_tried', None):
            self._native_batch_tried = set()
        try:
            folder = os.path.dirname(filepath)
            if folder and folder not in self._native_batch_tried:
                self._native_batch_tried.add(folder)
                self._decrypt_batch_in_dir(folder)
                hit = self._native_cache.get(filepath)
                if hit is not None:
                    return hit
        except Exception:
            pass
        # 3) 批量没覆盖到（例如文件不在那个目录）→ 退回单文件一次
        try:
            return self._decrypt_one_with_native(filepath)
        except Exception:
            return ('', '')

    def _decrypt_batch_in_dir(self, folder: str, limit: int = 300) -> int:
        """把这个目录（含子目录，最多往下 3 层）里的 .dat 一次性交给 node 批处理。

        为什么限制范围/数量：微信数据目录里 .dat 可能上万，全量批处理会拖慢首次导出。
        实测同目录的图片通常在同一批里，取 300 张做"预热"收益最大、代价可控；
        超出部分会走后面的单文件兜底。
        返回成功解出的张数。
        """
        import subprocess, json as _json
        node = self._find_node()
        if not node:
            return 0
        scripts_dir = os.path.join(self._base(), 'scripts')
        helper = os.path.join(scripts_dir, 'decrypt_image.js')
        if not os.path.exists(helper):
            return 0
        paths = []
        base_depth = folder.rstrip('\\/').count(os.sep)
        try:
            for dp, dns, fns in os.walk(folder):
                if dp.count(os.sep) - base_depth >= 3:
                    dns[:] = []          # 不再往下钻
                for fn in fns:
                    if fn.lower().endswith('.dat'):
                        paths.append(os.path.join(dp, fn))
                        if len(paths) >= limit:
                            break
                if len(paths) >= limit:
                    break
        except OSError:
            return 0
        resolved = self._decrypt_paths(paths)
        self._native_cache.update(resolved)
        return sum(bool(image[0]) for image in resolved.values())

    @staticmethod
    def _base():
        return os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))

    def _decrypt_paths(self, paths):
        import json
        import subprocess
        if not paths:
            return {}
        node = self._find_node()
        scripts_dir = os.path.join(self._base(), 'scripts')
        helper = os.path.join(scripts_dir, 'decrypt_image.js')
        if not node or not os.path.isfile(helper):
            return {}
        try:
            request = json.dumps({'dataDir': self.data_dir, 'paths': paths}).encode('utf-8')
            result = subprocess.run([node, helper, '--batch'], input=request, capture_output=True,
                                    timeout=max(30, len(paths) * 3), cwd=scripts_dir,
                                    creationflags=0x08000000 if os.name == 'nt' else 0)
            resolved = {}
            for line in result.stdout.splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if file := rec.get('path'):
                    resolved[file] = ((rec['ext'], rec['b64']) if rec.get('ok') and rec.get('b64') else ('', ''))
            return resolved
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"图片原生解密失败 {type(exc).__name__}")
            return {}

    def _find_node(self) -> str:
        """找 node/runtime。包内优先自带的 runtime\\node.exe。"""
        import shutil
        base = self._base()
        for p in (os.path.join(base, 'runtime', 'node.exe'),
                  os.path.join(base, 'APP', 'WeChatExport', 'runtime', 'node.exe')):
            if os.path.exists(p):
                return p
        return shutil.which('node') or shutil.which('node.exe') or ''

    def _decrypt_one_with_native(self, filepath: str) -> tuple:
        """单文件兜底（批量用不上时才走这里）。"""
        import subprocess
        node = self._find_node()
        if not node:
            return ('', '')
        scripts_dir = os.path.join(self._base(), 'scripts')
        helper = os.path.join(scripts_dir, 'decrypt_image.js')
        if not os.path.exists(helper):
            return ('', '')
        try:
            startupinfo = None
            if hasattr(subprocess, 'STARTUPINFO'):
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0  # SW_HIDE
            result = subprocess.run([node, helper, filepath],
                capture_output=True, timeout=5, cwd=scripts_dir,
                startupinfo=startupinfo, creationflags=0x08000000 if os.name == 'nt' else 0)
            if result.returncode == 0 and result.stdout:
                lines = result.stdout.decode('utf-8', errors='replace').strip().split('\n', 1)
                if len(lines) == 2:
                    ext, b64 = lines[0].strip(), lines[1].strip()
                    if ext and b64:
                        return (ext, b64)
        except Exception:
            pass
        return ('', '')

    def _search_bruteforce(self, data_dir: str, name_base: str) -> str:
        """兜底: 递归搜索整个 account 目录"""
        account_dirs = []
        if os.path.basename(data_dir).startswith('wxid_'):
            account_dirs = [data_dir]
        elif os.path.isdir(data_dir):
            try:
                for e in os.listdir(data_dir):
                    if e.startswith('wxid_'):
                        account_dirs.append(os.path.join(data_dir, e))
            except: pass

        for ad in account_dirs:
            for root, dirs, files in os.walk(ad):
                # 限制搜索深度
                if root.replace(ad, '').count(os.sep) > 6:
                    dirs.clear(); continue
                for f in files:
                    fl = f.lower()
                    if fl.endswith('.dat') and fl[:-4].removesuffix('_h').removesuffix('_t') == name_base:
                        return os.path.join(root, f)
        return ''
