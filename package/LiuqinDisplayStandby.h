// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8475 (Xiaomi Pad 6 Pro / liuqin) DPU 8.1 + Dual DSI 6G v2.6.0 显示流水线睡眠待机常量、
// MIPI DCS 短包编码器、状态机决策与诊断格式化函数。
// 硬件寄存器基址与实时值已对照真机 DpuProbe (m81_42_02_0b 华星屏) 读数核实：
//   - MDP 0x0AE01000 (ver 0x80050000), INTF_1 0x35000, INTF_2 0x36000, TIMING_EN +0x000, STATUS +0x26C
//   - DSI0 0x0AE94000 / DSI1 0x0AE96000 (ver 0x20060000), 6G 偏移 +4: CTRL 0x1F7, CLK_CTRL 0x23F
// 纯 C11 零内核依赖，由 scripts/check-display-standby.py 在 ASan/UBSan 下全覆盖验证。
#ifndef LIUQIN_DISPLAY_STANDBY_H
#define LIUQIN_DISPLAY_STANDBY_H
#include <stddef.h>
#include <stdint.h>
#ifndef __cplusplus
#include <stdbool.h>
#endif
#if defined(KERNEL) || defined(XNU_KERNEL_PRIVATE)
#include <libkern/libkern.h>
#else
#include <stdio.h>
#endif

#ifdef __cplusplus
extern "C" {
#endif

// ---- SM8475 DPU 8.1 MDP / Dual DSI 6G v2.6.0 物理地址与偏移 ----
#define LQ_DISP_MDP_BASE              UINT64_C(0x0AE01000)
#define LQ_DISP_MDP_SIZE              UINT64_C(0x40000)
#define LQ_DISP_MDP_VERSION_OFF       0x000u
#define LQ_DISP_INTF1_OFF             0x35000u
#define LQ_DISP_INTF2_OFF             0x36000u
#define LQ_DISP_INTF_TIMING_EN        0x000u
#define LQ_DISP_INTF_STATUS           0x26Cu
#define LQ_DISP_INTF_STATUS_ACTIVE    0x00000001u

#define LQ_DISP_DSI0_BASE             UINT64_C(0x0AE94000)
#define LQ_DISP_DSI1_BASE             UINT64_C(0x0AE96000)
#define LQ_DISP_DSI_SIZE              UINT64_C(0x400)
#define LQ_DSI_6G_SHIFT               4u
#define LQ_DSI_RAW_HW_VERSION         0x000u
#define LQ_DSI_SM8475_VERSION_MASK    0xFFFF0000u
#define LQ_DSI_SM8475_VERSION_VAL     0x20060000u

// 逻辑 dsi.xml 偏移（经 lq_dsi_reg_off() 加 4 后为物理偏移）
#define LQ_DSI_XML_CTRL               0x000u
#define LQ_DSI_XML_STATUS0            0x004u
#define LQ_DSI_XML_VID_CFG0           0x00Cu
#define LQ_DSI_XML_CMD_DMA_CTRL       0x038u
#define LQ_DSI_XML_DMA_BASE           0x044u
#define LQ_DSI_XML_DMA_LEN            0x048u
#define LQ_DSI_XML_TRIG_DMA           0x08Cu
#define LQ_DSI_XML_INTR_CTRL          0x10Cu
#define LQ_DSI_XML_CLK_CTRL           0x118u
#define LQ_DSI_XML_CLK_STATUS         0x11Cu

#define LQ_DSI_CTRL_ENABLE            (1u << 0)
#define LQ_DSI_CTRL_VID_MODE_EN       (1u << 1)
#define LQ_DSI_CTRL_CMD_MODE_EN       (1u << 2)
#define LQ_DSI_CTRL_ENGINES_MASK      (LQ_DSI_CTRL_ENABLE | LQ_DSI_CTRL_VID_MODE_EN | LQ_DSI_CTRL_CMD_MODE_EN)

#define LQ_DSI_STATUS0_CMD_BUSY       (1u << 0)
#define LQ_DSI_STATUS0_DMA_BUSY       (1u << 1)
#define LQ_DSI_STATUS0_VID_BUSY       (1u << 3)

#define LQ_DSI_CMD_DMA_LOW_POWER      (1u << 26)
#define LQ_DSI_CMD_DMA_FROM_FB        (1u << 28)
#define LQ_DSI_CMD_DMA_BROADCAST_EN   (1u << 31)

#define LQ_DSI_IRQ_CMD_DMA_DONE       (1u << 0)
#define LQ_DSI_IRQ_MASK_BITS          0x02220202u

// MDSS SMMU 32-bit 恒等映射区间（drivers/ShengUfs/NativeUfs.cpp dpuEnable() l1[2..3]）
#define LQ_DISP_DMA_IOVA_MIN          UINT64_C(0x80000000)
#define LQ_DISP_DMA_IOVA_MAX          UINT64_C(0x100000000)

// MIPI DSI DCS 常用命令
#define LQ_MIPI_DSI_DCS_SHORT_WRITE   0x05u
#define LQ_MIPI_DCS_ENTER_SLEEP_MODE  0x10u
#define LQ_MIPI_DCS_EXIT_SLEEP_MODE   0x11u
#define LQ_MIPI_DCS_SET_DISPLAY_OFF   0x28u
#define LQ_MIPI_DCS_SET_DISPLAY_ON    0x29u
#define LQ_MSM_DSI_DMA_FLAG_LAST      0x80u

// 待机模式（通过 kern.unixnu_disp_standby 或 disp-standby=<n> 控制，默认 0）
enum lq_disp_standby_mode {
    LQ_DISP_MODE_OFF         = 0,  // 完全关闭（默认安全模式）
    LQ_DISP_MODE_AUDIT       = 1,  // 只读硬件审计（不写任何寄存器）
    LQ_DISP_MODE_VIDEO_PAUSE = 2,  // 睡眠时停 DPU INTF + DSI Video（无需 DMA，释放内存自刷新）
    LQ_DISP_MODE_SLEEP_IN    = 3,  // 睡眠时停视频流 + 发 MIPI DISPLAY_OFF/SLEEP_IN，唤醒发 SLEEP_OUT/DISPLAY_ON
};

enum lq_disp_standby_state {
    LQ_DISP_STATE_AWAKE      = 0,
    LQ_DISP_STATE_PAUSED     = 1,  // 已停 DPU + DSI 视频流（未发 SLEEP_IN）
    LQ_DISP_STATE_SLEEP_IN   = 2,  // 已停视频流并已向面板发送 DISPLAY_OFF + SLEEP_IN
};

static inline uint32_t lq_dsi_reg_off(uint32_t xml_off)
{
    return xml_off + LQ_DSI_6G_SHIFT;
}

static inline int lq_disp_mode_valid(int mode)
{
    return mode >= (int)LQ_DISP_MODE_OFF && mode <= (int)LQ_DISP_MODE_SLEEP_IN;
}

static inline int lq_disp_dsi_version_ok(uint32_t ver0, uint32_t ver1)
{
    return ((ver0 & LQ_DSI_SM8475_VERSION_MASK) == LQ_DSI_SM8475_VERSION_VAL) &&
           ((ver1 & LQ_DSI_SM8475_VERSION_MASK) == LQ_DSI_SM8475_VERSION_VAL);
}

static inline int lq_disp_dma_pa_valid(uint64_t pa, uint64_t bytes)
{
    if (bytes == 0u || pa < LQ_DISP_DMA_IOVA_MIN) return 0;
    if (pa > LQ_DISP_DMA_IOVA_MAX || bytes > LQ_DISP_DMA_IOVA_MAX - pa) return 0;
    return (pa & 3u) == 0u ? 1 : 0;
}

static inline uint32_t lq_dsi_ctrl_for_lp_cmd(uint32_t saved_ctrl)
{
    return (saved_ctrl & ~LQ_DSI_CTRL_VID_MODE_EN) | LQ_DSI_CTRL_ENABLE | LQ_DSI_CTRL_CMD_MODE_EN;
}

static inline uint32_t lq_dsi_ctrl_paused(uint32_t saved_ctrl)
{
    return saved_ctrl & ~LQ_DSI_CTRL_ENGINES_MASK;
}

static inline uint32_t lq_dsi_intr_clear_word(uint32_t cur_intr, uint32_t clear_bits)
{
    return (cur_intr & LQ_DSI_IRQ_MASK_BITS) | (clear_bits & ~LQ_DSI_IRQ_MASK_BITS);
}

static inline uint32_t lq_dsi_pack_dcs_short_u32(uint8_t vc, uint8_t cmd)
{
    const uint8_t b0 = cmd;
    const uint8_t b1 = 0u;
    const uint8_t b2 = (uint8_t)(((vc & 3u) << 6) | (LQ_MIPI_DSI_DCS_SHORT_WRITE & 0x3Fu));
    const uint8_t b3 = LQ_MSM_DSI_DMA_FLAG_LAST;
    return (uint32_t)b0 | ((uint32_t)b1 << 8) | ((uint32_t)b2 << 16) | ((uint32_t)b3 << 24);
}

static inline uint32_t lq_dsi_dma_ctrl_lp(uint32_t saved_dma_ctrl)
{
    return (saved_dma_ctrl & ~LQ_DSI_CMD_DMA_FROM_FB) | LQ_DSI_CMD_DMA_LOW_POWER;
}

static inline int lq_disp_allow_frame_wake(uint32_t system_sleeping)
{
    return system_sleeping == 0u ? 1 : 0;
}

struct lq_disp_dsi_snap {
    uint32_t ver, ctrl, status0, vid0, dma_ctrl, clk_ctrl, clk_st, intr;
};

struct lq_disp_diag {
    uint32_t mode, state, hw_ok, dma_ok;
    uint32_t mdp_ver, intf1_en, intf1_st, intf2_en, intf2_st;
    uint32_t enters, exits, fails, last_fail_step, skipped_wakes;
    uint32_t dma_pa_lo;
    struct lq_disp_dsi_snap dsi[2];
};

static inline int lq_disp_format_diag_row(const struct lq_disp_diag *d, unsigned idx, char *buf, size_t cap)
{
    if (!d || !buf || cap == 0u) return 0;
    if (idx == 0u) {
        snprintf(buf, cap,
                 "[disp standby] mode=%u st=%u hw=%u dma=%u(0x%x) mdp=0x%x intf1=%u/%u intf2=%u/%u in=%u out=%u skip=%u fail=%u@%u",
                 d->mode, d->state, d->hw_ok, d->dma_ok, d->dma_pa_lo, d->mdp_ver,
                 d->intf1_en, d->intf1_st, d->intf2_en, d->intf2_st,
                 d->enters, d->exits, d->skipped_wakes, d->fails, d->last_fail_step);
        return 1;
    }
    if (idx == 1u || idx == 2u) {
        const unsigned i = idx - 1u;
        const struct lq_disp_dsi_snap *s = &d->dsi[i];
        snprintf(buf, cap,
                 "[disp dsi%u] ver=0x%x ctrl=0x%x st0=0x%x vid0=0x%x dma=0x%x clk=0x%x/0x%x intr=0x%x",
                 i, s->ver, s->ctrl, s->status0, s->vid0, s->dma_ctrl, s->clk_ctrl, s->clk_st, s->intr);
        return 1;
    }
    return 0;
}

#ifdef __cplusplus
}
#endif
#endif
