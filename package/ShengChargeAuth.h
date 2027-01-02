/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef SHENG_CHARGE_AUTH_H
#define SHENG_CHARGE_AUTH_H
#include <stdint.h>

/* 小米 PMIC GLINK 快充认证协议（已针对 SM8475 liuqin 硬件实测属性与流程校准）：
 * 由 ADSP 原厂充电固件全权控制 PD/PPS 合同、双电荷泵电流、电芯温控与恒压收尾，
 * 主机侧仅执行双电量计认证、小米 MiPPS UVDM 握手以及标准 PPS 通路放行。 */
#define SHENG_CHARGE_REQUEST_BYTES 52u
enum {
    ChargeIdle, ChargeGaugeCheck, ChargeGaugeChallenge, ChargeGaugeDigest, ChargeGaugeMark,
    ChargeAdapterCheck, ChargeHostRole, ChargeVerifyStart, ChargeVdmWrite, ChargeVdmState,
    ChargeVdmDigest, ChargeAdapterId, ChargeCompensation, ChargeVerified, ChargeVerifyEnd,
    ChargePdMark, ChargeDiagnostics, ChargeDone, ChargeFailed,
    ChargeNumbers
};
enum {
    ChargeNumbersFirst = 120,
    ChargeNumbersCount = 49,
    ChargeNumberUnread = -0x7fffffff,
    ChargeNoNumbers = -78
};
enum {
    ChargeAdapterSvid, ChargePdo2, ChargeAdapterIdValue, ChargeApdoMax, ChargePowerMax,
    ChargeFastMode, ChargeQuickType, ChargePpsPtf, ChargePump1Ok, ChargePump2Ok,
    ChargePump1Current, ChargePump2Current, ChargePumpVoltage, ChargePumpBatteryVoltage,
    ChargeGaugeFast, ChargeVdmVersion, ChargeVdmVoltage, ChargeVdmTemperature, ChargeDiagnosticCount
};
typedef struct {
    void (*random)(void *, uint32_t);
    void (*hmac)(const uint8_t *, uint32_t, const uint8_t *, uint32_t, uint8_t[32]);
} ShengChargeCrypto;
typedef struct {
    ShengChargeCrypto crypto;
    uint32_t state, pending, opcode, property, pending_bytes;
    uint64_t due_ms, deadline_ms;
    uint32_t generation, reads, writes, errors, timeouts, ignored, retries;
    uint32_t gauge_verified, adapter_verified, diagnostic_valid;
    int32_t diagnostic[ChargeDiagnosticCount];
    int32_t result, last_result, host_ready;
    uint8_t online, enabled, allow_standard_pps, gauge_boot_only;
    uint8_t usb_type, slave, tries, pdo_waits, adapter_attempts;
    uint8_t seed_index, vdm_command, diagnostic_cursor, diagnostic_due, cancelled, pd_marked;
    int8_t moved;
    uint8_t number_cursor, number_silent;
    int32_t numbers[ChargeNumbersCount];
    uint8_t challenge[32], expected[32];
} ShengChargeAuth;

void sheng_charge_auth_init(ShengChargeAuth *, const ShengChargeCrypto *);
/* 配置是否允许第三方标准 PPS 适配器在双电量计认证通过后放行高压快充（默认允许）。 */
void sheng_charge_auth_set_allow_pps(ShengChargeAuth *, int allow);
/* 开机 ADSP 通道就绪时主动完成主/副双电量计认证，无需等待插线。 */
void sheng_charge_auth_start_gauges(ShengChargeAuth *, uint64_t now_ms);
/* 断开或换线时复位本次连接状态；若有在途请求则保留占位，防止旧应答污染新连接。 */
void sheng_charge_auth_reconnect(ShengChargeAuth *, uint64_t now_ms);
/* 每次电池/UCSI 状态更新后调用，根据最新供电状态与 PD/PPS 类型推进认证。 */
void sheng_charge_auth_observe(ShengChargeAuth *, int online, int usb_type, uint64_t now_ms);
/* 与电池管理器共享串行 GLINK 请求队列。 */
uint32_t sheng_charge_auth_next(ShengChargeAuth *, uint64_t now_ms, uint8_t out[SHENG_CHARGE_REQUEST_BYTES]);
int sheng_charge_auth_receive(ShengChargeAuth *, const uint8_t *, uint32_t, uint64_t now_ms);
void sheng_charge_auth_timeout(ShengChargeAuth *, uint64_t now_ms);
uint32_t sheng_charge_auth_wait_ms(const ShengChargeAuth *, uint64_t now_ms);

#endif
