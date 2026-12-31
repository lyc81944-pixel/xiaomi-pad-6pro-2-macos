/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* 小米平板 6 Pro (liuqin) 开机状态离线 OTA 暂存区协议：
 * 位于 macos/userdata 分区末尾 1024 MiB 保留区内 [end - 544 MiB, end - 288 MiB)，
 * 紧邻 32 MiB 诊断日志与 256 MiB 导出区下方，与 APFS Data store 和 GPT/boot 分区完全物理隔离。
 *
 * 布局（4096 字节块）：
 *   Block 0:            OTA 头部块（魔数 LIUQINUP + 版本 + 长度 + SHA-256 + CRC32），必须最后落盘
 *   Block 1 .. 65535:   installer.img 原始字节流（最大约 255.99 MiB）
 */
#ifndef LIUQIN_OTA_STAGE_H
#define LIUQIN_OTA_STAGE_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define LIUQIN_OTA_BLOCK_BYTES      4096u
#define LIUQIN_OTA_END_OFFSET_MIB   288u   /* 32 MiB 日志 + 256 MiB 导出区 */
#define LIUQIN_OTA_SIZE_MIB         256u   /* 256 MiB 暂存区 */
#define LIUQIN_OTA_BLOCKS           ((uint64_t)LIUQIN_OTA_SIZE_MIB * 256ull)          /* 65536 块 */
#define LIUQIN_OTA_END_OFFSET_BLOCKS ((uint64_t)LIUQIN_OTA_END_OFFSET_MIB * 256ull)   /* 73728 块 */
#define LIUQIN_OTA_REQUIRED_RESERVE_BLOCKS (LIUQIN_OTA_END_OFFSET_BLOCKS + LIUQIN_OTA_BLOCKS) /* 544 MiB */
#define LIUQIN_OTA_MAX_IMAGE_BYTES  ((LIUQIN_OTA_BLOCKS - 1ull) * LIUQIN_OTA_BLOCK_BYTES)

#define LIUQIN_OTA_MAGIC            "LIUQINUP"
#define LIUQIN_OTA_FORMAT_VERSION   1u
#define LIUQIN_OTA_HEADER_BYTES     128u
#define LIUQIN_OTA_MAX_CHUNK_BLOCKS 64u    /* 单次 sysctl 写入最多 256 KiB */

enum {
    LIUQIN_OTA_OP_CLEAR  = 0u, /* 清零 Block 0 头部并落盘 */
    LIUQIN_OTA_OP_WRITE  = 1u, /* 写数据块（要求 rel_block >= 1） */
    LIUQIN_OTA_OP_COMMIT = 2u, /* 校验并落盘 Block 0 头部（要求 rel_block == 0, block_count == 1） */
};

struct liuqin_ota_req {
    uint32_t op;
    uint32_t rel_block;
    uint32_t block_count;
    uint32_t reserved;
};

struct liuqin_ota_header {
    char     magic[8];
    uint32_t format_version;
    uint32_t header_bytes;
    uint64_t image_size;
    uint8_t  sha256[32];
    char     version[32];
    uint8_t  reserved[36];
    uint32_t header_crc32;
};

static inline uint32_t liuqin_ota_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline uint64_t liuqin_ota_le64(const uint8_t *p) {
    return (uint64_t)liuqin_ota_le32(p) | ((uint64_t)liuqin_ota_le32(p + 4) << 32);
}

static inline void liuqin_ota_put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu);
    p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static inline void liuqin_ota_put_le64(uint8_t *p, uint64_t v) {
    liuqin_ota_put_le32(p, (uint32_t)(v & 0xffffffffu));
    liuqin_ota_put_le32(p + 4, (uint32_t)(v >> 32));
}

static inline uint32_t liuqin_ota_crc32(const uint8_t *data, size_t len) {
    uint32_t crc = 0xffffffffu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= data[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

/* 构造 4096 字节的 OTA 头部块（所有未用字段清零并填入 IEEE CRC32）。 */
static inline void liuqin_ota_build_header_block(uint8_t block[LIUQIN_OTA_BLOCK_BYTES],
                                                 uint64_t image_size,
                                                 const uint8_t sha256[32],
                                                 const char *version) {
    memset(block, 0, LIUQIN_OTA_BLOCK_BYTES);
    memcpy(block + 0, LIUQIN_OTA_MAGIC, 8);
    liuqin_ota_put_le32(block + 8, LIUQIN_OTA_FORMAT_VERSION);
    liuqin_ota_put_le32(block + 12, LIUQIN_OTA_HEADER_BYTES);
    liuqin_ota_put_le64(block + 16, image_size);
    if (sha256) memcpy(block + 24, sha256, 32);
    if (version) {
        size_t n = strlen(version);
        if (n > 31u) n = 31u;
        memcpy(block + 56, version, n);
    }
    liuqin_ota_put_le32(block + 124, liuqin_ota_crc32(block, 124));
}

/* 校验 4096 字节块是否为合法 OTA 头部；合法返回 1 并在 out 中输出解析结果，否则返回 0。 */
static inline int liuqin_ota_parse_header_block(const uint8_t block[LIUQIN_OTA_BLOCK_BYTES],
                                                uint64_t max_image_bytes,
                                                struct liuqin_ota_header *out) {
    if (!block) return 0;
    if (memcmp(block, LIUQIN_OTA_MAGIC, 8) != 0) return 0;
    const uint32_t fmt = liuqin_ota_le32(block + 8);
    const uint32_t hbytes = liuqin_ota_le32(block + 12);
    const uint64_t size = liuqin_ota_le64(block + 16);
    const uint32_t crc = liuqin_ota_le32(block + 124);
    if (fmt != LIUQIN_OTA_FORMAT_VERSION || hbytes != LIUQIN_OTA_HEADER_BYTES) return 0;
    if (size < 4096ull || size > max_image_bytes) return 0;
    if (liuqin_ota_crc32(block, 124) != crc) return 0;
    /* version 字符串必须安全结尾且仅含可见 ASCII 字符 */
    if (block[56 + 31] != 0) return 0;
    for (size_t i = 0; i < 31 && block[56 + i] != 0; ++i) {
        const uint8_t c = block[56 + i];
        if (c < 0x20u || c > 0x7eu) return 0;
    }
    if (out) {
        memset(out, 0, sizeof(*out));
        memcpy(out->magic, block, 8);
        out->format_version = fmt;
        out->header_bytes = hbytes;
        out->image_size = size;
        memcpy(out->sha256, block + 24, 32);
        memcpy(out->version, block + 56, 32);
        out->header_crc32 = crc;
    }
    return 1;
}

#endif
