#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""编译并打包小米平板 6 Pro (liuqin) 纯内存只读 DPU/DSI 刷新率探测镜像 dpu-probe.img。

用法：
  python3 scripts/build-dpu-probe.py [--work DIR] [--output PATH]

依赖工具：clang、ld.lld、llvm-objcopy、llvm-readelf（可选自检）、dtc。
生成的镜像采用与本仓库 boot.img 完全一致的 Android Boot Image Header v4 + Image.gz-dtb
格式（仅配合 `fastboot boot dpu-probe.img` 在内存运行，绝不修改任何分区）。
"""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PROBE_DIR = REPO / "firmware/DpuProbe"
PAGE_SIZE = 4096
BOOT_HEADER_V4_SIZE = 1584
BOOT_V4_SIGNATURE_SIZE = 4096
ARM64_TEXT_OFFSET = 0xA7100000


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align_up(value: int, alignment: int) -> int:
    return -(-value // alignment) * alignment


def run(cmd, **kwargs):
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


def compile_probe(work: Path) -> tuple[bytes, Path]:
    """交叉编译裸机 PIE AArch64 探测程序并检查头部与重定位表。"""
    clang = os.environ.get("CLANG", "clang")
    lld = os.environ.get("LLD", "ld.lld")
    objcopy = os.environ.get("OBJCOPY", "llvm-objcopy")

    flags = [
        "--target=aarch64-none-elf",
        "-Os",
        "-ffreestanding",
        "-fPIE",
        "-fvisibility=hidden",
        "-fno-stack-protector",
        "-fno-asynchronous-unwind-tables",
        "-mgeneral-regs-only",
        "-mstrict-align",
        "-mbranch-protection=none",
        "-Wall",
        "-Wextra",
        "-Werror",
    ]

    head_o = work / "head.o"
    probe_o = work / "probe.o"
    probe_elf = work / "dpu-probe.elf"
    probe_bin = work / "dpu-probe.bin"

    run([clang, *flags, "-c", PROBE_DIR / "head.S", "-o", head_o])
    run([clang, *flags, "-std=gnu11", "-c", PROBE_DIR / "probe.c", "-o", probe_o])
    run([
        lld,
        "-pie",
        "--no-dynamic-linker",
        "-z", "notext",
        "-z", "norelro",
        "-T", PROBE_DIR / "probe.ld",
        head_o,
        probe_o,
        "-o", probe_elf,
    ])

    # 若安装了 llvm-readelf，校验所有重定位项均为 R_AARCH64_RELATIVE 且不落入 .head (0x0..0x100)
    readelf = shutil.which("llvm-readelf") or shutil.which("readelf")
    if readelf:
        rel_out = subprocess.run([readelf, "-r", str(probe_elf)], capture_output=True, text=True, check=True).stdout
        for line in rel_out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and len(parts[0]) == 16 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
                offset = int(parts[0], 16)
                rtype = parts[2]
                if rtype != "R_AARCH64_RELATIVE":
                    raise SystemExit(f"错误：发现不支持的动态重定位类型 {rtype} @ {offset:#x}")
                if offset < 0x100:
                    raise SystemExit(f"错误：重定位落入了 .head 区域 ({offset:#x})")

    run([objcopy, "-O", "binary", probe_elf, probe_bin])
    raw = bytearray(probe_bin.read_bytes())

    # 校验并补齐 ARM64 Image 头部字段
    if len(raw) < 0x100 or len(raw) % PAGE_SIZE != 0:
        raise SystemExit(f"错误：probe.bin 长度异常 ({len(raw)} bytes，须为 4096 对齐)")
    if raw[56:60] != b"ARM\x64":
        raise SystemExit("错误：probe.bin 缺少 ARM64 Image 魔数 ARM\\x64")
    text_offset, image_size = struct.unpack_from("<QQ", raw, 8)
    if text_offset != ARM64_TEXT_OFFSET:
        raise SystemExit(f"错误：text_offset={text_offset:#x} 与预期 {ARM64_TEXT_OFFSET:#x} 不符")
    if image_size < len(raw):
        struct.pack_into("<Q", raw, 16, len(raw))
        image_size = len(raw)

    return bytes(raw), probe_elf


def compile_dtb(work: Path) -> bytes:
    """编译 liuqin.dts 为附带 cont_splash_region 的设备树 DTB。"""
    soc_dts = REPO / "soc/sm8475/dts"
    liuqin_dts = REPO / "dts/liuqin.dts"
    if not (soc_dts / "sm8475.dtsi").is_file() or not liuqin_dts.is_file():
        raise SystemExit("错误：未找到 dts/liuqin.dts 或 soc/sm8475/dts/sm8475.dtsi")
    dtb_path = work / "liuqin.dtb"
    run(["dtc", "-I", "dts", "-O", "dtb", "-i", soc_dts, "-o", dtb_path, liuqin_dts])
    dtb = dtb_path.read_bytes()
    if len(dtb) < 40 or dtb[:4] != b"\xd0\x0d\xfe\xed":
        raise SystemExit("错误：编译得到的 liuqin.dtb 魔数非法")
    if struct.unpack_from(">I", dtb, 4)[0] != len(dtb):
        raise SystemExit("错误：liuqin.dtb 头部总长度与文件实际长度不一致")
    if b"cont_splash_region" not in dtb:
        raise SystemExit("错误：liuqin.dtb 缺少 cont_splash_region，ABL 可能关闭屏幕")
    return dtb


def build_bootimg_v4(kernel: bytes, cmdline: str = "") -> bytes:
    """生成与 mkbootimg.py --header_version 4 --pagesize 4096 逐字节一致的 Android boot v4 镜像。"""
    cmdline_bytes = cmdline.encode("ascii")
    if len(cmdline_bytes) > 1536:
        raise SystemExit("错误：cmdline 超过 1536 字节限制")

    header = bytearray()
    header += struct.pack("<8s", b"ANDROID!")
    header += struct.pack("<I", len(kernel))
    header += struct.pack("<I", 0)                        # ramdisk_size = 0
    header += struct.pack("<I", 0)                        # os_version = 0
    header += struct.pack("<I", BOOT_HEADER_V4_SIZE)      # header_size = 1584
    header += struct.pack("<4I", 0, 0, 0, 0)              # reserved[4]
    header += struct.pack("<I", 4)                        # header_version = 4
    header += cmdline_bytes + bytes(1536 - len(cmdline_bytes))
    header += struct.pack("<I", BOOT_V4_SIGNATURE_SIZE)   # signature_size = 4096
    assert len(header) == BOOT_HEADER_V4_SIZE
    header += bytes(PAGE_SIZE - len(header))

    kernel_padded = kernel + bytes(-len(kernel) % PAGE_SIZE)
    signature_padded = bytes(BOOT_V4_SIGNATURE_SIZE)
    return bytes(header) + kernel_padded + signature_padded


def verify_bootimg_v4(image: bytes, expected_raw: bytes, expected_dtb: bytes) -> None:
    """解包并往返验证 boot v4 镜像的每一部分。"""
    if image[:8] != b"ANDROID!":
        raise SystemExit("校验失败：缺少 ANDROID! 魔数")
    kernel_size, ramdisk_size, _os_ver, header_size = struct.unpack_from("<4I", image, 8)
    header_version = struct.unpack_from("<I", image, 40)[0]
    sig_size = struct.unpack_from("<I", image, 1580)[0]
    if (header_version, header_size, ramdisk_size, sig_size) != (4, BOOT_HEADER_V4_SIZE, 0, BOOT_V4_SIGNATURE_SIZE):
        raise SystemExit("校验失败：boot v4 头部字段不匹配")
    kernel = image[PAGE_SIZE:PAGE_SIZE + kernel_size]
    unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
    unpacked = unpacker.decompress(kernel)
    if unpacked != expected_raw or not unpacker.eof or unpacker.unused_data != expected_dtb:
        raise SystemExit("校验失败：gzip 载荷或追加的 liuqin.dtb 往返不一致")
    expected_total = PAGE_SIZE + align_up(kernel_size, PAGE_SIZE) + BOOT_V4_SIGNATURE_SIZE
    if len(image) != expected_total:
        raise SystemExit(f"校验失败：镜像总字节数 {len(image)} != 预期 {expected_total}")


def git_revision() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", "-o", type=Path, default=REPO / "build/dpu-probe/dpu-probe.img")
    parser.add_argument("--work", type=Path, help="中间文件目录（默认临时目录）")
    args = parser.parse_args()

    temp_ctx = None
    if args.work:
        work = args.work
        work.mkdir(parents=True, exist_ok=True)
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="liuqin-dpu-probe-")
        work = Path(temp_ctx.name)

    try:
        raw_bin, _elf = compile_probe(work)
        dtb = compile_dtb(work)
        gz_bin = gzip.compress(raw_bin, compresslevel=9, mtime=0)
        kernel = gz_bin + dtb
        image = build_bootimg_v4(kernel)
        verify_bootimg_v4(image, raw_bin, dtb)

        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(image)

        meta = {
            "name": "dpu-probe",
            "mode": "read-only-ram-boot",
            "header_version": 4,
            "size": len(image),
            "sha256": sha256_bytes(image),
            "probe_bin_bytes": len(raw_bin),
            "probe_gz_bytes": len(gz_bin),
            "dtb_bytes": len(dtb),
            "dtb_sha256": sha256_bytes(dtb),
            "commit": git_revision(),
        }
        meta_path = args.output.with_suffix(".json")
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"已生成并校验通过：{args.output}")
        print(f"  镜像大小：{len(image)} 字节（裸机 {len(raw_bin)} B -> gzip {len(gz_bin)} B + DTB {len(dtb)} B）")
        print(f"  SHA-256 ：{meta['sha256']}")
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


if __name__ == "__main__":
    main()
