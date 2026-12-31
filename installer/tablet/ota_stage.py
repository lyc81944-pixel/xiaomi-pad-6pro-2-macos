# SPDX-License-Identifier: BSD-2-Clause-Patent
"""开机状态离线 OTA 暂存区读写模块（与内核 package/LiuqinOtaStage.h 协议严格一致）。

暂存区位于 macos（或单系统 userdata）分区末尾 1024 MiB 保留区内的 [end - 544 MiB, end - 288 MiB)，
总大小 256 MiB（65536 个 4096 字节块）：
  - Block 0:          LIUQINUP 头部（魔数、版本、镜像长度、SHA-256、版本号、IEEE CRC32）
  - Block 1 .. 65535: installer.img 原始字节流
"""
import hashlib
import os
import struct
import zlib
from pathlib import Path

BLOCK = 4096
MIB = 1 << 20
END_OFFSET = 288 * MIB          # 32 MiB BootLog + 256 MiB Export
SIZE = 256 * MIB                # 256 MiB OTA 暂存区
REQUIRED_RESERVE = END_OFFSET + SIZE   # 544 MiB
MAX_IMAGE_BYTES = SIZE - BLOCK

MAGIC = b'LIUQINUP'
FORMAT_VERSION = 1
HEADER_BYTES = 128
HEADER_FMT = struct.Struct('<8sIIQ32s32s36sI')
assert HEADER_FMT.size == HEADER_BYTES


def _pread_all(fd: int, count: int, offset: int) -> bytes:
    out = bytearray()
    while len(out) < count:
        chunk = os.pread(fd, count - len(out), offset + len(out))
        if not chunk:
            raise OSError('unexpected end of device while reading OTA staging area')
        out += chunk
    return bytes(out)


def _pwrite_all(fd: int, data: bytes | memoryview, offset: int) -> None:
    view = memoryview(data)
    while view:
        done = os.pwrite(fd, view, offset)
        if done <= 0:
            raise OSError('short write while updating OTA staging area')
        view = view[done:]
        offset += done


def region_offset(total_bytes: int) -> int | None:
    """根据分区总字节数计算 OTA 暂存区 Block 0 的字节偏移；空间不足时返回 None。"""
    total_blocks = total_bytes // BLOCK
    need_blocks = REQUIRED_RESERVE // BLOCK
    if total_blocks < need_blocks:
        return None
    return (total_blocks - need_blocks) * BLOCK


def build_header_block(image_size: int, sha256_digest: bytes, version: str = '') -> bytes:
    """构造 4096 字节 OTA 头部块（用于主机测试及跨语言互操作校验）。"""
    if len(sha256_digest) != 32:
        raise ValueError('sha256_digest must be 32 bytes')
    if image_size < BLOCK or image_size > MAX_IMAGE_BYTES:
        raise ValueError(f'image_size out of range: {image_size}')
    ver_raw = version.encode('ascii', 'ignore')[:31]
    ver_field = ver_raw.ljust(32, b'\0')
    prefix = struct.pack('<8sIIQ32s32s36s', MAGIC, FORMAT_VERSION, HEADER_BYTES,
                         image_size, sha256_digest, ver_field, bytes(36))
    crc = zlib.crc32(prefix) & 0xffffffff
    return (prefix + struct.pack('<I', crc)).ljust(BLOCK, b'\0')


def parse_header_block(block: bytes, max_image_bytes: int = MAX_IMAGE_BYTES) -> dict | None:
    """校验 4096 字节块是否为合法 OTA 头部；合法返回字典，否则返回 None。"""
    if len(block) < HEADER_BYTES:
        return None
    magic, fmt, hbytes, size, digest, ver_field, _reserved, crc = HEADER_FMT.unpack_from(block, 0)
    if magic != MAGIC or fmt != FORMAT_VERSION or hbytes != HEADER_BYTES:
        return None
    if size < BLOCK or size > max_image_bytes:
        return None
    if (zlib.crc32(block[:HEADER_BYTES - 4]) & 0xffffffff) != crc:
        return None
    if ver_field[-1] != 0:
        return None
    raw_ver = ver_field.split(b'\0', 1)[0]
    if any(b < 0x20 or b > 0x7e for b in raw_ver):
        return None
    return {
        'version': raw_ver.decode('ascii'),
        'size': size,
        'sha256': digest.hex(),
        'crc32': crc,
    }


def probe(device: str | Path) -> dict | None:
    """只读探测设备末尾 OTA 暂存区是否包含合法更新包头部。"""
    try:
        fd = os.open(str(device), os.O_RDONLY)
    except OSError:
        return None
    try:
        total = os.lseek(fd, 0, os.SEEK_END)
        base = region_offset(total)
        if base is None:
            return None
        header = _pread_all(fd, BLOCK, base)
        return parse_header_block(header)
    except OSError:
        return None
    finally:
        os.close(fd)


def clear(device: str | Path) -> bool:
    """将 OTA 暂存区 Block 0 头部清零并强制落盘，防止重复消费或循环重启。"""
    fd = os.open(str(device), os.O_RDWR)
    try:
        total = os.lseek(fd, 0, os.SEEK_END)
        base = region_offset(total)
        if base is None:
            return False
        _pwrite_all(fd, bytes(BLOCK), base)
        os.fsync(fd)
        return True
    finally:
        os.close(fd)


def extract(device: str | Path, out_path: str | Path, report=None) -> dict | None:
    """提取并校验暂存区中的 installer.img 到 out_path。

    无论提取/校验是否成功，只要识别到合法头部即立刻清零 Block 0 并 fsync，避免坏包导致死循环。
    校验失败时删除 out_path 并抛出 ValueError。
    """
    out = Path(out_path)
    fd = os.open(str(device), os.O_RDWR)
    info = None
    base = None
    try:
        total = os.lseek(fd, 0, os.SEEK_END)
        base = region_offset(total)
        if base is None:
            return None
        info = parse_header_block(_pread_all(fd, BLOCK, base))
        if not info:
            return None

        size = info['size']
        hasher = hashlib.sha256()
        first_magic = b''
        done = 0
        chunk_size = MIB
        try:
            with open(out, 'wb') as dst:
                while done < size:
                    take = min(chunk_size, size - done)
                    data = _pread_all(fd, take, base + BLOCK + done)
                    if done == 0:
                        first_magic = data[:8]
                    dst.write(data)
                    hasher.update(data)
                    done += len(data)
                    if report:
                        report(done, size)
        finally:
            # 无论后续校验成败，立刻清零头部防止重启死循环
            _pwrite_all(fd, bytes(BLOCK), base)
            os.fsync(fd)

        actual = hasher.hexdigest()
        if actual != info['sha256']:
            out.unlink(missing_ok=True)
            raise ValueError(f'暂存更新包 SHA-256 校验失败（期望 {info["sha256"][:16]}…，实际 {actual[:16]}…）')
        if first_magic != b'ANDROID!':
            out.unlink(missing_ok=True)
            raise ValueError('暂存更新包不是有效的 Android boot/installer 镜像')
        return info
    finally:
        os.close(fd)


def stage_file(device: str | Path, image_path: str | Path, version: str = '') -> dict:
    """将本地镜像写入目标设备/镜像文件的 OTA 暂存区（供主机回归测试使用）。"""
    src_path = Path(image_path)
    size = src_path.stat().st_size
    if size < BLOCK or size > MAX_IMAGE_BYTES:
        raise ValueError(f'image size out of range: {size}')
    fd = os.open(str(device), os.O_RDWR)
    try:
        total = os.lseek(fd, 0, os.SEEK_END)
        base = region_offset(total)
        if base is None:
            raise ValueError('device too small for OTA staging area')
        # 1. 先清零头部
        _pwrite_all(fd, bytes(BLOCK), base)
        os.fsync(fd)
        # 2. 流式写入镜像数据块（尾块补零对齐 4096）并计算 SHA-256
        hasher = hashlib.sha256()
        offset = 0
        with open(src_path, 'rb') as src:
            while chunk := src.read(MIB):
                hasher.update(chunk)
                pad = (-len(chunk)) % BLOCK
                _pwrite_all(fd, chunk + bytes(pad), base + BLOCK + offset)
                offset += len(chunk) + pad
        os.fsync(fd)
        # 3. 最后落盘带 CRC32 的头部块
        digest = hasher.digest()
        header = build_header_block(size, digest, version)
        _pwrite_all(fd, header, base)
        os.fsync(fd)
        return {'version': version[:31], 'size': size, 'sha256': digest.hex()}
    finally:
        os.close(fd)
