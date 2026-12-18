# 来源：本地已验证项目 wechatauto/media.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
# 源自wechatauto-replica，Apache-2.0；仅保留本机图片/视频读取方法闭包，移除GUI操作方法。
# -*- coding: utf-8 -*-
"""微信 4.x 媒体文件读取与下载（图片解密、语音、视频、文件）。

与 :mod:`wechatauto.db` 配合使用：``db`` 提供解密后的消息行（含 local_type、
server_id、packed_info），本模块负责把媒体内容从本地取回/解密/落地。

支持的媒体（local_type 见 :data:`wechatauto.db.MSG_TYPE_NAMES`）::

    local_type 3   图片     → 会话目录 msg/attach/<会话md5>/<YYYY-MM>/Img/<md5>.dat
    local_type 34  语音     → message/media_0.db VoiceInfo.voice_data（SILK 二进制）
    local_type 43  视频     → msg/video/<YYYY-MM>/<id>.mp4（未落地时返回 None）
    local_type 49 / (6<<32)|49 文件 → msg/file/<YYYY-MM>/<原文件名>，原名优先取
                            文件消息 XML，兼容资源库中的旧版纯文件名

图片加密（v2 格式，本库已在本机验证）::

    结构: [6B sig 07 08 56 32 08 07][4B aes_size LE][4B xor_size LE][1B pad]
          [aes 密文(ECB, PKCS7, 对齐 16B)][raw 明文][xor 密文]

    - AES 密钥: 16 字节 ASCII（字母/数字），仅在 Weixin.exe 进程内存中。
      通过 AES-ECB 解首块密文、校验 JPEG/PNG 魔数反推出（内存正则扫描）。
    - XOR 密钥: 单字节，等于 cfgDword 低字节（本机 2026-09-19 实测
      295/295 个 Sns 缓存容器与聊天 .dat 一致）；拿不到 cfg 时才退回
      缩略图尾部统计反推（``key = tail[0] ^ 0xFF``）。
    - 尾部页脚: Sns 缓存有 189/295 个容器在 ``FF D9`` 之后还追加 24 字节
      页脚，所以「明文末尾 == FF D9」不能当硬判据，解密后按结束标记裁剪。

用法::

    from chatloom.application.chat_reader import WeChatDB, MediaDownloader
    db = WeChatDB()
    md = MediaDownloader(db)
    md.download_media(chat_user, msg_row["local_id"])   # 按类型自动分发
"""

from __future__ import annotations

import ctypes
import glob
import hashlib
import html
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import wave
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple
from chatloom.infrastructure.logging import wxlog

V1_MAGIC = b"\x07\x08\x05\x56\x02\x05"
V2_MAGIC = b"\x07\x08\x56\x32\x08\x07"
V1_HEADER_SZ = 22  # 6B sig + 16B xor key
AES16_RE = re.compile(rb"[0-9a-zA-Z]{16,32}")
DEFAULT_SAVE_PATH = os.path.join(os.path.expanduser("~"), "Documents", "wechatauto_media")
# 49 是旧版文件码；复合应用消息只接受 subtype=6，不能把链接/引用也当文件。
_FILE_TYPES = (49, (6 << 32) | 49)
# 合并转发（聊天记录卡片）：appmsg subtype 19。内嵌 recordinfo 里 datatype=8 的
# 文件项带原文件名（datatitle）与 fullmd5/datasize，微信打开过即落在
# msg/file/<YYYY-MM>/<原文件名>（与普通文件同构），可按名导出。
FORWARD_TYPE = (19 << 32) | 49


def _jpeg_like(pt: bytes) -> bool:
    # JPEG: SOI 之后必须是合法段标记。只查前 3 字节会让原始字节滑窗
    # 命中大量假阳性（ff d8 ff + 随机字节）。真 key 解出的是 JFIF/Exif。
    if pt[:3] == b"\xff\xd8\xff":
        if pt[3] == 0xE0 and pt[5:10] == b"JFIF\x00":
            return True
        if pt[3] == 0xE1 and pt[5:10] == b"Exif\x00\x00":
            return True
        # 其余合法段标记，配合后续 00 长度高字节再收一层
        if pt[3] in (0xE0, 0xE1, 0xE2, 0xDB, 0xC0, 0xC2, 0xDA, 0xEE) and pt[4] == 0:
            return True
        return False
    return (
        pt[:4] in (b"\x89PNG", b"GIF8", b"RIFF")
        or pt[:4] == b"wxgf"  # 微信动画表情容器
    )


def aligned_aes_block_size(aes_size: int) -> int:
    return aes_size + (16 - aes_size % 16) if aes_size % 16 else aes_size + 16


def _aes_key_bytes(key: str) -> bytes:
    """密钥字符串还原成 16 字节。raw key 用 latin-1 存，不能走 UTF-8。"""
    data = key.encode("latin-1")
    return data[:16] if len(data) >= 16 else data.ljust(16, b"\x00")


def _clean_account_id(name: str) -> str:
    """账号目录名去掉 ``_xxxx`` 后缀（如 wxid_abc_236a → wxid_abc）。"""
    if "_" in name:
        base, suffix = name.rsplit("_", 1)
        if (len(base) >= 8 and len(suffix) >= 4
                and all(c in "0123456789abcdefABCDEF" for c in suffix)):
            return base
    return name


def _kvcomm_codes(db) -> List[int]:
    """从 kvcomm 的 ``key_<code>_*.statistic`` 文件名读取候选 cfgDword（纯文件）。

    微信会在 ``%APPDATA%/Tencent/xwechat/net*/kvcomm`` 或账号目录附近写入这些
    统计文件；文件名里第一段数字即 cfgDword（4.2.1.52 实测与图片密钥派生一致）。
    按修改时间倒序返回去重后的整数候选，供上层逐个派生并用真实图片密文验证。
    """
    dirs = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = os.path.join(appdata, "Tencent", "xwechat")
        if os.path.isdir(base):
            try:
                for entry in os.scandir(base):
                    if not entry.is_dir():
                        continue
                    for rel in ("kvcomm", os.path.join("net", "kvcomm"),
                                os.path.join("ilink", "kvcomm")):
                        p = os.path.join(entry.path, rel)
                        if os.path.isdir(p):
                            dirs.append(p)
            except OSError:
                pass
            direct = os.path.join(base, "kvcomm")
            if os.path.isdir(direct):
                dirs.append(direct)
    for anchor in (getattr(db, "db_dir", None), getattr(db, "account_dir", None)):
        if not anchor:
            continue
        parent = os.path.dirname(os.path.abspath(anchor))
        for rel in ("kvcomm", os.path.join("net", "kvcomm"),
                    os.path.join("ilink", "kvcomm")):
            p = os.path.join(parent, rel)
            if os.path.isdir(p):
                dirs.append(p)
    entries = []
    seen = set()
    for d in dict.fromkeys(dirs):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            if not (fn.startswith("key_") and fn.endswith(".statistic")):
                continue
            rest = fn[len("key_"):]
            code_txt = rest.split("_", 1)[0]
            if not code_txt.isdigit():
                continue
            code = int(code_txt)
            if code in seen:
                continue
            seen.add(code)
            try:
                mtime = os.path.getmtime(os.path.join(d, fn))
            except OSError:
                mtime = 0
            entries.append((mtime, code))
    entries.sort(reverse=True)
    return [code for _, code in entries]


# Sns 缓存容器会在图片结束标记之后再追加一段页脚（实测 24 字节）。只按
# 「明文末尾 == FF D9」判定密钥，会让这类容器退回错误密钥并留下坏尾。
_FOOTER_MAX = 32

_IMG_END_MARK = (
    (b"\xff\xd8", b"\xff\xd9"),
    (b"\x89PNG\r\n\x1a\n", b"\x49\x45\x4e\x44\xae\x42\x60\x82"),
)


def strip_container_footer(plain: bytes) -> Tuple[bytes, int]:
    """按图片结束标记裁掉尾部页脚，返回 (明文, 被裁掉的字节数)。"""
    for soi, end in _IMG_END_MARK:
        if not plain.startswith(soi) or len(plain) <= len(end):
            continue
        if plain.endswith(end):
            return plain, 0
        i = plain.rfind(end)
        if i > 0 and len(plain) - i - len(end) <= _FOOTER_MAX:
            return plain[:i + len(end)], len(plain) - i - len(end)
    return plain, 0


class ImageKeyUnavailable(RuntimeError):
    """本次没有找到可验证的图片密钥。"""


def _find_silkdec() -> Optional[str]:
    """定位 SILK 解码器 silkdec.exe（微信语音转 PCM 用）。

    查找顺序：环境变量 WECHATAUTO_SILKDEC → 包内 wechatauto/bin/silkdec.exe → PATH。
    找不到返回 None（调用方退回 .silk 原文件）。二进制来源与重建见
    wechatauto/bin/README.md。
    """
    env = os.environ.get("WECHATAUTO_SILKDEC")
    if env and os.path.isfile(env):
        return env
    bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "silkdec.exe")
    if os.path.isfile(bundled):
        return bundled
    return shutil.which("silkdec") or shutil.which("silkdec.exe")


class MediaDownloader:
    """微信 4.x 媒体下载器"""

    def __init__(self, db, save_dir: Optional[str] = None,
                 image_key: Optional[str] = None,
                 cfg_dword: Optional[int] = None, *,
                  image_key_scan_timeout: Optional[float] = None):
        self.db = db
        self.save_dir = save_dir or DEFAULT_SAVE_PATH
        self._image_key = image_key  # 显式注入的图片 AES 密钥
        self._cfg_dword = cfg_dword  # cfg+0x40, 派生图片密钥(最佳方案)
        self._xor_key: Optional[int] = None
        self._img_key: Optional[Tuple[str, int]] = None
        self._key_probe: Optional[bytes] = None
        self._image_key_scan_timeout = image_key_scan_timeout
        self._image_key_scan_deadline: Optional[float] = None

    @staticmethod
    def derive_image_keys(cfg_dword: int, wxid: str) -> Tuple[str, int]:
        """cfgDword 派生图片密钥(微信 4.x 最佳方案, 实测 3000/3000 验证)。

        imageXorKey = cfgDword & 0xFF
        imageAesKey = MD5(str(cfgDword) + wxid)[:16]   # 前 16 位即真 AES-128 密钥
        """
        xor_key = cfg_dword & 0xFF
        aes_key = hashlib.md5(
            ("%d" % cfg_dword + wxid).encode("utf-8")).hexdigest()[:16]
        return aes_key, xor_key

    def _derive_cfg_key(self, probe: Optional[bytes] = None) -> Optional[Tuple[str, int]]:
        """cfgDword 派生并验证; 优先显式注入, 否则用 db.cfg_dword(自动提取)。"""
        cfg_dword = self._cfg_dword
        if cfg_dword is None:
            cfg_dword = getattr(self.db, "cfg_dword", None)
        # 4.2.0.53：db.extract_image_key_seed 已解出 MD5hex32（image_digest）——
        # 存储摘要前 16 字符就是 ASCII AES key，优先于复算（复算依赖 cfgDword 精确值）。
        digest = getattr(self.db, "image_digest", None)
        if digest and re.fullmatch(r"[0-9a-f]{32}", digest):
            aes_key = digest[:16]
            xor_key = cfg_dword & 0xFF if cfg_dword else None
            if self._validate_key(aes_key, probe):
                return aes_key, (xor_key or 0)
        if not cfg_dword:
            cfg_dword = self._scan_cfg_dword(probe)
            if cfg_dword:
                # 命中后缓存，避免同一 MediaDownloader 内每张图重复扫描内存
                self._cfg_dword = cfg_dword
                try:
                    if getattr(self.db, "cfg_dword", None) is None:
                        self.db.cfg_dword = cfg_dword
                except Exception:
                    pass
        if not cfg_dword:
            return None
        aes_key, xor_key = self.derive_image_keys(cfg_dword, self.db.wxid)
        if self._validate_key(aes_key, probe):
            return aes_key, xor_key
        return None

    def _scan_cfg_dword(self, probe: Optional[bytes] = None) -> Optional[int]:
        """4.2.1.52 单例/地标链失效时，按 wxid 结构定位 cfgDword 并派生验证。

        候选须能派生出解密 probe 的 key 才算命中；只读不写。
        """
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return None
        wxid = getattr(self.db, "wxid", None)
        if not wxid:
            return None

        def validate(n: int) -> bool:
            aes_key, _ = self.derive_image_keys(n, wxid)
            return self._validate_key(aes_key, probe)

        # 0) kvcomm 离线候选：key_<code>_*.statistic 文件名即 cfgDword，纯文件毫秒级。
        #    不需要微信进程在运行，也不需要扫内存。
        for code in _kvcomm_codes(self.db):
            try:
                if validate(code):
                    return code
            except Exception:
                continue

        find_pids = getattr(self.db, "_find_weixin_pids", None)
        if not callable(find_pids):
            return None
        pids = find_pids()
        if not pids:
            return None
        from . import vendor_db as _dbmod

        for pid in pids:
            found = _dbmod.scan_cfg_dword_by_wxid(pid, wxid, validate)
            if found:
                return found
        # 结构布局不成立时的兜底：缩略图统计出 XOR 密钥(=cfgDword&0xFF)，
        # 用它在全内存 uint32 里筛候选再派生验证（不依赖脆弱的对象布局）。
        xor_key = self._get_xor_key(self._collect_templates())
        if xor_key is not None:
            for pid in pids:
                found = _dbmod.scan_cfg_dword_by_xor(pid, xor_key, validate)
                if found:
                    return found
        return None

    # ------------------------------------------------------------------
    # 图片密钥（内存扫描 + 缩略图反推）
    # ------------------------------------------------------------------
    def _probe_ct(self, dat_path: Optional[str] = None) -> bytes:
        """取一张 V2 图片的密文首块，作为密钥反测试样"""
        if dat_path is None and self._key_probe is not None:
            return self._key_probe
        if dat_path is None:
            base = os.path.join(self.db.account_dir, "msg", "attach")
            hits = glob.glob(os.path.join(base, "*", "*", "Img", "*.dat"))
        else:
            hits = [dat_path]
        for path in hits:
            try:
                with open(path, "rb") as f:
                    head = f.read(32)
            except OSError:
                continue
            # 旧格式或未下载完整的文件不能用来否定图片 AES 密钥。
            if head[:6] == V2_MAGIC and len(head) >= 31:
                self._key_probe = head[15:31]
                return self._key_probe
        return b""

    def _validate_key(self, aes_key: str, probe: Optional[bytes] = None) -> bool:
        """用真实密文首块反测密钥是否有效"""
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return False
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            dec = Cipher(algorithms.AES(_aes_key_bytes(aes_key)), modes.ECB()).decryptor()
            return _jpeg_like(dec.update(probe) + dec.finalize())
        except Exception:
            return False

    def _key_store(self) -> str:
        return os.path.join(self.db.workdir, "image_keys.json")

    def _load_persisted_key(self, probe: Optional[bytes] = None) -> Optional[str]:
        try:
            with open(self._key_store(), "r", encoding="utf-8") as f:
                saved = json.load(f)
            entry = saved.get(self.db.account)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        key = entry
        if isinstance(entry, dict):
            key = entry.get("key")
            xor = entry.get("xor")
            if isinstance(xor, int) and self._xor_key is None:
                self._xor_key = xor
        if key and self._validate_key(key, probe):
            return key
        return None

    def _persist_key(self, aes_key: str,
                     xor_key: Optional[int] = None) -> None:
        try:
            with open(self._key_store(), "r", encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError, json.JSONDecodeError):
            saved = {}
        old = saved.get(self.db.account)
        if xor_key is None and isinstance(old, dict) and old.get("key") == aes_key:
            return
        if xor_key is None:
            # 旧格式（纯字符串）：保留，回读时再按需推 XOR
            saved[self.db.account] = aes_key
        else:
            saved[self.db.account] = {"key": aes_key, "xor": int(xor_key)}
        try:
            os.makedirs(os.path.dirname(self._key_store()), exist_ok=True)
            with open(self._key_store(), "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=2)
        except OSError:
            pass

    def _collect_templates(self, limit: int = 32, keep: int = 16) -> List[str]:
        """递归收集 *_t.dat 缩略图模板: 按修改时间降序取前 keep 个"""
        base = os.path.join(self.db.account_dir, "msg", "attach")
        hits = glob.glob(os.path.join(base, "*", "*", "Img", "*_t.dat"))
        hits.sort(key=os.path.getmtime, reverse=True)
        return hits[:keep]

    def _get_xor_key(self, templates: List[str]) -> Optional[int]:
        """文件尾统计推 XOR 密钥: 缩略图明文为 JPEG, 尾部固定 FF D9。

        读每个模板最后 2 字节 (x, y), 统计出现最多的组合;
        xorKey = x ^ 0xFF 且校验 y ^ 0xD9 == xorKey 才返回。
        """
        tails: Dict[Tuple[int, int], int] = {}
        for p in templates:
            try:
                with open(p, "rb") as f:
                    f.seek(-2, 2)
                    tail = f.read(2)
            except OSError:
                continue
            if len(tail) == 2:
                tails[(tail[0], tail[1])] = tails.get((tail[0], tail[1]), 0) + 1
        for (x, y), _ in sorted(tails.items(), key=lambda kv: -kv[1]):
            key = x ^ 0xFF
            if y ^ 0xD9 == key:
                return key
        return None

    def _derive_xor_key(self, dat_path: str) -> int:
        """从同图缩略图 <md5>_t.dat 尾部 FF D9 反推单字节 XOR 密钥。

        结束标记允许出现在文件末尾之前（最多回看 ``_FOOTER_MAX`` 字节）——
        Sns 缓存在 FF D9 之后还挂着页脚，只比对末两字节会退化成错误密钥。
        """
        for cand in (
            dat_path[:-4] + "_t.dat",
            dat_path[:-4] + "_h.dat",
            dat_path,
        ):
            if not os.path.exists(cand):
                continue
            try:
                with open(cand, "rb") as f:
                    f.seek(0, 2)
                    back = min(f.tell(), 2 + _FOOTER_MAX)
                    f.seek(-back, 2)
                    tail = f.read()
            except OSError:
                continue
            for off in range(len(tail) - 1):
                key = tail[-2 - off] ^ 0xFF
                if tail[-1 - off] ^ key == 0xD9:
                    return key

        return 0x88

    def _install_xor_key(self, probe: Optional[bytes] = None) -> int:
        """账号级单字节 XOR 密钥：cfgDword 低字节(权威) → 缩略图统计 → 0x88。

        缓存到 ``self._xor_key``。逐文件猜尾部只作兜底，因为带页脚的容器
        会让尾部判据失效。
        """
        if self._xor_key is not None:
            return self._xor_key
        cfg_dword = self._cfg_dword or getattr(self.db, "cfg_dword", None)
        if cfg_dword:
            self._xor_key = cfg_dword & 0xFF
            return self._xor_key
        # 缩略图尾部统计：纯文件读取，不必为拿 xor 触发内存扫描
        stat = self._get_xor_key(self._collect_templates())
        if stat is not None:
            self._xor_key = stat
            return self._xor_key
        derived = self._derive_cfg_key(probe)
        self._xor_key = derived[1] if derived else 0x88
        return self._xor_key

    def _scan_aes_key(self, monitor: bool = False,
                      monitor_timeout: float = 120.0,
                      probe: Optional[bytes] = None) -> Optional[str]:
        """扫描 Weixin.exe 内存穷举候选密钥, AES-ECB 解密探针验证。

        候选两类模式(YARA 思路):
        - ASCII: 非字母数字 + 连续 32 个 [a-zA-Z0-9] + 非字母数字结尾,
          每候选取前 16 字节作 AES-128 key 解密探针, 明文为 JPEG SOI 命中;
        - UTF-16LE: 字母数字与 0x00 交错形式。
        """
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return None
        pids = self.db._find_weixin_pids()
        if not pids:
            return None
        deadline = time.monotonic() + max(0.0, monitor_timeout)
        if self._image_key_scan_timeout is not None:
            if self._image_key_scan_deadline is None:
                self._image_key_scan_deadline = time.monotonic() + self._image_key_scan_timeout
            deadline = min(deadline, self._image_key_scan_deadline)
        from . import vendor_db as _dbmod
        k32 = _dbmod._k32
        MBI = _dbmod._MBI

        ASCII32_RE = re.compile(rb"[^a-zA-Z0-9]([a-zA-Z0-9]{32})[^a-zA-Z0-9]")
        U16_RE = re.compile(rb"(?:[a-zA-Z0-9]\x00){32}")

        def read_mem(h, addr: int, n: int):
            buf = ctypes.create_string_buffer(n)
            br = ctypes.c_size_t(0)
            if k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n, ctypes.byref(br)) and br.value:
                return buf.raw[: br.value]
            return None

        def _try_key(key16: bytes) -> bool:
            try:
                from cryptography.hazmat.primitives.ciphers import (
                    Cipher, algorithms, modes,
                )
                pt = Cipher(algorithms.AES(key16), modes.ECB()).decryptor()
                out = pt.update(probe) + pt.finalize()
            except Exception as exc:
                wxlog.debug(f'图片密钥试解失败：{exc!r}')
                return False
            return _jpeg_like(out)

        def _candidates(buf: bytes):
            for m in ASCII32_RE.finditer(buf):
                yield m.group(1)[:16].encode() if isinstance(m.group(1), str) else m.group(1)[:16]
            for m in U16_RE.finditer(buf):
                yield bytes(b for i, b in enumerate(m.group()) if i % 2 == 0)[:16]

        def _raw_candidates(buf: bytes):
            # 4.2.1.52: key 常驻内存但是原始 16 字节, 不是 ASCII/UTF-16 文本,
            # 上面的文本正则整段漏掉。逐字节滑窗由 AES 探针定真伪, 命中率 1/2^128。
            for i in range(len(buf) - 15):
                yield buf[i:i + 16]

        def _scan_once() -> Optional[str]:
            # 保持微信进程原顺序扫描(主进程靠前, 命中率高)
            for pid in pids:
                if time.monotonic() >= deadline:
                    return None
                h = k32.OpenProcess(0x0010 | 0x0400, False, pid)
                if not h:
                    continue
                try:
                    addr = 0
                    while time.monotonic() < deadline:
                        mbi = MBI()
                        r = k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
                        if r == 0:
                            break
                        if (
                            mbi.State == 0x1000
                            and (mbi.Protect & 0xFF) & 0xE6
                            and not (mbi.Protect & 0x100)
                            and 0 < mbi.RegionSize < 0x2000000
                        ):
                            buf = read_mem(h, mbi.BaseAddress or 0, mbi.RegionSize)
                            if buf:
                                for key in _candidates(buf):
                                    if time.monotonic() >= deadline:
                                        return None
                                    if _try_key(key):
                                        return key.decode("ascii", "replace")
                                for key in _raw_candidates(buf):
                                    if time.monotonic() >= deadline:
                                        return None
                                    if _try_key(key):
                                        # 16 字节原样返回（latin-1 可逆），不是 hex：
                                        # _validate_key/decrypt_image 都按 16 字节编码密钥。
                                        return key.decode("latin-1")
                        addr = (mbi.BaseAddress or 0) + mbi.RegionSize
                finally:
                    k32.CloseHandle(h)
            return None

        found = _scan_once()
        if found or not monitor or time.monotonic() >= deadline:
            return found

        print(
            "未在微信进程内存中找到图片 AES 密钥。\n"
            "请现在打开微信，进入任意聊天，点击一张图片查看大图，\n"
            f"本程序将再等待最多 {max(0, deadline - time.monotonic()):.0f} 秒..."
        )
        while (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(2.0, remaining))
            found = _scan_once()
            if found:
                return found
        return None


    # ------------------------------------------------------------------
    # 图片解密
    # ------------------------------------------------------------------
    def decrypt_image(self, dat_path: str, aes_key: Optional[str] = None,
                      xor_key: Optional[int] = None) -> bytes:
        """解密单个 .dat 为图片字节（自动识别 v1/v2 格式）"""
        with open(dat_path, "rb") as f:
            data = f.read()
        if not data:
            raise ValueError("空文件: %s" % dat_path)
        magic = data[:6]
        if magic == V2_MAGIC:
            return self._decrypt_v2(data, dat_path, aes_key, xor_key)
        if magic == V1_MAGIC:
            if xor_key is None:
                xor_key = self._derive_xor_key(dat_path)
            key = data[6:22]
            body = data[22:]
            return bytes(b ^ (xor_key & 0xFF) for b in body)
        # 早期纯异或格式：逐字节 ^ 0xFF（无签名），按 JPEG/PNG 魔数回退判断
        for cand in (0x88, 0x30, 0xFF, 0xE9):
            out = bytes(b ^ cand for b in data)
            if out[:3] == b"\xff\xd8\xff" or out[:4] == b"\x89PNG":
                return out
        raise ValueError("无法识别的图片加密格式: %s" % dat_path)

    def _resolve_aes_key(self, probe: Optional[bytes] = None) -> Optional[str]:
        """统一密钥解析：显式注入 → 本地缓存 → cfgDword派生 → 内存扫描"""
        if self._image_key and self._validate_key(self._image_key, probe):
            return self._image_key
        # 本地缓存优先：命中即返回，避免每次调用都触发 kvcomm/内存派生
        cached = self._load_persisted_key(probe)
        if cached:
            return cached
        derived = self._derive_cfg_key(probe)
        if derived:
            self._persist_key(derived[0], derived[1])
            return derived[0]
        key = self._scan_aes_key(monitor=True, probe=probe)
        if key:
            self._persist_key(key)
        return key

    def _decrypt_v2(self, data: bytes, dat_path: str,
                    aes_key: Optional[str], xor_key: Optional[int]) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        if len(data) < 31:
            raise ValueError("V2 图片密文首块不完整")
        # 始终验证本次目标；不覆盖共享探针，避免连续或并发解图相互误导。
        probe = data[15:31]
        aes_size, xor_size = struct.unpack_from("<LL", data, 6)
        # 先解析 AES 密钥：缓存命中时会顺手带出 XOR 密钥，避免再触发扫描/派生
        if aes_key is None:
            aes_key = self._resolve_aes_key(probe)
            if not aes_key:
                raise ImageKeyUnavailable(
                    "无法获取图片 AES 密钥：请保持微信登录，并先在微信聊天中"
                    "打开（点击查看大图）任意一张图片，再重试 detect_image_key()；"
                    "或通过 MediaDownloader(image_key='...') 手动传入密钥。"
                )
        if xor_key is None:
            xor_key = self._install_xor_key(probe)
        aes_blk = aligned_aes_block_size(aes_size)
        off = 15
        aes_data = data[off: off + aes_blk]
        off += aes_blk
        raw_data = data[off: len(data) - xor_size]
        xor_data = data[len(data) - xor_size:]
        dec = Cipher(algorithms.AES(_aes_key_bytes(aes_key)), modes.ECB()).decryptor()
        pt = dec.update(aes_data) + dec.finalize()
        pad = pt[-1] if pt else 0
        if 1 <= pad <= 16 and all(b == pad for b in pt[-pad:]):
            pt = pt[:-pad]
        out = pt + raw_data + bytes(b ^ (xor_key & 0xFF) for b in xor_data)
        out, footer = strip_container_footer(out)
        if footer:
            wxlog.debug("V2 尾部 %d 字节页脚已按结束标记裁剪: %s"
                        % (footer, dat_path))
        return out

    # ------------------------------------------------------------------
    # 定位本地文件
    # ------------------------------------------------------------------
    def _chat_md5(self, user: str) -> str:
        import hashlib
        return hashlib.md5(user.encode()).hexdigest()



    # ------------------------------------------------------------------
    # 三档副本：_h.dat(原件) / .dat(微信下发的那一份，可能是完整图也可能是预览版) / _t.dat(预览图)
    # ------------------------------------------------------------------
    IMAGE_TIERS = ("original", "mid", "thumb")

    # 预览窗里那颗缩放切换键的两个状态名（同一颗按钮，Name 随显示状态变）：
    #   「图片原始大小」  = 当前是缩放显示，点它会去要/显示原件（可能触发下载）
    #   「图片适应窗口大小」= 原件已经在显示中，点它只会缩回去，不该点
    ZOOM_REQUEST = "图片原始大小"
    ZOOM_SHOWN = "图片适应窗口大小"

    def _image_files(self, user: str, md5: str) -> dict:
        """这条图片在本机有哪几档副本：``{tier: (path, bytes)}``，缺的档不出现。

        一次目录扫描出全部三档。原来每查一档就 ``os.walk`` 一整棵会话附件树，
        批量状态接口如果也这么写，300 张图就是 900 次全树遍历。
        """
        want = {md5 + "_h.dat": "original", md5 + ".dat": "mid",
                md5 + "_t.dat": "thumb"}
        base = os.path.join(self.db.account_dir, "msg", "attach", self._chat_md5(user))
        out = {}
        for root, _, files in os.walk(base):
            for f in files:
                tier = want.get(f)
                if tier and tier not in out:
                    p = os.path.join(root, f)
                    try:
                        out[tier] = (p, os.path.getsize(p))
                    except OSError:
                        continue
        return out

    @staticmethod
    def original_ready(h_size: Optional[int], mid_size: Optional[int] = None,
                       min_bytes: int = 1024) -> bool:
        """``_h.dat`` 存不存在、是不是空壳。**不比大小**——尺寸不能当「下完没下完」的判据。

        两代错判都在这儿：
        - 1.2.4.2 之前是硬编码 ``> 102400``：本机 705 个 ``_h.dat`` 中位数只有 91.5KB，
          51.3% 的真原图被当成「还没下载」。
        - 1.2.4.2 换成「不比压缩版 ``.dat`` 小 10% 以上」，用户实机证明**这条也是错的**：
          同一张图的 ``.dat`` 有时就是比 ``_h.dat`` 大（实测 h/mid 有 0.55、0.82 的，
          两种编码各存一份），于是真原图又被判成没下完，代码去点「图片原始大小」——
          而原图本来就在盘上，那个按钮只是切显示缩放，点了自然没有任何反应。

        判「完整」改看**解密后的结构**（:meth:`_image_complete`：JPEG 有没有 ``FF D9``、
        PNG 有没有 ``IEND``）；正在下载中的截断由 :meth:`_wait_h_dat` 的「大小不再变化」
        轮询负责，不靠尺寸猜。``mid_size`` 参数保留不动签名（1.2.4.2 已发布），
        但不再参与判断。
        """
        return bool(h_size) and int(h_size) >= int(min_bytes)

    @staticmethod
    def _image_complete(data) -> bool:
        """解密出来的字节看起来是不是**一张完整的图**，而不是下到一半的截断文件。

        认不出格式（wxgf 动画、别的容器）时返回 ``True``——不拿「看不懂」当「不完整」，
        否则会重演误杀。
        """
        if not data or len(data) < 16:
            return False
        head = data[:8]
        if head[:3] == b"\xff\xd8\xff":          # JPEG
            return b"\xff\xd9" in data[-64:]
        if head[:4] == b"\x89PNG":               # PNG
            return b"IEND" in data[-16:]
        if head[:6] in (b"GIF87a", b"GIF89a"):   # GIF 结束符 0x3B，可能补零
            return b"\x3b" in data[-16:]
        return True




    # 可视行类名 → 参与对齐的种类。实机对着数据库核过一遍（同一会话同一屏）：
    #   ``mmui::ChatTextItemView``          = 文本（Name 是被截断的正文）
    #   ``mmui::ChatImageItemView``         = 图片气泡（4.1.15.56 实机：Name=='图片'）
    #   ``mmui::ChatBubbleReferItemView``   = 旧版图片气泡，但**只有 Name=='图片' 的那几行**
    #       （同一个类名还用来渲染引用卡片等，Name 是摘要文字）
    #   ``mmui::ChatBubbleItemView``        = 文件/链接/卡片（库里正文 ~1900 字 XML，
    #       UIA 只给 43 字摘要）——**不是文本行**，按直觉映射成 text 会把整段对齐带偏
    #   ``mmui::ChatSystemInfoItemView``    = 系统消息
    #   ``mmui::ChatItemView``              = 时间分隔行（Name 形如 ``11:31``）
    # 后三类不参与对齐：微信的时间文案规则（今天/昨天/M月D日/星期）不值得复刻，
    # 而两侧同时丢掉同一种行不影响对齐结果。
    # 4.1.15.56 起图片气泡改用独立类名；只认旧类名的后果是图片行整片“看不见”，
    # 对齐/取原件一路报「可视区里没有图片气泡」。两个类名都留着，跨版本都能用。
    _UI_ROW_KIND = {"mmui::ChatBubbleReferItemView": "image",
                    "mmui::ChatImageItemView": "image",
                    "mmui::ChatTextItemView": "text"}
    _DB_ROW_KIND = {"图片": "image", "文本": "text"}






    # 气泡离「发送方那一侧边缘」的绝对锚点（物理像素）。
    # 为什么用绝对值而不是百分比：气泡的位置**不随行宽等比缩放**——头像列加边距是
    # 固定像素，气泡本身也有个上限宽度。实测两种布局：
    #   宽窗口 行宽 2598 → 气泡在左边缘 +44~+632（+1.7%~+24.3%）
    #   竖屏   行宽  720 → 气泡在左边缘 +141~+459（+19.6%~+63.8%）
    # 「行宽的 12%」在前者是 311px（命中），在后者只有 86px（落在底色上，点不中）。
    # 300px 这个锚点在两种布局里都落在气泡内（竖屏 300∈[141,459]，宽窗 300∈[44,632]）。
    BUBBLE_ANCHOR_PX = 300



    # 预览窗的顶层形状实测有两种（同一台机、同一个微信版本）：
    #   ① 桌面的直接子节点就是 ``mmui::PreviewWindow``（Name 是 'Weixin'）；
    #   ② 顶层是 ``Qt51514QWindowIcon``、标题「图片和视频」，``mmui::PreviewWindow``
    #      在它**里面一层**。
    # 只按直接子节点的类名筛的话，第 ② 种永远找不到——于是「图片原始大小」按钮
    # 一次都没被点过，看起来就像「点击不对 / 比例错了」。
    _PREVIEW_TITLES = ("图片和视频",)



    def _write_decrypted(self, data: bytes, stem: str, save_dir: Optional[str]) -> str:
        """按文件头判格式落盘（wxgf 先试转码），返回路径。"""
        if data[:3] == b"\xff\xd8\xff":
            ext = "jpg"
        elif data[:4] == b"\x89PNG":
            ext = "png"
        elif data[:3] == b"GIF":
            ext = "gif"
        elif data[:4] == b"wxgf":
            # WXAM 格式：微信 4.x 普通图片也用 HEVC 编码存储（含动画表情）。
            # 优先用 ffmpeg 转码为 jpg；不可用时把原始解密数据落盘为 .wxgf 兜底。
            jpg = self._wxgf_to_jpg(data)
            if jpg is not None:
                out = self._out(save_dir, stem + ".jpg")
                with open(out, "wb") as f:
                    f.write(jpg)
                return out
            ext = "wxgf"
        else:
            ext = "img"
        out = self._out(save_dir, stem + "." + ext)
        with open(out, "wb") as f:
            f.write(data)
        return out

    def image_status(self, user: str, local_id: int, verify: bool = False,
                     shard: Optional[str] = None) -> dict:
        """一条图片消息在本机的副本情况——让「只要原图」的调用方不必靠猜。

        Args:
            verify: True 时会把 ``_h.dat`` **解密看一眼**再判完整（JPEG 有没有
                ``FF D9``、PNG 有没有 ``IEND``）。批量调用不要开：那等于把每张原图
                都解一遍。拿不到图片密钥时不否决，按尺寸结论返回。

        Returns:
            dict：``local_id`` / ``md5`` / ``tiers``（``{'original': 字节, 'mid':…,
            'thumb':…}``，没有的档不出现）/ ``best``（本机最高一档）/
            ``available`` / ``has_mid`` / ``reason``。

            - ``available``：有没有**原件** ``_h.dat``（且不是空壳）。**只有这一档是
              确定的原图**。
            - ``has_mid``：有没有 ``.dat`` 这一份。注意它**不保证是"完整图"**——
              ``.dat`` 是"微信下发的那一份"，可能是完整图，也可能本身就是预览版
              （实测例：某条 ``.dat`` 44,002 字节、预览图 2,961 字节，那张 ``.dat``
              仍是预览图）。本机分不出来，只有预览窗里有没有「图片原始大小」那颗键
              能回答。
            ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
                同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
            ``reason`` 取值：``ok``、``no_message_row``、``not_image``、``no_md5``、
            ``no_local_copy``、``only_thumbnail``、``mid_only``、``original_partial``
            （有 ``_h.dat`` 但结构不完整，即原图下载中断）。
        """
        row = self.db.get_message_row(user, local_id, local_type=3, shard=shard)
        if not row or row.get("local_type") != 3:
            return {"local_id": local_id, "md5": None, "tiers": {},
                    "best": None, "available": False, "reason": "no_message_row"}
        md5 = self._img_md5(row)
        if not md5:
            return {"local_id": local_id, "md5": None, "tiers": {},
                    "best": None, "available": False, "reason": "no_md5"}
        return self._image_status_for(user, local_id, md5, verify=verify)

    def _image_status_for(self, user: str, local_id: int, md5: str,
                          verify: bool = False) -> dict:
        files = self._image_files(user, md5)
        tiers = {t: sz for t, (_p, sz) in files.items()}
        best = next((t for t in self.IMAGE_TIERS if t in tiers), None)
        reason = "no_local_copy"
        if "original" in tiers:
            ok = self.original_ready(tiers["original"])
            if ok and verify:
                complete = self._decrypted_complete(user, md5)
                if complete is False:
                    ok = False
            reason = "ok" if ok else "original_partial"
            if not ok:
                best = next((t for t in ("mid", "thumb") if t in tiers), None)
        elif "mid" in tiers:
            reason = "mid_only"
        elif "thumb" in tiers:
            reason = "only_thumbnail"
        return {"local_id": local_id, "md5": md5, "tiers": tiers,
                "best": best, "available": reason == "ok", "reason": reason,
                # 有没有 .dat 这一份。注意这不等于「有完整图」——.dat 有时本身就是预览版。
                "has_mid": ("mid" in tiers) or ("original" in tiers)}

    def _decrypted_complete(self, user: str, md5: str):
        """解密看一眼 ``_h.dat`` 完不完整；``True``/``False``/``None``（判不了，不否决）。"""
        path = (self._image_files(user, md5).get("original") or (None, 0))[0]
        if not path:
            return None
        try:
            data = self.decrypt_image(path)
        except Exception:
            return None
        if not data:
            return None
        return self._image_complete(data)


    # ------------------------------------------------------------------
    # 各类媒体下载
    # ------------------------------------------------------------------
    def _out(self, save_dir: Optional[str], name: str) -> str:
        d = save_dir or self.save_dir
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)

    # ------------------------------------------------------------------
    # WXAM (wxgf) 解码：微信 4.x 普通图片的新存储格式，内部为 HEVC 裸流
    # ------------------------------------------------------------------
    def _extract_hevc(self, data: bytes) -> Optional[bytes]:
        """从 wxgf 容器提取 HEVC Annex-B 裸流（自首个 NALU 起始码起）。"""
        start = data.find(b"\x00\x00\x00\x01")
        return data[start:] if start >= 0 else None

    @staticmethod
    def _ffmpeg_exe() -> Optional[str]:
        import shutil
        exe = shutil.which("ffmpeg")
        if exe:
            return exe
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None

    def _wxgf_to_jpg(self, data: bytes) -> Optional[bytes]:
        """用 ffmpeg 把 wxgf 内的 HEVC 裸流转码为 jpg。失败返回 None。"""
        exe = self._ffmpeg_exe()
        if exe is None:
            return None
        hevc = self._extract_hevc(data)
        if not hevc:
            return None
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.hevc")
            dst = os.path.join(td, "out.jpg")
            with open(src, "wb") as f:
                f.write(hevc)
            try:
                r = subprocess.run(
                    [exe, "-y", "-v", "error", "-i", src, "-frames:v", "1", dst],
                    capture_output=True, timeout=30,
                )
            except Exception:
                return None
            if r.returncode == 0:
                try:
                    with open(dst, "rb") as f:
                        out = f.read()
                    return out if out[:3] == b"\xff\xd8\xff" else None
                except OSError:
                    return None
        return None

    def _img_md5(self, row: dict) -> Optional[str]:
        pi = row.get("packed_info")
        content = row.get("content")
        for blob in (pi, content):
            if isinstance(blob, bytes):
                m = re.search(rb"([0-9a-fA-F]{32})", blob)
                if m:
                    return m.group(1).decode().lower()
        return None

    @staticmethod
    def _pick_full(files, mid_sz):
        """本机「不是 ``_t.dat`」的那一份：``_h.dat`` > ``.dat``；只有预览图时 ``None``。

        别把这里的 ``.dat`` 理解成"完整图"：它是微信下发的那一份，可能是完整图也可能
        是预览版，**本机分不出来**。这个方法只保证一件事——**不会拿预览图档交差**。
        要确定的原件就别用它，用 :meth:`download_image_original`（它会走界面去要
        ``_h.dat``）。
        """
        hit = files.get('original')
        if hit and MediaDownloader.original_ready(hit[1], mid_sz):
            return hit, '_h'
        if 'mid' in files:
            return files['mid'], ''
        return None

    def download_image(self, user: str, local_id: int, save_dir: Optional[str] = None,
                       aes_key: Optional[str] = None, xor_key: Optional[int] = None,
                       tier: Optional[str] = None,
                       shard: Optional[str] = None) -> Optional[str]:
        """下载图片消息并解密为 jpg/png/gif，返回落盘路径。

        一条图片在本地最多有三档：``_h.dat`` 原图（点过「查看原图」才有）、
        ``.dat`` 微信默认下发的压缩版、``_t.dat`` 缩略图。

        Args:
            tier: ``None``（默认，**行为与旧版逐字一致**）先取压缩版、没有再退缩略图；
                ``'original'`` 只要原图，本机没有就返回 ``None`` 不悄悄降级；
                ``'mid'`` 只要压缩版；``'thumb'`` 只要缩略图；
                ``'best'`` 原图 > 压缩版 > 缩略图，并把档位标在文件名上
                （``_h`` / 无 / ``_thumb``）；
                ``'full'`` **只要「不是 ``_t.dat`」的那一份**：``_h.dat`` > ``.dat``，
                绝不用预览图档交差；本机两档都没有时返回 ``None``（这个方法只读本机，
                不碰界面）。**别把这里的 ``.dat`` 当成"完整图"**：它是微信下发的那一份，
                可能是完整图，也可能本身就是预览版，在本机看不出来——要**确定的原件**用
                :meth:`download_image_original`（本机没有 ``_h.dat`` 就驱动界面去下载）。
                想要「本机有什么就给什么」的调用方应该用这个或 ``'best'``，而不是
                ``'original'``——``'original'`` 要的是"发的时候勾了原图"那一档，本机多数图
                根本没有（实测自发图 554 条里 19 条有、别人发的 3401 条里 611 条有）。
                以前 ``tier=None`` 拿到压缩版时文件名不带任何标记，调用方分不清
                自己拿到的是原图还是压缩版，只能靠大小猜——「只要原图」的调用方
                因此要么误收、要么反复重试。
            ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
                同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
        """
        row = self.db.get_message_row(user, local_id, local_type=3, shard=shard)
        if not row or row["local_type"] != 3:
            return None
        md5 = self._img_md5(row)
        if not md5:
            return None
        files = self._image_files(user, md5)
        if not files:
            return None
        mid_sz = (files.get('mid') or (0, 0))[1]
        if tier is None:                       # 老行为：压缩版 → 缩略图
            if 'mid' in files:
                pick, suffix = files['mid'], ''
            elif 'thumb' in files:
                pick, suffix = files['thumb'], '_thumb'
            else:
                wxlog.debug("图片 %s/%s 本机三档副本都没有（.dat/_h.dat/_t.dat）：%s",
                            user, local_id,
                            "要让微信去下载用 download_image_original()")
                return None
        elif tier == 'original':
            hit = files.get('original')
            if not hit or not self.original_ready(hit[1], mid_sz):
                # 最高频的误会（issue #30）：把 .dat 当完整图、或以为解密能变出原件。
                # _h.dat 只有点过「查看原图」（或发送方勾了原图）才会落盘；
                # 本机没有这一档时解密无能为力，必须驱动界面去要。
                wxlog.debug(
                    "图片 %s/%s 本机没有可用的 _h.dat（原图档）：tier='original' 只认"
                    "已有原件、不悄悄降级。解密变不出原件——要让微信去下载请改用"
                    " download_image_original()（会点开气泡触发），或先用 image_status()"
                    " 看本机实际有哪几档。", user, local_id)
                return None
            pick, suffix = hit, '_h'
        elif tier == 'best':
            hit = files.get('original')
            if hit and self.original_ready(hit[1], mid_sz):
                pick, suffix = hit, '_h'
            elif 'mid' in files:
                pick, suffix = files['mid'], ''
            elif 'thumb' in files:
                pick, suffix = files['thumb'], '_thumb'
            else:
                return None
        elif tier == 'full':
            # 「不是 _t.dat 的那一份」，**只读本机**：download_image 的口径就是本机有什么
            # 就交什么，绝不碰界面。要确定的原件（本机没有就驱动界面去下载）用
            # download_image_original()。
            got = self._pick_full(files, mid_sz)
            if got is None:
                wxlog.debug("图片 %s/%s 本机只有预览图（或压根没下过）：download_image 不碰"
                            "界面，要让微信去下请用 download_image_original()", user, local_id)
                return None
            pick, suffix = got
        elif tier in ('mid', 'thumb'):
            hit = files.get(tier)
            if not hit:
                return None
            pick, suffix = hit, ('' if tier == 'mid' else '_thumb')
        else:
            return None
        data = self.decrypt_image(pick[0], aes_key, xor_key)
        return self._write_decrypted(data, "%s_%s%s" % (user, local_id, suffix), save_dir)





    # ------------------------------------------------------------------
    # 「保存」兜底：预览窗的保存按钮 → 微信自己写出的明文文件
    # ------------------------------------------------------------------
    _SAVE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")





    # 「保存」对话框里**不能往里写值**的那几颗 Edit：文件格式选择器（保存类型:）里面
    # 也有一颗 Edit，实机就把目标路径写进过那儿；右上角搜索栏也是 Edit。
    _BAD_EDIT_WORDS = ("类型", "格式", "搜索", "地址")





















    def download_video(self, user: str, local_id: int, save_dir: Optional[str] = None,
                       shard: Optional[str] = None) -> Optional[str]:
        """视频：按 packed_info 中的 id 在 msg/video 下查找 <id>.mp4

        ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
            同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
        """
        row = self.db.get_message_row(user, local_id, local_type=43, shard=shard)
        if not row or row["local_type"] != 43:
            return None
        pi = row.get("packed_info")
        if not isinstance(pi, bytes):
            return None
        m = re.search(rb"([0-9a-fA-F]{32})", pi)
        vid = m.group(1).decode().lower() if m else None
        base = os.path.join(self.db.account_dir, "msg", "video")
        for root, _, files in os.walk(base):
            for f in files:
                if vid and f == vid + ".mp4":
                    out = self._out(save_dir, "%s_%s.mp4" % (user, local_id))
                    with open(out, "wb") as w:
                        with open(os.path.join(root, f), "rb") as r:
                            w.write(r.read())
                    return out
        return None













