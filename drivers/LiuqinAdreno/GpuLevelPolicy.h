/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Which frequency level the GPU gets next: pure rules, shared by gpu_dcvs_loop (PongAdrenoPlatform.cpp) and scripts/check-gpu-levels.py.
 * The loop looks every 16 ms, which is shorter than the gap between two frames. Judged by itself, a window that holds one whole
 * frame of the desktop (8 ms at 900 MHz) asks for the top level, although the GPU rests most of the time: on 2026-12-26 it stayed at
 * 900 MHz in 633 of 736 samples while 35 to 57 % busy. As the official port does (gpu-dcvs-span=3 in GpuPowerProbe.cpp), the need is
 * taken over the last three windows, and a step down looks at the highest need of the last sixteen. The aim is two thirds busy, not
 * the official half: three windows hold two frames or three, so with the half the same desktop still kept the top. A frame takes a
 * few milliseconds longer for it; the frame rate was the processor's to set (WindowServer used a whole core for 43 a second). */
#ifndef LIUQIN_GPU_LEVEL_POLICY_H
#define LIUQIN_GPU_LEVEL_POLICY_H

#include <stdbool.h>
#include <stdint.h>

enum {
    LQ_GPU_SPAN = 4,        /* 负载评估窗口数（8 ms × 4 ≈ 32 ms，覆盖约 4 个 120 Hz 帧） */
    LQ_GPU_KEEP = 24,       /* 降频前观察的历史峰值窗口数（8 ms × 24 ≈ 192 ms） */
    LQ_GPU_DOWN = 6,        /* 连续需要更低频率的窗口数（8 ms × 6 ≈ 48 ms）后再降一档 */
    LQ_GPU_INPUT_MHZ = 765, /* 触摸、键盘或指针交互期间的 GPU 频率下限（level 10） */
};

struct lq_gpu_load {
    uint64_t busy[LQ_GPU_SPAN], ns[LQ_GPU_SPAN], work[LQ_GPU_SPAN]; /* work: busy time x the MHz it ran at */
    uint64_t need[LQ_GPU_KEEP];
    unsigned at, need_at, down;
    uint64_t run_ns; /* busy without a break */
};

/* mhz[1] is the lowest level, mhz[top] the highest. */
static inline unsigned lq_gpu_level_for(const uint32_t *mhz, unsigned top, uint64_t want)
{
    unsigned l = 1;
    while (l < top && mhz[l] < want) ++l;
    return l;
}

/* 120 Hz 面向流畅度与能效平衡的调频策略：目标 66% 负载，连续高负载（>80% 或持续运行 >=40 ms）立即冲顶，
 * 降频保持一档一档平滑回落，避免窗口切换与动画掉帧。 */
static inline unsigned lq_gpu_level_next(struct lq_gpu_load *s, const uint32_t *mhz, unsigned top, unsigned floor, unsigned cur,
                                         uint64_t busy_ns, uint64_t ns)
{
    s->busy[s->at] = busy_ns;
    s->ns[s->at] = ns;
    s->work[s->at] = busy_ns * mhz[cur];
    s->at = (s->at + 1) % LQ_GPU_SPAN;
    uint64_t busy = 0, all = 0, work = 0;
    for (unsigned i = 0; i < LQ_GPU_SPAN; ++i) {
        busy += s->busy[i];
        all += s->ns[i];
        work += s->work[i];
    }
    if (!all) return cur;
    const uint64_t need = work * 3 / 2 / all;
    s->need[s->need_at] = need;
    s->need_at = (s->need_at + 1) % LQ_GPU_KEEP;
    uint64_t peak = 0;
    for (unsigned i = 0; i < LQ_GPU_KEEP; ++i)
        if (s->need[i] > peak) peak = s->need[i];
    s->run_ns = busy_ns * 100 >= ns * 90 ? s->run_ns + ns : 0;

    unsigned want = cur;
    if (busy * 100 > all * 80 || s->run_ns >= 40000000ull) want = top;
    else if (need > mhz[cur]) want = lq_gpu_level_for(mhz, top, need);
    else if (cur > floor && peak <= mhz[cur - 1]) {
        if (++s->down >= LQ_GPU_DOWN) want = cur - 1;
        else return cur;
    }
    s->down = 0;
    return want < floor ? floor : want;
}

#endif /* LIUQIN_GPU_LEVEL_POLICY_H */
