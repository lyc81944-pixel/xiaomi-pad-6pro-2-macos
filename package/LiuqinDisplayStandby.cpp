// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8475 (Xiaomi Pad 6 Pro / liuqin) DPU 8.1 + Dual DSI 6G v2.6.0 显示流水线睡眠待机驱动。
// 通过已有 sysctl kern.unixnu_disp_standby（或 boot-arg disp-standby=<n>，默认 0）分层控制：
//   0 = 关闭（默认安全模式，不写任何显示寄存器）
//   1 = 只读硬件审计（经 kern.unixnu_disp_diag 输出 [disp standby] / [disp dsi0] / [disp dsi1]）
//   2 = 睡眠时停 DPU INTF1/2 Timing Engine 与 DSI0/1 Video 引擎（无需 DMA，释放 LPDDR5 自刷新），唤醒恢复
//   3 = 停视频流 + 经低 32-bit MDSS SMMU 恒等映射 DMA 发送 MIPI DCS DISPLAY_OFF(0x28)/SLEEP_IN(0x10)，
//       唤醒时发 SLEEP_OUT(0x11)/DISPLAY_ON(0x29) 后恢复视频流（任何步骤失败立即安全回滚）
// 不触碰面板 ±5.8V 偏置电源与 DISP_CC 时钟门控，避免破坏 TDDI/触控供电或触发重启。
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <kern/task.h>
#include <pexpert/pexpert.h>
#include <string.h>
#include "LiuqinDisplayStandby.h"

extern "C" volatile uint32_t sheng_system_sleeping __attribute__((weak_import));

namespace {
IOLock *gLock;
IOMemoryMap *gMdpMap;
IOMemoryMap *gDsiMap[2];
volatile uint32_t *gMdp;
volatile uint32_t *gDsi[2];
IOBufferMemoryDescriptor *gDmaDesc;
uint32_t *gDmaVirt;
uint32_t gDmaPa;
uint32_t gSavedCtrl[2];
uint32_t gSavedDmaCtrl[2];
volatile uint32_t gStateAtomic;
struct lq_disp_diag gDiag;
bool gProbed;

inline void barrier() {
    __asm__ volatile("dsb sy" ::: "memory");
}

inline uint32_t mdpRd(uint32_t off) {
    return gMdp[off / 4u];
}

inline void mdpWr(uint32_t off, uint32_t val) {
    gMdp[off / 4u] = val;
}

inline uint32_t dsiRawRd(unsigned idx, uint32_t off) {
    return gDsi[idx][off / 4u];
}

inline uint32_t dsiRd(unsigned idx, uint32_t xmlOff) {
    return gDsi[idx][lq_dsi_reg_off(xmlOff) / 4u];
}

inline void dsiWr(unsigned idx, uint32_t xmlOff, uint32_t val) {
    gDsi[idx][lq_dsi_reg_off(xmlOff) / 4u] = val;
}

void snapshotLocked() {
    if (!gMdp || !gDsi[0] || !gDsi[1]) return;
    gDiag.mdp_ver  = mdpRd(LQ_DISP_MDP_VERSION_OFF);
    gDiag.intf1_en = mdpRd(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_TIMING_EN);
    gDiag.intf1_st = mdpRd(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_STATUS);
    gDiag.intf2_en = mdpRd(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_TIMING_EN);
    gDiag.intf2_st = mdpRd(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_STATUS);
    for (unsigned i = 0; i < 2u; ++i) {
        struct lq_disp_dsi_snap &s = gDiag.dsi[i];
        s.ver      = dsiRawRd(i, LQ_DSI_RAW_HW_VERSION);
        s.ctrl     = dsiRd(i, LQ_DSI_XML_CTRL);
        s.status0  = dsiRd(i, LQ_DSI_XML_STATUS0);
        s.vid0     = dsiRd(i, LQ_DSI_XML_VID_CFG0);
        s.dma_ctrl = dsiRd(i, LQ_DSI_XML_CMD_DMA_CTRL);
        s.clk_ctrl = dsiRd(i, LQ_DSI_XML_CLK_CTRL);
        s.clk_st   = dsiRd(i, LQ_DSI_XML_CLK_STATUS);
        s.intr     = dsiRd(i, LQ_DSI_XML_INTR_CTRL);
    }
}

void restoreVideoLocked() {
    for (unsigned i = 0; i < 2u; ++i) {
        dsiWr(i, LQ_DSI_XML_CMD_DMA_CTRL, gSavedDmaCtrl[i]);
        dsiWr(i, LQ_DSI_XML_CTRL, gSavedCtrl[i]);
    }
    barrier();
    mdpWr(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_TIMING_EN, 1u);
    mdpWr(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_TIMING_EN, 1u);
    barrier();
}

bool stopVideoLocked() {
    for (unsigned i = 0; i < 2u; ++i) {
        gSavedCtrl[i]    = dsiRd(i, LQ_DSI_XML_CTRL);
        gSavedDmaCtrl[i] = dsiRd(i, LQ_DSI_XML_CMD_DMA_CTRL);
    }
    mdpWr(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_TIMING_EN, 0u);
    mdpWr(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_TIMING_EN, 0u);
    barrier();
    bool stopped = false;
    for (unsigned ms = 0; ms < 35u; ++ms) {
        const uint32_t s1 = mdpRd(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_STATUS);
        const uint32_t s2 = mdpRd(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_STATUS);
        if (((s1 | s2) & LQ_DISP_INTF_STATUS_ACTIVE) == 0u) {
            stopped = true;
            break;
        }
        IOSleep(1);
    }
    if (!stopped) {
        // 硬件未在 35 ms 内停稳，立即恢复 INTF Timing Engine，防止黑屏残留
        mdpWr(LQ_DISP_INTF1_OFF + LQ_DISP_INTF_TIMING_EN, 1u);
        mdpWr(LQ_DISP_INTF2_OFF + LQ_DISP_INTF_TIMING_EN, 1u);
        barrier();
        gDiag.fails++;
        gDiag.last_fail_step = 1u;
        return false;
    }
    IOSleep(2);
    return true;
}

void prepareLpCmdLocked() {
    for (unsigned i = 0; i < 2u; ++i) {
        dsiWr(i, LQ_DSI_XML_CMD_DMA_CTRL, lq_dsi_dma_ctrl_lp(gSavedDmaCtrl[i]));
        dsiWr(i, LQ_DSI_XML_CTRL, lq_dsi_ctrl_for_lp_cmd(gSavedCtrl[i]));
    }
    barrier();
    IODelay(200);
}

bool waitDmaDoneLocked(unsigned idx) {
    for (unsigned tries = 0; tries < 125u; ++tries) {
        const uint32_t intr = dsiRd(idx, LQ_DSI_XML_INTR_CTRL);
        if (intr & LQ_DSI_IRQ_CMD_DMA_DONE) {
            dsiWr(idx, LQ_DSI_XML_INTR_CTRL, lq_dsi_intr_clear_word(intr, LQ_DSI_IRQ_CMD_DMA_DONE));
            barrier();
            return true;
        }
        IODelay(200);
    }
    return false;
}

void waitCmdIdleLocked(unsigned idx) {
    for (unsigned tries = 0; tries < 25u; ++tries) {
        const uint32_t st = dsiRd(idx, LQ_DSI_XML_STATUS0);
        if ((st & (LQ_DSI_STATUS0_CMD_BUSY | LQ_DSI_STATUS0_DMA_BUSY)) == 0u) return;
        IODelay(200);
    }
}

bool sendDcsShortLocked(uint8_t cmd) {
    if (!gDmaVirt || !gDiag.dma_ok) return false;
    *gDmaVirt = lq_dsi_pack_dcs_short_u32(0u, cmd);
    __asm__ volatile("dc cvac, %0\n\tdsb sy" :: "r"(gDmaVirt) : "memory");

    const bool broadcast = (gSavedDmaCtrl[0] & LQ_DSI_CMD_DMA_BROADCAST_EN) != 0u;
    if (broadcast) {
        for (unsigned i = 0; i < 2u; ++i) {
            waitCmdIdleLocked(i);
            const uint32_t cur = dsiRd(i, LQ_DSI_XML_INTR_CTRL);
            dsiWr(i, LQ_DSI_XML_INTR_CTRL, lq_dsi_intr_clear_word(cur, LQ_DSI_IRQ_CMD_DMA_DONE));
            dsiWr(i, LQ_DSI_XML_DMA_BASE, gDmaPa);
            dsiWr(i, LQ_DSI_XML_DMA_LEN, 4u);
        }
        barrier();
        // Dual DSI 广播模式：先触发从控制器 (DSI1)，再触发主控制器 (DSI0) 同步发包
        dsiWr(1u, LQ_DSI_XML_TRIG_DMA, 1u);
        dsiWr(0u, LQ_DSI_XML_TRIG_DMA, 1u);
        barrier();
        const bool ok0 = waitDmaDoneLocked(0u);
        const bool ok1 = waitDmaDoneLocked(1u);
        return ok0 && ok1;
    }

    for (unsigned i = 0; i < 2u; ++i) {
        waitCmdIdleLocked(i);
        const uint32_t cur = dsiRd(i, LQ_DSI_XML_INTR_CTRL);
        dsiWr(i, LQ_DSI_XML_INTR_CTRL, lq_dsi_intr_clear_word(cur, LQ_DSI_IRQ_CMD_DMA_DONE));
        dsiWr(i, LQ_DSI_XML_DMA_BASE, gDmaPa);
        dsiWr(i, LQ_DSI_XML_DMA_LEN, 4u);
        barrier();
        dsiWr(i, LQ_DSI_XML_TRIG_DMA, 1u);
        barrier();
        if (!waitDmaDoneLocked(i)) return false;
    }
    return true;
}

void wakeLocked() {
    if (gDiag.state == LQ_DISP_STATE_AWAKE) return;
    if (gDiag.state == LQ_DISP_STATE_SLEEP_IN && gDiag.dma_ok) {
        prepareLpCmdLocked();
        if (!sendDcsShortLocked(LQ_MIPI_DCS_EXIT_SLEEP_MODE)) {
            gDiag.fails++;
            gDiag.last_fail_step = 4u;
        }
        IOSleep(120);
        if (!sendDcsShortLocked(LQ_MIPI_DCS_SET_DISPLAY_ON)) {
            gDiag.fails++;
            gDiag.last_fail_step = 5u;
        }
        IOSleep(20);
    }
    restoreVideoLocked();
    gDiag.state = LQ_DISP_STATE_AWAKE;
    __atomic_store_n(&gStateAtomic, LQ_DISP_STATE_AWAKE, __ATOMIC_RELEASE);
    gDiag.exits++;
    snapshotLocked();
    IOLog("liuqin disp-standby: resumed (mode=%u in=%u out=%u fail=%u@%u)\n",
          gDiag.mode, gDiag.enters, gDiag.exits, gDiag.fails, gDiag.last_fail_step);
}
}  // namespace

extern "C" void sheng_display_standby_probe(void) {
    if (gProbed) return;
    gProbed = true;
    memset(&gDiag, 0, sizeof gDiag);

    unsigned bootMode = LQ_DISP_MODE_VIDEO_PAUSE;
    gDiag.mode = bootMode;
    if (PE_parse_boot_argn("disp-standby", &bootMode, sizeof bootMode) && lq_disp_mode_valid(static_cast<int>(bootMode))) {
        gDiag.mode = bootMode;
    }
    gLock = IOLockAlloc();
    if (!gLock) return;

    auto mapMmio = [](uint64_t base, uint64_t size, IOMemoryMap **outMap) -> volatile uint32_t * {
        IODeviceMemory *mem = IODeviceMemory::withRange(base, size);
        IOMemoryMap *m = mem ? mem->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
        if (mem) mem->release();
        *outMap = m;
        return m ? reinterpret_cast<volatile uint32_t *>(m->getVirtualAddress()) : nullptr;
    };
    gMdp    = mapMmio(LQ_DISP_MDP_BASE, LQ_DISP_MDP_SIZE, &gMdpMap);
    gDsi[0] = mapMmio(LQ_DISP_DSI0_BASE, LQ_DISP_DSI_SIZE, &gDsiMap[0]);
    gDsi[1] = mapMmio(LQ_DISP_DSI1_BASE, LQ_DISP_DSI_SIZE, &gDsiMap[1]);
    if (!gMdp || !gDsi[0] || !gDsi[1]) {
        IOLog("liuqin disp-standby: MMIO map failed (mdp=%d dsi0=%d dsi1=%d)\n",
              gMdp != nullptr, gDsi[0] != nullptr, gDsi[1] != nullptr);
        return;
    }

    snapshotLocked();
    gDiag.hw_ok = (lq_disp_dsi_version_ok(gDiag.dsi[0].ver, gDiag.dsi[1].ver) &&
                   gDiag.intf1_en == 1u && gDiag.intf2_en == 1u) ? 1u : 0u;

    // 分配 1 页低 32-bit 连续 DMA 缓冲用于 Mode 3 MIPI DCS 发包（落在 dpuEnable() 恒等映射区间内）
    gDmaDesc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task,
        static_cast<IOOptionBits>(kIODirectionInOut) | static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous),
        4096u,
        UINT64_C(0x00000000FFFFF000));
    if (gDmaDesc) {
        if (gDmaDesc->prepare() == kIOReturnSuccess) {
            IOByteCount segLen = 0;
            const uint64_t pa = gDmaDesc->getPhysicalSegment(0, &segLen, kIOMemoryMapperNone);
            if (segLen >= 4096u && lq_disp_dma_pa_valid(pa, 4096u)) {
                gDmaVirt = static_cast<uint32_t *>(gDmaDesc->getBytesNoCopy());
                gDmaPa   = static_cast<uint32_t>(pa);
                gDiag.dma_ok    = 1u;
                gDiag.dma_pa_lo = gDmaPa;
            } else {
                gDmaDesc->complete();
                gDmaDesc->release();
                gDmaDesc = nullptr;
            }
        } else {
            gDmaDesc->release();
            gDmaDesc = nullptr;
        }
    }

    IOLog("liuqin disp-standby: ready mode=%u hw=%u dma=%u(0x%x) mdp=0x%x dsi=0x%x/0x%x ctrl=0x%x/0x%x\n",
          gDiag.mode, gDiag.hw_ok, gDiag.dma_ok, gDiag.dma_pa_lo, gDiag.mdp_ver,
          gDiag.dsi[0].ver, gDiag.dsi[1].ver, gDiag.dsi[0].ctrl, gDiag.dsi[1].ctrl);
}

extern "C" int sheng_display_standby_control(int set, int value) {
    if (!gLock) return -1;
    if (!set) return static_cast<int>(__atomic_load_n(&gDiag.mode, __ATOMIC_ACQUIRE));
    if (!lq_disp_mode_valid(value)) return -1;
    IOLockLock(gLock);
    if (value < static_cast<int>(LQ_DISP_MODE_VIDEO_PAUSE) && gDiag.state != LQ_DISP_STATE_AWAKE) {
        wakeLocked();
    }
    __atomic_store_n(&gDiag.mode, static_cast<uint32_t>(value), __ATOMIC_RELEASE);
    if (value >= static_cast<int>(LQ_DISP_MODE_AUDIT) && gDiag.state == LQ_DISP_STATE_AWAKE) {
        snapshotLocked();
    }
    IOLockUnlock(gLock);
    IOLog("liuqin disp-standby: mode set to %d (hw=%u dma=%u)\n", value, gDiag.hw_ok, gDiag.dma_ok);
    return 0;
}

extern "C" int sheng_display_standby_diag_row(unsigned idx, char *buf, size_t cap) {
    if (!gLock || !buf || cap == 0u || idx > 2u) return 0;
    struct lq_disp_diag copy;
    IOLockLock(gLock);
    if (idx == 0u && gDiag.state == LQ_DISP_STATE_AWAKE) {
        snapshotLocked();
    }
    copy = gDiag;
    IOLockUnlock(gLock);
    return lq_disp_format_diag_row(&copy, idx, buf, cap);
}

extern "C" void sheng_display_standby_sleep_quiesce(void) {
    if (!gLock) return;
    IOLockLock(gLock);
    const uint32_t mode = __atomic_load_n(&gDiag.mode, __ATOMIC_ACQUIRE);
    if (mode < LQ_DISP_MODE_VIDEO_PAUSE || !gDiag.hw_ok || gDiag.state != LQ_DISP_STATE_AWAKE) {
        IOLockUnlock(gLock);
        return;
    }
    if (!stopVideoLocked()) {
        IOLockUnlock(gLock);
        IOLog("liuqin disp-standby: stopVideo timed out, rolled back\n");
        return;
    }

    uint32_t nextState = LQ_DISP_STATE_PAUSED;
    if (mode == LQ_DISP_MODE_SLEEP_IN && gDiag.dma_ok) {
        prepareLpCmdLocked();
        if (!sendDcsShortLocked(LQ_MIPI_DCS_SET_DISPLAY_OFF)) {
            gDiag.fails++;
            gDiag.last_fail_step = 2u;
            restoreVideoLocked();
            IOLockUnlock(gLock);
            IOLog("liuqin disp-standby: DISPLAY_OFF failed, rolled back\n");
            return;
        }
        IOSleep(20);
        if (!sendDcsShortLocked(LQ_MIPI_DCS_ENTER_SLEEP_MODE)) {
            gDiag.fails++;
            gDiag.last_fail_step = 3u;
            // DISPLAY_OFF 已发出，尝试先发 DISPLAY_ON 再恢复视频流
            (void)sendDcsShortLocked(LQ_MIPI_DCS_SET_DISPLAY_ON);
            IOSleep(20);
            restoreVideoLocked();
            IOLockUnlock(gLock);
            IOLog("liuqin disp-standby: SLEEP_IN failed, rolled back\n");
            return;
        }
        IOSleep(120);
        nextState = LQ_DISP_STATE_SLEEP_IN;
    }

    for (unsigned i = 0; i < 2u; ++i) {
        dsiWr(i, LQ_DSI_XML_CTRL, lq_dsi_ctrl_paused(gSavedCtrl[i]));
    }
    barrier();
    gDiag.state = nextState;
    __atomic_store_n(&gStateAtomic, nextState, __ATOMIC_RELEASE);
    gDiag.enters++;
    IOLockUnlock(gLock);
    IOLog("liuqin disp-standby: entered state=%u (mode=%u in=%u)\n", nextState, mode, gDiag.enters);
}

extern "C" void sheng_display_standby_wait_awake(void) {
    if (__atomic_load_n(&gStateAtomic, __ATOMIC_ACQUIRE) == LQ_DISP_STATE_AWAKE) return;
    const uint32_t sleeping = &sheng_system_sleeping
        ? __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) : 0u;
    if (!lq_disp_allow_frame_wake(sleeping)) {
        __atomic_fetch_add(&gDiag.skipped_wakes, 1u, __ATOMIC_RELAXED);
        return;
    }
    if (!gLock) return;
    IOLockLock(gLock);
    wakeLocked();
    IOLockUnlock(gLock);
}

extern "C" void sheng_display_standby_wake_async(void) {
    sheng_display_standby_wait_awake();
}

extern "C" void sheng_display_standby_notify(bool off) {
    // 日常息屏保持零延迟不主动关视频流，仅由 platform-sleep 进入待机；
    // 亮屏通知若发现仍处于待机态则立刻兜底唤醒显示流水线。
    if (!off) sheng_display_standby_wait_awake();
}
