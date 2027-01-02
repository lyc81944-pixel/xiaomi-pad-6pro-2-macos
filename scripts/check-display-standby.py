#!/usr/bin/env python3
"""Host checks of package/LiuqinDisplayStandby.h (SM8475 DPU 8.1 + Dual DSI 6G v2.6.0 standby math and formatting)."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "LiuqinDisplayStandby.h"

static unsigned checks;
static void check(bool ok, const char *what) {
    ++checks;
    if (!ok) {
        fprintf(stderr, "FAIL: %s\n", what);
        exit(1);
    }
}

int main(void) {
    // 1. SM8475 真机 DpuProbe 核实的基址与 6G +4 偏移
    check(LQ_DISP_MDP_BASE == UINT64_C(0x0AE01000), "MDP base");
    check(LQ_DISP_INTF1_OFF == 0x35000u && LQ_DISP_INTF2_OFF == 0x36000u, "INTF1/INTF2 offsets");
    check(LQ_DISP_INTF_TIMING_EN == 0x000u && LQ_DISP_INTF_STATUS == 0x26Cu, "DPU 8.1 INTF regs");
    check(LQ_DISP_DSI0_BASE == UINT64_C(0x0AE94000) && LQ_DISP_DSI1_BASE == UINT64_C(0x0AE96000), "Dual DSI bases");
    check(lq_dsi_reg_off(LQ_DSI_XML_CTRL) == 0x004u, "DSI 6G CTRL physical offset");
    check(lq_dsi_reg_off(LQ_DSI_XML_CLK_CTRL) == 0x11Cu, "DSI 6G CLK_CTRL physical offset");
    check(lq_dsi_reg_off(LQ_DSI_XML_INTR_CTRL) == 0x110u, "DSI 6G INTR_CTRL physical offset");
    check(lq_dsi_reg_off(LQ_DSI_XML_TRIG_DMA) == 0x090u, "DSI 6G TRIG_DMA physical offset");

    // 2. 待机模式边界校验（默认安全模式为 0）
    check(LQ_DISP_MODE_OFF == 0, "default safe mode is 0");
    check(!lq_disp_mode_valid(-1) && !lq_disp_mode_valid(4) && !lq_disp_mode_valid(99), "invalid modes rejected");
    for (int m = 0; m <= 3; ++m) check(lq_disp_mode_valid(m) == 1, "valid mode accepted");

    // 3. DSI 硬件版本校验（SM8475 = 0x2006xxxx）
    check(lq_disp_dsi_version_ok(0x20060000u, 0x20060000u) == 1, "SM8475 DSI 2.6 accepted");
    check(lq_disp_dsi_version_ok(0x20060001u, 0x20060002u) == 1, "SM8475 DSI 2.6 minor accepted");
    check(lq_disp_dsi_version_ok(0x20070000u, 0x20070000u) == 0, "SM8550 DSI 2.7 rejected");
    check(lq_disp_dsi_version_ok(0x20060000u, 0u) == 0, "missing DSI1 rejected");

    // 4. MDSS SMMU 32-bit 恒等映射 DMA 地址校验
    check(lq_disp_dma_pa_valid(0x80000000ULL, 4096ULL) == 1, "DMA lower bound accepted");
    check(lq_disp_dma_pa_valid(0xFFFFF000ULL, 4096ULL) == 1, "DMA upper page accepted");
    check(lq_disp_dma_pa_valid(0xFFFFF000ULL, 4097ULL) == 0, "DMA overflow past 4 GiB rejected");
    check(lq_disp_dma_pa_valid(0x7FFFF000ULL, 4096ULL) == 0, "DMA below 0x80000000 rejected");
    check(lq_disp_dma_pa_valid(0x100000000ULL, 4096ULL) == 0, "DMA above 4 GiB rejected");
    check(lq_disp_dma_pa_valid(0x80001002ULL, 4ULL) == 0, "unaligned DMA address rejected");
    check(lq_disp_dma_pa_valid(0x80001000ULL, 0ULL) == 0, "zero-byte DMA rejected");

    // 5. 对照真机实测 DSI_CTRL = 0x000001F7 的模式切换位运算
    check(lq_dsi_ctrl_for_lp_cmd(0x000001F7u) == 0x000001F5u, "LP CMD mode clears VID_MODE_EN and keeps lanes+EN+CMD");
    check(lq_dsi_ctrl_paused(0x000001F7u) == 0x000001F0u, "paused CTRL clears EN/VID/CMD and preserves lane config");

    // 6. DMA_CTRL LP 模式与 INTR_CTRL 掩码保留
    check(lq_dsi_dma_ctrl_lp(LQ_DSI_CMD_DMA_BROADCAST_EN | LQ_DSI_CMD_DMA_FROM_FB) ==
          (LQ_DSI_CMD_DMA_BROADCAST_EN | LQ_DSI_CMD_DMA_LOW_POWER),
          "DMA LP sets LOW_POWER, clears FROM_FB, preserves BROADCAST_EN");
    const uint32_t cur_intr = 0x02000201u; // mask bits + stale status bit 0
    check(lq_dsi_intr_clear_word(cur_intr, LQ_DSI_IRQ_CMD_DMA_DONE) == 0x02000201u,
          "INTR clear preserves mask bits and writes W1C status bit");
    check(lq_dsi_intr_clear_word(0x00000102u, LQ_DSI_IRQ_CMD_DMA_DONE) == 0x00000003u,
          "INTR clear drops unrelated status bit 8 while keeping mask bit 1");

    // 7. MIPI DCS 短包 DMA 编码（小端 4 字节：[cmd, 0x00, (vc<<6)|0x05, 0x80]）
    check(lq_dsi_pack_dcs_short_u32(0u, LQ_MIPI_DCS_SET_DISPLAY_OFF) == 0x80050028u, "DCS DISPLAY_OFF");
    check(lq_dsi_pack_dcs_short_u32(0u, LQ_MIPI_DCS_ENTER_SLEEP_MODE) == 0x80050010u, "DCS SLEEP_IN");
    check(lq_dsi_pack_dcs_short_u32(0u, LQ_MIPI_DCS_EXIT_SLEEP_MODE) == 0x80050011u, "DCS SLEEP_OUT");
    check(lq_dsi_pack_dcs_short_u32(0u, LQ_MIPI_DCS_SET_DISPLAY_ON) == 0x80050029u, "DCS DISPLAY_ON");
    check(lq_dsi_pack_dcs_short_u32(2u, LQ_MIPI_DCS_SET_DISPLAY_OFF) == 0x80850028u, "DCS VC=2 encoding");

    // 8. 睡眠期晚到帧唤醒拦截决策
    check(lq_disp_allow_frame_wake(0u) == 1, "frame wake allowed when awake");
    check(lq_disp_allow_frame_wake(1u) == 0, "frame wake blocked while system is sleeping");

    // 9. 诊断输出格式化与边界保护
    struct lq_disp_diag d;
    memset(&d, 0, sizeof d);
    d.mode = LQ_DISP_MODE_AUDIT;
    d.state = LQ_DISP_STATE_AWAKE;
    d.hw_ok = 1u;
    d.dma_ok = 1u;
    d.dma_pa_lo = 0x81234000u;
    d.mdp_ver = 0x80050000u;
    d.intf1_en = 1u; d.intf1_st = 1u;
    d.intf2_en = 1u; d.intf2_st = 1u;
    d.skipped_wakes = 3u;
    d.dsi[0].ver = 0x20060000u; d.dsi[0].ctrl = 0x1F7u; d.dsi[0].clk_ctrl = 0x23Fu;
    d.dsi[1].ver = 0x20060000u; d.dsi[1].ctrl = 0x1F7u; d.dsi[1].clk_ctrl = 0x23Fu;

    char row[256];
    check(lq_disp_format_diag_row(&d, 0u, row, sizeof row) == 1, "row 0 formatted");
    check(strstr(row, "[disp standby] mode=1 st=0 hw=1 dma=1(0x81234000) mdp=0x80050000") != NULL, "row 0 content");
    check(strstr(row, "skip=3 fail=0@0") != NULL, "row 0 skip counter");
    check(lq_disp_format_diag_row(&d, 1u, row, sizeof row) == 1, "row 1 formatted");
    check(strstr(row, "[disp dsi0] ver=0x20060000 ctrl=0x1f7") != NULL, "row 1 content");
    check(lq_disp_format_diag_row(&d, 2u, row, sizeof row) == 1, "row 2 formatted");
    check(strstr(row, "[disp dsi1] ver=0x20060000 ctrl=0x1f7") != NULL, "row 2 content");
    check(lq_disp_format_diag_row(&d, 3u, row, sizeof row) == 0, "row 3 stops iteration");
    check(lq_disp_format_diag_row(NULL, 0u, row, sizeof row) == 0, "null diag safe");
    check(lq_disp_format_diag_row(&d, 0u, row, 0u) == 0, "zero cap safe");

    printf("display standby checks: %u passed\n", checks);
    return 0;
}
"""


def main():
    cpp = (ROOT / 'package/LiuqinDisplayStandby.cpp').read_text()
    for sym in (
        'sheng_display_standby_probe',
        'sheng_display_standby_control',
        'sheng_display_standby_diag_row',
        'sheng_display_standby_sleep_quiesce',
        'sheng_display_standby_wait_awake',
        'sheng_display_standby_notify',
        'lq_disp_allow_frame_wake',
    ):
        assert sym in cpp, f'missing symbol {sym} in LiuqinDisplayStandby.cpp'
    assert 'unsigned bootMode = LQ_DISP_MODE_VIDEO_PAUSE;' in cpp, 'default display standby mode should be verified mode 2'

    with tempfile.TemporaryDirectory() as tmp:
        cc = os.environ.get('CC', 'cc')
        cxx = os.environ.get('CXX', 'c++')
        for label, compiler, ext, std in (
            ('c11', cc, '.c', '-std=c11'),
            ('cxx17', cxx, '.cpp', '-std=c++17'),
        ):
            src, exe = Path(tmp) / f'check_{label}{ext}', Path(tmp) / f'check_{label}'
            src.write_text(MAIN)
            subprocess.run(
                [compiler, std, '-Wall', '-Wextra', '-Wsign-compare', '-Werror',
                 '-fsanitize=address,undefined', '-I', str(ROOT / 'package'), str(src), '-o', str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
