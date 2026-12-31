#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""在 Linux 上使用新编译的 8 GB UEFI 固件（MemoryMapLib.c）与当前仓库安装程序（setup.py），
基于上游公开 Release 的 installer.img 中的内存无关 macOS pack 组件重新打包 8 GB 专用 installer.img。

用法：
  python3 scripts/repack-8gb-installer-linux.py \
    --upstream-installer upstream-installer.img \
    --unixnu ../UniXNU \
    --uefi ../uefi-sheng \
    --fd ../uefi-sheng/Build/liuqinPkg/DEBUG_CLANGPDB/FV/SILICIUM_UEFI.fd \
    --dtb ../UniXNU/build/liuqin/liuqin.dtb \
    --edk2 ../UniXNU/out/feeds/mu_basecore-8f10084c \
    --version 0.1.8 \
    --changes "适配 8GB + 256GB (HyperOS 3)" \
    installer.img
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
import start_image  # noqa: E402


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def extract_cpio_prefix(zst_blob: bytes, dest: Path, prefix: str) -> None:
    """解压由多个 zstd 帧拼接而成的 initrd，提取指定前缀（如 pack/）的全部文件。"""
    proc = subprocess.run(['zstd', '-dcq'], input=zst_blob, capture_output=True, check=True)
    data = proc.stdout
    at = 0
    total = len(data)
    while at + 110 <= total:
        # 跳过多个 cpio 拼接之间可能存在的零填充
        while at < total and data[at] == 0:
            at += 1
        if at + 110 > total:
            break
        if data[at:at + 6] != b'070701':
            raise SystemExit(f'unexpected cpio magic at offset {at}: {data[at:at + 6]!r}')
        fields = [int(data[at + 6 + 8 * i:at + 14 + 8 * i], 16) for i in range(13)]
        mode, filesize, namesize = fields[1], fields[6], fields[11]
        name = data[at + 110:at + 110 + namesize - 1].decode('utf-8')
        body = at + 110 + namesize
        body += (-body) % 4
        at = body + filesize
        at += (-at) % 4
        if name in ('TRAILER!!!', '.'):
            continue
        norm = name.lstrip('./')
        if not (norm == prefix.rstrip('/') or norm.startswith(prefix)):
            continue
        rel = norm[len(prefix):] if norm.startswith(prefix) else ''
        if not rel:
            continue
        target = dest / rel
        if (mode >> 12) == 4:
            target.mkdir(parents=True, exist_ok=True)
        elif (mode >> 12) == 8:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data[body:body + filesize])
            target.chmod(mode & 0o7777)
        elif (mode >> 12) == 10:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.unlink(missing_ok=True)
            target.symlink_to(data[body:body + filesize].decode('utf-8'))


def build_front_and_dtb(unixnu_dir: Path, uefi_dir: Path, fd_file: Path, dtb_file: Path, scratch: Path):
    """使用官方 UniXNU bootimg.py 编译 BootShim 并拼接全新 8 GB SILICIUM_UEFI.fd 与补丁后的 DTB。"""
    sys.path.insert(0, str(unixnu_dir / 'scripts'))
    from unixnu import bootimg  # noqa: E402

    board = tomllib.loads((REPO / 'board.toml').read_text())
    fw_cfg = tomllib.loads((uefi_dir / 'Resources/Configs' / f'{board["firmware"]["config"]}.toml').read_text())
    base = fw_cfg['uefi_fd']['base']
    size = fw_cfg['uefi_fd']['size']
    requires_header = fw_cfg.get('boot_shim', {}).get('requires_kernel_header', True)

    firmware_bytes = fd_file.read_bytes()
    if len(firmware_bytes) != size:
        raise SystemExit(f'FD size mismatch: got {len(firmware_bytes):#x}, expected {size:#x}')

    shim = bootimg.compile_shim(uefi_dir, base, size, requires_header, scratch)
    front = shim + firmware_bytes
    if front[56:60] != b'ARM\x64':
        raise SystemExit('front.bin does not carry a valid ARM64 kernel header')

    dtb_nodes = board.get('bootimg', {}).get('dtb_node', [])
    tail_dtb = bootimg.patch_dtb(dtb_file.read_bytes(), dtb_nodes, scratch)
    if tail_dtb[:4] != b'\xd0\x0d\xfe\xed' or struct.unpack_from('>I', tail_dtb, 4)[0] != len(tail_dtb):
        raise SystemExit('invalid patched tail.dtb')
    return front, tail_dtb, board


def resolve_kernel_arg_overrides(board: dict, extra_args: list[str]) -> dict[str, str]:
    """从 board.toml 提取刷新率启动参数（vsync / vsync-fixed）并与命令行 --set-kernel-arg 合并。"""
    overrides: dict[str, str] = {}
    for token in board.get('payload', {}).get('kernel_args', []):
        if '=' in token:
            k, v = token.split('=', 1)
            if k in ('vsync', 'vsync-fixed'):
                overrides[k] = v
    for item in extra_args:
        if '=' not in item:
            raise SystemExit(f'--set-kernel-arg expects KEY=VALUE, got {item!r}')
        k, v = item.split('=', 1)
        overrides[k] = v
    return overrides


def apply_overrides_to_cmdline(cmdline: str, overrides: dict[str, str]) -> str:
    """将 overrides 同步到 pack.json 的 kernel_args 展示字段并校验 1000 字节上限。"""
    tokens = cmdline.split()
    out, seen = [], set()
    for token in tokens:
        key = token.split('=', 1)[0]
        if key in overrides:
            if key not in seen:
                out.append(f'{key}={overrides[key]}')
                seen.add(key)
        else:
            out.append(token)
    for key, val in overrides.items():
        if key not in seen:
            out.append(f'{key}={val}')
    line = ' '.join(out)
    if len(line.encode('ascii')) > 1000:
        raise SystemExit(f'kernel_args length {len(line)} exceeds 1000 bytes')
    return line


def verify_output(output_img: Path, expected_front_sha: str, expected_version: str,
                  expected_overrides: dict[str, str], expected_payload_zst_sha: str | None = None,
                  expected_payload_sha: str | None = None) -> None:
    """重新解包产物 installer.img，确认 8 GB 固件、8 GB 安装程序、新内核差分与内核参数覆盖项已准确写入。"""
    _, _, both, _, _ = start_image.boot_parts(output_img.read_bytes())
    with tempfile.TemporaryDirectory(prefix='verify-8gb-') as tmp:
        tmp_path = Path(tmp)
        pack_dir = tmp_path / 'pack'
        opt_dir = tmp_path / 'opt'
        extract_cpio_prefix(both, pack_dir, 'pack/')
        extract_cpio_prefix(both, opt_dir, 'opt/installer/')
        info = json.loads((pack_dir / 'pack.json').read_text())
        if info['version'] != expected_version:
            raise SystemExit(f'version mismatch in output pack.json: {info["version"]} != {expected_version}')
        actual_front_sha = sha256_file(pack_dir / 'front.bin')
        if actual_front_sha != expected_front_sha or info['files']['front.bin'] != expected_front_sha:
            raise SystemExit('front.bin SHA-256 verification failed in output installer.img')
        actual_payload_zst_sha = sha256_file(pack_dir / 'payload.zst')
        if expected_payload_zst_sha and (actual_payload_zst_sha != expected_payload_zst_sha or info['files']['payload.zst'] != expected_payload_zst_sha):
            raise SystemExit('payload.zst SHA-256 verification failed in output installer.img')
        if expected_payload_sha and info.get('payload_sha256') != expected_payload_sha:
            raise SystemExit(f'payload_sha256 mismatch: {info.get("payload_sha256")} != {expected_payload_sha}')
        if info.get('kernel_args_override', {}) != expected_overrides:
            raise SystemExit(f'kernel_args_override mismatch: {info.get("kernel_args_override")} != {expected_overrides}')
        setup_py = (opt_dir / 'installer/tablet/setup.py').read_text()
        if 'only the 8 GB model is supported' not in setup_py:
            raise SystemExit('8 GB memory guard missing from installer/tablet/setup.py inside installer.img')
        if 'lyc81944-pixel/xiaomi-pad-6pro-2-macos' not in setup_py:
            raise SystemExit('custom OTA repository missing from installer/tablet/setup.py inside installer.img')
        bootimage_py = (opt_dir / 'installer/tablet/bootimage.py').read_text()
        payload_py = (opt_dir / 'installer/tablet/payload.py').read_text()
        if 'kernel_args_override' not in bootimage_py or 'with_kernel_args' not in payload_py:
            raise SystemExit('kernel_args_override support missing from installer/tablet inside installer.img')
        if not (opt_dir / 'installer/tablet/ota_stage.py').is_file() or 'apply_staged' not in setup_py:
            raise SystemExit('offline OTA staging support missing from installer/tablet inside installer.img')
        print(f'VERIFY PASS: version={info["version"]}, front.bin={actual_front_sha[:16]}..., '
              f'payload.zst={actual_payload_zst_sha[:16]}..., overrides={expected_overrides}, '
              f'8GB setup.py, offline OTA & custom repo verified')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--upstream-installer', type=Path, required=True)
    parser.add_argument('--unixnu', type=Path)
    parser.add_argument('--uefi', type=Path)
    parser.add_argument('--fd', type=Path)
    parser.add_argument('--dtb', type=Path)
    parser.add_argument('--front-bin', type=Path, help='可选：直接使用预先编译好的 8 GB front.bin')
    parser.add_argument('--tail-dtb', type=Path, help='可选：直接使用预先编译好的 tail.dtb')
    parser.add_argument('--payload-zst', type=Path, help='可选：替换为新编译内核生成的 payload.zst 差分包')
    parser.add_argument('--payload-sha256', help='与 --payload-zst 对应的清零 SEED 后 payload 卷 SHA-256')
    parser.add_argument('--kernel-args', help='可选：更新 pack.json 中记录的 kernel_args 字符串')
    parser.add_argument('--edk2', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--changes', default='')
    parser.add_argument('--set-kernel-arg', action='append', default=[],
                        help='额外覆盖写入 unixnu.toml 的内核启动参数（KEY=VALUE，可多次指定）')
    parser.add_argument('--work', type=Path, default=REPO / 'build/repack-8gb')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()

    if bool(args.payload_zst) != bool(args.payload_sha256):
        raise SystemExit('--payload-zst and --payload-sha256 must be supplied together')

    args.work.mkdir(parents=True, exist_ok=True)
    pack_dir = args.work / 'pack'
    shutil.rmtree(pack_dir, ignore_errors=True)
    pack_dir.mkdir(parents=True)

    # 1. 提取上游公开 installer.img 中的 pack 目录
    _, _, upstream_both, _, _ = start_image.boot_parts(args.upstream_installer.read_bytes())
    extract_cpio_prefix(upstream_both, pack_dir, 'pack/')
    if not (pack_dir / 'pack.json').is_file() or not (pack_dir / 'payload.zst').is_file():
        raise SystemExit('failed to extract pack/ from upstream installer.img')

    # 2. 获取全新 8 GB front.bin 与 tail.dtb（直接传入或现场使用 BootShim 拼接）
    old_front = (pack_dir / 'front.bin').read_bytes()
    if args.front_bin and args.tail_dtb:
        new_front = args.front_bin.read_bytes()
        new_dtb = args.tail_dtb.read_bytes()
        board = tomllib.loads((REPO / 'board.toml').read_text())
        if new_front[56:60] != b'ARM\x64':
            raise SystemExit('front.bin does not carry a valid ARM64 kernel header')
        if new_dtb[:4] != b'\xd0\x0d\xfe\xed' or struct.unpack_from('>I', new_dtb, 4)[0] != len(new_dtb):
            raise SystemExit('invalid tail.dtb')
    else:
        for req_name in ('unixnu', 'uefi', 'fd', 'dtb'):
            if getattr(args, req_name) is None:
                raise SystemExit(f'--{req_name} is required when --front-bin / --tail-dtb are not supplied')
        with tempfile.TemporaryDirectory(prefix='front-8gb-') as scratch:
            new_front, new_dtb, board = build_front_and_dtb(
                args.unixnu.resolve(), args.uefi.resolve(), args.fd.resolve(), args.dtb.resolve(), Path(scratch)
            )
    print(f'front.bin: upstream={len(old_front)} bytes ({sha256_bytes(old_front)[:16]}...) -> '
          f'new 8GB={len(new_front)} bytes ({sha256_bytes(new_front)[:16]}...)')
    if len(new_front) != len(old_front):
        raise SystemExit(f'unexpected front.bin size difference: {len(new_front)} != {len(old_front)}')

    # 3. 写入新 8 GB 固件、DTB 以及可选的新内核差分 payload.zst，清理旧环境文件
    (pack_dir / 'front.bin').write_bytes(new_front)
    (pack_dir / 'tail.dtb').write_bytes(new_dtb)
    expected_payload_zst_sha = None
    expected_payload_sha = None
    if args.payload_zst:
        shutil.copy2(args.payload_zst.resolve(), pack_dir / 'payload.zst')
        expected_payload_zst_sha = sha256_file(pack_dir / 'payload.zst')
        expected_payload_sha = args.payload_sha256.strip().lower()
        print(f'payload.zst: replaced with {expected_payload_zst_sha[:16]}... '
              f'(volume sha256={expected_payload_sha[:16]}...)')
    for stale in ('linux.gz', 'installer.dtb', 'start.bin'):
        (pack_dir / stale).unlink(missing_ok=True)

    overrides = resolve_kernel_arg_overrides(board, args.set_kernel_arg)
    info = json.loads((pack_dir / 'pack.json').read_text())
    info['version'] = args.version
    info['board'] = board['board'].get('description', info.get('board', ''))
    if expected_payload_sha:
        info['payload_sha256'] = expected_payload_sha
    if args.kernel_args:
        info['kernel_args'] = args.kernel_args
    if overrides:
        info['kernel_args_override'] = overrides
        if 'kernel_args' in info:
            info['kernel_args'] = apply_overrides_to_cmdline(info['kernel_args'], overrides)
    info.pop('environment', None)
    info['files'] = {p.name: sha256_file(p) for p in sorted(pack_dir.iterdir()) if p.is_file() and p.name != 'pack.json'}
    (pack_dir / 'pack.json').write_text(json.dumps(info, indent=1, sort_keys=True) + '\n')

    # 4. 调用仓库标准 build-installer.py 重新构建 8 GB installer.img 与 installer.json
    subprocess.run([
        sys.executable, str(REPO / 'scripts/build-installer.py'),
        '--pack', str(pack_dir),
        '--edk2', str(args.edk2.resolve()),
        '--work', str(args.work / 'installer-work'),
        '--changes', args.changes,
        str(args.output.resolve()),
    ], check=True)

    # 5. 产物完整性自检
    verify_output(args.output.resolve(), sha256_bytes(new_front), args.version, overrides,
                  expected_payload_zst_sha, expected_payload_sha)


if __name__ == '__main__':
    main()

