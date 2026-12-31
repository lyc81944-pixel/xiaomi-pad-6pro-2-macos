#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""vmm-hide 通配符与排除列表内核补丁的主机回归测试（ASan + UBSan）。

验证：
1. patches/xnu-12377/series 包含 liuqin-macos-vmm-hide-expand.patch；
2. package/BootWatchdogPolicy.c 中内置 vmm-hide= 参数长度 < 255 字节，开启通配隐藏并排除
   launchd / WindowServer / watchdogd / loginwindow；
3. 从 patches/xnu-12377/liuqin-macos-vmm-hide-expand.patch 直接还原补丁后的
   native_vmm_present_hidden_in_list() C 实现，在 ASan + UBSan 下验证全部匹配与边界用例。
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PATCH = REPO / 'patches/xnu-12377/liuqin-macos-vmm-hide-expand.patch'
SERIES = REPO / 'patches/xnu-12377/series'
POLICY = REPO / 'package/BootWatchdogPolicy.c'

# 与上游 UniXNU macos-vmm-present-proc-filter.patch 应用后的原始片段一致（用于离线 git apply 验证）
BASE_SNIPPET = (
    "extern const char *proc_best_name(proc_t p);\n"
    "volatile uint32_t native_vmm_hide_hits = 0;\n"
    "\n"
    "static bool\n"
    "native_vmm_present_hidden_in_list(const char *list, const char *pname)\n"
    "{\n"
    "\tif (list == NULL || pname == NULL || pname[0] == '\\0' ||\n"
    "\t    list[0] == '\\0' || strcmp(list, \"0\") == 0 || strcmp(list, \"none\") == 0) {\n"
    "\t\treturn false;\n"
    "\t}\n"
    "\tsize_t plen = strlen(pname);\n"
    "\tfor (const char *item = list; *item != '\\0';) {\n"
    "\t\tconst char *comma = strchr(item, ',');\n"
    "\t\tsize_t len = comma != NULL ? (size_t)(comma - item) : strlen(item);\n"
    "\t\tif (len == plen && strncmp(item, pname, len) == 0) {\n"
    "\t\t\treturn true;\n"
    "\t\t}\n"
    "\t\tif (comma == NULL) {\n"
    "\t\t\tbreak;\n"
    "\t\t}\n"
    "\t\titem = comma + 1;\n"
    "\t}\n"
    "\treturn false;\n"
    "}\n"
)

TEST_HARNESS_TAIL = r'''
#include <assert.h>
#include <stdio.h>

int main(void) {
    const char *prod = "*,!launchd,!WindowServer,!watchdogd,!loginwindow";

    /* 1. 核心受保护系统进程必须继续看到 kern.hv_vmm_present = 1（不被隐藏） */
    assert(!native_vmm_present_hidden_in_list(prod, "launchd"));
    assert(!native_vmm_present_hidden_in_list(prod, "WindowServer"));
    assert(!native_vmm_present_hidden_in_list(prod, "watchdogd"));
    assert(!native_vmm_present_hidden_in_list(prod, "loginwindow"));

    /* 2. Apple 账户、系统设置（含空格）、iCloud、查找、App Store、FairPlay、连续互通、天气全部隐藏为 0 */
    const char *must_hide[] = {
        "AppleIDSettings",
        "System Settings",
        "FamilySettings",
        "FollowUpSettingsExtension",
        "appleaccountd",
        "accountsd",
        "cdpd",
        "cloudd",
        "bird",
        "findmydeviced",
        "FindMyMacd",
        "findmybeaconingd",
        "findmylocateagent",
        "findmydevice-user-agent",
        "App Store",
        "appstoreagent",
        "appstored",
        "amsaccountsd",
        "storeuid",
        "storekitagent",
        "passd",
        "adid",
        "fairplayd",
        "fairplaydeviceidentityd",
        "akd",
        "apsd",
        "identityservicesd",
        "imagent",
        "AirPlay Receiver",
        "AirPlayXPCHelper",
        "AirPlayUIAgent",
        "ControlCenter",
        "sharingd",
        "rapportd",
        "wifip2pd",
        "Weather",
        "WeatherWidget",
    };
    for (size_t i = 0; i < sizeof(must_hide) / sizeof(must_hide[0]); ++i) {
        assert(native_vmm_present_hidden_in_list(prod, must_hide[i]));
    }

    /* 3. 顺序无关：排除项写在 * 之前同样生效 */
    assert(!native_vmm_present_hidden_in_list("!WindowServer,*", "WindowServer"));
    assert(native_vmm_present_hidden_in_list("!WindowServer,*", "AppleIDSettings"));

    /* 4. 前缀通配与前缀排除 */
    assert(native_vmm_present_hidden_in_list("AppleID*,!AppleIDDebug", "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list("AppleID*,!AppleIDDebug", "AppleIDDebug"));
    assert(!native_vmm_present_hidden_in_list("AppleID*,!AppleIDDebug", "OtherProc"));
    assert(!native_vmm_present_hidden_in_list("*,!Window*", "WindowServer"));
    assert(!native_vmm_present_hidden_in_list("*,!Window*", "WindowManager"));
    assert(native_vmm_present_hidden_in_list("*,!Window*", "AppleIDSettings"));

    /* 5. 向后兼容上游精确白名单及关闭语义 */
    assert(native_vmm_present_hidden_in_list("adid,fairplayd,akd", "akd"));
    assert(!native_vmm_present_hidden_in_list("adid,fairplayd,akd", "akd2"));
    assert(!native_vmm_present_hidden_in_list("adid,fairplayd,akd", "WindowServer"));
    assert(!native_vmm_present_hidden_in_list("0", "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list("none", "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list("", "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list(NULL, "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list(prod, NULL));
    assert(!native_vmm_present_hidden_in_list(prod, ""));

    /* 6. 畸形逗号/孤立感叹号不越界不崩溃 */
    assert(native_vmm_present_hidden_in_list(",,!,*,!WindowServer,,", "AppleIDSettings"));
    assert(!native_vmm_present_hidden_in_list(",,!,*,!WindowServer,,", "WindowServer"));
    assert(!native_vmm_present_hidden_in_list("!", "AppleIDSettings"));

    printf("PASS: vmm-hide wildcard & exclusion checks (ASan/UBSan)\n");
    return 0;
}
'''


def main():
    series_lines = [line.strip() for line in SERIES.read_text().splitlines() if line.strip() and not line.strip().startswith('#')]
    assert 'liuqin-macos-vmm-hide-expand.patch' in series_lines, 'patch missing from patches/xnu-12377/series'

    policy_text = POLICY.read_text()
    m = re.search(r'vmm-hide=([^\s"]+)', policy_text)
    assert m, 'vmm-hide boot-arg missing in BootWatchdogPolicy.c'
    vmm_val = m.group(1)
    assert len(vmm_val) < 255, f'vmm-hide exceeds 255-byte kernel buffer: {len(vmm_val)}'
    tokens = set(vmm_val.split(','))
    assert '*' in tokens, 'vmm-hide must include wildcard *'
    for keep in ('!launchd', '!WindowServer', '!watchdogd', '!loginwindow'):
        assert keep in tokens, f'vmm-hide missing safety exclusion {keep}'

    with tempfile.TemporaryDirectory(prefix='vmm-hide-test-') as tmp:
        td = Path(tmp)
        subprocess.run(['git', 'init', '-q'], cwd=td, check=True)
        hvg = td / 'bsd/kern/hvg_sysctl.c'
        hvg.parent.mkdir(parents=True)
        # 填充与真实 bsd/kern/hvg_sysctl.c 对齐的前置空行，直接执行真实 git apply 验证
        hvg.write_text('\n' * 136 + BASE_SNIPPET + '\nstatic int\nsysctl_vmm_present(void)\n{\n\treturn 0;\n}\n')
        apply_res = subprocess.run(['git', 'apply', str(PATCH)], cwd=td, text=True, capture_output=True)
        if apply_res.returncode != 0:
            print('git apply failed:', apply_res.stderr, file=sys.stderr)
            raise SystemExit(1)

        patched_body = hvg.read_text()
        patched_body = patched_body.split('\nstatic int\nsysctl_vmm_present', 1)[0]
        assert 'native_vmm_token_matches' in patched_body
        assert 'native_vmm_present_hidden_in_list' in patched_body

        c_code = (
            '#include <stdbool.h>\n'
            '#include <stddef.h>\n'
            '#include <stdint.h>\n'
            '#include <string.h>\n'
            'typedef void *proc_t;\n'
            + patched_body + '\n'
            + TEST_HARNESS_TAIL
        )
        c_src = td / 'test_vmm_hide.c'
        c_bin = td / 'test_vmm_hide'
        c_src.write_text(c_code)
        res = subprocess.run(
            ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined', str(c_src), '-o', str(c_bin)],
            text=True, capture_output=True
        )
        if res.returncode != 0:
            print(res.stdout, file=sys.stderr)
            print(res.stderr, file=sys.stderr)
            raise SystemExit(1)
        run = subprocess.run([str(c_bin)], text=True, capture_output=True)
        if run.returncode != 0:
            print(run.stdout, file=sys.stderr)
            print(run.stderr, file=sys.stderr)
            raise SystemExit(1)
        print(run.stdout.strip())
        print(f'BootWatchdogPolicy.c vmm-hide={vmm_val} ({len(vmm_val)} bytes) verified OK')


if __name__ == '__main__':
    main()
