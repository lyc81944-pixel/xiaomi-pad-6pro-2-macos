// SPDX-License-Identifier: BSD-2-Clause-Patent
// 小米平板 6 Pro (liuqin, SM8475 / DPU 8.1) 纯内存只读 DPU/DSI 刷新率探测程序
//
// 运行方式：fastboot boot dpu-probe.img（仅加载至 RAM，不写入任何 UFS/闪存分区）
// 功能：
//   1. 直接在 ABL cont_splash 帧缓冲 (0xB8000000, 1800x2880 -> 横屏 2880x1800) 上打印诊断结果；
//   2. 严格只读（仅当帧/行计数器关闭时临时置位 INTF_FRAME_LINE_COUNT_EN=0x3 测 1 秒并立即复原）；
//   3. 100% 避开 DPU 8.x 已移除的 top 0x380..0x3A7 禁区与 SM8550 独有的 DMA4..5；
//   4. 所有 MMIO 读取经过 head.S 异常恢复窗口保护，防止同步 Abort 或 SError 导致静默重启。

#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include "DiagFont.h"

// ---- 硬件物理地址（核对自 sm8450.dtsi、dpu_8_1_sm8450.h 与 DisplayTimingProbe.cpp）
#ifndef PROBE_PANEL_BASE
#define PROBE_PANEL_BASE    0xB8000000ULL
#endif
#define PROBE_PANEL_BYTES   0x01400000ULL   // 1800 * 2880 * 4 = 20,736,000 B，向上对齐 2 MiB
#define PROBE_PANEL_STRIDE  1800u
#define SCREEN_W            2880u
#define SCREEN_H            1800u

#ifndef PROBE_MDSS_BASE
#define PROBE_MDSS_BASE     0x0AE00000ULL
#endif
#define PROBE_MDSS_MAP_SIZE 0x00200000ULL   // 2 MiB 块：覆盖 MDSS/MDP/INTF/DSC/DSI0/DSI1/PHY0/PHY1

#define MDP_BASE            (PROBE_MDSS_BASE + 0x001000ULL)
#define CTL0_BASE           (MDP_BASE + 0x15000ULL)
#define CTL1_BASE           (MDP_BASE + 0x16000ULL)
#define INTF1_BASE          (MDP_BASE + 0x35000ULL)  // 0x0AE36000 -> DSI0
#define INTF2_BASE          (MDP_BASE + 0x36000ULL)  // 0x0AE37000 -> DSI1
#define DSC_CMN_BASE        (MDP_BASE + 0x80000ULL)  // 0x0AE81000
#define DSC0_ENC_BASE       (DSC_CMN_BASE + 0x100ULL)
#define DSC1_ENC_BASE       (DSC_CMN_BASE + 0x200ULL)
#define DSC0_CTL_BASE       (DSC_CMN_BASE + 0xF00ULL)
#define DSC1_CTL_BASE       (DSC_CMN_BASE + 0xF80ULL)

#define DSI0_BASE           (PROBE_MDSS_BASE + 0x94000ULL)  // 0x0AE94000
#define DSI0_PHY_CMN_BASE   (PROBE_MDSS_BASE + 0x94400ULL)  // 0x0AE94400
#define DSI0_PHY_PLL_BASE   (PROBE_MDSS_BASE + 0x94900ULL)  // 0x0AE94900
#define DSI1_BASE           (PROBE_MDSS_BASE + 0x96000ULL)  // 0x0AE96000
#define DSI1_PHY_CMN_BASE   (PROBE_MDSS_BASE + 0x96400ULL)  // 0x0AE96400
#define DSI1_PHY_PLL_BASE   (PROBE_MDSS_BASE + 0x96900ULL)  // 0x0AE96900

// ---- DPU 8.1 INTF 寄存器偏移（dpu_hw_intf.c）
#define INTF_TIMING_ENGINE_EN       0x000u
#define INTF_CONFIG                 0x004u
#define INTF_HSYNC_CTL              0x008u
#define INTF_VSYNC_PERIOD_F0        0x00Cu
#define INTF_VSYNC_PULSE_WIDTH_F0   0x014u
#define INTF_DISPLAY_V_START_F0     0x01Cu
#define INTF_DISPLAY_V_END_F0       0x024u
#define INTF_DISPLAY_HCTL           0x03Cu
#define INTF_CONFIG2                0x060u
#define INTF_DISPLAY_DATA_HCTL      0x064u
#define INTF_FRAME_LINE_COUNT_EN    0x0A8u
#define INTF_FRAME_COUNT            0x0ACu
#define INTF_LINE_COUNT             0x0B0u
#define INTF_MUX                    0x25Cu
#define INTF_STATUS                 0x26Cu
#define INTF_AVR_CONTROL            0x270u
#define INTF_AVR_MODE               0x274u
#define INTF_AVR_VTOTAL             0x27Cu
#define INTF_TEAR_CHECK_EN          0x284u
#define INTF_TEAR_AUTOREFRESH_CFG   0x2B4u

// ---- DPU 8.1 CTL / SSPP / DSC 偏移（dpu_hw_ctl.c / dpu_hw_sspp.c / dpu_hw_dsc_1_2.c）
#define CTL_LAYER_0                 0x000u
#define CTL_LAYER_1                 0x004u
#define CTL_TOP                     0x014u
#define CTL_FLUSH                   0x018u
#define CTL_MERGE_3D_ACTIVE         0x0E4u
#define CTL_DSC_ACTIVE              0x0E8u
#define CTL_INTF_ACTIVE             0x0F4u
#define CTL_FETCH_PIPE_ACTIVE       0x0FCu
#define CTL_PIPE_ACTIVE             0x12Cu
#define CTL_INTF_MASTER             0x134u

#define SSPP_SRC_SIZE               0x000u
#define SSPP_OUT_SIZE               0x00Cu
#define SSPP_SRC0_ADDR              0x014u
#define SSPP_SRC_YSTRIDE0           0x024u
#define SSPP_SRC_FORMAT             0x030u

#define DSC_ENC_DF_CTRL             0x000u
#define DSC_ENC_MAIN_CONF           0x030u
#define DSC_ENC_PICTURE_SIZE        0x034u
#define DSC_ENC_SLICE_SIZE          0x038u
#define DSC_ENC_MISC_SIZE           0x03Cu
#define DSC_CTL_CTL                 0x000u
#define DSC_CTL_CFG                 0x004u

// ---- DSI 控制器寄存器偏移（dsi.xml）
#define DSI_CTRL                    0x000u
#define DSI_STATUS0                 0x004u
#define DSI_VID_CFG0                0x00Cu
#define DSI_ACTIVE_H                0x020u
#define DSI_ACTIVE_V                0x024u
#define DSI_TOTAL                   0x028u
#define DSI_ACTIVE_HSYNC            0x02Cu
#define DSI_ACTIVE_VSYNC_VPOS       0x034u
#define DSI_CLK_CTRL                0x118u
#define DSI_CLK_STATUS              0x11Cu
#define DSI_VERSION                 0x1F0u
#define DSI_VID_COMP_CTRL           0x29Cu

// ---- DSI 5nm/7nm PHY & PLL 寄存器偏移（dsi_phy_7nm.xml / dsi_phy_7nm.c）
#define PHY_CMN_REV_ID0             0x000u
#define PHY_CMN_CLK_CFG0            0x010u
#define PHY_CMN_CLK_CFG1            0x014u
#define PHY_CMN_PLL_CNTRL           0x03Cu
#define PHY_CMN_PHY_STATUS          0x140u

#define PLL_DECIMAL_DIV_START_1     0x0E0u
#define PLL_FRAC_DIV_LOW_1          0x0E4u
#define PLL_FRAC_DIV_MID_1          0x0E8u
#define PLL_FRAC_DIV_HIGH_1         0x0ECu
#define PLL_OUTDIV_RATE             0x154u
#define PLL_COMMON_STATUS_ONE       0x1B0u

// ---- 颜色定义（BGRA32：0xAARRGGBB）
#define COL_BG          0xFF0B0F17u
#define COL_CARD_BG     0xFF132238u
#define COL_CARD_BORDER 0xFF38BDF8u
#define COL_TITLE       0xFF7DD3FCu
#define COL_SECTION     0xFFF59E0Bu
#define COL_TEXT        0xFFF1F5F9u
#define COL_DIM         0xFF94A3B8u
#define COL_DECODE      0xFF93C5FDu
#define COL_GOOD        0xFF4ADE80u
#define COL_WARN        0xFFFACC15u
#define COL_ERR         0xFFF87171u
#define COL_DONE_BG     0xFF0D2818u
#define COL_DONE_BORDER 0xFF22C55Eu
#define COL_DONE_TEXT   0xFF86EFACu

#define MIB2 0x200000ULL
enum { MEM_DEV = 0, MEM_WB = 1, MEM_WC = 2 };

extern char _head[], probe_end[];
extern volatile uint64_t g_last_fault_esr, g_last_fault_far, g_last_fault_elr, g_last_fault_kind;
extern int probe_safe_read32(uint64_t addr, uint32_t *out);
extern int probe_safe_write32(uint64_t addr, uint32_t val);

void *memset(void *to, int c, size_t n) {
  uint8_t *p = (uint8_t *)to;
  while (n--) *p++ = (uint8_t)c;
  return to;
}

void *memcpy(void *to, const void *from, size_t n) {
  uint8_t *t = (uint8_t *)to;
  const uint8_t *f = (const uint8_t *)from;
  while (n--) *t++ = *f++;
  return to;
}

// ---- 页表与 MMU 初始化（沿用 StartStage/start.c 经真机验证的 39-bit 2 MiB 块映射）
static uint64_t level1[512] __attribute__((aligned(4096)));
static uint64_t level2[4][512] __attribute__((aligned(4096)));

static void mmu_map(uint64_t at, uint64_t bytes, unsigned kind) {
  for (uint64_t end = at + bytes, block = at & ~(MIB2 - 1ULL); block < end; block += MIB2) {
    const unsigned i = (unsigned)(block >> 30) & 511u;
    if (i > 3u) return;
    level1[i] = (uint64_t)(uintptr_t)level2[i] | 3ULL;
    // 有效块描述符、AF=1、Inner Shareable；仅自身代码区（MEM_WB）允许执行
    level2[i][(block >> 21) & 511u] =
        block | 1ULL | ((uint64_t)kind << 2) | (3ULL << 8) | (1ULL << 10) |
        (kind == MEM_WB ? 0ULL : (3ULL << 53));
  }
  __asm__ volatile("dsb sy\n\tisb" ::: "memory");
}

static void mmu_on(void) {
  uint64_t range = 0, control = 0;
  __asm__ volatile("mrs %0, id_aa64mmfr0_el1" : "=r"(range));
  range &= 7ULL;
  const uint64_t tcr = 25ULL | (1ULL << 8) | (1ULL << 10) | (3ULL << 12) | (1ULL << 23) | (range << 32);
  // MAIR: index0=0x00 (Device-nGnRnE), index1=0xFF (Normal WB), index2=0x44 (Normal NC/WC)
  __asm__ volatile(
      "msr mair_el1, %0\n\t"
      "msr tcr_el1, %1\n\t"
      "msr ttbr0_el1, %2\n\t"
      "dsb sy\n\t"
      "isb\n\t"
      "tlbi vmalle1\n\t"
      "dsb sy\n\t"
      "isb"
      :: "r"(0x44FF00ULL), "r"(tcr), "r"(level1) : "memory");
  __asm__ volatile("mrs %0, sctlr_el1" : "=r"(control));
  // 打开 M (bit0)、C (bit2)、I (bit12)，清除 WXN (bit19)
  __asm__ volatile("msr sctlr_el1, %0\n\tisb" :: "r"((control & ~(1ULL << 19)) | 0x1005ULL) : "memory");
}

// ---- 计时器工具
static inline uint64_t ticks_now(void) {
  uint64_t t = 0;
  __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(t));
  return t;
}

static inline uint64_t ticks_freq(void) {
  uint64_t f = 0;
  __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(f));
  return f ? f : 19200000ULL;
}

static void delay_ticks(uint64_t dt) {
  const uint64_t end = ticks_now() + dt;
  while (ticks_now() < end) {}
}

// ---- 横屏帧缓冲渲染（与 StartMenu.h 完全一致的旋转映射）
static volatile uint32_t *const g_fb = (volatile uint32_t *)(uintptr_t)PROBE_PANEL_BASE;
static const uint64_t g_font[96] = PROBE_GLYPH_FONT;

static inline void fb_sync(void) {
  __asm__ volatile("dsb sy" ::: "memory");
}

static void fb_fill_rect(unsigned x, unsigned y, unsigned w, unsigned h, uint32_t color) {
  if (x >= SCREEN_W || y >= SCREEN_H) return;
  if (x + w > SCREEN_W) w = SCREEN_W - x;
  if (y + h > SCREEN_H) h = SCREEN_H - y;
  // 按列循环可顺序写入物理显存行，显著提升 WRITE_COMBINE 填充速度
  for (unsigned cx = x; cx < x + w; ++cx) {
    volatile uint32_t *col = g_fb + (size_t)cx * PROBE_PANEL_STRIDE;
    for (unsigned cy = y; cy < y + h; ++cy) {
      col[SCREEN_H - 1u - cy] = color;
    }
  }
  fb_sync();
}

static void fb_draw_box(unsigned x, unsigned y, unsigned w, unsigned h, uint32_t bg, uint32_t border) {
  fb_fill_rect(x, y, w, h, bg);
  fb_fill_rect(x, y, w, 4, border);
  fb_fill_rect(x, y + h - 4, w, 4, border);
  fb_fill_rect(x, y, 4, h, border);
  fb_fill_rect(x + w - 4, y, 4, h, border);
}

static void fb_draw_char(unsigned x, unsigned y, unsigned scale, char ch, uint32_t fg, uint32_t bg) {
  if (ch < 32 || ch > 126) ch = '?';
  const uint64_t glyph = g_font[(unsigned)(ch - 32)];
  for (unsigned gx = 0; gx < 5; ++gx) {
    for (unsigned dx = 0; dx < scale; ++dx) {
      const unsigned px = x + gx * scale + dx;
      if (px >= SCREEN_W) continue;
      volatile uint32_t *col = g_fb + (size_t)px * PROBE_PANEL_STRIDE;
      for (unsigned gy = 0; gy < 12; ++gy) {
        const uint64_t row = (gy < 6) ? ((glyph >> 32) >> (gy * 5)) : ((glyph & 0xFFFFFFFFULL) >> ((gy - 6) * 5));
        const uint32_t c = ((row >> gx) & 1ULL) ? fg : bg;
        const unsigned base_y = y + gy * scale;
        for (unsigned dy = 0; dy < scale; ++dy) {
          const unsigned py = base_y + dy;
          if (py < SCREEN_H) col[SCREEN_H - 1u - py] = c;
        }
      }
    }
  }
}

static void fb_draw_text(unsigned x, unsigned y, unsigned scale, uint32_t fg, uint32_t bg, const char *s) {
  const unsigned step = 6u * scale;
  while (*s && x + step <= SCREEN_W) {
    fb_draw_char(x, y, scale, *s++, fg, bg);
    x += step;
  }
  fb_sync();
}

// ---- 简易文本控制台与无 libc 格式化输出
static unsigned g_cur_y = 24;
static const unsigned g_margin_x = 40;

struct fmt_buf {
  char data[256];
  size_t len;
};

static void fb_putc_buf(struct fmt_buf *b, char c) {
  if (b->len + 1 < sizeof(b->data)) b->data[b->len++] = c;
}

static void fb_puts_buf(struct fmt_buf *b, const char *s) {
  while (*s) fb_putc_buf(b, *s++);
}

static void fb_put_uint(struct fmt_buf *b, uint64_t v, unsigned base, unsigned width, char pad, int upper) {
  char tmp[32];
  unsigned n = 0;
  const char *digits = upper ? "0123456789ABCDEF" : "0123456789abcdef";
  if (v == 0) {
    tmp[n++] = '0';
  } else {
    while (v) {
      tmp[n++] = digits[v % base];
      v /= base;
    }
  }
  while (n < width && n < sizeof(tmp)) tmp[n++] = pad;
  while (n--) fb_putc_buf(b, tmp[n]);
}

static void fb_vformat(struct fmt_buf *b, const char *fmt, va_list ap) {
  b->len = 0;
  while (*fmt) {
    if (*fmt != '%') {
      fb_putc_buf(b, *fmt++);
      continue;
    }
    ++fmt;
    char pad = ' ';
    if (*fmt == '0') { pad = '0'; ++fmt; }
    unsigned width = 0;
    while (*fmt >= '0' && *fmt <= '9') { width = width * 10u + (unsigned)(*fmt - '0'); ++fmt; }
    int is_long = 0;
    if (*fmt == 'l') { is_long = 1; ++fmt; if (*fmt == 'l') { is_long = 2; ++fmt; } }
    switch (*fmt) {
      case 'u': {
        uint64_t v = is_long ? va_arg(ap, uint64_t) : (uint64_t)va_arg(ap, uint32_t);
        fb_put_uint(b, v, 10, width, pad, 0);
        break;
      }
      case 'x': {
        uint64_t v = is_long ? va_arg(ap, uint64_t) : (uint64_t)va_arg(ap, uint32_t);
        fb_put_uint(b, v, 16, width, pad, 0);
        break;
      }
      case 'X': {
        uint64_t v = is_long ? va_arg(ap, uint64_t) : (uint64_t)va_arg(ap, uint32_t);
        fb_put_uint(b, v, 16, width, pad, 1);
        break;
      }
      case 's': {
        const char *s = va_arg(ap, const char *);
        fb_puts_buf(b, s ? s : "(null)");
        break;
      }
      case '%':
        fb_putc_buf(b, '%');
        break;
      default:
        fb_putc_buf(b, '%');
        if (*fmt) fb_putc_buf(b, *fmt);
        break;
    }
    if (*fmt) ++fmt;
  }
  b->data[b->len] = '\0';
}

static void con_line(uint32_t fg, unsigned scale, const char *fmt, ...) {
  struct fmt_buf b;
  va_list ap;
  va_start(ap, fmt);
  fb_vformat(&b, fmt, ap);
  va_end(ap);
  const unsigned line_h = 13u * scale + 4u;
  if (g_cur_y + line_h > SCREEN_H - 110u) return;
  fb_draw_text(g_margin_x, g_cur_y, scale, fg, COL_BG, b.data);
  g_cur_y += line_h;
}

static void draw_box_fmt(unsigned x, unsigned y, unsigned scale, uint32_t fg, uint32_t bg, const char *fmt, ...) {
  struct fmt_buf b;
  va_list ap;
  va_start(ap, fmt);
  fb_vformat(&b, fmt, ap);
  va_end(ap);
  fb_draw_text(x, y, scale, fg, bg, b.data);
}

// 意外致命异常兜底打印（非安全读写窗口触发时，停机保留已输出的屏幕数据）
void probe_fatal_fault(uint64_t esr, uint64_t far, uint64_t elr, uint64_t kind) {
  fb_draw_box(36, SCREEN_H - 116, SCREEN_W - 72, 92, 0xFF3A0D0Du, COL_ERR);
  draw_box_fmt(56, SCREEN_H - 92, 3, COL_ERR, 0xFF3A0D0Du,
               "FATAL EXCEPTION kind=%lu ESR=0x%08lx FAR=0x%012lx ELR=0x%012lx (Halted)",
               kind, esr, far, elr);
}

// ---- 安全寄存器读取封装
static int rd32(uint64_t addr, uint32_t *val) {
  return probe_safe_read32(addr, val);
}

static void report_fault(const char *tag, uint64_t addr) {
  con_line(COL_ERR, 3, "  %s: FAULT @ 0x%08lx kind=%lu ESR=0x%08lx FAR=0x%012lx",
           tag, addr, g_last_fault_kind, g_last_fault_esr, g_last_fault_far);
}

// ---- 1.000 秒刷新率双指标实测（FRAME_COUNT 差分 + LINE_COUNT 回绕平均周期）
struct refresh_meas {
  uint32_t f1_delta;
  uint32_t f2_delta;
  uint32_t elapsed_us;
  uint32_t wraps;
  uint32_t valid_gaps;
  uint32_t avg_us;
  uint32_t min_us;
  uint32_t max_us;
  uint32_t line_min;
  uint32_t line_max;
  uint32_t hz_frame_x100;
  uint32_t hz_line_x100;
  int faulted;
};

static void measure_1s(uint64_t cntfrq, struct refresh_meas *m) {
  memset(m, 0, sizeof(*m));
  m->line_min = 0xFFFFFFFFu;
  uint32_t f1_0 = 0, f2_0 = 0, prev_line = 0;
  if (rd32(INTF1_BASE + INTF_FRAME_COUNT, &f1_0) ||
      rd32(INTF1_BASE + INTF_LINE_COUNT, &prev_line)) {
    m->faulted = 1;
    return;
  }
  const int has_f2 = !rd32(INTF2_BASE + INTF_FRAME_COUNT, &f2_0);

  const uint64_t t0 = ticks_now();
  const uint64_t target = t0 + cntfrq;       // 精确 1.000 秒
  const uint64_t poll_step = cntfrq / 200000ULL; // 约 5 us 轮询步进，不挤占 DPU 总线
  uint64_t last_wrap_t = 0;
  uint64_t sum_us = 0;

  while (ticks_now() < target) {
    uint32_t line = 0;
    if (rd32(INTF1_BASE + INTF_LINE_COUNT, &line)) {
      m->faulted = 1;
      return;
    }
    if (line < m->line_min) m->line_min = line;
    if (line > m->line_max) m->line_max = line;

    // 检测到行计数器从高位回绕至低位，记为一次物理 VSYNC 边界
    if (prev_line > 100u && line < (prev_line >> 1)) {
      const uint64_t now = ticks_now();
      m->wraps++;
      if (last_wrap_t != 0) {
        const uint64_t gap_us = ((now - last_wrap_t) * 1000000ULL) / cntfrq;
        if (gap_us >= 1000ULL && gap_us <= 200000ULL) {
          sum_us += gap_us;
          m->valid_gaps++;
          if (!m->min_us || (uint32_t)gap_us < m->min_us) m->min_us = (uint32_t)gap_us;
          if ((uint32_t)gap_us > m->max_us) m->max_us = (uint32_t)gap_us;
        }
      }
      last_wrap_t = now;
    }
    prev_line = line;
    if (poll_step) delay_ticks(poll_step);
  }

  const uint64_t t1 = ticks_now();
  uint32_t f1_1 = 0, f2_1 = 0;
  if (rd32(INTF1_BASE + INTF_FRAME_COUNT, &f1_1)) {
    m->faulted = 1;
    return;
  }
  const int has_f2_end = has_f2 && !rd32(INTF2_BASE + INTF_FRAME_COUNT, &f2_1);

  const uint64_t dt_us = ((t1 - t0) * 1000000ULL) / cntfrq;
  m->elapsed_us = (uint32_t)dt_us;
  m->f1_delta = f1_1 - f1_0;
  m->f2_delta = has_f2_end ? (f2_1 - f2_0) : 0u;
  if (dt_us > 0) {
    m->hz_frame_x100 = (uint32_t)(((uint64_t)m->f1_delta * 100000000ULL + dt_us / 2ULL) / dt_us);
  }
  if (m->valid_gaps > 0) {
    const uint64_t avg = (sum_us + m->valid_gaps / 2ULL) / m->valid_gaps;
    m->avg_us = (uint32_t)avg;
    if (avg > 0) {
      m->hz_line_x100 = (uint32_t)((100000000ULL + avg / 2ULL) / avg);
    }
  }
}

// ---- 打印单个 DSI 控制器状态
static void probe_dsi_ctrl(const char *name, uint64_t base) {
  uint32_t ctrl, stat0, vid0, act_h, act_v, tot, hsync, vsync_v, clkc, clks, ver, comp;
  if (rd32(base + DSI_CTRL, &ctrl) ||
      rd32(base + DSI_STATUS0, &stat0) ||
      rd32(base + DSI_VID_CFG0, &vid0) ||
      rd32(base + DSI_ACTIVE_H, &act_h) ||
      rd32(base + DSI_ACTIVE_V, &act_v) ||
      rd32(base + DSI_TOTAL, &tot) ||
      rd32(base + DSI_ACTIVE_HSYNC, &hsync) ||
      rd32(base + DSI_ACTIVE_VSYNC_VPOS, &vsync_v) ||
      rd32(base + DSI_CLK_CTRL, &clkc) ||
      rd32(base + DSI_CLK_STATUS, &clks) ||
      rd32(base + DSI_VERSION, &ver) ||
      rd32(base + DSI_VID_COMP_CTRL, &comp)) {
    report_fault(name, base);
    return;
  }
  con_line(COL_TEXT, 3, "  %s CTRL=%08X STAT=%08X VID0=%08X ACT_H=%08X ACT_V=%08X TOT=%08X",
           name, ctrl, stat0, vid0, act_h, act_v, tot);
  con_line(COL_TEXT, 3, "  %s HSYNC=%08X VSYNCV=%08X CLKC=%08X CLKS=%08X VER=%08X COMP=%08X",
           name, hsync, vsync_v, clkc, clks, ver, comp);
}

// ---- 打印单个 5nm/7nm DSI PHY & PLL 状态并反算 VCO/BITCLK/BYTECLK 频率
static void probe_dsi_phy_pll(const char *name, uint64_t cmn_base, uint64_t pll_base) {
  uint32_t rev0, clk0, clk1, pll_c, phy_stat;
  if (rd32(cmn_base + PHY_CMN_REV_ID0, &rev0) ||
      rd32(cmn_base + PHY_CMN_CLK_CFG0, &clk0) ||
      rd32(cmn_base + PHY_CMN_CLK_CFG1, &clk1) ||
      rd32(cmn_base + PHY_CMN_PLL_CNTRL, &pll_c) ||
      rd32(cmn_base + PHY_CMN_PHY_STATUS, &phy_stat)) {
    report_fault(name, cmn_base);
    return;
  }
  con_line(COL_TEXT, 3, "  %s_CMN REV0=%08X CLK0=%08X CLK1=%08X PLL_C=%08X STAT=%08X",
           name, rev0, clk0, clk1, pll_c, phy_stat);

  uint32_t dec1, frac_lo, frac_mid, frac_hi, outdiv_reg, pll_stat1;
  if (rd32(pll_base + PLL_DECIMAL_DIV_START_1, &dec1) ||
      rd32(pll_base + PLL_FRAC_DIV_LOW_1, &frac_lo) ||
      rd32(pll_base + PLL_FRAC_DIV_MID_1, &frac_mid) ||
      rd32(pll_base + PLL_FRAC_DIV_HIGH_1, &frac_hi) ||
      rd32(pll_base + PLL_OUTDIV_RATE, &outdiv_reg) ||
      rd32(pll_base + PLL_COMMON_STATUS_ONE, &pll_stat1)) {
    report_fault(name, pll_base);
    return;
  }

  const uint32_t dec = dec1 & 0xFFu;
  const uint32_t frac = (frac_lo & 0xFFu) | ((frac_mid & 0xFFu) << 8) | ((frac_hi & 0x3u) << 16);
  const uint32_t outdiv = 1u << (outdiv_reg & 0x3u);
  const uint32_t div30_raw = clk0 & 0xFu;
  const uint32_t div74_raw = (clk0 >> 4) & 0xFu;
  const uint32_t div30 = div30_raw ? div30_raw : 1u;
  const uint32_t div74 = div74_raw ? div74_raw : 1u;
  const uint32_t mux = clk1 & 0x3u;

  // VCO_HZ = (dec + frac / 2^18) * (19.2 MHz * 2)，对应 dsi_phy_7nm_vco_recalc_rate()
  const uint64_t ref2 = 38400000ULL;
  const uint64_t vco_hz = (uint64_t)dec * ref2 + (((uint64_t)frac * ref2) >> 18);
  const uint64_t outdiv_hz = vco_hz / outdiv;
  const uint64_t bitclk_hz = outdiv_hz / div30;
  const uint64_t byteclk_hz = bitclk_hz / 8ULL;

  // 以 0.01 MHz 定点单位输出
  const uint32_t vco_c = (uint32_t)((vco_hz + 5000ULL) / 10000ULL);
  const uint32_t bit_c = (uint32_t)((bitclk_hz + 5000ULL) / 10000ULL);
  const uint32_t byt_c = (uint32_t)((byteclk_hz + 5000ULL) / 10000ULL);

  con_line(COL_TEXT, 3, "  %s_PLL DEC1=%02X FRAC1=%05X OUTDIV=%02X(x%u) STAT1=%08X",
           name, dec, frac, outdiv_reg & 0xFFu, outdiv, pll_stat1);
  con_line(COL_DECODE, 3,
           "  %s_CLK VCO=%u.%02uMHz BIT=%u.%02uMHz BYTE=%u.%02uMHz DIV30=%u DIV74=%u MUX=%u",
           name, vco_c / 100u, vco_c % 100u, bit_c / 100u, bit_c % 100u,
           byt_c / 100u, byt_c % 100u, div30, div74, mux);
}

// ---- 主入口：由 head.S 在 EL1 自重定位并安装向量表后调用
void probe_main(uint64_t fdt, uint64_t image_base) {
  // 1. 建立最小映射并启用 MMU/Cache（显存使用 WRITE_COMBINE 直刷）
  memset(level1, 0, sizeof(level1));
  memset(level2, 0, sizeof(level2));
  mmu_map(image_base, (uint64_t)(uintptr_t)probe_end - image_base, MEM_WB);
  mmu_map(PROBE_PANEL_BASE, PROBE_PANEL_BYTES, MEM_WC);
  mmu_map(PROBE_MDSS_BASE, PROBE_MDSS_MAP_SIZE, MEM_DEV);
  mmu_on();

  // 2. 清屏并绘制标题栏与基础环境信息
  fb_fill_rect(0, 0, SCREEN_W, SCREEN_H, COL_BG);
  g_cur_y = 22;

  uint64_t cur_el = 0;
  __asm__ volatile("mrs %0, CurrentEL" : "=r"(cur_el));
  const uint64_t cntfrq = ticks_freq();

  con_line(COL_TITLE, 4, "XIAOMI PAD 6 PRO (LIUQIN) DPU/DSI REFRESH PROBE v1 [READ-ONLY]");
  g_cur_y += 4;

  // 先读 MDSS / MDP 版本号
  uint32_t mdss_ver = 0, mdp_rev = 0;
  int mdss_ok = !rd32(PROBE_MDSS_BASE + 0x000u, &mdss_ver);
  int mdp_ok = !rd32(MDP_BASE + 0x000u, &mdp_rev);
  con_line(COL_DIM, 3, "EL=%lu CNTFRQ=%lu Hz BASE=0x%08lx FDT=0x%08lx MDSS=%s%08X MDP=%s%08X",
           (cur_el >> 2) & 3ULL, cntfrq, image_base, fdt,
           mdss_ok ? "0x" : "ERR:", mdss_ver, mdp_ok ? "0x" : "ERR:", mdp_rev);

  // 3. 顶部大字结果卡片占位，先立即可视化“正在测频”
  const unsigned card_y = g_cur_y + 6;
  const unsigned card_h = 148;
  fb_draw_box(36, card_y, SCREEN_W - 72, card_h, COL_CARD_BG, COL_CARD_BORDER);
  draw_box_fmt(60, card_y + 24, 5, COL_WARN, COL_CARD_BG, "MEASURING PHYSICAL REFRESH RATE (1.0s)...");
  draw_box_fmt(60, card_y + 98, 3, COL_DIM, COL_CARD_BG, "Sampling DPU INTF_1/INTF_2 hardware frame & line counters...");
  g_cur_y = card_y + card_h + 18;

  // 4. Stage 1：读取 INTF_1 / INTF_2 核心时序寄存器，并进行 1.000 秒实测
  uint32_t i1_en = 0, i1_stat = 0, i1_cfg = 0, i1_cfg2 = 0, i1_mux = 0, i1_cnt_en = 0;
  uint32_t i1_hsync = 0, i1_vper = 0, i1_vpw = 0, i1_dhctl = 0, i1_ddatah = 0;
  uint32_t i1_dvst = 0, i1_dven = 0, i1_avrc = 0, i1_avrm = 0, i1_avrvt = 0, i1_teen = 0, i1_teauto = 0;

  int i1_err = rd32(INTF1_BASE + INTF_TIMING_ENGINE_EN, &i1_en) ||
               rd32(INTF1_BASE + INTF_STATUS, &i1_stat) ||
               rd32(INTF1_BASE + INTF_CONFIG, &i1_cfg) ||
               rd32(INTF1_BASE + INTF_CONFIG2, &i1_cfg2) ||
               rd32(INTF1_BASE + INTF_MUX, &i1_mux) ||
               rd32(INTF1_BASE + INTF_FRAME_LINE_COUNT_EN, &i1_cnt_en) ||
               rd32(INTF1_BASE + INTF_HSYNC_CTL, &i1_hsync) ||
               rd32(INTF1_BASE + INTF_VSYNC_PERIOD_F0, &i1_vper) ||
               rd32(INTF1_BASE + INTF_VSYNC_PULSE_WIDTH_F0, &i1_vpw) ||
               rd32(INTF1_BASE + INTF_DISPLAY_HCTL, &i1_dhctl) ||
               rd32(INTF1_BASE + INTF_DISPLAY_DATA_HCTL, &i1_ddatah) ||
               rd32(INTF1_BASE + INTF_DISPLAY_V_START_F0, &i1_dvst) ||
               rd32(INTF1_BASE + INTF_DISPLAY_V_END_F0, &i1_dven);
  const uint64_t i1_fault_esr = g_last_fault_esr, i1_fault_far = g_last_fault_far, i1_fault_kind = g_last_fault_kind;

  // 可选 AVR / TEAR 寄存器单独安全读取，即使某项异常也不影响主刷新率测量
  int i1_ext_err = i1_err ||
                   rd32(INTF1_BASE + INTF_AVR_CONTROL, &i1_avrc) ||
                   rd32(INTF1_BASE + INTF_AVR_MODE, &i1_avrm) ||
                   rd32(INTF1_BASE + INTF_AVR_VTOTAL, &i1_avrvt) ||
                   rd32(INTF1_BASE + INTF_TEAR_CHECK_EN, &i1_teen) ||
                   rd32(INTF1_BASE + INTF_TEAR_AUTOREFRESH_CFG, &i1_teauto);

  uint32_t i2_en = 0, i2_stat = 0, i2_cfg = 0, i2_cfg2 = 0, i2_cnt_en = 0;
  uint32_t i2_hsync = 0, i2_vper = 0, i2_dhctl = 0, i2_ddatah = 0, i2_avrc = 0, i2_avrvt = 0;
  int i2_err = rd32(INTF2_BASE + INTF_TIMING_ENGINE_EN, &i2_en) ||
               rd32(INTF2_BASE + INTF_STATUS, &i2_stat) ||
               rd32(INTF2_BASE + INTF_CONFIG, &i2_cfg) ||
               rd32(INTF2_BASE + INTF_CONFIG2, &i2_cfg2) ||
               rd32(INTF2_BASE + INTF_FRAME_LINE_COUNT_EN, &i2_cnt_en) ||
               rd32(INTF2_BASE + INTF_HSYNC_CTL, &i2_hsync) ||
               rd32(INTF2_BASE + INTF_VSYNC_PERIOD_F0, &i2_vper) ||
               rd32(INTF2_BASE + INTF_DISPLAY_HCTL, &i2_dhctl) ||
               rd32(INTF2_BASE + INTF_DISPLAY_DATA_HCTL, &i2_ddatah);
  const uint64_t i2_fault_esr = g_last_fault_esr, i2_fault_far = g_last_fault_far, i2_fault_kind = g_last_fault_kind;
  if (!i2_err) {
    (void)rd32(INTF2_BASE + INTF_AVR_CONTROL, &i2_avrc);
    (void)rd32(INTF2_BASE + INTF_AVR_VTOTAL, &i2_avrvt);
  }

  struct refresh_meas meas;
  memset(&meas, 0, sizeof(meas));
  const char *meas_mode = "READ-ONLY";
  if (!i1_err) {
    measure_1s(cntfrq, &meas);
    // 若 ABL 未打开统计计数器（帧/行均静止且 COUNT_EN != 3），仅临时开启 1 秒后立刻复原
    if (!meas.faulted && meas.f1_delta == 0 && meas.wraps == 0 && ((i1_cnt_en & 0x3u) != 0x3u)) {
      if (!probe_safe_write32(INTF1_BASE + INTF_FRAME_LINE_COUNT_EN, i1_cnt_en | 0x3u)) {
        delay_ticks(cntfrq / 50ULL); // 等待 20 ms 使计数器稳定
        measure_1s(cntfrq, &meas);
        probe_safe_write32(INTF1_BASE + INTF_FRAME_LINE_COUNT_EN, i1_cnt_en);
        meas_mode = "TEMP-CNT-EN(RESTORED)";
      }
    }
  } else {
    meas.faulted = 1;
  }

  // 立即更新顶部核心刷新率结果大框（哪怕后续可选区块失败，最关键结果已落屏）
  fb_draw_box(36, card_y, SCREEN_W - 72, card_h, COL_CARD_BG,
              (meas.hz_frame_x100 || meas.hz_line_x100) ? COL_GOOD : COL_WARN);
  if (meas.faulted) {
    draw_box_fmt(60, card_y + 24, 5, COL_ERR, COL_CARD_BG, "REFRESH MEASURE FAULTED");
    draw_box_fmt(60, card_y + 98, 3, COL_ERR, COL_CARD_BG, "ESR=0x%08lx FAR=0x%012lx",
                 i1_err ? i1_fault_esr : g_last_fault_esr,
                 i1_err ? i1_fault_far : g_last_fault_far);
  } else {
    draw_box_fmt(60, card_y + 22, 5,
                 (meas.hz_frame_x100 || meas.hz_line_x100) ? COL_GOOD : COL_WARN, COL_CARD_BG,
                 "REFRESH: %u.%02u Hz (FRAME) | %u.%02u Hz (LINE)",
                 meas.hz_frame_x100 / 100u, meas.hz_frame_x100 % 100u,
                 meas.hz_line_x100 / 100u, meas.hz_line_x100 % 100u);
    draw_box_fmt(60, card_y + 98, 3, COL_TEXT, COL_CARD_BG,
                 "dFrame1=%u dFrame2=%u in %u.%u ms | Wraps=%u avg=%u us (min=%u max=%u) line=[%u..%u] | %s",
                 meas.f1_delta, meas.f2_delta, meas.elapsed_us / 1000u, (meas.elapsed_us % 1000u) / 100u,
                 meas.wraps, meas.avg_us, meas.min_us, meas.max_us,
                 meas.line_min == 0xFFFFFFFFu ? 0u : meas.line_min, meas.line_max, meas_mode);
  }

  // 输出 Section 1：INTF_1 & INTF_2 详细时序与解码
  con_line(COL_SECTION, 3, "[1] DPU 8.1 INTF_1 (0x0AE36000) & INTF_2 (0x0AE37000)");
  if (i1_err) {
    con_line(COL_ERR, 3, "  INTF1: FAULT @ 0x%08lx kind=%lu ESR=0x%08lx FAR=0x%012lx",
             INTF1_BASE, i1_fault_kind, i1_fault_esr, i1_fault_far);
  } else {
    con_line(COL_TEXT, 3, "  INTF1 EN=%08X STAT=%08X CFG=%08X CFG2=%08X MUX=%08X CNT_EN=%08X",
             i1_en, i1_stat, i1_cfg, i1_cfg2, i1_mux, i1_cnt_en);
    con_line(COL_TEXT, 3, "  INTF1 HSYNC=%08X VPER=%08X VPW=%08X DHCTL=%08X DDATAH=%08X",
             i1_hsync, i1_vper, i1_vpw, i1_dhctl, i1_ddatah);
    if (i1_ext_err) {
      con_line(COL_TEXT, 3, "  INTF1 DV_ST=%08X DV_EN=%08X (AVR/TEAR ext unavailable)", i1_dvst, i1_dven);
    } else {
      con_line(COL_TEXT, 3, "  INTF1 DV_ST=%08X DV_EN=%08X AVR_C=%08X AVR_M=%08X AVR_VT=%08X TE=%X/%X",
               i1_dvst, i1_dven, i1_avrc, i1_avrm, i1_avrvt, i1_teen, i1_teauto);
    }

    const uint32_t h_tot = i1_hsync >> 16;
    const uint32_t h_pw = i1_hsync & 0xFFFFu;
    const uint32_t h_start = i1_dhctl & 0xFFFFu;
    const uint32_t h_end = i1_dhctl >> 16;
    const uint32_t h_act = (h_end >= h_start) ? (h_end - h_start + 1u) : 0u;
    const uint32_t dh_start = i1_ddatah & 0xFFFFu;
    const uint32_t dh_end = i1_ddatah >> 16;
    const uint32_t h_dact = (dh_end >= dh_start && i1_ddatah) ? (dh_end - dh_start + 1u) : 0u;
    const uint32_t v_tot = h_tot ? (i1_vper / h_tot) : 0u;
    const uint32_t v_pw = h_tot ? (i1_vpw / h_tot) : 0u;
    const uint32_t v_act = (h_tot && i1_dven >= i1_dvst) ? ((i1_dven + 1u - i1_dvst) / h_tot) : 0u;
    const uint32_t hz_use = meas.hz_line_x100 ? meas.hz_line_x100 : meas.hz_frame_x100;
    const uint32_t pclk_khz = (uint32_t)(((uint64_t)h_tot * (uint64_t)v_tot * (uint64_t)hz_use) / 100000ULL);
    con_line(COL_DECODE, 3,
             "  INTF1 DECODED: H_TOT=%u H_PW=%u H_ACT=%u DATA_H=%u | V_TOT=%u V_PW=%u V_ACT=%u | WB=%u DSC=%u | PCLK~%u kHz",
             h_tot, h_pw, h_act, h_dact, v_tot, v_pw, v_act,
             i1_cfg2 & 1u, (i1_cfg2 >> 12) & 1u, pclk_khz);
  }
  if (i2_err) {
    con_line(COL_ERR, 3, "  INTF2: FAULT @ 0x%08lx kind=%lu ESR=0x%08lx FAR=0x%012lx",
             INTF2_BASE, i2_fault_kind, i2_fault_esr, i2_fault_far);
  } else {
    con_line(COL_TEXT, 3, "  INTF2 EN=%08X STAT=%08X CFG=%08X CFG2=%08X HSYNC=%08X VPER=%08X",
             i2_en, i2_stat, i2_cfg, i2_cfg2, i2_hsync, i2_vper);
    con_line(COL_TEXT, 3, "  INTF2 DHCTL=%08X DDATAH=%08X CNT_EN=%08X AVR_C=%08X AVR_VT=%08X",
             i2_dhctl, i2_ddatah, i2_cnt_en, i2_avrc, i2_avrvt);
  }

  // 5. Stage 2：CTL_0/1、活跃 SSPP (VIG0..3 / DMA0..3)、DSC_0/1
  g_cur_y += 8;
  con_line(COL_SECTION, 3, "[2] CTL_0/1, ACTIVE SSPP (VIG0..3 / DMA0..3) & DSC_0/1");
  static const struct { const char *name; uint64_t base; } ctls[2] = {
    {"CTL0", CTL0_BASE}, {"CTL1", CTL1_BASE}
  };
  for (unsigned c = 0; c < 2; ++c) {
    uint32_t l0, l1, top, flush, m3d, dsc_a, intf_a, fetch_a, pipe_a, mstr;
    if (rd32(ctls[c].base + CTL_LAYER_0, &l0) ||
        rd32(ctls[c].base + CTL_LAYER_1, &l1) ||
        rd32(ctls[c].base + CTL_TOP, &top) ||
        rd32(ctls[c].base + CTL_FLUSH, &flush) ||
        rd32(ctls[c].base + CTL_MERGE_3D_ACTIVE, &m3d) ||
        rd32(ctls[c].base + CTL_DSC_ACTIVE, &dsc_a) ||
        rd32(ctls[c].base + CTL_INTF_ACTIVE, &intf_a) ||
        rd32(ctls[c].base + CTL_FETCH_PIPE_ACTIVE, &fetch_a) ||
        rd32(ctls[c].base + CTL_PIPE_ACTIVE, &pipe_a) ||
        rd32(ctls[c].base + CTL_INTF_MASTER, &mstr)) {
      report_fault(ctls[c].name, ctls[c].base);
      continue;
    }
    if (c == 0 || l0 || l1 || intf_a || pipe_a) {
      con_line(COL_TEXT, 3, "  %s L0=%08X L1=%08X TOP=%08X FL=%04X M3D=%02X DSC=%02X INTF=%02X FT=%06X PP=%04X MS=%02X",
               ctls[c].name, l0, l1, top, flush & 0xFFFFu, m3d & 0xFFu, dsc_a & 0xFFu, intf_a & 0xFFu,
               fetch_a & 0xFFFFFFu, pipe_a & 0xFFFFu, mstr & 0xFFu);
    }
  }

  // 仅遍历 SM8475 实际存在的 4 条 VIG 与 4 条 DMA
  static const struct { const char *name; uint32_t off; } pipes[8] = {
    {"VIG0", 0x04000u}, {"VIG1", 0x06000u}, {"VIG2", 0x08000u}, {"VIG3", 0x0A000u},
    {"DMA0", 0x24000u}, {"DMA1", 0x26000u}, {"DMA2", 0x28000u}, {"DMA3", 0x2A000u},
  };
  unsigned active_pipes = 0;
  for (unsigned p = 0; p < 8; ++p) {
    const uint64_t pb = MDP_BASE + pipes[p].off;
    uint32_t ssz = 0, osz = 0, addr0 = 0, stride0 = 0, fmt = 0;
    if (rd32(pb + SSPP_SRC_SIZE, &ssz) ||
        rd32(pb + SSPP_OUT_SIZE, &osz) ||
        rd32(pb + SSPP_SRC0_ADDR, &addr0) ||
        rd32(pb + SSPP_SRC_YSTRIDE0, &stride0) ||
        rd32(pb + SSPP_SRC_FORMAT, &fmt)) {
      report_fault(pipes[p].name, pb);
      continue;
    }
    if (ssz || addr0) {
      con_line(COL_TEXT, 3, "  %s SRC=%ux%u OUT=%ux%u ADDR=0x%08X STRIDE=%u FMT=%08X",
               pipes[p].name, ssz & 0xFFFFu, ssz >> 16, osz & 0xFFFFu, osz >> 16, addr0, stride0, fmt);
      if (++active_pipes >= 4) break;
    }
  }
  if (active_pipes == 0) {
    con_line(COL_DIM, 3, "  SSPP: no active VIG0..3 / DMA0..3 pipe reported");
  }

  // DSC 1.2 编码器与控制寄存器
  uint32_t dsc_cmn = 0;
  int dsc_cmn_ok = !rd32(DSC_CMN_BASE + 0x000u, &dsc_cmn);
  static const struct { const char *name; uint64_t enc; uint64_t ctl; } dscs[2] = {
    {"DSC0", DSC0_ENC_BASE, DSC0_CTL_BASE},
    {"DSC1", DSC1_ENC_BASE, DSC1_CTL_BASE},
  };
  for (unsigned d = 0; d < 2; ++d) {
    uint32_t df = 0, main_c = 0, pic = 0, slice = 0, misc = 0, ctl = 0, cfg = 0;
    if (rd32(dscs[d].enc + DSC_ENC_DF_CTRL, &df) ||
        rd32(dscs[d].enc + DSC_ENC_MAIN_CONF, &main_c) ||
        rd32(dscs[d].enc + DSC_ENC_PICTURE_SIZE, &pic) ||
        rd32(dscs[d].enc + DSC_ENC_SLICE_SIZE, &slice) ||
        rd32(dscs[d].enc + DSC_ENC_MISC_SIZE, &misc) ||
        rd32(dscs[d].ctl + DSC_CTL_CTL, &ctl) ||
        rd32(dscs[d].ctl + DSC_CTL_CFG, &cfg)) {
      report_fault(dscs[d].name, dscs[d].enc);
      continue;
    }
    con_line(COL_TEXT, 3, "  %s CMN=%04X DF=%04X MAIN=%08X PIC=%ux%u SLICE=%ux%u MISC=%08X CTL=%X CFG=%X",
             dscs[d].name, dsc_cmn_ok ? (dsc_cmn & 0xFFFFu) : 0xFFFFu, df & 0xFFFFu, main_c,
             pic & 0xFFFFu, pic >> 16, slice & 0xFFFFu, slice >> 16, misc, ctl, cfg);
  }

  // 6. Stage 3：双路 DSI 控制器（带异常保护）
  g_cur_y += 8;
  con_line(COL_SECTION, 3, "[3] DSI_0 (0x0AE94000) & DSI_1 (0x0AE96000) [GUARDED]");
  probe_dsi_ctrl("DSI0", DSI0_BASE);
  probe_dsi_ctrl("DSI1", DSI1_BASE);

  // 7. Stage 4：5nm DSI0/DSI1 PHY & PLL 频率反算（带异常保护）
  g_cur_y += 8;
  con_line(COL_SECTION, 3, "[4] DSI_0/1 5nm PHY & PLL (0x0AE94400/900, 0x0AE96400/900) [GUARDED]");
  probe_dsi_phy_pll("PHY0", DSI0_PHY_CMN_BASE, DSI0_PHY_PLL_BASE);
  probe_dsi_phy_pll("PHY1", DSI1_PHY_CMN_BASE, DSI1_PHY_PLL_BASE);

  // 8. 底部绿色完成横幅，并常驻保持画面等待拍照与长按电源重启
  fb_draw_box(36, SCREEN_H - 96, SCREEN_W - 72, 74, COL_DONE_BG, COL_DONE_BORDER);
  draw_box_fmt(58, SCREEN_H - 76, 3, COL_DONE_TEXT, COL_DONE_BG,
               "DONE [READ-ONLY, 0 FLASH WRITES] - Take a photo of this screen, then hold Power (~10s) to reboot back to macOS.");
}
