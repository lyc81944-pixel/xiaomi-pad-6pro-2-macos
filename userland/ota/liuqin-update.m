/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* 小米平板 6 Pro (liuqin) macOS 开机状态免电脑一键更新工具 (liuqin-update)
 *
 * 工作流程：
 *   1. 在 macOS 开机状态下联网查询 GitHub 最新 Release（自动继承系统代理如 Clash/HTTP/SOCKS5/PAC
 *      以及终端代理环境变量，也可通过 --proxy 手动指定或直接传入本地 installer.img）；
 *   2. 流式下载 installer.img 并校验大小、SHA-256 与 ANDROID! 镜像头；
 *   3. 通过内核 root-only sysctl (kern.unixnu_ota_stage) 写入 macos 分区末尾 256 MiB 独立 OTA 暂存区
 *      （先清零头部，再按 256 KiB 分块写入数据，最后落盘带 CRC32 的 LIUQINUP 头部）；
 *   4. 通过 IOKit (LiuqinStatus) 设置 request-next = "update"，重启后由内置安装器离线校验并完成更新。
 */
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <CommonCrypto/CommonDigest.h>

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/wait.h>
#include <unistd.h>

#include "../../package/LiuqinOtaStage.h"

extern char **environ;

static NSString *const kRepoSlug = @"lyc81944-pixel/xiaomi-pad-6pro-2-macos";
static NSString *const kReleaseApiURL = @"https://api.github.com/repos/lyc81944-pixel/xiaomi-pad-6pro-2-macos/releases/latest";
static NSString *const kLatestDownloadBase = @"https://github.com/lyc81944-pixel/xiaomi-pad-6pro-2-macos/releases/latest/download/";
static NSString *const kVersionFilePath = @"/Library/Application Support/xiaomi-pad-6pro-2-macos/VERSION";
static const char *kSysctlOtaStatus = "kern.unixnu_ota_status";
static const char *kSysctlOtaStage = "kern.unixnu_ota_stage";

static volatile sig_atomic_t gInterrupted = 0;

static void handle_sigint(int sig) {
    (void)sig;
    gInterrupted = 1;
}

static void print_usage(void) {
    fprintf(stderr,
            "用法：sudo liuqin-update [选项] [本地 installer.img 路径]\n"
            "\n"
            "在 macOS 开机状态下直接下载并暂存新版更新包（自动继承当前系统代理，免电脑更新）。\n"
            "\n"
            "常用示例：\n"
            "  sudo liuqin-update                              # 自动检查 GitHub 最新版本并下载更新\n"
            "  sudo liuqin-update ~/Downloads/installer.img    # 直接使用本地已下载的 installer.img 更新\n"
            "  sudo liuqin-update --proxy http://127.0.0.1:7890 # 指定 HTTP 或 SOCKS5 代理下载\n"
            "  liuqin-update --check                           # 仅检查当前版本、暂存区与最新版本（无需 sudo）\n"
            "\n"
            "全部选项：\n"
            "  --check               仅检查本机版本、OTA 暂存区状态与最新 Release，不写入\n"
            "  --clear               清空 OTA 暂存区并取消下次重启进入更新模式\n"
            "  --proxy <URL>         指定代理，例如 http://127.0.0.1:7890 或 socks5://127.0.0.1:7890\n"
            "  --version <VER>       搭配本地镜像使用时标注版本号（可选，仅用于显示）\n"
            "  --no-reboot           仅写入暂存区并设置下次重启更新，不自动立即重启\n"
            "  --force               即使本机已是最新或更高版本也强制重新下载并暂存\n"
            "  -h, --help            显示此帮助信息\n");
}

static NSString *read_installed_version(void) {
    NSError *err = nil;
    NSString *raw = [NSString stringWithContentsOfFile:kVersionFilePath encoding:NSUTF8StringEncoding error:&err];
    if (!raw) return nil;
    NSString *trimmed = [raw stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    return trimmed.length > 0 ? trimmed : nil;
}

static NSString *read_ota_status_string(void) {
    char buf[512];
    size_t len = sizeof(buf) - 1;
    if (sysctlbyname(kSysctlOtaStatus, buf, &len, NULL, 0) != 0) {
        return nil;
    }
    if (len >= sizeof(buf)) len = sizeof(buf) - 1;
    buf[len] = '\0';
    return [[NSString stringWithUTF8String:buf] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
}

static int compare_versions(NSString *a, NSString *b) {
    NSArray<NSString *> *pa = [a componentsSeparatedByString:@"."];
    NSArray<NSString *> *pb = [b componentsSeparatedByString:@"."];
    NSUInteger maxCount = pa.count > pb.count ? pa.count : pb.count;
    for (NSUInteger i = 0; i < maxCount; ++i) {
        NSInteger va = i < pa.count ? pa[i].integerValue : 0;
        NSInteger vb = i < pb.count ? pb[i].integerValue : 0;
        if (va != vb) return va > vb ? 1 : -1;
    }
    return 0;
}

static NSDictionary *parse_proxy_dictionary(NSString *rawProxy) {
    if (!rawProxy || rawProxy.length == 0) return nil;
    NSString *trimmed = [rawProxy stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (trimmed.length == 0) return nil;
    NSString *withScheme = [trimmed containsString:@"://"] ? trimmed : [@"http://" stringByAppendingString:trimmed];
    NSURL *url = [NSURL URLWithString:withScheme];
    if (!url || !url.host || url.host.length == 0 || !url.port) {
        return nil;
    }
    NSString *scheme = url.scheme.lowercaseString;
    if ([scheme isEqualToString:@"socks5"] || [scheme isEqualToString:@"socks5h"] || [scheme isEqualToString:@"socks"]) {
        return @{
            @"SOCKSEnable": @1,
            @"SOCKSProxy": url.host,
            @"SOCKSPort": url.port,
        };
    }
    return @{
        @"HTTPEnable": @1,
        @"HTTPProxy": url.host,
        @"HTTPPort": url.port,
        @"HTTPSEnable": @1,
        @"HTTPSProxy": url.host,
        @"HTTPSPort": url.port,
    };
}

static NSString *detect_env_proxy(void) {
    const char *keys[] = { "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy" };
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); ++i) {
        const char *val = getenv(keys[i]);
        if (val && val[0] != '\0') {
            return [NSString stringWithUTF8String:val];
        }
    }
    return nil;
}

static NSURLSessionConfiguration *make_session_config(NSString *explicitProxy, NSString **usedProxyDesc) {
    NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration defaultSessionConfiguration];
    cfg.requestCachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
    cfg.URLCache = nil;
    cfg.timeoutIntervalForRequest = 30.0;
    cfg.timeoutIntervalForResource = 1800.0;

    NSString *proxyStr = explicitProxy.length > 0 ? explicitProxy : detect_env_proxy();
    if (proxyStr.length > 0) {
        NSDictionary *proxyDict = parse_proxy_dictionary(proxyStr);
        if (proxyDict) {
            cfg.connectionProxyDictionary = proxyDict;
            if (usedProxyDesc) *usedProxyDesc = proxyStr;
        } else if (explicitProxy.length > 0) {
            fprintf(stderr, "错误：代理格式无效（%s），请使用例如 http://127.0.0.1:7890 或 socks5://127.0.0.1:7890\n",
                    explicitProxy.UTF8String);
            return nil;
        }
    } else if (usedProxyDesc) {
        *usedProxyDesc = @"macOS 系统网络代理（自动继承）";
    }
    return cfg;
}

static NSData *http_get_data(NSURLSession *session, NSString *urlStr, NSString *accept, NSInteger *statusOut, NSError **errorOut) {
    NSURL *url = [NSURL URLWithString:urlStr];
    if (!url) return nil;
    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url];
    [req setValue:@"liuqin-update/1.0" forHTTPHeaderField:@"User-Agent"];
    if (accept.length > 0) {
        [req setValue:accept forHTTPHeaderField:@"Accept"];
    }
    __block NSData *resultData = nil;
    __block NSInteger httpStatus = 0;
    __block NSError *resultErr = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSURLSessionDataTask *task = [session dataTaskWithRequest:req completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
        if ([resp isKindOfClass:[NSHTTPURLResponse class]]) {
            httpStatus = ((NSHTTPURLResponse *)resp).statusCode;
        }
        resultData = data;
        resultErr = err;
        dispatch_semaphore_signal(sem);
    }];
    [task resume];
    dispatch_semaphore_wait(sem, DISPATCH_TIME_FOREVER);
    if (statusOut) *statusOut = httpStatus;
    if (errorOut) *errorOut = resultErr;
    return resultData;
}

@interface LiuqinDownloadDelegate : NSObject <NSURLSessionDownloadDelegate>
@property (nonatomic, strong) NSString *destinationPath;
@property (nonatomic, strong) dispatch_semaphore_t doneSem;
@property (nonatomic, strong) NSError *error;
@property (nonatomic, assign) NSInteger httpStatus;
@property (nonatomic, assign) int64_t expectedBytes;
@property (nonatomic, assign) double startTime;
@property (nonatomic, assign) double lastPrintTime;
@property (nonatomic, assign) BOOL succeeded;
@end

@implementation LiuqinDownloadDelegate

- (instancetype)initWithDestination:(NSString *)dest expectedBytes:(int64_t)expected {
    self = [super init];
    if (self) {
        _destinationPath = dest;
        _expectedBytes = expected;
        _doneSem = dispatch_semaphore_create(0);
        _startTime = CFAbsoluteTimeGetCurrent();
        _lastPrintTime = 0.0;
    }
    return self;
}

- (void)URLSession:(NSURLSession *)session
      downloadTask:(NSURLSessionDownloadTask *)downloadTask
      didWriteData:(int64_t)bytesWritten
 totalBytesWritten:(int64_t)totalBytesWritten
totalBytesExpectedToWrite:(int64_t)totalBytesExpectedToWrite {
    (void)session;
    (void)bytesWritten;
    if (gInterrupted) {
        [downloadTask cancel];
        return;
    }
    double now = CFAbsoluteTimeGetCurrent();
    int64_t total = totalBytesExpectedToWrite > 0 ? totalBytesExpectedToWrite : self.expectedBytes;
    if (now - self.lastPrintTime < 0.25 && (total <= 0 || totalBytesWritten < total)) {
        return;
    }
    self.lastPrintTime = now;
    double elapsed = now - self.startTime;
    double speedMB = elapsed > 0.1 ? ((double)totalBytesWritten / (1024.0 * 1024.0)) / elapsed : 0.0;
    if (total > 0) {
        double pct = (100.0 * (double)totalBytesWritten) / (double)total;
        if (pct > 100.0) pct = 100.0;
        fprintf(stderr, "\r下载进度：%.1f / %.1f MB (%.1f%%) · %.2f MB/s   ",
                (double)totalBytesWritten / (1024.0 * 1024.0),
                (double)total / (1024.0 * 1024.0),
                pct,
                speedMB);
    } else {
        fprintf(stderr, "\r已下载：%.1f MB · %.2f MB/s   ",
                (double)totalBytesWritten / (1024.0 * 1024.0),
                speedMB);
    }
    fflush(stderr);
}

- (void)URLSession:(NSURLSession *)session
      downloadTask:(NSURLSessionDownloadTask *)downloadTask
didFinishDownloadingToURL:(NSURL *)location {
    (void)session;
    if ([downloadTask.response isKindOfClass:[NSHTTPURLResponse class]]) {
        self.httpStatus = ((NSHTTPURLResponse *)downloadTask.response).statusCode;
    }
    if (self.httpStatus >= 200 && self.httpStatus < 300) {
        NSFileManager *fm = [NSFileManager defaultManager];
        [fm removeItemAtPath:self.destinationPath error:nil];
        NSError *moveErr = nil;
        if ([fm moveItemAtURL:location toURL:[NSURL fileURLWithPath:self.destinationPath] error:&moveErr]) {
            self.succeeded = YES;
        } else {
            self.error = moveErr;
        }
    }
}

- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)error {
    (void)session;
    if ([task.response isKindOfClass:[NSHTTPURLResponse class]]) {
        self.httpStatus = ((NSHTTPURLResponse *)task.response).statusCode;
    }
    if (error) {
        self.error = error;
        self.succeeded = NO;
    }
    dispatch_semaphore_signal(self.doneSem);
}

@end

static BOOL download_file(NSURLSessionConfiguration *cfg, NSString *urlStr, NSString *destPath, int64_t expectedBytes) {
    LiuqinDownloadDelegate *delegate = [[LiuqinDownloadDelegate alloc] initWithDestination:destPath expectedBytes:expectedBytes];
    NSURLSession *dlSession = [NSURLSession sessionWithConfiguration:cfg delegate:delegate delegateQueue:nil];
    NSURL *url = [NSURL URLWithString:urlStr];
    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url];
    [req setValue:@"liuqin-update/1.0" forHTTPHeaderField:@"User-Agent"];
    [req setValue:@"application/octet-stream" forHTTPHeaderField:@"Accept"];

    NSURLSessionDownloadTask *task = [dlSession downloadTaskWithRequest:req];
    [task resume];
    dispatch_semaphore_wait(delegate.doneSem, DISPATCH_TIME_FOREVER);
    [dlSession invalidateAndCancel];
    fprintf(stderr, "\n");

    if (!delegate.succeeded) {
        if (gInterrupted) {
            fprintf(stderr, "已取消下载。\n");
        } else if (delegate.error) {
            fprintf(stderr, "下载失败：%s\n", delegate.error.localizedDescription.UTF8String);
        } else {
            fprintf(stderr, "下载失败：HTTP %ld\n", (long)delegate.httpStatus);
        }
        return NO;
    }
    return YES;
}

static BOOL fetch_latest_release(NSURLSession *session,
                                 NSString **versionOut,
                                 uint64_t *sizeOut,
                                 NSString **sha256Out,
                                 NSString **changesOut,
                                 NSString **imageUrlOut) {
    NSString *jsonUrl = nil;
    NSString *imgUrl = nil;

    /* 1. 优先查询 GitHub Releases API（可定位精确 asset 地址） */
    NSInteger apiStatus = 0;
    NSError *apiErr = nil;
    NSData *apiData = http_get_data(session, kReleaseApiURL, @"application/vnd.github+json", &apiStatus, &apiErr);
    if (apiData && apiStatus == 200) {
        NSDictionary *releaseObj = [NSJSONSerialization JSONObjectWithData:apiData options:0 error:nil];
        if ([releaseObj isKindOfClass:[NSDictionary class]]) {
            NSArray *assets = releaseObj[@"assets"];
            if ([assets isKindOfClass:[NSArray class]]) {
                for (id item in assets) {
                    if (![item isKindOfClass:[NSDictionary class]]) continue;
                    NSString *name = item[@"name"];
                    NSString *dl = item[@"browser_download_url"];
                    if (![name isKindOfClass:[NSString class]] || ![dl isKindOfClass:[NSString class]]) continue;
                    if ([name isEqualToString:@"installer.json"]) jsonUrl = dl;
                    else if ([name isEqualToString:@"installer.img"]) imgUrl = dl;
                }
            }
        }
    }

    if (!jsonUrl) jsonUrl = [kLatestDownloadBase stringByAppendingString:@"installer.json"];
    if (!imgUrl) imgUrl = [kLatestDownloadBase stringByAppendingString:@"installer.img"];

    /* 2. 读取权威 installer.json（含 version / size / sha256 / changes） */
    NSInteger jsonStatus = 0;
    NSError *jsonErr = nil;
    NSData *jsonData = http_get_data(session, jsonUrl, @"application/octet-stream", &jsonStatus, &jsonErr);
    if (!jsonData || jsonStatus != 200) {
        fprintf(stderr, "无法获取最新版本信息（HTTP %ld%s%s）。\n",
                (long)jsonStatus,
                jsonErr ? "，原因：" : "",
                jsonErr ? jsonErr.localizedDescription.UTF8String : "");
        fprintf(stderr, "提示：请确认当前代理或网络可访问 GitHub，或加参数 --proxy http://127.0.0.1:端口 重试。\n");
        return NO;
    }

    NSDictionary *info = [NSJSONSerialization JSONObjectWithData:jsonData options:0 error:nil];
    if (![info isKindOfClass:[NSDictionary class]]) {
        fprintf(stderr, "错误：installer.json 格式无效。\n");
        return NO;
    }
    NSString *ver = [info[@"version"] isKindOfClass:[NSString class]] ? info[@"version"] : nil;
    NSNumber *sz = [info[@"size"] isKindOfClass:[NSNumber class]] ? info[@"size"] : nil;
    NSString *sha = [info[@"sha256"] isKindOfClass:[NSString class]] ? info[@"sha256"] : nil;
    NSString *changes = [info[@"changes"] isKindOfClass:[NSString class]] ? info[@"changes"] : @"";
    if (!ver || !sz || !sha || sha.length != 64) {
        fprintf(stderr, "错误：installer.json 缺少必要字段（version / size / sha256）。\n");
        return NO;
    }
    *versionOut = ver;
    *sizeOut = sz.unsignedLongLongValue;
    *sha256Out = sha.lowercaseString;
    *changesOut = changes;
    *imageUrlOut = imgUrl;
    return YES;
}

static BOOL hash_and_validate_image(NSString *path, uint64_t *sizeOut, uint8_t digestOut[32], NSString **hexOut) {
    struct stat st;
    if (stat(path.fileSystemRepresentation, &st) != 0) {
        fprintf(stderr, "错误：无法读取文件 %s（%s）\n", path.UTF8String, strerror(errno));
        return NO;
    }
    if (!S_ISREG(st.st_mode)) {
        fprintf(stderr, "错误：%s 不是普通文件。\n", path.UTF8String);
        return NO;
    }
    uint64_t fileSize = (uint64_t)st.st_size;
    if (fileSize < LIUQIN_OTA_BLOCK_BYTES || fileSize > LIUQIN_OTA_MAX_IMAGE_BYTES) {
        fprintf(stderr, "错误：镜像大小不合法（%llu 字节，允许范围 %u ~ %llu 字节）。\n",
                (unsigned long long)fileSize,
                LIUQIN_OTA_BLOCK_BYTES,
                (unsigned long long)LIUQIN_OTA_MAX_IMAGE_BYTES);
        return NO;
    }

    int fd = open(path.fileSystemRepresentation, O_RDONLY);
    if (fd < 0) {
        fprintf(stderr, "错误：打开文件失败：%s\n", strerror(errno));
        return NO;
    }

    uint8_t *buf = malloc(1024 * 1024);
    if (!buf) {
        close(fd);
        fprintf(stderr, "错误：内存分配失败。\n");
        return NO;
    }

    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    uint64_t totalRead = 0;
    BOOL magicChecked = NO;
    BOOL ok = YES;

    while (totalRead < fileSize) {
        ssize_t n = read(fd, buf, 1024 * 1024);
        if (n < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "错误：读取镜像失败：%s\n", strerror(errno));
            ok = NO;
            break;
        }
        if (n == 0) {
            fprintf(stderr, "错误：文件意外提前结束。\n");
            ok = NO;
            break;
        }
        if (!magicChecked) {
            if (n < 8 || memcmp(buf, "ANDROID!", 8) != 0) {
                fprintf(stderr, "错误：该文件不是有效的 Android boot / installer.img 镜像（缺少 ANDROID! 文件头）。\n");
                ok = NO;
                break;
            }
            magicChecked = YES;
        }
        CC_SHA256_Update(&ctx, buf, (CC_LONG)n);
        totalRead += (uint64_t)n;
    }

    free(buf);
    close(fd);
    if (!ok) return NO;

    CC_SHA256_Final(digestOut, &ctx);
    *sizeOut = fileSize;
    if (hexOut) {
        NSMutableString *hex = [NSMutableString stringWithCapacity:64];
        for (int i = 0; i < 32; ++i) {
            [hex appendFormat:@"%02x", digestOut[i]];
        }
        *hexOut = hex;
    }
    return YES;
}

static BOOL sysctl_ota_clear(void) {
    struct liuqin_ota_req req;
    memset(&req, 0, sizeof(req));
    req.op = LIUQIN_OTA_OP_CLEAR;
    if (sysctlbyname(kSysctlOtaStage, NULL, NULL, &req, sizeof(req)) != 0) {
        fprintf(stderr, "错误：清零 OTA 暂存区失败（errno=%d: %s）。\n", errno, strerror(errno));
        if (errno == ENOENT) {
            fprintf(stderr, "提示：当前运行的内核尚不支持开机离线 OTA 暂存接口（请先升级至支持版本）。\n");
        } else if (errno == EPERM || errno == EACCES) {
            fprintf(stderr, "提示：请使用 sudo 运行 liuqin-update。\n");
        }
        return NO;
    }
    return YES;
}

static BOOL stage_image_to_ufs(NSString *path, uint64_t fileSize, const uint8_t digest[32], NSString *version) {
    if (!sysctl_ota_clear()) return NO;

    int fd = open(path.fileSystemRepresentation, O_RDONLY);
    if (fd < 0) {
        fprintf(stderr, "错误：打开镜像失败：%s\n", strerror(errno));
        return NO;
    }

    const size_t maxPayload = (size_t)LIUQIN_OTA_MAX_CHUNK_BLOCKS * LIUQIN_OTA_BLOCK_BYTES;
    uint8_t *frame = malloc(sizeof(struct liuqin_ota_req) + maxPayload);
    if (!frame) {
        close(fd);
        fprintf(stderr, "错误：内存分配失败。\n");
        return NO;
    }

    uint64_t writtenBytes = 0;
    uint32_t nextRelBlock = 1;
    BOOL ok = YES;

    while (writtenBytes < fileSize) {
        if (gInterrupted) {
            fprintf(stderr, "\n已中断写入，正在清理未完成的暂存头…\n");
            sysctl_ota_clear();
            ok = NO;
            break;
        }
        uint64_t remain = fileSize - writtenBytes;
        size_t toRead = remain > maxPayload ? maxPayload : (size_t)remain;
        size_t got = 0;
        uint8_t *payloadPtr = frame + sizeof(struct liuqin_ota_req);
        while (got < toRead) {
            ssize_t n = read(fd, payloadPtr + got, toRead - got);
            if (n < 0) {
                if (errno == EINTR) continue;
                fprintf(stderr, "\n错误：读取镜像失败：%s\n", strerror(errno));
                ok = NO;
                break;
            }
            if (n == 0) {
                fprintf(stderr, "\n错误：读取镜像提前结束。\n");
                ok = NO;
                break;
            }
            got += (size_t)n;
        }
        if (!ok) break;

        size_t pad = (LIUQIN_OTA_BLOCK_BYTES - (got % LIUQIN_OTA_BLOCK_BYTES)) % LIUQIN_OTA_BLOCK_BYTES;
        if (pad > 0) {
            memset(payloadPtr + got, 0, pad);
        }
        uint32_t blockCount = (uint32_t)((got + pad) / LIUQIN_OTA_BLOCK_BYTES);

        struct liuqin_ota_req req;
        memset(&req, 0, sizeof(req));
        req.op = LIUQIN_OTA_OP_WRITE;
        req.rel_block = nextRelBlock;
        req.block_count = blockCount;
        memcpy(frame, &req, sizeof(req));

        size_t frameLen = sizeof(struct liuqin_ota_req) + (size_t)blockCount * LIUQIN_OTA_BLOCK_BYTES;
        if (sysctlbyname(kSysctlOtaStage, NULL, NULL, frame, frameLen) != 0) {
            fprintf(stderr, "\n错误：写入 OTA 暂存区失败（block=%u, count=%u, errno=%d: %s）。\n",
                    nextRelBlock, blockCount, errno, strerror(errno));
            sysctl_ota_clear();
            ok = NO;
            break;
        }

        writtenBytes += got;
        nextRelBlock += blockCount;
        double pct = (100.0 * (double)writtenBytes) / (double)fileSize;
        fprintf(stderr, "\r正在写入本机 OTA 暂存区：%.1f / %.1f MB (%.1f%%)   ",
                (double)writtenBytes / (1024.0 * 1024.0),
                (double)fileSize / (1024.0 * 1024.0),
                pct);
        fflush(stderr);
    }

    close(fd);
    if (!ok) {
        free(frame);
        return NO;
    }
    fprintf(stderr, "\n正在落盘 OTA 校验头（CRC32 + SHA-256）…\n");

    struct liuqin_ota_req commitReq;
    memset(&commitReq, 0, sizeof(commitReq));
    commitReq.op = LIUQIN_OTA_OP_COMMIT;
    commitReq.rel_block = 0;
    commitReq.block_count = 1;
    memcpy(frame, &commitReq, sizeof(commitReq));
    liuqin_ota_build_header_block(frame + sizeof(commitReq),
                                  fileSize,
                                  digest,
                                  version.length > 0 ? version.UTF8String : "local");

    if (sysctlbyname(kSysctlOtaStage, NULL, NULL, frame, sizeof(commitReq) + LIUQIN_OTA_BLOCK_BYTES) != 0) {
        fprintf(stderr, "错误：提交 OTA 头部失败（errno=%d: %s）。\n", errno, strerror(errno));
        sysctl_ota_clear();
        free(frame);
        return NO;
    }
    free(frame);
    return YES;
}

static BOOL set_next_boot_target(NSString *target) {
    io_service_t service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("LiuqinStatus"));
    if (service == IO_OBJECT_NULL) {
        fprintf(stderr, "错误：未找到 LiuqinStatus 内核服务，无法设置下次启动目标。\n");
        return NO;
    }
    NSDictionary *props = @{ @"request-next": target };
    kern_return_t kr = IORegistryEntrySetCFProperties(service, (__bridge CFDictionaryRef)props);
    IOObjectRelease(service);
    if (kr != KERN_SUCCESS) {
        fprintf(stderr, "错误：设置 LiuqinStatus request-next=%s 失败（0x%x）。\n", target.UTF8String, kr);
        return NO;
    }
    return YES;
}

static int trigger_reboot(void) {
    char *const argv[] = { (char *)"/sbin/reboot", NULL };
    pid_t pid = 0;
    int rc = posix_spawn(&pid, "/sbin/reboot", NULL, NULL, argv, environ);
    if (rc != 0) {
        fprintf(stderr, "自动重启失败（%s），请手动点击左上角苹果菜单 -> 重新启动。\n", strerror(rc));
        return 1;
    }
    int status = 0;
    waitpid(pid, &status, 0);
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        signal(SIGINT, handle_sigint);

        BOOL checkOnly = NO;
        BOOL clearOnly = NO;
        BOOL noReboot = NO;
        BOOL force = NO;
        NSString *explicitProxy = nil;
        NSString *localPath = nil;
        NSString *localVersion = nil;

        for (int i = 1; i < argc; ++i) {
            NSString *arg = [NSString stringWithUTF8String:argv[i]];
            if ([arg isEqualToString:@"-h"] || [arg isEqualToString:@"--help"]) {
                print_usage();
                return 0;
            } else if ([arg isEqualToString:@"--check"]) {
                checkOnly = YES;
            } else if ([arg isEqualToString:@"--clear"]) {
                clearOnly = YES;
            } else if ([arg isEqualToString:@"--no-reboot"]) {
                noReboot = YES;
            } else if ([arg isEqualToString:@"--force"]) {
                force = YES;
            } else if ([arg isEqualToString:@"--proxy"]) {
                if (i + 1 >= argc) {
                    fprintf(stderr, "错误：--proxy 缺少代理地址参数。\n");
                    return 2;
                }
                explicitProxy = [NSString stringWithUTF8String:argv[++i]];
            } else if ([arg isEqualToString:@"--version"]) {
                if (i + 1 >= argc) {
                    fprintf(stderr, "错误：--version 缺少版本号参数。\n");
                    return 2;
                }
                localVersion = [NSString stringWithUTF8String:argv[++i]];
            } else if ([arg hasPrefix:@"-"]) {
                fprintf(stderr, "错误：未知参数 %s（使用 --help 查看用法）。\n", arg.UTF8String);
                return 2;
            } else if (!localPath) {
                localPath = arg.stringByExpandingTildeInPath;
            } else {
                fprintf(stderr, "错误：多余的位置参数 %s。\n", arg.UTF8String);
                return 2;
            }
        }

        if (clearOnly) {
            if (geteuid() != 0) {
                fprintf(stderr, "请使用 sudo liuqin-update --clear 运行。\n");
                return 1;
            }
            if (!sysctl_ota_clear()) return 1;
            (void)set_next_boot_target(@"none");
            printf("已清空本机 OTA 暂存区，并取消下次重启更新标记。\n");
            return 0;
        }

        NSString *installedVer = read_installed_version();
        NSString *otaStatus = read_ota_status_string();

        if (checkOnly) {
            printf("当前系统版本：%s\n", installedVer ? installedVer.UTF8String : "未知（自定义构建）");
            printf("OTA 暂存区状态：%s\n", otaStatus ? otaStatus.UTF8String : "当前内核不支持（未注册 kern.unixnu_ota_status）");
            NSString *proxyDesc = nil;
            NSURLSessionConfiguration *cfg = make_session_config(explicitProxy, &proxyDesc);
            if (!cfg) return 1;
            printf("网络通道：%s\n", proxyDesc.UTF8String);
            printf("正在查询 %s 最新 Release…\n", kRepoSlug.UTF8String);
            NSURLSession *session = [NSURLSession sessionWithConfiguration:cfg];
            NSString *ver = nil, *sha = nil, *changes = nil, *imgUrl = nil;
            uint64_t size = 0;
            BOOL ok = fetch_latest_release(session, &ver, &size, &sha, &changes, &imgUrl);
            [session invalidateAndCancel];
            if (!ok) return 1;
            printf("最新可用版本：%s（%.1f MB）\n", ver.UTF8String, (double)size / (1024.0 * 1024.0));
            if (changes.length > 0) {
                printf("更新说明：%s\n", changes.UTF8String);
            }
            if (installedVer && compare_versions(ver, installedVer) <= 0) {
                printf("状态：当前已是最新版本（如需重刷可加 --force）。\n");
            } else {
                printf("状态：可更新！运行 sudo liuqin-update 即可一键下载暂存并重启更新。\n");
            }
            return 0;
        }

        if (geteuid() != 0) {
            fprintf(stderr, "写入 OTA 暂存区需要管理员权限，请运行：\n  sudo liuqin-update%s\n",
                    localPath ? [[NSString stringWithFormat:@" \"%@\"", localPath] UTF8String] : "");
            return 1;
        }

        if (!otaStatus) {
            fprintf(stderr, "错误：当前运行的内核未提供 kern.unixnu_ota_status，暂不支持开机状态离线 OTA。\n");
            return 1;
        }
        if (![otaStatus containsString:@"ready=1"]) {
            fprintf(stderr, "错误：OTA 暂存区未就绪（%s）。\n", otaStatus.UTF8String);
            return 1;
        }

        NSString *imageToStage = nil;
        NSString *tempDownloadPath = nil;
        NSString *targetVersion = localVersion;
        NSString *expectedSha256 = nil;
        uint64_t expectedSize = 0;

        if (localPath) {
            imageToStage = localPath;
            if (!targetVersion || targetVersion.length == 0) {
                targetVersion = @"local";
            }
            printf("使用本地镜像：%s（标注版本：%s）\n", imageToStage.UTF8String, targetVersion.UTF8String);
        } else {
            NSString *proxyDesc = nil;
            NSURLSessionConfiguration *cfg = make_session_config(explicitProxy, &proxyDesc);
            if (!cfg) return 1;
            printf("当前系统版本：%s\n", installedVer ? installedVer.UTF8String : "未知");
            printf("网络通道：%s\n", proxyDesc.UTF8String);
            printf("正在检查 %s 最新版本…\n", kRepoSlug.UTF8String);

            NSURLSession *session = [NSURLSession sessionWithConfiguration:cfg];
            NSString *ver = nil, *sha = nil, *changes = nil, *imgUrl = nil;
            uint64_t size = 0;
            BOOL ok = fetch_latest_release(session, &ver, &size, &sha, &changes, &imgUrl);
            [session invalidateAndCancel];
            if (!ok) return 1;

            printf("发现最新版本：%s（%.1f MB）\n", ver.UTF8String, (double)size / (1024.0 * 1024.0));
            if (changes.length > 0) {
                printf("更新内容：%s\n", changes.UTF8String);
            }
            if (!force && installedVer && compare_versions(ver, installedVer) <= 0) {
                printf("当前系统已经是最新版本（%s），无需更新。若要强制重刷请加 --force。\n", installedVer.UTF8String);
                return 0;
            }
            if (size < LIUQIN_OTA_BLOCK_BYTES || size > LIUQIN_OTA_MAX_IMAGE_BYTES) {
                fprintf(stderr, "错误：远端 installer.img 体积（%llu 字节）超出 256 MiB 暂存区上限。\n",
                        (unsigned long long)size);
                return 1;
            }

            tempDownloadPath = [NSTemporaryDirectory() stringByAppendingPathComponent:
                                [NSString stringWithFormat:@"liuqin-installer-%d.img", getpid()]];
            printf("开始下载 installer.img …\n");
            if (!download_file(cfg, imgUrl, tempDownloadPath, (int64_t)size)) {
                [[NSFileManager defaultManager] removeItemAtPath:tempDownloadPath error:nil];
                return 1;
            }
            imageToStage = tempDownloadPath;
            targetVersion = ver;
            expectedSha256 = sha;
            expectedSize = size;
        }

        printf("正在校验镜像格式与 SHA-256…\n");
        uint64_t actualSize = 0;
        uint8_t digest[32];
        NSString *actualHex = nil;
        if (!hash_and_validate_image(imageToStage, &actualSize, digest, &actualHex)) {
            if (tempDownloadPath) [[NSFileManager defaultManager] removeItemAtPath:tempDownloadPath error:nil];
            return 1;
        }
        if (expectedSize > 0 && actualSize != expectedSize) {
            fprintf(stderr, "错误：下载文件大小不匹配（期望 %llu，实际 %llu），已放弃写入。\n",
                    (unsigned long long)expectedSize, (unsigned long long)actualSize);
            if (tempDownloadPath) [[NSFileManager defaultManager] removeItemAtPath:tempDownloadPath error:nil];
            return 1;
        }
        if (expectedSha256 && ![actualHex isEqualToString:expectedSha256]) {
            fprintf(stderr, "错误：SHA-256 校验失败（期望 %s，实际 %s），已放弃写入。\n",
                    expectedSha256.UTF8String, actualHex.UTF8String);
            if (tempDownloadPath) [[NSFileManager defaultManager] removeItemAtPath:tempDownloadPath error:nil];
            return 1;
        }
        printf("校验通过：%.1f MB，SHA-256 %s…\n",
               (double)actualSize / (1024.0 * 1024.0),
               [actualHex substringToIndex:16].UTF8String);

        BOOL stagedOk = stage_image_to_ufs(imageToStage, actualSize, digest, targetVersion);
        if (tempDownloadPath) {
            [[NSFileManager defaultManager] removeItemAtPath:tempDownloadPath error:nil];
        }
        if (!stagedOk) return 1;

        NSString *afterStatus = read_ota_status_string();
        if (!afterStatus || ![afterStatus containsString:@"staged=1"]) {
            fprintf(stderr, "错误：暂存区回读校验异常（%s）。\n",
                    afterStatus ? afterStatus.UTF8String : "无响应");
            return 1;
        }
        printf("OTA 暂存区已就绪：%s\n", afterStatus.UTF8String);

        if (!set_next_boot_target(@"update")) {
            fprintf(stderr, "提示：更新包已写入暂存区，你可以手动重启并在开机菜单选择“更新”完成安装。\n");
            return 1;
        }

        if (noReboot) {
            printf("\n已写入更新包并设好下次启动直接进入离线更新（保留全部文件、软件和设置）。\n");
            printf("随时重启平板即可自动完成更新！\n");
            return 0;
        }

        printf("\n已准备就绪！平板将在 3 秒后自动重启进入离线更新（按 Ctrl+C 可取消，稍后手动重启同样生效）…\n");
        for (int sec = 3; sec > 0; --sec) {
            if (gInterrupted) {
                printf("\n已取消自动重启。下次你手动重启平板时会自动进入离线更新（如需撤销可运行 sudo liuqin-update --clear）。\n");
                return 0;
            }
            printf("  %d...\n", sec);
            fflush(stdout);
            sleep(1);
        }
        return trigger_reboot();
    }
}
