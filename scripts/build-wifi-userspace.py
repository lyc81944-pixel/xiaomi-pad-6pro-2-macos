#!/usr/bin/env python3
"""Stage the board's own programs and their launchd jobs for the Data addon (board.toml wifi_tool).

The Wi-Fi supplicant: wpa_supplicant 2.12 with Ath12kWifi's driver for the control socket of the
Wi-Fi stack in the kernel (build-liuqin-ath11k.py). It does the password handshakes, WPA3's among them; networks and passwords come from
macOS over that socket, and none are written to a file.

The jobs are plists of /Library/LaunchDaemons and /Library/LaunchAgents (daemons_prefix in the report is their parent), which launchd
loads itself; the programs run from /private/var/ngpu/bin. The radio's firmware is the tablet's own, read from its modem partition, so nothing of it is staged here.
From UniXNU-sheng's script of the same name.

The Metal driver for gpu-turnip=1, when LIUQIN_TURNIP_METAL names the TurnipMetal.bundle of build-turnip-metal.py. It goes beside the m2v
plug-in in /Library/GPUBundles, and the kernel names the one that is to be loaded.

The on-screen keyboards, the job and the application in /Library/Input Methods: liuqin_osk.py. A job that turns off the one of the system's
that cannot work here.

MiPadTools, the menu bar's status app, when LIUQIN_STATUS_APP names the application of build-status-app.sh: in /Applications with its device
profile, and a job that opens it at login. The kernel writes it with the rest at each start, so a deleted one is back after the next."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

import liuqin_osk
from liuqin_wifi_sources import prepare_shared, run_shared

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output', type=Path)
parser.add_argument('target', choices=('macos27',))
parser.add_argument('--page-size', choices=('4096', '16384'), default=os.environ.get('UNIXNU_PAGE_SIZE', '16384'))
args = parser.parse_args()
out = args.output.resolve()
out.mkdir(parents=True, exist_ok=True)
(out / 'report.json').unlink(missing_ok=True)

shared = prepare_shared()
run_shared(shared, sys.executable, 'tools/build-supplicant.py', '--target', 'macos')

for name in ('bin', 'etc/wifi', 'daemons', 'daemons/LaunchDaemons', 'daemons/LaunchAgents', 'Applications'):
    shutil.rmtree(out / name, ignore_errors=True)
    (out / name).mkdir(parents=True)
binary = out / 'bin/unixnu-wpa_supplicant'
shutil.copy2(shared / 'out/wpa-macos/bin/wpa_supplicant', binary)
binary.chmod(0o755)
entitlements = out / 'entitlements.plist'
entitlements.write_bytes(plistlib.dumps({}))
subprocess.run(['codesign', '--force', '--sign', '-', '--pagesize', args.page_size, '--identifier', 'org.unixnu.wifi.supplicant',
                '--entitlements', entitlements, binary], check=True)
subprocess.run(['codesign', '--verify', '--strict', binary], check=True)
detail = subprocess.run(['codesign', '--display', '--verbose=4', binary], check=True, capture_output=True, text=True).stderr
cdhash = re.search(r'^CDHash=([0-9a-f]{40})$', detail, re.M)
if not cdhash:
    raise SystemExit('signed supplicant has no CDHash')
(out / 'etc/wifi/wpa_supplicant.conf').write_text('# Networks come from macOS over the control socket.\nap_scan=1\n')
# -s: warnings and errors go to syslog; no log file grows on Data.
job = {'Label': 'org.unixnu.wifi.supplicant',
       'ProgramArguments': ['/private/var/ngpu/bin/unixnu-wpa_supplicant', '-Dsheng', '-ien0',
                            '-c/private/var/ngpu/etc/wifi/wpa_supplicant.conf', '-q', '-s'],
       'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 3, 'UserName': 'root', 'Umask': 0o77, 'ProcessType': 'Interactive'}
(out / 'daemons/LaunchDaemons/org.unixnu.wifi.supplicant.plist').write_bytes(plistlib.dumps(job))
# 禁用平板无对应硬件或高耗资源的系统级后台（prngseedd/modelcatalogd/遥测/Time Machine/PerfPowerServices 耗电遥测死循环；
# 保留 mobileactivationd 以确保系统设置 Apple ID / iCloud 设备校验正常收尾），
# 并首次关闭全盘 Spotlight 索引（保留用户后续手动 sudo mdutil -a -i on 恢复的能力）。
system_disabled_jobs = (
    'com.apple.prngseedd',
    'com.apple.modelcatalogd',
    'com.apple.analyticsd',
    'com.apple.backupd',
    'com.apple.backupd-helper',
    'com.apple.backupd-auto',
    'com.apple.SubmitDiagInfo',
    'com.apple.PerfPowerServices',
    'com.apple.PerfPowerServicesExtended',
    'com.apple.perfpowermetricd',
)
system_jobs_list = ' '.join(system_disabled_jobs)
system_disable_script = (
    'sys_marker="/var/db/.liuqin-sys-tune-v2"; '
    f'for svc in {system_jobs_list}; do '
    '/bin/launchctl disable "system/$svc" >/dev/null 2>&1 || true; '
    'if [ ! -f "$sys_marker" ]; then /bin/launchctl bootout "system/$svc" >/dev/null 2>&1 || true; fi; '
    'done; '
    'if [ ! -f "$sys_marker" ]; then /usr/bin/touch "$sys_marker" >/dev/null 2>&1 || true; fi; '
    '/bin/launchctl enable system/com.apple.mobileactivationd >/dev/null 2>&1 || true; '
    'if [ ! -f /var/db/.liuqin-spotlight-off ]; then '
    '/usr/bin/mdutil -a -i off >/dev/null 2>&1 || true; '
    '/usr/bin/touch /var/db/.liuqin-spotlight-off >/dev/null 2>&1 || true; fi; '
    '/bin/mkdir -p /usr/local/bin >/dev/null 2>&1 || true; '
    '/bin/ln -sf /private/var/ngpu/bin/liuqin-update /usr/local/bin/liuqin-update >/dev/null 2>&1 || true'
)
quiet = {'Label': 'org.unixnu.disabled-jobs',
         'ProgramArguments': ['/bin/sh', '-c', system_disable_script],
         'RunAtLoad': True, 'UserName': 'root'}
(out / 'daemons/LaunchDaemons/org.unixnu.disabled-jobs.plist').write_bytes(plistlib.dumps(quiet))
# 编译并签名原生 arm64e 开机离线 OTA 工具 liuqin-update，放进 /private/var/ngpu/bin/ 并纳入 trust cache。
ota_source = Path(__file__).resolve().parents[1] / 'userland/ota/liuqin-update.m'
ota_binary = out / 'bin/liuqin-update'
subprocess.run(['xcrun', '--sdk', 'macosx', 'clang', '-target', 'arm64e-apple-macos27.0',
                '-Wall', '-Wextra', '-Werror', '-O2', '-fobjc-arc', '-fblocks', '-Wl,-fatal_warnings',
                ota_source, '-framework', 'Foundation', '-framework', 'IOKit', '-o', ota_binary], check=True)
ota_binary.chmod(0o755)
subprocess.run(['codesign', '--force', '--sign', '-', '--pagesize', args.page_size,
                '--identifier', 'org.unixnu.liuqin.update', '--entitlements', entitlements, ota_binary], check=True)
subprocess.run(['codesign', '--verify', '--strict', ota_binary], check=True)
# 8 GB 内存与 GPU 减负（用户登录会话）：同时在 gui/$uid 与 user/$uid 双域禁用无 ANE 支持的 Apple Intelligence/Siri、
# 媒体/照片后台分析、Spotlight 知识图谱及遥测代理（修复 Background 会话类型代理仅禁 gui 域不生效的问题）；
# 首次默认开启“降低透明度”以大幅降低 120 Hz 下 WindowServer 高斯模糊 GPU 负载（仅在 v1 标记不存在时写入，避免覆盖用户手动修改）。
user_disabled_agents = (
    'com.apple.Siri.agent',
    'com.apple.assistantd',
    'com.apple.assistant_service',
    'com.apple.assistant_cdmd',
    'com.apple.intelligenceplatformd',
    'com.apple.intelligencetasksd',
    'com.apple.intelligenceflowd',
    'com.apple.intelligencecontextd',
    'com.apple.intelligentroutingd',
    'com.apple.visualintelligenced',
    'com.apple.callintelligenced',
    'com.apple.siriinferenced',
    'com.apple.siriactionsd',
    'com.apple.siriknowledged',
    'com.apple.siriappintentsd',
    'com.apple.sirittsd',
    'com.apple.siri.context.service',
    'com.apple.SiriTTSTrainingAgent',
    'com.apple.siriusergroundingd',
    'com.apple.ModelCatalogAgent',
    'com.apple.mediaanalysisd',
    'com.apple.photoanalysisd',
    'com.apple.duetexpertd',
    'com.apple.suggestd',
    'com.apple.knowledgeconstructiond',
    'com.apple.knowledge-agent',
    'com.apple.tipsd',
    'com.apple.triald',
    'com.apple.corespotlightd',
    'com.apple.corespotlightservice',
    'com.apple.managedcorespotlightd',
    'com.apple.spotlightknowledged',
    'com.apple.spotlightknowledged.importer',
    'com.apple.spotlightknowledged.updater',
    'com.apple.analyticsagent',
    'com.apple.inputanalyticsd',
    'com.apple.geoanalyticsd',
    'com.apple.diagnostics_agent',
    'com.apple.diagnosticextensionsd',
    'com.apple.diagnosticspushd',
    'com.apple.DiagnosticsReporter',
    'com.apple.SoftwareUpdateNotificationManager',
)
user_agents_list = ' '.join(user_disabled_agents)
user_tune_script = (
    'uid=$(/usr/bin/id -u); '
    'marker_v1="$HOME/.config/liuqin-8gb-tune-v1"; '
    'marker="$HOME/.config/liuqin-8gb-tune-v2"; '
    f'for svc in {user_agents_list}; do '
    '/bin/launchctl disable "gui/$uid/$svc" >/dev/null 2>&1 || true; '
    '/bin/launchctl disable "user/$uid/$svc" >/dev/null 2>&1 || true; '
    'if [ ! -f "$marker" ]; then '
    '/bin/launchctl bootout "gui/$uid/$svc" >/dev/null 2>&1 || true; '
    '/bin/launchctl bootout "user/$uid/$svc" >/dev/null 2>&1 || true; '
    'fi; '
    'done; '
    'if [ ! -f "$marker_v1" ]; then '
    '/bin/mkdir -p "$HOME/.config"; '
    '/usr/bin/defaults write com.apple.universalaccess reduceTransparency -bool true >/dev/null 2>&1 || true; '
    '/usr/bin/defaults write com.apple.assistant.support "Assistant Enabled" -bool false >/dev/null 2>&1 || true; '
    '/usr/bin/defaults write com.apple.Siri StatusMenuVisible -bool false >/dev/null 2>&1 || true; '
    '/usr/bin/defaults write com.apple.Siri UserHasDeclinedEnable -bool true >/dev/null 2>&1 || true; '
    '/usr/bin/touch "$marker_v1" >/dev/null 2>&1 || true; '
    'fi; '
    'if [ ! -f "$marker" ]; then '
    '/bin/mkdir -p "$HOME/.config"; '
    '/usr/bin/touch "$marker" >/dev/null 2>&1 || true; '
    'fi'
)
user_tune = {
    'Label': 'org.unixnu.liuqin-8gb-tune',
    'ProgramArguments': ['/bin/sh', '-c', user_tune_script],
    'RunAtLoad': True,
    'LimitLoadToSessionType': 'Aqua',
}
tune_plist = out / 'daemons/LaunchAgents/org.unixnu.liuqin-8gb-tune.plist'
tune_plist.write_bytes(plistlib.dumps(user_tune))
tune_plist.chmod(0o644)
# 开机同步 NVRAM 中的 MLB 与 ROM（与 IODeviceTree:/ mlb-serial-number 及 en0 MAC 地址一致），供 App Store / FairPlay 读取。
nvram_script = (
    'for _ in 1 2 3 4 5; do /sbin/ifconfig en0 2>/dev/null | /usr/bin/grep -q "ether " && break; /bin/sleep 1; done; '
    'mlb=$(/usr/sbin/ioreg -rd1 -c IOPlatformExpertDevice -a 2>/dev/null | '
    '/usr/bin/awk \'/<key>mlb-serial-number<\\/key>/{k=1;next} k&&/<data>/{d=1;sub(/.*<data>/,"")} '
    'd{if(/<\\/data>/){sub(/<\\/data>.*/,"");print;exit}print}\' | '
    '/usr/bin/base64 -D 2>/dev/null | /usr/bin/tr -cd "0-9A-Za-z"); '
    '[ ${#mlb} -ge 10 ] && /usr/sbin/nvram "4D1EDE05-38C7-4A6A-9CC6-4BCCA8B38C14:MLB=$mlb" >/dev/null 2>&1 || true; '
    'mac=$(/sbin/ifconfig en0 2>/dev/null | /usr/bin/awk \'/ether /{print $2; exit}\'); '
    'rom="%$(printf "%s" "$mac" | /usr/bin/tr ":" "%")"; '
    '[ ${#rom} -eq 18 ] && /usr/sbin/nvram "4D1EDE05-38C7-4A6A-9CC6-4BCCA8B38C14:ROM=$rom" >/dev/null 2>&1 || true'
)
nvram_job = {'Label': 'org.unixnu.nvram-identity', 'ProgramArguments': ['/bin/sh', '-c', nvram_script],
             'RunAtLoad': True, 'UserName': 'root'}
(out / 'daemons/LaunchDaemons/org.unixnu.nvram-identity.plist').write_bytes(plistlib.dumps(nvram_job))
# With pairing codes on, macOS 27 lists a device of the same Apple Account in AirDrop only through Apple's registration of devices. Off,
# unless the owner has set it: from yzddmr6/onepluspad-2pro-macos (image/project-links.sh).
codes = '/Library/Preferences/com.apple.Sharing PINPairingAirDrop'
airdrop = {'Label': 'org.unixnu.airdrop-codes', 'ProgramArguments': [
               '/bin/sh', '-c', f'/usr/bin/defaults read {codes} >/dev/null 2>&1 || /usr/bin/defaults write {codes} -bool false'],
           'RunAtLoad': True, 'UserName': 'root'}
(out / 'daemons/LaunchDaemons/org.unixnu.airdrop-codes.plist').write_bytes(plistlib.dumps(airdrop))
# 首次开机自动调优 pmset 省电策略（关闭 powernap/tcpkeepalive 等导致的频繁暗唤醒），使用标记文件避免覆盖用户后续自定义。
power_tune_script = (
    'marker="/Library/Preferences/.liuqin-power-tune-v1"; '
    '[ -f "$marker" ] && exit 0; '
    'for _ in 1 2 3; do '
    '/usr/bin/pmset -a powernap 0 tcpkeepalive 0 womp 0 proximitywake 0 ttyskeepawake 0 >/dev/null 2>&1 && '
    '/usr/bin/pmset -b displaysleep 3 sleep 3 >/dev/null 2>&1 && '
    '/usr/bin/pmset -c displaysleep 10 sleep 15 >/dev/null 2>&1 && '
    '/usr/bin/touch "$marker" >/dev/null 2>&1 && exit 0; '
    '/bin/sleep 2; '
    'done; exit 0'
)
power_tune = {
    'Label': 'org.unixnu.liuqin-power-tune',
    'ProgramArguments': ['/bin/sh', '-c', power_tune_script],
    'RunAtLoad': True,
    'UserName': 'root',
}
power_tune_plist = out / 'daemons/LaunchDaemons/org.unixnu.liuqin-power-tune.plist'
power_tune_plist.write_bytes(plistlib.dumps(power_tune))
power_tune_plist.chmod(0o644)
liuqin_osk.stage(out, out / 'bin', out / 'daemons', args.page_size)
status = os.environ.get('LIUQIN_STATUS_APP')
if status:
    folder = Path(__file__).resolve().parents[1] / 'status'
    app = out / 'Applications' / Path(status).name
    shutil.copytree(status, app)
    subprocess.run(['codesign', '--force', '--sign', '-', '--pagesize', args.page_size, app], check=True)
    subprocess.run(['codesign', '--verify', '--strict', app], check=True)
    info = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    agent = folder / f'{info["CFBundleIdentifier"]}.plist'
    if plistlib.loads(agent.read_bytes())['ProgramArguments'] != [f'/Applications/{app.name}/Contents/MacOS/{info["CFBundleExecutable"]}']:
        raise SystemExit(f'{agent}: does not open {app.name}')
    shutil.copyfile(agent, out / 'daemons/LaunchAgents' / agent.name)
    profile = out / 'daemons/Application Support' / info['CFBundleName'] / 'profile.json5'
    profile.parent.mkdir(parents=True)
    shutil.copyfile(folder / 'profile.json5', profile)
    version = os.environ.get('LIUQIN_VERSION')
    if version:      # the app asks for newer ones; an image without a version is somebody's own build and is not offered any
        named = re.search(r'directory: "/Library/(Application Support/[\w-]+)"', profile.read_text())[1]
        (out / 'daemons' / named).mkdir()
        (out / 'daemons' / named / 'VERSION').write_text(version + '\n')
turnip = os.environ.get('LIUQIN_TURNIP_METAL')
shutil.rmtree(out / 'firmware', ignore_errors=True)
if turnip:
    # The core's one directory of the report whose place in the addon the board chooses; this board has no firmware to put there.
    shutil.copytree(turnip, out / 'firmware')
    subprocess.run(['codesign', '--verify', '--strict', out / 'firmware'], check=True)
files = [path for name in ('bin', 'etc/wifi', 'daemons', 'Applications', *(['firmware'] if turnip else [])) for path in sorted((out / name).rglob('*')) if path.is_file()]
(out / 'report.json').write_text(json.dumps({
    'built': True, 'target': args.target, 'cdhash': cdhash[1], 'daemons_prefix': 'Library',
    **({'firmware_prefix': 'GPUBundles/TurnipMetal.bundle'} if turnip else {}),
    'files': {str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest() for path in files},
    'supplicant': json.loads((shared / 'out/wpa-macos/report.json').read_text()),
}, indent=2) + '\n')
print(f'staged signed Wi-Fi supplicant: {out}; CDHash {cdhash[1]}')
