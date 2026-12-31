#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""开机状态离线 OTA 暂存区全链路主机回归测试。

验证：
1. C/C++ (ASan + UBSan)：package/LiuqinOtaStage.h 协议编解码与 CRC32 校验，以及
   drivers/ShengUfs/RootCommands.h 中 gStore / gLog / gOta 三窗口互斥与越界拒写；
2. 跨语言二进制互操作：C 端构造 LIUQINUP 头部与模拟 ANDROID! 镜像 -> Python 安装器
   installer/tablet/ota_stage.py 探测、流式提取校验 SHA-256 及自动清零防死循环；
3. 故障注入：坏 CRC32、坏 SHA-256、缺少 ANDROID! 头、过小分区均安全拒绝并清零头部；
4. 集成检查：weak defaults 生成器、Python 语法编译及 userland/ota/liuqin-update.m 静态约束。
"""
import hashlib
import os
import py_compile
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'installer/tablet'))
import ota_stage  # noqa: E402

C_TEST_SRC = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "package/LiuqinOtaStage.h"

static void test_header_codec(const char *dump_header_path, const char *sha_hex, uint64_t img_size) {
    uint8_t digest[32];
    for (int i = 0; i < 32; ++i) {
        unsigned v = 0;
        assert(sscanf(sha_hex + i * 2, "%02x", &v) == 1);
        digest[i] = (uint8_t)v;
    }

    uint8_t blk[LIUQIN_OTA_BLOCK_BYTES];
    liuqin_ota_build_header_block(blk, img_size, digest, "0.1.12");

    struct liuqin_ota_header hdr;
    assert(liuqin_ota_parse_header_block(blk, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 1);
    assert(hdr.image_size == img_size);
    assert(strcmp(hdr.version, "0.1.12") == 0);
    assert(memcmp(hdr.sha256, digest, 32) == 0);

    /* 写入文件供 Python ota_stage.py 跨语言解析校验 */
    FILE *fp = fopen(dump_header_path, "wb");
    assert(fp != NULL);
    assert(fwrite(blk, 1, sizeof(blk), fp) == sizeof(blk));
    fclose(fp);

    /* 1. 篡改 CRC 应拒绝 */
    uint8_t bad[LIUQIN_OTA_BLOCK_BYTES];
    memcpy(bad, blk, sizeof(blk));
    bad[124] ^= 0x01;
    assert(liuqin_ota_parse_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 0);

    /* 2. 篡改魔数应拒绝 */
    memcpy(bad, blk, sizeof(blk));
    bad[0] = 'X';
    assert(liuqin_ota_parse_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 0);

    /* 3. 大小小于 4096 应拒绝 */
    liuqin_ota_build_header_block(bad, 4095, digest, "0.1.12");
    assert(liuqin_ota_parse_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 0);

    /* 4. 大小超出上限应拒绝 */
    liuqin_ota_build_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES + 1, digest, "0.1.12");
    assert(liuqin_ota_parse_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 0);

    /* 5. 版本号含不可打印控制字符应拒绝 */
    liuqin_ota_build_header_block(bad, img_size, digest, "0.1.\n12");
    assert(liuqin_ota_parse_header_block(bad, LIUQIN_OTA_MAX_IMAGE_BYTES, &hdr) == 0);
}

int main(int argc, char **argv) {
    assert(argc == 4);
    uint64_t sz = strtoull(argv[3], NULL, 10);
    test_header_codec(argv[1], argv[2], sz);
    printf("C header codec tests PASSED\n");
    return 0;
}
'''

CPP_WINDOW_TEST_SRC = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>

using Callback = uint64_t (*)(unsigned operation, uint64_t address, uint64_t value, void *bytes);
extern "C" {
void ufs_test_reset(Callback cb, uint64_t physical);
uint32_t ufs_test_store_open(uint64_t first, uint64_t blocks);
uint32_t ufs_test_log_open(uint64_t first, uint64_t blocks);
uint32_t ufs_test_ota_open(uint64_t first, uint64_t blocks);
bool ufs_test_in_window(uint64_t lba, uint32_t blocks);
uint32_t ufs_test_write(uint8_t lun, uint64_t lba, uint32_t blocks, const void *src);
}

static uint64_t dummy_cb(unsigned, uint64_t, uint64_t, void *) { return 0; }

int main() {
    ufs_test_reset(dummy_cb, 0x10000000ULL);

    /* 模拟 64 GiB 分区末尾几何：
     * store: [1000000, 1100000)
     * ota:   [1400000, 1465536)  (256 MiB = 65536 blocks)
     * log:   [1465536, 1539264)  (288 MiB = 73728 blocks)
     */
    assert(ufs_test_store_open(1000000, 100000) == 1);
    assert(ufs_test_log_open(1465536, 73728) == 1);

    /* 与 store 重叠 1 块 -> 必须拒绝 */
    assert(ufs_test_ota_open(1099999, 65536) == 0);
    /* 与 log 重叠 1 块 -> 必须拒绝 */
    assert(ufs_test_ota_open(1400001, 65536) == 0);
    /* 0 块或溢出 -> 必须拒绝 */
    assert(ufs_test_ota_open(1400000, 0) == 0);
    assert(ufs_test_ota_open(UINT64_MAX - 10, 65536) == 0);

    /* 紧贴 log 下界（无重叠）-> 允许打开 */
    assert(ufs_test_ota_open(1400000, 65536) == 1);
    /* 二次重复打开必须拒绝（由 NativeUfs 做幂等封装） */
    assert(ufs_test_ota_open(1400000, 65536) == 0);

    /* 窗口内合法读写 */
    assert(ufs_test_in_window(1400000, 1) == true);
    assert(ufs_test_in_window(1400000, 65536) == true);
    assert(ufs_test_in_window(1465535, 1) == true);

    /* 窗口外越界 1 块 -> 必须拒绝 */
    assert(ufs_test_in_window(1399999, 1) == false);
    assert(ufs_test_in_window(1399999, 2) == false);
    assert(ufs_test_in_window(1465535, 2) == false);
    assert(ufs_test_in_window(1465536, 1) == true); /* log 窗口首块 */
    assert(ufs_test_in_window(1539264, 1) == false); /* 越出 log 窗口 */

    /* 非 LUN 0 或窗口外写 -> 在提交硬件前立即被 kIOReturnBadArgument/kIOReturnUnsupported 拒绝 */
    uint8_t dummy[4096] = {0};
    assert(ufs_test_write(0, 1399999, 1, dummy) != 0);
    assert(ufs_test_write(1, 1400000, 1, dummy) != 0);

    /* 反向校验：先开 OTA，再开与其重叠的 store/log 同样必须被拒绝 */
    ufs_test_reset(dummy_cb, 0x10000000ULL);
    assert(ufs_test_ota_open(1400000, 65536) == 1);
    assert(ufs_test_store_open(1350000, 50001) == 0);
    assert(ufs_test_log_open(1465535, 73728) == 0);
    assert(ufs_test_store_open(1300000, 100000) == 1);
    assert(ufs_test_log_open(1465536, 73728) == 1);

    printf("C++ RootCommands 3-window isolation tests PASSED\n");
    return 0;
}
'''


def run_cmd(cmd, **kw):
    res = subprocess.run(cmd, text=True, capture_output=True, **kw)
    if res.returncode != 0:
        print('COMMAND FAILED:', ' '.join(map(str, cmd)), file=sys.stderr)
        print(res.stdout, file=sys.stderr)
        print(res.stderr, file=sys.stderr)
        raise SystemExit(1)
    return res


def test_c_and_cross_language():
    with tempfile.TemporaryDirectory(prefix='ota-stage-test-') as tmp:
        td = Path(tmp)
        # 1. 准备一份模拟 installer.img（非 4096 对齐长度，检验尾块补零与精确截取）
        payload_data = b'ANDROID!' + os.urandom(3 * 1024 * 1024 + 137)
        payload_sha = hashlib.sha256(payload_data).hexdigest()

        # 2. 编译运行 C 头部编解码测试（ASan + UBSan）并输出二进制头部
        c_src = td / 'test_hdr.c'
        c_bin = td / 'test_hdr'
        c_hdr = td / 'c_header.bin'
        c_src.write_text(C_TEST_SRC)
        run_cmd(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                 f'-I{REPO}', str(c_src), '-o', str(c_bin)])
        res = run_cmd([str(c_bin), str(c_hdr), payload_sha, str(len(payload_data))])
        print(res.stdout.strip())

        # 3. 编译运行 C++ RootCommands 三窗口互斥防越界测试（ASan + UBSan，直接链接真实桥接代码）
        cpp_src = td / 'test_win.cpp'
        cpp_bin = td / 'test_win'
        cpp_src.write_text(CPP_WINDOW_TEST_SRC)
        run_cmd(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-unused-variable',
                 '-fsanitize=address,undefined', f'-I{REPO}',
                 str(REPO / 'drivers/ShengUfs/tests/RootCommandsBridge.cpp'), str(cpp_src), '-o', str(cpp_bin)])
        res = run_cmd([str(cpp_bin)])
        print(res.stdout.strip())

        # 4. 创建 600 MiB 稀疏分区镜像（不占实际磁盘空间），写入 C 端生成的头部 + 模拟镜像
        part = td / 'macos.part'
        part_size = 600 * 1024 * 1024
        with open(part, 'wb') as f:
            f.truncate(part_size)

        assert ota_stage.probe(part) is None, 'empty partition should have no staged OTA'

        base = ota_stage.region_offset(part_size)
        assert base == part_size - 544 * 1024 * 1024
        c_header_bytes = c_hdr.read_bytes()
        assert len(c_header_bytes) == 4096

        # 交叉校验：Python 解析 C 端构造的头部，并且和 Python 自己构造的头部逐字节完全一致
        py_header_bytes = ota_stage.build_header_block(len(payload_data), bytes.fromhex(payload_sha), '0.1.12')
        assert c_header_bytes == py_header_bytes, 'C and Python header blocks must match byte-for-byte'

        with open(part, 'r+b') as f:
            f.seek(base + 4096)
            f.write(payload_data)
            f.seek(base)
            f.write(c_header_bytes)

        info = ota_stage.probe(part)
        assert info is not None
        assert info['version'] == '0.1.12'
        assert info['size'] == len(payload_data)
        assert info['sha256'] == payload_sha

        # 5. 流式提取并验证内容一致 + 头部已被自动清零防死循环
        out_img = td / 'extracted.img'
        progress_calls = []
        extracted = ota_stage.extract(part, out_img, report=lambda d, t: progress_calls.append((d, t)))
        assert extracted is not None and extracted['version'] == '0.1.12'
        assert out_img.read_bytes() == payload_data
        assert progress_calls and progress_calls[-1] == (len(payload_data), len(payload_data))
        assert ota_stage.probe(part) is None, 'header must be cleared after extract to prevent boot loop'

        # 6. 故障注入 A：镜像被破坏 1 字节 -> SHA-256 拒绝、删除输出文件且清零头部
        src_img = td / 'src.img'
        src_img.write_bytes(payload_data)
        ota_stage.stage_file(part, src_img, '0.1.12')
        assert ota_stage.probe(part) is not None
        with open(part, 'r+b') as f:
            f.seek(base + 4096 + 100)
            orig = f.read(1)
            f.seek(base + 4096 + 100)
            f.write(bytes([orig[0] ^ 0xff]))
        bad_out = td / 'bad.img'
        try:
            ota_stage.extract(part, bad_out)
            raise AssertionError('corrupted payload should have failed SHA-256 check')
        except ValueError:
            pass
        assert not bad_out.exists(), 'corrupted output must be removed'
        assert ota_stage.probe(part) is None, 'header must be cleared even when SHA-256 fails'

        # 7. 故障注入 B：缺少 ANDROID! 魔数 -> 拒绝并清零头部
        non_android = td / 'not_android.img'
        non_android.write_bytes(b'NOTBOOT!' + bytes(8192))
        ota_stage.stage_file(part, non_android, '0.1.12')
        try:
            ota_stage.extract(part, bad_out)
            raise AssertionError('non-ANDROID image should be rejected')
        except ValueError:
            pass
        assert not bad_out.exists()
        assert ota_stage.probe(part) is None

        # 8. 故障注入 C：小于 544 MiB 的设备安全返回 None
        tiny = td / 'tiny.part'
        with open(tiny, 'wb') as f:
            f.truncate(128 * 1024 * 1024)
        assert ota_stage.probe(tiny) is None

        # 9. weak defaults 生成器检查
        weak_out = td / 'weak.c'
        run_cmd([sys.executable, str(REPO / 'scripts/gen-liuqin-weak-defaults.py'),
                 str(weak_out), str(REPO / 'package/BootDiagExport.c'), str(REPO / 'package/ShengPowerPolicy.h')])
        weak_text = weak_out.read_text()
        for sym in ('native_ufs_ota_open', 'native_ufs_ota_write', 'native_ufs_ota_read', 'native_ufs_ota_sync'):
            assert sym in weak_text, f'missing weak default for {sym}'

        print('Python cross-language, fault-injection & weak-defaults tests PASSED')


def test_python_and_tool_checks():
    for rel in ('installer/tablet/ota_stage.py', 'installer/tablet/setup.py',
                'scripts/build-wifi-userspace.py', 'scripts/repack-8gb-installer-linux.py',
                'scripts/build-liuqin-gop-display-27.py'):
        py_compile.compile(str(REPO / rel), doraise=True)

    src = (REPO / 'userland/ota/liuqin-update.m').read_text()
    assert 'kIOMasterPortDefault' not in src, 'do not use deprecated kIOMasterPortDefault'
    for token in ('LiuqinOtaStage.h', 'kern.unixnu_ota_stage', 'kern.unixnu_ota_status',
                  'LiuqinStatus', 'request-next', 'ANDROID!', 'kIOMainPortDefault'):
        assert token in src, f'liuqin-update.m missing required token: {token}'
    print('Syntax & static integration checks PASSED')


def main():
    test_c_and_cross_language()
    test_python_and_tool_checks()
    print('ALL OTA STAGE CHECKS PASSED')


if __name__ == '__main__':
    main()
