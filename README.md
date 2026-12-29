<div align="center">

# 小米平板 6 Pro（8 GB 维护版）运行原生 macOS

小米平板 6 Pro（`liuqin`，骁龙 8+ Gen 1，**8 GB + 256 GB 华星屏**）直接运行 macOS 27，支持触屏、弹出式屏幕键盘和键盘保护套。

本仓库基于上游 [fangjiejiee/xiaomi-pad-6pro-2-macos](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos) 维护，针对 **8 GB 内存机型（HyperOS 3 实机 `/proc/iomem`）** 重写高位内存映射与保留区，并接入 GitHub Actions 云端自动构建与自定义 OTA 更新源。

不是虚拟机、远程桌面或模拟器：macOS 的内核直接运行在平板上。

![macOS](https://img.shields.io/badge/macOS-27.3_beta-lightgrey) ![设备](https://img.shields.io/badge/liuqin-8_GB_%2B_256_GB-orange) [![许可](https://img.shields.io/badge/license-BSD--2--Clause--Patent-blue)](LICENSE)

[支持状态](#支持状态) · [安装](#安装) · [关于 Mac & Android 双系统](#关于-mac--android-双系统) · [关于更新](#关于更新) · [赞助](#赞助) · [更新历史](#更新历史) · [鸣谢](#鸣谢)

</div>

## 支持状态

✅ 支持　🟡 部分支持　❌ 暂不支持

上游功能验证来自 12 GB + 256 GB 华星屏真机；本分支根据 **8 GB + 256 GB（HyperOS 3 `OS3.0.304.97.WMYCNXM`，华星屏 `m81_42_02_0b`）** 实机 `/proc/iomem` 适配高位内存与保留区（`0x800000000..0x980000000`），并保留原项目全部驱动与安装程序功能。

### 系统与性能

| 状态 | 功能 | 说明 |
| :---: | --- | --- |
| ✅ | 系统 | macOS 27.3 测试版（26C5035r），开机自动登录到桌面；只能运行 arm64 应用 |
| ✅ | 处理器与内存 | 八核全部启用；8 GB 机型经实机内存映射仿真预计可用 ~6.98 GiB（含低位内存与加密 Swap） |
| ✅ | 存储 | 装在内置存储里，文件和设置在重启后保留。安装程序会给 macOS 单独分一个区，安卓留多少自己选 |
| ✅ | 状态栏 | MiPadTools：菜单栏显示处理器、内存、网速和整机功耗，点开是详细面板；随镜像自带，登录后自动打开 |
| ✅ | 安装与开机 | 安装在平板上完成，装好以后不用电脑就能开机进 macOS。进桌面之前屏幕会黑一会儿 |
| ✅ | Mac & Android 双系统 | 开机先出现选择页，可以选 macOS、安卓或“安装与更新”，点屏幕或者按键；两边的数据互不影响。“恢复安卓”只在虚拟机里走通过。见[关于 Mac & Android 双系统](#关于-mac--android-双系统) |
| ✅ | 在平板上更新 | 平板自己从本仓库下载新版本并更新，不用电脑，文件和设置都保留。见[关于更新](#关于更新) |
| 🟡 | Apple 账户 | 每台平板用自己的随机编号；还没有登录过 |
| ❌ | Apple 的系统更新、FileVault | 请关闭系统的自动更新 |

### 显示与输入

| 状态 | 功能 | 说明 |
| :---: | --- | --- |
| ✅ | 显示与图形 | Adreno 730 硬件加速，Metal 驱动是移植自一加平板项目的 TurnipMetal；60 Hz，一档 HiDPI 缩放（1440 × 900） |
| ✅ | 亮度 | 可以调节，没有自动亮度 |
| ✅ | 触屏 | 多点触控 |
| ✅ | 屏幕键盘 | 没有接键盘时，点输入框会从底部弹出，锁屏也能用；**开机的登录页上还出不来**，所以请保留自动登录 |
| ✅ | 键盘保护套 | 按键和触控板可用；触控板最多识别三根手指，手势要设成“用三指轻扫” |
| ❌ | 旋转、夜览、手写笔、外接显示器 | |

### 网络与外设

| 状态 | 功能 | 说明 |
| :---: | --- | --- |
| ✅ | Wi-Fi | 从系统菜单连接 WPA2 网络，睡眠唤醒后自动重连；WPA3 已写好，没有试过 |
| ✅ | 蓝牙 | 能发现和连接设备；配对在重启后是否保留还没有确认 |
| ✅ | 隔空投送 | 能搜到设备、能接收照片和视频；一次收到几个时，要在“照片”里再点一下“导入所有新项目”。从平板往外发还没有确认 |
| ❌ | USB-C 外设 | 数据口现在只向电脑输出启动日志，不能接键鼠、U 盘和扩展坞 |

### 电源

| 状态 | 功能 | 说明 |
| :---: | --- | --- |
| ✅ | 电池与充电 | 显示电量和功率；普通充电，没有快充 |
| 🟡 | 睡眠与唤醒 | 合盖或按电源键睡眠，开盖或按电源键唤醒，唤醒后要输密码；睡很久以后的唤醒还在观察 |
| ✅ | 温度保护 | 过热时自动降频 |
| 🟡 | 低电量模式 | 已写好，没有试过 |

### 影音

| 状态 | 功能 | 说明 |
| :---: | --- | --- |
| 🟡 | 扬声器 | 有声音，音量在重启后保留；**没有扬声器保护，请勿长时间大音量播放** |
| 🟡 | 麦克风 | 已接上，没有确认录音 |
| 🟡 | 视频 | 只有软件解码，在线视频会占用较多处理器 |
| ❌ | 摄像头、手电筒 | |

## 安装

### 让 AI 助手引导安装或升级

把下面这段发给能在你的电脑上运行命令的 AI 编程助手（它要遵守的规则在 [docs/AGENT-INSTALL.md](docs/AGENT-INSTALL.md)）：

```text
请先完整阅读 https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/blob/main/docs/AGENT-INSTALL.md，逐项向我确认平板型号、内存和容量、屏幕面板、给安卓留多少空间，以及这次是安装、更新还是恢复安卓。确认后再帮我把 macOS 装到小米平板 6 Pro。每次启动平板之前都先问我。
```

### 准备

- 小米平板 6 Pro（`liuqin`，23046RP50C）**12 GB 内存**、华星屏，已解锁 Bootloader
- 一台装有 Google [Platform-Tools](https://developer.android.com/tools/releases/platform-tools)（`fastboot`）的电脑，Windows、macOS 或 Linux 都可以；一根 USB-C 数据线
- 能上网的 Wi‑Fi：平板从 Apple 的服务器下载约 14 GB 系统文件
- 充电器；先备份平板上的全部数据，安装会清空它
- 安装包 [`installer.img`](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/latest/download/installer.img)（约 104 MB），在本仓库的[最新 Release](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/latest) 里；校验值在同一页的 [`installer.json`](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/latest/download/installer.json)

### 步骤

1. **启动安装程序**：平板关机，按住 **音量下 + 电源** 进 fastboot，接上电脑，运行下面这一条。它只在内存里运行，不写平板。

   ```sh
   fastboot boot installer.img
   ```

   在 `fastboot` 所在的文件夹里运行；Windows PowerShell 写成 `.\fastboot`，macOS 和 Linux 写成 `./fastboot`。

2. **在平板上安装**：点“安装 macOS”，选给安卓留多少空间（默认 16 GB，剩下的全部给 macOS），连 Wi‑Fi，确认。平板自己下载、写入、核对。中途断开可以接着装。
3. **开机选系统**：重新启动后先出现选择页，点一下要进的系统，或者按一下对应的键：**音量上**进 macOS，**音量下**进安卓，**电源键**进“安装与更新”。
4. **改密码**：默认账户和密码都是 `admin`，装好以后请马上改，方法见[账户和密码](docs/INSTALL.md#账户和密码)。改完要当场重新打开自动登录，否则没有键盘保护套时，下次开机会停在登录页、打不了字。

| 平板上的安装程序 | 开机选择页 |
| :---: | :---: |
| <img src="docs/images/installer.png" alt="平板上的安装程序" width="440"> | <img src="docs/images/start-page.png" alt="开机选择页" width="440"> |

每一页怎么点、会写哪些分区、出错时怎么办，都在[安装说明](docs/INSTALL.md)。

开发者自己构建和仓库结构见[构建说明](docs/BUILD.md)。

## 关于 Mac & Android 双系统

macOS 和安卓装在同一台平板里，各用各的空间，每次开机选一个进。安卓还是平板原来的那个系统和版本，只是数据清空了。

**配置**

1. **分空间**：安装时有一页“给安卓留多少空间？”，拖动滑块或点按钮。默认给安卓 16 GB，剩下的全部给 macOS；安卓里要装很多应用就多留一些。以后要改只能重新安装。
2. **第一次进安卓**：重新启动，在选择页点 Android（或按**音量下**）。平板会进小米的 recovery，因为安卓的数据分区还没有格式化。选“清除数据”，再重新启动，在选择页再点一次 Android，然后像新平板一样设置。这一步只清安卓自己的空间，macOS 里的文件和设置都在。只有第一次需要这样做。

**切换系统**：重新启动，在选择页点要进的那个。

| 系统 | 点卡片，或者按 |
| --- | --- |
| macOS | 音量上 |
| Android | 音量下 |
| 安装与更新 | 电源键 |

**用双系统时**

- 不要接受安卓的系统更新。更新会切到另一套启动分区，开机就没有选择页了
- 两边的文件互相看不到，要用网盘或局域网传
- 更新 macOS 不影响安卓
- 不想要 macOS 了，在选择页进“安装与更新”，点“恢复安卓”：空间全部还给安卓，两边的数据都会清空

## 关于更新

更新在平板上直接做，不用电脑，需要连着 Wi‑Fi。文件、软件、设置、账户和密码都保留，安卓也不动。

**从 macOS 里更新**（0.1.3 或更新的版本）

1. 点开菜单栏的 MiPadTools。有新版本时，标题旁边的版本号会变成“↑ 新版本号”；想马上查，点它右上角的 ⋯，再点“检查更新”
2. 点“↑ 新版本号”，会打开更新说明的窗口。右下角有“重启并更新”，点它并确认，平板会直接打开更新页。已经是最新版本时没有这个按钮；面板上的“重启到 Fastboot”是用电脑刷机时用的，不是更新
3. 连上 Wi‑Fi，点“下载并更新”，约 104 MB，下载完会接着更新；如果停在“你想做什么？”这一页，点“更新 macOS”
4. 显示“更新好了”以后点“重新启动”，在选择页进 macOS

**从选择页更新**：重新启动，点“安装与更新”（或按**电源键**），再点“检查更新”，后面和上面的第 3、4 步一样。进不了 macOS 时也可以这样更新。

**连不上 GitHub**：先再试一次，或者换一个网络，比如手机热点；0.1.4 开始还可以填 HTTP 代理。都不行就在电脑上下载新的 `installer.img`，平板进 fastboot，运行 `fastboot boot installer.img`，点“更新 macOS”。

**更新中断或想退回旧版**：中断了就再打开“安装与更新”，点“继续安装”，数据还在。想退回去，从电脑启动旧版的 `installer.img`，点“更新 macOS”。

macOS 自己的“软件更新”装不上，请在系统设置里关掉自动更新。

## 赞助

适配和调试都在一台真机上一点点试出来。如果这个项目对你有帮助，欢迎赞助，完全自愿，感谢支持。

<div align="center">
<table>
<tr><th>微信赞赏</th></tr>
<tr><td align="center"><img src="docs/images/sponsor-wechat.jpg" height="300" alt="微信赞赏码"></td></tr>
</table>
</div>

## 更新历史

| 日期 | 变化 |
| --- | --- |
| 2026-12-28 | [0.1.6](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/tag/0.1.6)：没有活动时隐藏灵动岛的黑胶囊；让出 HyperOS 3 底层固件占用的内存 |
| 2026-12-28 | [0.1.5](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/tag/0.1.5)：进 macOS 后也能搜到 2.4 GHz 的 12、13 频道的 Wi‑Fi |
| 2026-12-28 | [0.1.4](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/tag/0.1.4)：开机选择页改成三张一样大的卡片，点一下或者按一下对应的键就进，没有倒计时。检查更新改走更容易连上的地址，连不上时可以重试、换网络或填 HTTP 代理 |
| 2026-12-28 | [0.1.3](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/tag/0.1.3)：在平板上更新。菜单栏的 MiPadTools 显示版本号、提示新版本，一键重启进更新页 |
| 2026-12-28 | [0.1.2](https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos/releases/tag/0.1.2)：第一次在平板上完整装好并自己开机。修好 0.1.0 的安装程序黑屏、用不了 Wi‑Fi、接着键盘保护套时触摸失灵；连上的 Wi‑Fi 不能上网会当场说明，下载时可以停下换网络 |
| 2026-12-28 | 第一个安装包 0.1.0。它在平板上是黑屏，请用 0.1.2 |
| 2026-12-27 | 新的安装方式：电脑只运行一条 `fastboot boot installer.img`，其余在平板上点；可以选给安卓留多少空间；开机选 macOS 或安卓；在平板上更新 |
| 2026-12-27 | 隔空投送可以接收照片和视频；修好屏幕键盘和网页小图标缺块的问题 |
| 2026-12-27 | 状态栏软件改名 MiPadTools，有了自己的图标，随镜像自带并在登录后打开 |
| 2026-12-27 | 可用内存从 9.62 GiB 增加到 10.98 GiB；蓝牙可用；显卡驱动预先编译常用着色器，桌面不再长时间停顿 |
| 2026-12-27 | 换用一加平板项目的 TurnipMetal 显卡驱动；屏幕键盘改成 MacBook 布局；每台平板有自己的编号 |
| 2026-12-26 | 过热自动降频；弹出式屏幕键盘，锁屏可用；新的 Wi-Fi 协议栈；状态栏软件；睡眠后重新锁屏 |
| 2026-12-26 | Wi-Fi 联网，Safari 和“照片”能打开；亮度可调；电源键睡眠和唤醒；键盘保护套的按键和触控板可用 |
| 2026-12-25 | 显卡启动，第一次看到桌面；改为横屏，触屏可用 |
| 2026-12-25 | 第一次在平板上启动内核，第一次把 macOS 写入内置存储 |

逐次启动的记录见 [reports/ram-starts.md](reports/ram-starts.md)，和一加平板项目的功能对照见 [reports/onepluspad-gap.md](reports/onepluspad-gap.md)。

## 鸣谢

这个项目是站在很多人的工作上做出来的。下面是实际用到或参考过的项目，感谢它们的作者和贡献者。

**移植的基础**

| 项目 | 用在哪里 |
| --- | --- |
| [UniXNU/UniXNU](https://github.com/UniXNU/UniXNU) | 让 macOS 在这类平板上启动的公共核心：内核补丁、系统配置和构建系统 |
| [UniXNU/UniXNU-sheng](https://github.com/UniXNU/UniXNU-sheng) | 小米平板 6S Pro 的移植，音频、电池、Wi-Fi 接口等许多部分以它为底 |
| [Dimerry/UniXNU-liuqin](https://github.com/Dimerry/UniXNU-liuqin) | 小米平板 6 Pro 的移植，本仓库从它开始 |
| [jcs66/UniXNU-liuqin-ipados27](https://github.com/jcs66/UniXNU-liuqin-ipados27) | 同型号平板的移植：存储、USB、Wi-Fi 底层和睡眠唤醒的实机参数 |
| [1696108518/UniXNU-liuqin-ipados27](https://github.com/1696108518/UniXNU-liuqin-ipados27) | 同型号平板的移植：12 GB 型号的内存布局 |
| [verssionhack/unixnu-liuqin](https://github.com/verssionhack/unixnu-liuqin) | 同型号平板的移植，参考了它的实机结果 |
| [yzddmr6/onepluspad-2pro-macos](https://github.com/yzddmr6/onepluspad-2pro-macos) | 一加平板 2 Pro 的移植：TurnipMetal 显卡驱动、弹出式屏幕键盘、内存和睡眠的做法，以及在平板上安装和更新的方式。本页的结构也参照它的首页 |
| [yzddmr6/ErhaiStatus](https://github.com/yzddmr6/ErhaiStatus) | 菜单栏状态软件，MiPadTools 就是在它上面改的 |

**引导和驱动**

| 项目 | 用在哪里 |
| --- | --- |
| [UniXNU/uefi-sheng](https://github.com/UniXNU/uefi-sheng)、[Project-Silicium/Mu-Silicium](https://github.com/Project-Silicium/Mu-Silicium)、[tianocore/edk2](https://github.com/tianocore/edk2) | 引导固件 |
| [ShengUfs](https://github.com/UniXNU/ShengUfs)、[QcomDwc3](https://github.com/UniXNU/QcomDwc3)、[ShengHidInput](https://github.com/UniXNU/ShengHidInput)、[ShengNovatekTouch](https://github.com/UniXNU/ShengNovatekTouch)、[SoftwareAES](https://github.com/UniXNU/SoftwareAES) | 存储、USB、输入、触摸和加密 |
| [Ath12kWifi](https://github.com/UniXNU/Ath12kWifi)、[torvalds/linux](https://github.com/torvalds/linux) 的 ath11k | Wi-Fi 和点对点 Wi-Fi |
| [QcaBluetooth](https://github.com/UniXNU/QcaBluetooth)、[daimile2/renoir_xnu_bluethooth](https://github.com/daimile2/renoir_xnu_bluethooth)、[ianchb/sm8550-mainline](https://github.com/ianchb/sm8550-mainline)、[ianchb/debian-sheng](https://github.com/ianchb/debian-sheng)、[bluez/bluez](https://github.com/bluez/bluez) | 蓝牙 |
| [Mesa](https://gitlab.freedesktop.org/mesa/mesa)（Turnip）、[UniXNU/AdrenoMetal](https://github.com/UniXNU/AdrenoMetal)、[llvm/llvm-project](https://github.com/llvm/llvm-project) | 显卡驱动和着色器编译器 |
| [lenzhang/UniXNU-xiaomipad8pro](https://github.com/lenzhang/UniXNU-xiaomipad8pro)、[Droid-VM/UniXNU](https://github.com/Droid-VM-UniXNU/UniXNU)、[Thxsry/unixnu-elden](https://github.com/Thxsry/unixnu-elden) | 显卡驱动里的几个 Mesa 补丁 |
| [yzddmr6/linux-sm8450-liuqin](https://github.com/yzddmr6/linux-sm8450-liuqin)、[yzddmr6/xiaomipad-6pro-mainline](https://github.com/yzddmr6/xiaomipad-6pro-mainline) | 小米平板 6 Pro 的主线 Linux：键盘保护套、扬声器和板级资料；安装程序就运行在它的内核上 |
| [FFT-infra/QcomXnuUsbDebug](https://github.com/FFT-infra/QcomXnuUsbDebug)、[AsahiLinux/m1n1](https://github.com/AsahiLinux/m1n1) | 经 USB 输出启动日志 |
| [linux-firmware](https://gitlab.com/kernel-firmware/linux-firmware) | 蓝牙固件 |
| [lvgl/lvgl](https://github.com/lvgl/lvgl)、[DaveGamble/cJSON](https://github.com/DaveGamble/cJSON)、[Ubuntu](https://ubuntu.com)、[notofonts/noto-cjk](https://github.com/notofonts/noto-cjk) | 安装程序的界面、工具和字体 |
| [blacktop/ipsw](https://github.com/blacktop/ipsw) | 下载和解开 Apple 的系统文件 |

各部分的来源、提交号和许可写在对应目录的说明里。如果漏了你的项目，请提 Issue 告诉我们。

## 许可

项目主体采用 BSD-2-Clause-Patent（见 [LICENSE](LICENSE)），`drivers/`、`firmware/`、`hal/`、`userland/` 等目录里的组件保留各自的许可和来源说明。仓库不包含、也不分发 Apple 的系统文件；它们由你的平板（或你的 Mac）从 Apple 下载，在本机组装，组装出来的镜像不要发给别人。

## 免责声明

<details>
<summary>构建、安装或使用本项目，即表示你已阅读并同意以下条款（点击展开）</summary>

- 本项目是实验性的，按“现状”提供，不附带任何明示或默示的担保。
- 解锁 Bootloader 和安装第三方系统都有风险，可能丢失全部数据、平板无法启动、失去保修，或带来其他损失。请自己判断能否接受，并在安装前备份。
- 作者和贡献者不对因安装或使用本项目产生的任何损失承担责任，也不提供售后支持。
- 本项目与 Apple、小米、Qualcomm 都没有关联，也没有得到它们的认可。macOS 是 Apple Inc. 的商标。使用 Apple 的软件须遵守它的许可协议，是否符合由你自己确认。

</details>
