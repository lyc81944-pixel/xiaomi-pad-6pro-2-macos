/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "ShengChargeAuth.h"
#include <string.h>

/* SM8475 (liuqin) ADSP 小米充电扩展属性编号（0x50/0x51，已与 liuqin qcom_battmgr 硬件实测对齐） */
enum {
    Owner = 32778,
    Get = 0x50,
    Set = 0x51,
    VerifyDigest = 1,
    ConnectorTemp = 2,
    Authentic = 3,
    RealType = 6,
    VerifyProcess = 7,
    VdmBase = 7,              /* cmd 1..5 -> 8..12 */
    VdmVerified = 13,         /* cmd 6 */
    VdmRemoveComp = 14,       /* cmd 7 */
    CurrentState = 16,        /* 31 = SNK_Ready */
    AdapterId = 17,
    AdapterSvid = 18,
    PdVerified = 19,
    Pdo2 = 20,
    VdmState = 21,
    Bq2597xBusCurrent = 24,
    Bq2597xSlaveBusCurrent = 25,
    Bq2597xBusVoltage = 27,
    FastchgMode = 38,
    QuickChargeType = 44,
    ApdoMax = 45,
    PowerMax = 46,
    Gauge1Remaining = 120,
    SlaveAuthentic = 139,
    Gauge2Remaining = 152,
    GaugeFullLow = 1000000,   /* uAh：电芯满充容量合理下限 */
    GaugeFullHigh = 6000000,  /* uAh：电芯满充容量合理上限 */
    GaugeRemainingLow = 10000,
    NumbersSilent = 6,
    MaxPdoWaits = 16,         /* 最初约 8 秒内每 500 ms 等待 PDO2 就绪 */
    MaxAdapterAttempts = 3,   /* 小米适配器最多重试 3 轮（退避 1 s、2 s） */
    UsbTypePdPps = 8
};

static const uint8_t diagnostic_properties[ChargeDiagnosticCount] = {
    AdapterSvid, Pdo2, AdapterId, ApdoMax, PowerMax,
    FastchgMode, QuickChargeType, CurrentState, PdVerified, VerifyProcess,
    Bq2597xBusCurrent, Bq2597xSlaveBusCurrent, Bq2597xBusVoltage, ConnectorTemp,
    RealType, 8, 9, 10
};

/* 公开协议常量（来自 xiaomi-mipps-auth） */
static const char *const gauge_keys[] = {
    "45f0f5a023b09a7437d9b85a6ea2033539321d5437b9543f3f2292e0c966d675",
    "02b3a85ea4c1a6db6fbd1fd5767c1a42314f37ba7c9460c9ed79a12bb2b5d99c"
};
static const char *const session_seeds[] = {
    "d6e9770506c7f5f4df7a40008c7467b8", "09604eb9ad37e17bd6b2a4f2a3515984",
    "f6295ce3bde8678c9ffeab616098aba0", "ae0c8ee9b05ba233799badcb9fa22b41",
    "56b7470c9d6f22ca003e40326fa77eb5", "6019b457cd77fd5fedffdc3d0ed06106",
    "09e47c32760fb2facfc5843df0716465", "a601934c1403bfd955ebd77f509ba17f",
    "3e02b44e19dc24f438e62f026ade4aa7", "343d6b41b900beb4c8bf0e8fa7df8c13"
};
static const char *const adapter_keys[] = {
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

static uint32_t get32(const uint8_t *p) {return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;}
static void put32(uint8_t *p, uint32_t v) {p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);}
static unsigned nibble(char c) {return c <= '9' ? (unsigned)(c - '0') : (unsigned)(c - 'a' + 10);}
static void unhex(uint8_t *out, const char *hex, unsigned count) {
    for (unsigned i = 0; i < count; ++i) out[i] = (uint8_t)(nibble(hex[2*i]) << 4 | nibble(hex[2*i+1]));
}
static int equal(const uint8_t *a, const uint8_t *b, unsigned count) {
    uint8_t difference = 0;
    for (unsigned i = 0; i < count; ++i) difference |= a[i] ^ b[i];
    return difference == 0;
}
static uint32_t request(ShengChargeAuth *a, uint8_t *out, uint32_t opcode, uint32_t property, unsigned bytes) {
    memset(out, 0, SHENG_CHARGE_REQUEST_BYTES);
    put32(out, Owner); put32(out + 4, 1); put32(out + 8, opcode);
    put32(out + (bytes == 24 ? 16 : 12), property);
    a->pending = 1; a->opcode = opcode; a->property = property; a->pending_bytes = bytes;
    if (opcode == Get) a->reads++; else a->writes++;
    return bytes;
}
static uint32_t scalar(ShengChargeAuth *a, uint8_t *out, uint32_t opcode, uint32_t property, uint32_t value) {
    request(a, out, opcode, property, 24); put32(out + 20, value); return 24;
}
/* VDM 32 位词按原厂字节序翻转（与 qcom_battmgr.c swab32 一致） */
static void vdm_words(uint8_t *out, const uint8_t *bytes) {
    for (unsigned i = 0; i < 16; i += 4)
        for (unsigned j = 0; j < 4; ++j) out[i+j] = bytes[i+3-j];
}
static int can_allow_standard_pps(const ShengChargeAuth *a) {
    return a->allow_standard_pps && a->gauge_verified == 3u && a->usb_type == UsbTypePdPps &&
           ((a->diagnostic_valid >> ChargePdo2) & 1u) && a->diagnostic[ChargePdo2] != 0;
}
static void diagnostics(ShengChargeAuth *a, int result) {
    a->result = result;
    memset(a->challenge, 0, sizeof a->challenge);
    memset(a->expected, 0, sizeof a->expected);
    if (!a->online) {
        a->gauge_boot_only = 0;
        a->state = ChargeIdle;
        return;
    }
    a->state = ChargeDiagnostics; a->diagnostic_cursor = 0; a->diagnostic_due = 0;
}
static void enter_adapter_or_idle(ShengChargeAuth *a, uint64_t now) {
    if (!a->online) {
        a->gauge_boot_only = 0;
        a->state = ChargeIdle;
        return;
    }
    a->gauge_boot_only = 0;
    a->state = ChargeAdapterCheck;
    a->due_ms = now + 100;
}
/* 单颗电量计三元组校验（剩余容量 uAh、满充容量 uAh、健康度千分比） */
static int gauge_at(const int32_t *number) {
    const int32_t remaining = number[0], full = number[1], health = number[2];
    return full >= GaugeFullLow && full <= GaugeFullHigh &&
           remaining >= GaugeRemainingLow && remaining <= full + full / 8 &&
           health >= 0 && health <= 1000;
}
/* 同时匹配相距 32 的双电芯电量计，返回固件相对基准 (120/152) 的偏移量（例如 HyperOS 3 为 +3） */
static int8_t numbers_moved(const int32_t *numbers) {
    enum {
        First = Gauge1Remaining - ChargeNumbersFirst,
        Second = Gauge2Remaining - ChargeNumbersFirst,
        Most = ChargeNumbersCount - Second - 3
    };
    for (int by = 0; by <= Most; ++by) {
        if (gauge_at(numbers + First + by) && gauge_at(numbers + Second + by)) return (int8_t)by;
    }
    return -1;
}
static void numbers_begin(ShengChargeAuth *a, uint64_t now) {
    a->state = ChargeNumbers;
    a->number_cursor = 0;
    a->number_silent = 0;
    a->due_ms = now;
    for (unsigned i = 0; i < ChargeNumbersCount; ++i) a->numbers[i] = ChargeNumberUnread;
}
static uint32_t authentic_prop(const ShengChargeAuth *a) {
    return a->slave ? SlaveAuthentic + (uint32_t)(a->moved > 0 ? a->moved : 0) : Authentic;
}
static void enter_next_gauge(ShengChargeAuth *a, uint64_t now) {
    if ((a->gauge_verified & 1u) == 0u) {
        a->slave = 0; a->tries = 0; a->state = ChargeGaugeCheck; a->due_ms = now;
    } else if ((a->gauge_verified & 2u) == 0u) {
        a->slave = 1; a->tries = 0;
        if (a->moved < 0) numbers_begin(a, now);
        else { a->state = ChargeGaugeCheck; a->due_ms = now + 200; }
    } else {
        enter_adapter_or_idle(a, now);
    }
}
static void failure(ShengChargeAuth *a, int result, uint64_t now) {
    if (a->state == ChargeNumbers) {
        a->number_cursor++;
        return;
    }
    a->errors++; a->last_result = result;
    if (a->state >= ChargeGaugeCheck && a->state <= ChargeGaugeMark && a->tries < 10) {
        a->retries++; a->state = ChargeGaugeChallenge; a->due_ms = now + 200; return;
    }
    /* 小米适配器握手失败：明确 0x2717 按退避最多重试 3 轮；未报 SVID (0) 仅探测 1 轮，失败后按标准 PPS 回退 */
    if (a->state >= ChargeHostRole && a->state <= ChargeVerified) {
        const int in_vdm = a->state >= ChargeVdmWrite && a->state <= ChargeVerified;
        const uint8_t max_attempts = a->diagnostic[ChargeAdapterSvid] == 0x2717 ? MaxAdapterAttempts : 1u;
        if (a->adapter_attempts < max_attempts) {
            const uint64_t backoff = a->adapter_attempts == 1 ? 1000u : 2000u;
            a->retries++;
            a->adapter_verified = 0;
            a->diagnostic_valid &= ~((1u << ChargeAdapterSvid) | (1u << ChargePdo2));
            a->state = in_vdm ? ChargeVerifyEnd : ChargeAdapterCheck;
            a->result = in_vdm ? -11 : 0; /* -11 标记结束后重试 */
            a->due_ms = now + (in_vdm ? 0 : backoff);
            return;
        }
        a->result = result;
        if (in_vdm) {
            a->state = ChargeVerifyEnd;
            a->due_ms = now;
            return;
        }
        if (can_allow_standard_pps(a)) {
            a->result = 0;
            a->state = ChargePdMark;
            a->due_ms = now + 50;
            return;
        }
        /* 无 SVID 探测失败（如普通固定 PD 头或电脑口拒切 host）：干净结束而不报致命错误 */
        if (a->diagnostic[ChargeAdapterSvid] == 0) {
            diagnostics(a, 0);
            return;
        }
    }
    diagnostics(a, result);
}
static void gauge_done(ShengChargeAuth *a, uint64_t now) {
    a->gauge_verified |= 1u << a->slave;
    a->tries = 0;
    enter_next_gauge(a, now);
}
static void vdm_next(ShengChargeAuth *a, uint64_t now) {
    if (a->vdm_command < 5) {a->vdm_command++; a->state = ChargeVdmWrite; a->due_ms = now;}
    else {a->state = ChargeVdmDigest; a->due_ms = now;}
}

void sheng_charge_auth_init(ShengChargeAuth *a, const ShengChargeCrypto *crypto) {
    memset(a, 0, sizeof *a);
    a->allow_standard_pps = 1;
    a->moved = -1;
    if (crypto) {a->crypto = *crypto; a->enabled = crypto->random && crypto->hmac;}
}
void sheng_charge_auth_set_allow_pps(ShengChargeAuth *a, int allow) {
    if (a) a->allow_standard_pps = allow != 0;
}
void sheng_charge_auth_start_gauges(ShengChargeAuth *a, uint64_t now) {
    if (!a || !a->enabled || a->gauge_verified == 3u) return;
    if (a->state != ChargeIdle) return;
    a->gauge_boot_only = 1;
    enter_next_gauge(a, now);
}
void sheng_charge_auth_reconnect(ShengChargeAuth *a, uint64_t now) {
    const ShengChargeCrypto crypto = a->crypto;
    const uint32_t generation = a->generation, pending = a->pending, opcode = a->opcode,
                   property = a->property, bytes = a->pending_bytes, gauge_verified = a->gauge_verified;
    const uint8_t allow_pps = a->allow_standard_pps;
    const int8_t moved = a->moved;
    int32_t saved_numbers[ChargeNumbersCount];
    memcpy(saved_numbers, a->numbers, sizeof saved_numbers);
    sheng_charge_auth_init(a, &crypto);
    a->allow_standard_pps = allow_pps;
    a->gauge_verified = gauge_verified;
    a->moved = moved;
    memcpy(a->numbers, saved_numbers, sizeof a->numbers);
    a->generation = generation; a->due_ms = now;
    if (pending) {
        a->pending = a->cancelled = 1;
        a->opcode = opcode; a->property = property; a->pending_bytes = bytes;
    }
}
void sheng_charge_auth_observe(ShengChargeAuth *a, int online, int usb_type, uint64_t now) {
    const int pd = usb_type == 6 || usb_type == 7 || usb_type == 8;
    if (!online || (!pd && a->online)) {
        sheng_charge_auth_reconnect(a, now);
        return;
    }
    if (!a->enabled || !pd) return;
    if (!a->online) {
        a->online = 1;
        a->usb_type = (uint8_t)usb_type;
        a->generation++;
        a->gauge_boot_only = 0;
        if (a->state == ChargeIdle) enter_next_gauge(a, now);
    } else {
        const uint8_t prev = a->usb_type;
        a->usb_type = (uint8_t)usb_type;
        /* 若同一连接稍后从固定 PD 升级为 PD_PPS 且尚未放行高压，重新探测并放行快充 */
        if ((a->state == ChargeDone || a->state == ChargeFailed) &&
            !a->pd_marked && prev != UsbTypePdPps && usb_type == UsbTypePdPps) {
            a->pdo_waits = 0;
            a->adapter_attempts = 0;
            a->result = 0;
            a->diagnostic_valid &= ~((1u << ChargeAdapterSvid) | (1u << ChargePdo2));
            enter_next_gauge(a, now);
        } else if (a->state == ChargeDone || a->state == ChargeFailed) {
            a->diagnostic_due = 1;
        }
    }
}
uint32_t sheng_charge_auth_next(ShengChargeAuth *a, uint64_t now, uint8_t out[SHENG_CHARGE_REQUEST_BYTES]) {
    if ((!a->online && !a->gauge_boot_only) || !a->enabled || a->pending || now < a->due_ms) return 0;
    if ((a->state == ChargeDone || a->state == ChargeFailed) && a->diagnostic_due) diagnostics(a, a->result);
    switch (a->state) {
    case ChargeGaugeCheck:
        return scalar(a, out, Get, authentic_prop(a), 0);
    case ChargeGaugeChallenge:
        a->crypto.random(a->challenge, 32); a->tries++;
        request(a, out, Set, VerifyDigest, 52); memcpy(out + 16, a->challenge, 32); out[48] = a->slave; return 52;
    case ChargeGaugeDigest:
        request(a, out, Get, VerifyDigest, 52); out[48] = a->slave; return 52;
    case ChargeGaugeMark:
        return scalar(a, out, Set, authentic_prop(a), 1);
    case ChargeNumbers:
        if (a->number_cursor < ChargeNumbersCount)
            return scalar(a, out, Get, ChargeNumbersFirst + a->number_cursor, 0);
        a->moved = numbers_moved(a->numbers);
        if (a->moved >= 0) {
            a->state = ChargeGaugeCheck;
        } else {
            a->errors++;
            diagnostics(a, ChargeNoNumbers);
        }
        return sheng_charge_auth_next(a, now, out);
    case ChargeAdapterCheck:
        return scalar(a, out, Get, (a->diagnostic_valid & (1u << ChargeAdapterSvid)) ? Pdo2 : AdapterSvid, 0);
    case ChargeHostRole:
        if (a->host_ready > 0) {a->state = ChargeVerifyStart; return sheng_charge_auth_next(a, now, out);}
        if (a->host_ready < 0 || now >= a->deadline_ms) {failure(a, -95, now); return sheng_charge_auth_next(a, now, out);}
        a->due_ms = now + 100; return 0;
    case ChargeVerifyStart:
        return scalar(a, out, Set, VerifyProcess, 1);
    case ChargeVdmWrite:
        if (a->vdm_command <= 3) return scalar(a, out, Set, VdmBase + a->vdm_command, 0);
        request(a, out, Set, VdmBase + a->vdm_command, 32);
        if (a->vdm_command == 4) {
            uint8_t seed[16]; unhex(seed, session_seeds[a->seed_index], 16); vdm_words(out + 16, seed);
        } else {
            a->crypto.random(a->challenge, 16); vdm_words(out + 16, a->challenge);
        }
        return 32;
    case ChargeVdmState:
        return scalar(a, out, Get, VdmState, 0);
    case ChargeVdmDigest:
        return request(a, out, Get, VdmBase + 5, 32);
    case ChargeAdapterId:
        return scalar(a, out, Get, AdapterId, 0);
    case ChargeCompensation:
        /* liuqin 原厂实测顺序：先发 REMOVE_COMPENSATION (cmd 7)，再发 VERIFIED (cmd 6)，跳过会超时的 cmd 8 */
        return scalar(a, out, Set, VdmRemoveComp, a->adapter_verified);
    case ChargeVerified:
        return scalar(a, out, Set, VdmVerified, a->adapter_verified);
    case ChargeVerifyEnd:
        return scalar(a, out, Set, VerifyProcess, 0);
    case ChargePdMark:
        return scalar(a, out, Set, PdVerified, (a->adapter_verified || can_allow_standard_pps(a)) ? 1u : 0u);
    case ChargeDiagnostics:
        if (a->diagnostic_cursor < ChargeDiagnosticCount)
            return scalar(a, out, Get, diagnostic_properties[a->diagnostic_cursor], 0);
        a->state = a->result ? ChargeFailed : ChargeDone;
        return 0;
    default:
        return 0;
    }
}
int sheng_charge_auth_receive(ShengChargeAuth *a, const uint8_t *data, uint32_t bytes, uint64_t now) {
    if (!a->pending || bytes < 16 || get32(data) != Owner || get32(data+4) != 1 ||
        get32(data+8) != a->opcode || get32(data+12) != a->property) return 0;
    if (a->cancelled) {a->pending = a->cancelled = 0; return 1;}
    const int scalar_reply = bytes == 24;
    const int32_t result = scalar_reply ? (int32_t)get32(data+20) : 0;
    if ((!scalar_reply && bytes < 16 + (a->pending_bytes == 52 ? 32u : 16u)) ||
        (a->opcode == Get && a->pending_bytes > 24 && scalar_reply && !result)) {
        a->pending = 0; failure(a, -61, now); return 1;
    }
    a->pending = 0; a->last_result = result; a->due_ms = now;
    if (result) {
        if (a->state == ChargeDiagnostics) {
            a->diagnostic_valid &= ~(1u << a->diagnostic_cursor); a->diagnostic_cursor++; a->errors++;
        } else if (a->state == ChargeVerifyStart) {
            /* 某些固件版本不支持 VerifyProcess 属性时仍继续 UVDM 握手 */
            a->vdm_command = 1; a->state = ChargeVdmWrite;
        } else if (a->state == ChargeVerifyEnd) {
            if (a->result == -11) {
                a->result = 0;
                a->state = ChargeAdapterCheck;
                a->due_ms = now + (a->adapter_attempts == 1 ? 1000u : 2000u);
            } else if (a->adapter_verified || can_allow_standard_pps(a)) {
                a->result = 0;
                a->state = ChargePdMark;
                a->due_ms = now + 50;
            } else {
                diagnostics(a, a->diagnostic[ChargeAdapterSvid] == 0 ? 0 : a->result);
            }
        } else {
            failure(a, result, now);
        }
        return 1;
    }
    const uint32_t value = get32(data + 16);
    switch (a->state) {
    case ChargeGaugeCheck:
        if (value == 1) gauge_done(a, now);
        else if (value && a->slave) { a->errors++; a->moved = -1; diagnostics(a, ChargeNoNumbers); }
        else a->state = ChargeGaugeChallenge;
        break;
    case ChargeNumbers:
        a->numbers[a->number_cursor++] = (int32_t)value;
        break;
    case ChargeGaugeChallenge:
        a->state = ChargeGaugeDigest; a->due_ms = now + 1400;
        break;
    case ChargeGaugeDigest: {
        uint8_t key[32], digest[32]; int matched = 0;
        for (unsigned i = 0; i < sizeof gauge_keys / sizeof *gauge_keys; ++i) {
            unhex(key, gauge_keys[i], 32); a->crypto.hmac(key, 32, a->challenge, 32, digest);
            matched |= equal(digest, data + 16, 32);
        }
        memset(key, 0, sizeof key); memset(digest, 0, sizeof digest);
        if (matched) a->state = ChargeGaugeMark; else failure(a, -74, now);
        break;
    }
    case ChargeGaugeMark:
        gauge_done(a, now);
        break;
    case ChargeAdapterCheck:
        if (a->property == AdapterSvid) {
            a->diagnostic[ChargeAdapterSvid] = (int32_t)value;
            a->diagnostic_valid |= 1u << ChargeAdapterSvid;
            /* 无论是否为小米 SVID，均继续读取 PDO2 以判断是否支持标准 PPS */
        } else {
            a->diagnostic[ChargePdo2] = (int32_t)value;
            a->diagnostic_valid |= 1u << ChargePdo2;
            if (!value) {
                /* 合同可能尚未就绪，在最初约 8 秒内每隔 500 ms 重试一次 */
                if (a->pdo_waits < MaxPdoWaits) {
                    a->pdo_waits++;
                    a->diagnostic_valid &= ~((1u << ChargeAdapterSvid) | (1u << ChargePdo2));
                    a->due_ms = now + 500;
                } else {
                    diagnostics(a, 0);
                }
            } else if (a->diagnostic[ChargeAdapterSvid] == 0x2717 ||
                       (!a->diagnostic[ChargeAdapterSvid] && a->adapter_attempts == 0)) {
                /* 小米协议适配器（含不主动报 SVID 的小米原装 67W 头）：先切 host 数据角色再走 UVDM 握手 */
                uint8_t seed; a->crypto.random(&seed, 1); a->seed_index = seed % 10;
                a->adapter_attempts++;
                a->state = ChargeHostRole; a->host_ready = 0; a->deadline_ms = now + 5000;
            } else if (can_allow_standard_pps(a)) {
                /* 第三方标准 PPS 适配器：保持当前数据角色，直接放行标准 PPS 高压通路 */
                a->adapter_verified = 0;
                a->state = ChargePdMark;
                a->due_ms = now + 50;
            } else {
                diagnostics(a, 0);
            }
        }
        break;
    case ChargeVerifyStart:
        a->vdm_command = 1; a->state = ChargeVdmWrite;
        break;
    case ChargeVdmWrite:
        a->state = ChargeVdmState; a->deadline_ms = now + 2000;
        a->due_ms = now + (a->vdm_command >= 4 ? 500 : 5);
        break;
    case ChargeVdmState:
        if (value == a->vdm_command) vdm_next(a, now);
        else if (now >= a->deadline_ms) failure(a, -60, now);
        else a->due_ms = now + 20;
        break;
    case ChargeVdmDigest:
        vdm_words(a->expected, data + 16); a->state = ChargeAdapterId;
        break;
    case ChargeAdapterId: {
        if (!value) {failure(a, -61, now); break;}
        uint8_t key[32], message[20], digest[32];
        a->diagnostic[ChargeAdapterIdValue] = (int32_t)value; a->diagnostic_valid |= 1u << ChargeAdapterIdValue;
        memcpy(message, a->challenge, 16);
        for (unsigned i = 0; i < 4; ++i) message[16+i] = (uint8_t)(value >> (24-8*i));
        unhex(key, adapter_keys[a->seed_index], 32); a->crypto.hmac(key, 32, message, 20, digest);
        a->adapter_verified = (uint32_t)equal(a->expected, digest, 16);
        memcpy(a->expected, digest, 32);
        memset(key, 0, sizeof key); memset(message, 0, sizeof message); memset(digest, 0, sizeof digest);
        if (!a->adapter_verified) {
            failure(a, -74, now);
            break;
        }
        /* 按原厂实测顺序：7 (REMOVE_COMPENSATION) -> 6 (VERIFIED) -> 写 VerifyProcess=0 -> PdVerified=1 */
        a->state = ChargeCompensation;
        break;
    }
    case ChargeCompensation:
        a->state = ChargeVerified; a->due_ms = now + 50;
        break;
    case ChargeVerified:
        a->state = ChargeVerifyEnd; a->due_ms = now + 50;
        break;
    case ChargeVerifyEnd:
        if (a->result == -11) {
            a->result = 0;
            a->state = ChargeAdapterCheck;
            a->due_ms = now + (a->adapter_attempts == 1 ? 1000u : 2000u);
        } else if (a->adapter_verified || can_allow_standard_pps(a)) {
            a->result = 0;
            a->state = ChargePdMark;
            a->due_ms = now + 50;
        } else {
            diagnostics(a, a->diagnostic[ChargeAdapterSvid] == 0 ? 0 : a->result);
        }
        break;
    case ChargePdMark:
        a->pd_marked = 1;
        diagnostics(a, a->result);
        break;
    case ChargeDiagnostics:
        a->diagnostic[a->diagnostic_cursor] = (int32_t)value;
        a->diagnostic_valid |= 1u << a->diagnostic_cursor; a->diagnostic_cursor++;
        break;
    default:
        break;
    }
    return 1;
}
void sheng_charge_auth_timeout(ShengChargeAuth *a, uint64_t now) {
    if (!a->pending) return;
    a->pending = 0; a->timeouts++;
    if (a->cancelled) {a->cancelled = 0; return;}
    if (a->state == ChargeDiagnostics) {a->diagnostic_valid &= ~(1u << a->diagnostic_cursor); a->diagnostic_cursor++; return;}
    if (a->state == ChargeNumbers && ++a->number_silent >= NumbersSilent) {a->number_cursor = ChargeNumbersCount; return;}
    failure(a, -60, now);
}
uint32_t sheng_charge_auth_wait_ms(const ShengChargeAuth *a, uint64_t now) {
    if (!a->enabled || (!a->online && !a->gauge_boot_only) || a->pending ||
        a->state == ChargeIdle || a->state == ChargeDone || a->state == ChargeFailed) return 0;
    return a->due_ms > now ? (uint32_t)(a->due_ms - now) : 1;
}
