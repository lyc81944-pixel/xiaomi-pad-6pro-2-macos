#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""SM8475 liuqin 快充认证（ShengChargeAuth.c / ShengBattmgr.c）主机回归测试。"""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MAIN = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ShengBattmgr.h"
#include "ShengChargeAuth.h"

/* 极简纯 C SHA-256 + HMAC-SHA256，用于独立主机单测校验真实密钥握手 */
static const uint32_t kShaK[64] = {
    0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
    0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
    0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
    0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
    0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
    0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
    0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
    0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
};
static uint32_t rotr32(uint32_t x, unsigned n) { return (x >> n) | (x << (32u - n)); }
static void sha256(const uint8_t *data, size_t len, uint8_t out[32]) {
    uint32_t h[8] = {0x6a09e667u,0xbb67ae85u,0x3c6ef372u,0xa54ff53au,0x510e527fu,0x9b05688cu,0x1f83d9abu,0x5be0cd19u};
    size_t total = ((len + 9u + 63u) / 64u) * 64u;
    uint8_t *buf = (uint8_t *)calloc(1, total);
    memcpy(buf, data, len);
    buf[len] = 0x80u;
    uint64_t bits = (uint64_t)len * 8u;
    for (int i = 0; i < 8; ++i) buf[total - 1 - i] = (uint8_t)(bits >> (8 * i));
    for (size_t off = 0; off < total; off += 64u) {
        uint32_t w[64];
        for (int i = 0; i < 16; ++i)
            w[i] = ((uint32_t)buf[off+4*i] << 24) | ((uint32_t)buf[off+4*i+1] << 16) |
                   ((uint32_t)buf[off+4*i+2] << 8) | (uint32_t)buf[off+4*i+3];
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = rotr32(w[i-15], 7) ^ rotr32(w[i-15], 18) ^ (w[i-15] >> 3);
            uint32_t s1 = rotr32(w[i-2], 17) ^ rotr32(w[i-2], 19) ^ (w[i-2] >> 10);
            w[i] = w[i-16] + s0 + w[i-7] + s1;
        }
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4],f=h[5],g=h[6],k=h[7];
        for (int i = 0; i < 64; ++i) {
            uint32_t S1 = rotr32(e,6)^rotr32(e,11)^rotr32(e,25);
            uint32_t ch = (e&f)^((~e)&g);
            uint32_t t1 = k + S1 + ch + kShaK[i] + w[i];
            uint32_t S0 = rotr32(a,2)^rotr32(a,13)^rotr32(a,22);
            uint32_t maj = (a&b)^(a&c)^(b&c);
            uint32_t t2 = S0 + maj;
            k=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=k;
    }
    free(buf);
    for (int i = 0; i < 8; ++i) {
        out[4*i] = (uint8_t)(h[i]>>24); out[4*i+1] = (uint8_t)(h[i]>>16);
        out[4*i+2] = (uint8_t)(h[i]>>8); out[4*i+3] = (uint8_t)h[i];
    }
}
static void test_hmac(const uint8_t *key, uint32_t klen, const uint8_t *msg, uint32_t mlen, uint8_t out[32]) {
    uint8_t ipad[64], opad[64], inner[32];
    for (unsigned i = 0; i < 64; ++i) {
        uint8_t kb = i < klen ? key[i] : 0;
        ipad[i] = kb ^ 0x36u;
        opad[i] = kb ^ 0x5cu;
    }
    uint8_t *ibuf = (uint8_t *)malloc(64 + mlen);
    memcpy(ibuf, ipad, 64); memcpy(ibuf + 64, msg, mlen);
    sha256(ibuf, 64 + mlen, inner);
    free(ibuf);
    uint8_t obuf[96];
    memcpy(obuf, opad, 64); memcpy(obuf + 64, inner, 32);
    sha256(obuf, 96, out);
}
static uint8_t gRandSeq = 0x10;
static void test_random(void *buf, uint32_t n) {
    uint8_t *p = (uint8_t *)buf;
    for (uint32_t i = 0; i < n; ++i) p[i] = gRandSeq++;
}
static const ShengChargeCrypto kCrypto = {test_random, test_hmac};

static uint32_t rd32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1]<<8 | (uint32_t)p[2]<<16 | (uint32_t)p[3]<<24; }
static void wr32(uint8_t *p, uint32_t v) { p[0]=v; p[1]=v>>8; p[2]=v>>16; p[3]=v>>24; }
static unsigned hexnib(char c) { return c <= '9' ? (unsigned)(c - '0') : (unsigned)(c - 'a' + 10); }
static void parse_hex(uint8_t *out, const char *hex, unsigned n) {
    for (unsigned i = 0; i < n; ++i) out[i] = (uint8_t)((hexnib(hex[2*i])<<4) | hexnib(hex[2*i+1]));
}
static void swap_words(uint8_t *out, const uint8_t *in) {
    for (unsigned i = 0; i < 16; i += 4)
        for (unsigned j = 0; j < 4; ++j) out[i+j] = in[i+3-j];
}

static int checks = 0, failed = 0;
#define CHECK(x) do { ++checks; if (!(x)) { ++failed; fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); } } while (0)

struct FakeDsp {
    uint32_t authentic, slave_authentic, pd_verified, verify_process;
    uint32_t svid, pdo2, adapter_id, vdm_state;
    uint32_t moved;
    int fail_vdm;
    int pdo_zero_reads_left;
    int host_role_answer;
    int host_role_requests;
    uint8_t gauge_challenge[2][32];
    uint8_t vdm_seed[16], vdm_challenge[16];
    uint32_t write_seq[64];
    unsigned write_count;
};

static const char *kGaugeKey0 = "45f0f5a023b09a7437d9b85a6ea2033539321d5437b9543f3f2292e0c966d675";
static const char *kSeeds[10] = {
    "d6e9770506c7f5f4df7a40008c7467b8", "09604eb9ad37e17bd6b2a4f2a3515984",
    "f6295ce3bde8678c9ffeab616098aba0", "ae0c8ee9b05ba233799badcb9fa22b41",
    "56b7470c9d6f22ca003e40326fa77eb5", "6019b457cd77fd5fedffdc3d0ed06106",
    "09e47c32760fb2facfc5843df0716465", "a601934c1403bfd955ebd77f509ba17f",
    "3e02b44e19dc24f438e62f026ade4aa7", "343d6b41b900beb4c8bf0e8fa7df8c13"
};
static const char *kAdapterKeys[10] = {
    "5c4d4179da1501ed11747492e26083d96b8fbc73c82e7bdf5d3255c2a036a1dc",
    "4554ea907fc3250d2078bd6277d6cf0cb823e62258d087378af29c466b101026",
    "83d30625cb0f7ce6d49649ff4cfcf9cebe62469b57e31ba62d01de2810ff621a",
    "a1447305166b4a786df5ddd707a8360a7328ced7038487607fa21128a15d1864",
    "e4fb00afd15186af1a44502005d3d1b0b1e9d1a636a51c26349422e7dbadc273",
    "46b8cae9a46a3254ee551282cf07b7bb6b2ef12bf615463c239bb63b984e42a9",
    "eaf45b6ff3ccce769e82bd0b007b69c406a66b98f427a2bbe455d1ffcb1ecdcc",
    "e787db568b7d704d29cc50a2bb1e971f6f1fd7fe9604deb4d4a1a7a72c63ff42",
    "b5f704a75d0db54a0b5e731779949b321105adc9d5c0858c50efc9bf92892cf4",
    "df47cc3249833bdefeb4a04a257489fc7500d827b2b66b2689bded7ffe49465e"
};

static uint32_t dsp_reply(struct FakeDsp *d, const uint8_t *req, uint32_t req_len, uint8_t out[52]) {
    memset(out, 0, 52);
    const uint32_t owner = rd32(req), type = rd32(req + 4), op = rd32(req + 8);
    const uint32_t prop = rd32(req + (req_len == 24 ? 16 : 12));
    wr32(out, owner); wr32(out + 4, type); wr32(out + 8, op); wr32(out + 12, prop);
    if (op == 0x51 && d->write_count < 64) d->write_seq[d->write_count++] = prop;

    if (prop == 1) { /* XM_VERIFY_DIGEST */
        const unsigned sl = req[48] ? 1u : 0u;
        if (op == 0x51) {
            memcpy(d->gauge_challenge[sl], req + 16, 32);
            wr32(out + 20, 0);
            return 24;
        }
        uint8_t key[32], digest[32];
        parse_hex(key, kGaugeKey0, 32);
        test_hmac(key, 32, d->gauge_challenge[sl], 32, digest);
        memcpy(out + 16, digest, 32);
        out[48] = (uint8_t)sl;
        return 52;
    }
    if (op == 0x51 && prop == 11) { /* XM_VDM_SESSION_SEED */
        swap_words(d->vdm_seed, req + 16);
        d->vdm_state = 4;
        return 32;
    }
    if (op == 0x51 && prop == 12) { /* XM_VDM_AUTHENTICATION */
        swap_words(d->vdm_challenge, req + 16);
        d->vdm_state = 5;
        return 32;
    }
    if (op == 0x50 && prop == 12) { /* GET XM_VDM_AUTHENTICATION */
        if (d->fail_vdm) {
            return 32; /* 全 0 错误摘要，模拟非小米普通 PD 头 */
        }
        int idx = -1;
        for (int i = 0; i < 10; ++i) {
            uint8_t s[16]; parse_hex(s, kSeeds[i], 16);
            if (memcmp(s, d->vdm_seed, 16) == 0) { idx = i; break; }
        }
        CHECK(idx >= 0);
        uint8_t key[32], msg[20], digest[32];
        parse_hex(key, kAdapterKeys[idx >= 0 ? idx : 0], 32);
        memcpy(msg, d->vdm_challenge, 16);
        for (int i = 0; i < 4; ++i) msg[16 + i] = (uint8_t)(d->adapter_id >> (24 - 8 * i));
        test_hmac(key, 32, msg, 20, digest);
        swap_words(out + 16, digest);
        return 32;
    }
    const uint32_t slave_auth_prop = 139u + d->moved;
    if (op == 0x51) {
        const uint32_t val = rd32(req + 20);
        if (prop == 3) d->authentic = val;
        else if (prop == slave_auth_prop) d->slave_authentic = val;
        else if (prop == 7) d->verify_process = val;
        else if (prop == 19) d->pd_verified = val;
        else if (prop >= 8 && prop <= 10) d->vdm_state = prop - 7;
        wr32(out + 16, val); wr32(out + 20, 0);
        return 24;
    }
    uint32_t val = 0;
    if (prop == 3) val = d->authentic;
    else if (prop == slave_auth_prop) val = d->slave_authentic;
    else if (prop == 120u + d->moved) val = 2000000u;
    else if (prop == 121u + d->moved) val = 4000000u;
    else if (prop == 122u + d->moved) val = 950u;
    else if (prop == 152u + d->moved) val = 1980000u;
    else if (prop == 153u + d->moved) val = 3950000u;
    else if (prop == 154u + d->moved) val = 940u;
    else if (prop == 18) val = d->svid;
    else if (prop == 20) {
        if (d->pdo_zero_reads_left > 0) { d->pdo_zero_reads_left--; val = 0; }
        else val = d->pdo2;
    }
    else if (prop == 17) val = d->adapter_id;
    else if (prop == 21) val = d->vdm_state;
    else if (prop == 19) val = d->pd_verified;
    else if (prop == 38) val = d->pd_verified;
    else if (prop == 24) val = 3000000;
    else if (prop == 25) val = 2800000;
    else if (prop == 27) val = 9000000;
    wr32(out + 16, val); wr32(out + 20, 0);
    return 24;
}

static uint64_t drive(ShengChargeAuth *a, struct FakeDsp *d, uint64_t now) {
    for (int step = 0; step < 300; ++step) {
        if (a->state == ChargeHostRole && !a->host_ready) {
            d->host_role_requests++;
            a->host_ready = d->host_role_answer;
        }
        uint8_t req[SHENG_CHARGE_REQUEST_BYTES], rep[52];
        uint32_t n = sheng_charge_auth_next(a, now, req);
        if (!n) {
            uint32_t w = sheng_charge_auth_wait_ms(a, now);
            if (!w) break;
            now += w;
            continue;
        }
        uint32_t rn = dsp_reply(d, req, n, rep);
        CHECK(sheng_charge_auth_receive(a, rep, rn, now) == 1);
    }
    return now;
}

int main(void) {
    /* 1. 验证 ShengBattmgr.c SM8475 小米属性编号 */
    ShengBattmgr bm;
    sheng_battmgr_init(&bm);
    sheng_battmgr_refresh(&bm, 1);
    int seen_real = 0, seen_pmax = 0, seen_pdv = 0, seen_slave = 0;
    for (int i = 0; i < 40; ++i) {
        uint8_t req[SHENG_BATTMGR_REQUEST_BYTES];
        uint32_t n = sheng_battmgr_next(&bm, req);
        if (!n) break;
        const uint32_t op = rd32(req + 8), prop = rd32(req + 16);
        if (op == SHENG_BATTMGR_OP_BOARD_GET) {
            if (prop == 6) seen_real = 1;
            if (prop == 46) seen_pmax = 1;
            if (prop == 19) seen_pdv = 1;
            if (prop == 139) seen_slave = 1;
            CHECK(prop != 0x07 && prop != 0x18 && prop != 0x33 && prop != 0xa5);
        }
        uint8_t rep[24] = {0};
        wr32(rep, SHENG_BATTMGR_OWNER); wr32(rep+4, 1); wr32(rep+8, op);
        wr32(rep+12, prop); wr32(rep+16, 0); wr32(rep+20, 0);
        sheng_battmgr_receive(&bm, rep, 24);
    }
    CHECK(seen_real && seen_pmax && seen_pdv && seen_slave);

    /* 2. 开机无插线主动认证双电量计（Authentic=3, SlaveAuthentic=139） */
    ShengChargeAuth a;
    struct FakeDsp d = {0};
    d.svid = 0x2717; d.pdo2 = 0x000190c8u; d.adapter_id = 0x0000a661u; d.host_role_answer = 1;
    sheng_charge_auth_init(&a, &kCrypto);
    sheng_charge_auth_start_gauges(&a, 100);
    uint64_t t = drive(&a, &d, 100);
    CHECK(a.gauge_verified == 3u && d.authentic == 1u && d.slave_authentic == 1u);
    CHECK(a.state == ChargeIdle && d.pd_verified == 0u && d.host_role_requests == 0);

    /* 3. 插入小米原装 67W MiPPS（含 PDO2 延迟就绪 + 验证 7->6 顺序且跳过 cmd 8） */
    d.pdo_zero_reads_left = 3;
    d.write_count = 0;
    sheng_charge_auth_observe(&a, 1, 8, t);
    t = drive(&a, &d, t);
    CHECK(a.state == ChargeDone && a.adapter_verified == 1u && a.pd_marked == 1u);
    CHECK(d.pd_verified == 1u && d.verify_process == 0u && d.host_role_requests == 1);
    int idx_comp = -1, idx_ver = -1, seen_rev = 0;
    for (unsigned i = 0; i < d.write_count; ++i) {
        if (d.write_seq[i] == 14) idx_comp = (int)i;
        if (d.write_seq[i] == 13) idx_ver = (int)i;
        if (d.write_seq[i] == 15) seen_rev = 1;
    }
    CHECK(idx_comp >= 0 && idx_ver > idx_comp && !seen_rev);

    /* 4. 拔线复位，保留电量计认证状态；接入第三方标准 PPS（非 0x2717），不切 Host 角色直接放行 */
    sheng_charge_auth_observe(&a, 0, 0, t + 100);
    CHECK(a.gauge_verified == 3u && a.online == 0u && a.pd_marked == 0u);
    d.svid = 0x05acu; d.pdo2 = 0x00012c96u; d.pd_verified = 0; d.host_role_requests = 0; d.pdo_zero_reads_left = 0;
    sheng_charge_auth_observe(&a, 1, 8, t + 200);
    t = drive(&a, &d, t + 200);
    CHECK(a.state == ChargeDone && a.adapter_verified == 0u && a.pd_marked == 1u);
    CHECK(d.pd_verified == 1u && d.host_role_requests == 0);

    /* 5. 非小米普通固定 PD (svid=0, type=6) 探测 1 次失败后安静结束；稍后升级为 PD_PPS (8) 自动放行 */
    sheng_charge_auth_observe(&a, 0, 0, t + 100);
    d.svid = 0x0000u; d.pdo2 = 0x00012c96u; d.pd_verified = 0; d.fail_vdm = 1; d.host_role_answer = 1; d.host_role_requests = 0;
    sheng_charge_auth_observe(&a, 1, 6, t + 200);
    t = drive(&a, &d, t + 200);
    CHECK(d.host_role_requests == 1 && a.state == ChargeDone && d.pd_verified == 0u && a.pd_marked == 0u);
    sheng_charge_auth_observe(&a, 1, 8, t + 300);
    t = drive(&a, &d, t + 300);
    CHECK(a.state == ChargeDone && d.pd_verified == 1u && a.pd_marked == 1u);
    d.fail_vdm = 0;

    /* 6. 小米适配器 Host 角色连续 3 次失败后，自动优雅降级放行标准 PPS */
    sheng_charge_auth_observe(&a, 0, 0, t + 100);
    d.svid = 0x2717u; d.pdo2 = 0x000190c8u; d.pd_verified = 0; d.host_role_answer = -95; d.host_role_requests = 0;
    sheng_charge_auth_observe(&a, 1, 8, t + 200);
    t = drive(&a, &d, t + 200);
    CHECK(d.host_role_requests == 3 && a.adapter_verified == 0u && d.pd_verified == 1u && a.state == ChargeDone);

    /* 7. 禁用标准 PPS（charge-auth-pps=0）时拒绝第三方适配器放行 */
    sheng_charge_auth_observe(&a, 0, 0, t + 100);
    sheng_charge_auth_set_allow_pps(&a, 0);
    d.svid = 0x05acu; d.pdo2 = 0x00012c96u; d.pd_verified = 0;
    sheng_charge_auth_observe(&a, 1, 8, t + 200);
    t = drive(&a, &d, t + 200);
    CHECK(d.pd_verified == 0u && a.pd_marked == 0u && a.state == ChargeDone);

    /* 8. HyperOS 3 (+3 偏移) + 小米原装 67W 不自报 SVID (svid=0, real=6, pdo2=0x2d12c) 全流程 */
    ShengChargeAuth a3;
    struct FakeDsp d3 = {0};
    d3.moved = 3u;
    d3.authentic = 1u; d3.slave_authentic = 1u; /* 开机固件已预认证，142 读出 1 */
    d3.svid = 0u; d3.pdo2 = 0x2d12cu; d3.adapter_id = 0x0000a661u; d3.host_role_answer = 1;
    sheng_charge_auth_init(&a3, &kCrypto);
    sheng_charge_auth_observe(&a3, 1, 6, 1000);
    uint64_t t3 = drive(&a3, &d3, 1000);
    (void)t3;
    CHECK(a3.moved == 3 && a3.gauge_verified == 3u);
    CHECK(d3.host_role_requests == 1 && a3.adapter_verified == 1u && a3.pd_marked == 1u && d3.pd_verified == 1u && a3.state == ChargeDone);

    /* 同步 moved=3 给 ShengBattmgr 后，双电芯与 SlaveAuthentic 属性编号自动平移 +3 */
    ShengBattmgr bm3;
    sheng_battmgr_init(&bm3);
    bm3.moved = (uint8_t)a3.moved;
    sheng_battmgr_refresh(&bm3, 1);
    int seen_g1 = 0, seen_g2 = 0, seen_s142 = 0, seen_sus37 = 0;
    for (int i = 0; i < 40; ++i) {
        uint8_t req[SHENG_BATTMGR_REQUEST_BYTES];
        uint32_t n = sheng_battmgr_next(&bm3, req);
        if (!n) break;
        const uint32_t op = rd32(req + 8), prop = rd32(req + 16);
        if (op == SHENG_BATTMGR_OP_BOARD_GET) {
            if (prop == 123) seen_g1 = 1;
            if (prop == 155) seen_g2 = 1;
            if (prop == 142) seen_s142 = 1;
            if (prop == 37) seen_sus37 = 1;
            CHECK(prop != 120 && prop != 152 && prop != 139);
        }
        uint8_t rep[24] = {0};
        wr32(rep, SHENG_BATTMGR_OWNER); wr32(rep+4, 1); wr32(rep+8, op);
        wr32(rep+12, prop); wr32(rep+16, 0); wr32(rep+20, 0);
        sheng_battmgr_receive(&bm3, rep, 24);
    }
    CHECK(seen_g1 && seen_g2 && seen_s142 && seen_sus37);

    if (!failed) printf("PASS: %d SM8475 liuqin charge-auth & battmgr checks\n", checks);
    return failed != 0;
}
"""

with tempfile.TemporaryDirectory(prefix='liuqin-charge-auth-') as folder:
    source, binary = Path(folder, 'main.c'), Path(folder, 't')
    source.write_text(MAIN)
    subprocess.run([
        os.environ.get('CC') or 'cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O1',
        '-fsanitize=address,undefined', '-I', str(ROOT / 'package'),
        str(source), str(ROOT / 'package/ShengChargeAuth.c'), str(ROOT / 'package/ShengBattmgr.c'),
        '-o', str(binary)
    ], check=True)
    raise SystemExit(subprocess.run([str(binary)], env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=0'}).returncode)
