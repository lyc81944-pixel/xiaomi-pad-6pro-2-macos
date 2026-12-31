#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""The installer on the tablet: what can be done with it, asked and shown by installer-ui, and the doing.

  setup.py [--pack FOLDER]     the pack of installer.img; without one it can look for a newer installer, or give Android everything back

Nothing is written before the page that says what is lost was confirmed. The order of the writing is such that the tablet always starts
something: the boot partition is last, and macOS has no manifest until all of it was read back."""
import argparse
import ctypes
import hashlib
import http.client
import json
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'scripts')]
import apple  # noqa: E402
import bootimage  # noqa: E402
import disk  # noqa: E402
import net  # noqa: E402
import ota_stage  # noqa: E402
import payload  # noqa: E402
import seed  # noqa: E402
import start_image  # noqa: E402
import system  # noqa: E402
from disk import GIB, Refused, need  # noqa: E402

# The newest release, by GitHub's interface and by its website. From some networks in China the website answers only now and then, while the
# interface and the server that holds the files always do; the interface answers 60 questions an hour from one address.
RELEASE = 'https://api.github.com/repos/lyc81944-pixel/xiaomi-pad-6pro-2-macos/releases/latest'
LATEST = 'https://github.com/lyc81944-pixel/xiaomi-pad-6pro-2-macos/releases/latest/download/'
LEAST_MACOS = 24          # GiB for the user's data
WIPE = 16 << 20
INITRD = Path('/sys/firmware/initrd')
KEEP_ON = '请接上充电器，不要关机。断网会自动重试；万一中途关机，再打开安装程序就从断开的地方接着装。'


class Back(Exception):
    pass


class Ui:
    def __init__(self, command):
        self.program = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.status, self.page = '', ''

    def show(self, page, **fields):
        self.page = page
        self.program.stdin.write(json.dumps(dict(fields, page=page, status=self.status), ensure_ascii=False) + '\n')
        self.program.stdin.flush()

    def ask(self, page, **fields):
        self.show(page, **fields)
        answer = {'id': 'stop'}
        while answer.get('id') == 'stop':     # a tap that came after the last moment to stop
            line = self.program.stdout.readline()
            if not line:
                raise SystemExit('the interface is gone')
            answer = json.loads(line)
        if answer.get('id') == 'back':
            raise Back
        return answer

    def choose(self, title, text, items, **fields):
        return self.ask('list', title=title, text=text, items=items, **fields)['id']


class Work:
    """The page that shows how far something is. SHARES: how much of the bar each step is. LOAD: the step that is a download, which can be
    stopped; stop() then ends this program."""

    def __init__(self, ui, title, steps, shares, load, stop, note=KEEP_ON):
        self.ui, self.title, self.steps, self.shares, self.load, self.stop, self.note = ui, title, steps, shares, load, stop, note
        self.at, self.last, self.began = -1, 0, None

    def next(self):
        self.at += 1
        self.began = None
        self.report(0, 1, force=True)
        if self.at == self.load:
            threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        def here():      # also a problem's own page takes the place of this one
            return self.at == self.load and self.ui.page == 'work'
        answers = self.ui.program.stdout
        while here():
            if select.select([answers], [], [], 0.5)[0] and here():
                if json.loads(answers.readline() or '{}').get('id') == 'stop':
                    self.stop()
                return

    def report(self, done, total, force=False, unit=None):
        now = time.monotonic()
        if not force and now - self.last < 0.5 and done < total:
            return
        self.last = now
        text = ''
        if unit == 'bytes':
            if self.began is None:
                self.began = (now, done)
            passed, more = now - self.began[0], done - self.began[1]
            text = f'{done / 1e9:.1f} / {total / 1e9:.1f} GB'
            if passed > 20 and more > 0:
                left = (total - done) * passed / more
                text += f'  ·  {more / passed / 1e6:.1f} MB/s  ·  还要约 ' + (f'{left / 60:.0f} 分钟' if left >= 90 else '1 分钟')
        percent = sum(self.shares[:self.at]) + self.shares[self.at] * done / max(total, 1)
        self.ui.show('work', title=self.title, steps=self.steps, step=self.at, percent=int(100 * percent / sum(self.shares)), text=text, note=self.note,
                     stop=self.at == self.load)


def words():
    """What the bootloader said: on the command line, or put into the device tree by the start page."""
    found = {}
    for path in ('/proc/cmdline', '/proc/device-tree/chosen/liuqin,abl-bootargs', '/proc/device-tree/chosen/liuqin,abl-bootconfig'):
        try:
            text = Path(path).read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace')
        except OSError:
            continue
        for key, value in re.findall(r'(androidboot\.[\w.]+)\s*=\s*"?([^\s"]*)', text):
            found.setdefault(key, value)
    return found


def wished():
    """'update' when that was chosen already: in macOS, which the start page passes on, or in the older installer that fetched this one."""
    if 'INSTALLER_WISH' in os.environ:
        return os.environ['INSTALLER_WISH']
    return 'update' if 'liuqin.wish=update' in Path('/proc/cmdline').read_text().split() else ''


def number_of(version):
    """0.1.10 is newer than 0.1.9."""
    return tuple(int(part) for part in version.split('.'))


class Tablet:
    def __init__(self):
        self.words, self.nodes = words(), {}
        self.changed = set()      # what was written since the start: 'storage', 'boot'
        for _ in range(60):
            self.nodes = disk.nodes()
            if {'userdata', 'metadata', 'boot_a', 'boot_b'} <= self.nodes.keys():
                break
            time.sleep(0.5)
        need({'userdata', 'metadata', 'boot_a', 'boot_b'} <= self.nodes.keys(), 'the storage was not found')
        self.disk = self.nodes['userdata'][1]
        self.storage = disk.Storage(self.disk)
        suffix = self.words.get('androidboot.slot_suffix', '')
        if suffix not in ('_a', '_b'):    # the bootloader's own mark in the partition table
            table = disk.Table(self.nodes['boot_a'][1])
            active = [s for s in ('_a', '_b') if table.part('boot' + s).flags & disk.ACTIVE]
            need(len(active) == 1, 'it is not known which of the two boot partitions is used')
            suffix = active[0]
        self.slot = 'boot' + suffix
        with open(self.nodes[self.slot][0], 'rb') as boot:
            self.present = bootimage.Present(boot.read())
        self.memory = int(re.search(r'MemTotal:\s+(\d+)', Path('/proc/meminfo').read_text())[1]) << 10

    def open_storage(self):
        """Read the table again; the nodes follow it."""
        self.nodes, self.storage = disk.nodes(), disk.Storage(self.disk)

    @property
    def macos_device(self):
        for _ in range(40):
            self.nodes = disk.nodes()
            if 'macos' in self.nodes:
                return self.nodes['macos'][0]
            time.sleep(0.25)
        raise Refused('the partition for macOS did not appear')

    def battery(self):
        """(percent, charging), or None where nothing tells."""
        level, power = None, False

        def read(path):      # without buffers: at first the battery answers "ask again later", which is None here
            with open(path, 'rb', buffering=0) as file:
                return (file.read(64) or b'').decode().strip()
        for supply in Path('/sys/class/power_supply').glob('*'):
            try:
                if read(supply / 'type') == 'Battery':
                    level = int(read(supply / 'capacity'))
                    power |= read(supply / 'status') in ('Charging', 'Full')
                elif read(supply / 'online') == '1':
                    power = True
            except (OSError, ValueError):
                continue
        return None if level is None else (level, power)

    def mounted_macos(self):
        """Whether the macOS partition holds a system, whichever version."""
        if not self.storage.macos:
            return False
        with open(self.macos_device, 'rb') as part:
            return part.read(8) == b'SHNGROOT'

    def macos_in_userdata(self):
        """macOS as it was installed from a Mac, in the place of Android's data."""
        with open(self.nodes['userdata'][0], 'rb') as part:
            return part.read(8) == b'SHNGROOT'

    def ota_device(self):
        """返回包含 macOS 末尾 1024 MiB 保留区（及 OTA 暂存区）的块设备路径；不存在时返回 None。"""
        if self.storage.macos:
            try:
                return self.macos_device
            except Refused:
                return None
        if self.macos_in_userdata():
            return self.nodes['userdata'][0]
        return None


def writable(device, on):
    if str(device).startswith('/dev/') and shutil.which('blockdev'):
        subprocess.run(['blockdev', '--setrw' if on else '--setro', device], check=False)


def wipe(device):
    """Android makes its data anew where it finds zeros."""
    fd = os.open(device, os.O_RDWR)
    try:
        size = min(WIPE, os.lseek(fd, 0, os.SEEK_END))
        system.write_all(fd, bytes(size), 0)
        os.fsync(fd)
    finally:
        os.close(fd)


def restart(how=''):
    """how: '', 'bootloader' or 'off'."""
    os.sync()
    number = {'off': 0x4321fedc, 'bootloader': 0xa1b2c3d4}.get(how, 0x01234567)
    ctypes.CDLL(None).syscall(142, 0xfee1dead, 672274793, ctypes.c_uint(number), how.encode() if how == 'bootloader' else None)
    raise SystemExit('the tablet did not restart')


def unpack(stream, root):
    """cpio archives (newc) behind each other, as scripts/build-installer.py writes them."""
    while len(head := stream.read(110)) == 110:
        need(head[:6] == b'070701', 'the new installer is damaged')
        mode, size, name_size = (int(head[6 + 8 * i:14 + 8 * i], 16) for i in (1, 6, 11))
        name = stream.read(name_size + -(110 + name_size) % 4)[:name_size - 1].decode()
        data = stream.read(size + -size % 4)[:size]
        if name in ('TRAILER!!!', '.'):
            continue
        path = root / name
        need(root in path.parents and '..' not in path.parts, 'the new installer is damaged')
        if mode >> 12 == 4:
            path.mkdir(exist_ok=True)
        elif mode >> 12 == 10:
            path.symlink_to(data.decode())
        elif mode >> 12 == 8:
            path.write_bytes(data)
            path.chmod(mode & 0o7777)


class Installer:
    def __init__(self, ui, tablet, pack):
        self.ui, self.tablet, self.pack, self.wifi = ui, tablet, pack, None
        self.online = False
        self.files, self.places = {}, {}      # of the newest release: name -> address, and where that led

    # ---- pages

    def status(self):
        parts = []
        battery = self.tablet.battery()
        if battery:
            parts.append(f'电量 {battery[0]}%' + ('，充电中' if battery[1] else ''))
        if self.online:
            parts.append('已联网')
        self.ui.status = '  ·  '.join(parts)

    def home(self):
        tablet, pack = self.tablet, self.pack
        self.status()
        present, storage = tablet.present, tablet.storage
        installed = present.macos is not None and tablet.mounted_macos()
        items = []
        if pack:
            unfinished = self.unfinished()
            if installed:
                version = present.about.get('version')
                same = version == pack.version
                items.append(dict(id='update', kind='main', title='更新 macOS' if not same else '重新写入启动部分',
                                  text=f'{"从 " + version + " " if version else ""}更新到 {pack.version}。你的文件、软件和设置都保留，安卓不动。' if not same
                                  else f'已经是 {pack.version}。启动不了的时候可以用，你的文件都保留。'))
            if unfinished is not None:
                items.append(dict(id='continue', kind='main', title='继续安装', text=f'上次装到一半，系统已经下载 {unfinished:.0%}，从那里接着来。'))
            items.append(dict(id='install', kind='plain' if items else 'main', title='重新安装 macOS' if installed or unfinished is not None else '安装 macOS',
                              text='清空平板，重新分配安卓和 macOS 的空间。' if installed or unfinished is not None else
                              '从苹果的服务器下载约 14 GB，需要 Wi-Fi。安卓里的数据会清空。'))
        else:
            staged = self.staged_info()
            if staged:
                ver = staged['version']
                items.append(dict(id='staged', kind='main',
                                  title=f'安装已下载的更新 {ver}' if ver else '安装已下载的更新',
                                  text=f'已在 macOS 中提前下载好（{staged["size"] / 1e6:.0f} MB），无需连接 GitHub。你的文件、软件和设置都保留。'))
            items.append(dict(id='online', kind='plain' if staged else 'main', title='检查更新',
                              text='联网看看有没有新版本，有就下载并更新。你的文件、软件和设置都保留。'))
        if present.android and (storage.macos or present.macos):
            items.append(dict(id='android', kind='danger', title='恢复安卓', text='删除 macOS 和它的全部文件，把空间都还给安卓。安卓也会像新的一样重新开始。'))
        items.append(dict(id='proxy', title='设置 HTTP 代理', text=net.proxy() or '连 GitHub 慢时可填 主机:端口，如 192.168.1.10:7890'))
        items.append(dict(id='power', title='重新启动或关机', text='什么都不改。'))
        text = 'macOS 和安卓都在这台平板上。' if installed and present.android else 'macOS 已经装在这台平板上。' if installed else \
            '平板的存储会分成两份，安卓和 macOS 各用一份，每次开机都可以选进哪个。'
        choice = self.ui.choose('你想做什么？', text, items, note=f'安装程序 {pack.version if pack else present.about.get("version", "")}')
        {'update': self.update, 'continue': self.go_on, 'install': self.install, 'staged': self.apply_staged,
         'online': lambda: self.newer(allow_staged=False), 'android': self.android, 'proxy': self.proxy, 'power': self.power}[choice]()

    def asked(self):
        """What wished() says, without the first page."""
        if not self.pack:
            self.newer()
        elif self.tablet.present.macos is not None and self.tablet.mounted_macos():
            target = system.System(self.tablet.macos_device, self.pack.system)
            try:
                same = target.is_there()
            finally:
                target.close()
            if same:      # another version of macOS is a long download: the first page says so
                self.update()

    def power(self):
        how = self.ui.choose('重新启动或关机', '', [dict(id='', kind='main', title='重新启动'), dict(id='off', title='关机'),
                                                    dict(id='bootloader', title='进入 Fastboot', text='用电脑刷机的时候才需要。')], back=True)
        restart(how)

    def message(self, title, text, button='知道了', **fields):
        self.ui.choose(title, text, [dict(id='ok', kind='main', title=button)], **fields)

    def network(self, always=False):
        """Until there is one: a cable if there is one, otherwise the user's choice of Wi-Fi."""
        if self.online and not always:
            return
        self.ui.show('list', title='正在查找网络…', text='', items=[])
        try:
            if net.cable():
                self.online = True
                self.status()
                return
        except (net.Failed, OSError, subprocess.SubprocessError):
            pass
        why = {'radio': '无线网卡没有准备好。重新启动平板再试一次。', 'scan': '搜索没有成功，再试一次。', 'password': '密码不对，或者路由器拒绝了连接。',
               'timeout': '连不上这个网络。离路由器近一点再试。', 'address': '连上了，但是路由器没有分配地址。', 'internet': '连上了，但是这个网络不能上网。换一个网络。',
               'page': '这个网络要先在网页上登录，安装程序里没有浏览器。换一个网络，或者用手机热点。', 'proxy': '连不上填的 HTTP 代理，检查一下地址和端口。'}
        error = ''
        while True:
            try:
                self.wifi = self.wifi or net.Wifi()
                if self.wifi.connected():
                    try:
                        net.reach()
                        self.online = True
                        self.status()
                        return
                    except net.Failed as problem:
                        self.wifi.leave()
                        error = why[problem.why]
                self.ui.show('list', title='正在搜索 Wi-Fi…', text=error, items=[])
                found = self.wifi.scan()
            except (net.Failed, OSError, subprocess.SubprocessError) as problem:
                print('Wi-Fi:', getattr(problem, 'why', type(problem).__name__), flush=True)
                self.wifi = None
                self.ui.choose('没有找到 Wi-Fi', why.get(getattr(problem, 'why', ''), why['radio']), [dict(id='again', kind='main', title='再试一次')], back=True)
                continue
            items = [dict(id=str(number), title=one['name'], bars=one['bars'], text='需要密码' if one['secure'] else '') for number, one in enumerate(found)]
            choice = self.ui.choose('连接 Wi-Fi', error or ('点一个网络。' if items else '附近没有搜到网络。'),
                                    [dict(id='proxy', title='HTTP 代理（可选）', text=net.proxy() or '连 GitHub 慢时可先填写'),
                                     *items, dict(id='again', title='重新搜索')], small=True, back=True)
            error = ''
            if choice == 'again':
                continue
            if choice == 'proxy':
                self.proxy()
                continue
            one = found[int(choice)]
            try:
                password = self.ui.ask('type', title=one['name'], text='输入这个网络的密码。', button='连接', least=8, back=True)['text'] if one['secure'] else ''
            except Back:
                continue
            self.ui.show('list', title='正在连接…', text=one['name'], items=[])
            try:
                self.wifi.connect(one['name'], password)
                self.online = True
                self.status()
                return
            except (net.Failed, OSError) as problem:
                print('Wi-Fi:', getattr(problem, 'why', type(problem).__name__), flush=True)
                error = why.get(getattr(problem, 'why', ''), why['timeout'])

    def proxy(self):
        text = '填 主机:端口，比如 192.168.1.10:7890。留空就是不用代理。'
        try:
            while not net.use_proxy(self.ui.ask('type', title='HTTP 代理', text=text, button='确定', value=net.proxy(), back=True)['text']):
                text = '写法不对，要写成 主机:端口，比如 192.168.1.10:7890。'
        except Back:
            pass

    def stop(self):
        """The button on the page of a download: begin again at the first page, without the Wi-Fi. For the storage it is like switching the
        tablet off, and what is written stays."""
        print('stopped by the user', flush=True)
        if self.wifi:
            self.wifi.leave()
        self.ui.program.kill()
        os.execv(sys.executable, sys.orig_argv)

    # ---- what must hold before anything is written

    def ready(self, android=True):
        tablet = self.tablet
        need(6 * GIB < tablet.memory < 10 * GIB, 'only the 8 GB model is supported')
        apple.ready()
        payload.ready()
        if self.pack:
            self.pack.ready()
        need(shutil.which('zstd'), 'zstd is missing')
        battery = tablet.battery()
        while battery and battery[0] < 30 and not battery[1]:
            self.ui.choose('电量不够', f'现在只有 {battery[0]}%。接上充电器再继续。', [dict(id='ok', kind='main', title='接好了')], back=True)
            battery = tablet.battery()
        if android and not tablet.present.android:
            answer = self.ui.choose('启动分区里没有安卓', '以后开机就不能选安卓，也不能从这里恢复安卓。想留着安卓的话，先用小米的官方线刷包把平板刷回去，再来安装。',
                                    [dict(id='go', kind='danger', title='只装 macOS'), dict(id='no', kind='main', title='先不装')], back=True)
            if answer == 'no':
                raise Back

    def number(self):
        """The macOS in the boot partition had a number: keep it. Otherwise the one of this tablet."""
        if self.tablet.present.macos:
            try:
                return self.tablet.present.volume()[1]
            except (Refused, subprocess.SubprocessError, OSError) as error:
                print('no device number in the boot partition:', error, flush=True)
        return bootimage.new_number(self.tablet.words.get('androidboot.serialno'))

    def unfinished(self):
        """How much of this pack's system is on the partition of an installation that was not finished."""
        if not self.tablet.storage.macos or self.tablet.mounted_macos():
            return None
        try:
            disk_ = system.System(self.tablet.macos_device, self.pack.system)
        except Refused:
            return None
        try:
            state, windows = disk_._state(), self.pack.system['windows']
            done = sum(w['source']['size'] for w in windows if w['name'] in state.get('windows', [])) + (state.get('window') or {}).get('at', 0)
            return done / sum(w['source']['size'] for w in windows) if state else None
        finally:
            disk_.close()

    def fetch(self, start, size, report=lambda count: None):
        stream = apple.Remote(self.pack.system['url'], start, size, progress=report)
        try:
            return stream.read(size)
        finally:
            stream.close()

    # ---- installing

    def install(self):
        tablet, storage = self.tablet, self.tablet.storage
        self.ready()
        room = storage.room
        least_macos = -(-(self.pack.system['image_bytes'] + system.RESERVE) // GIB) + 1 + LEAST_MACOS
        need(room >= disk.LEAST_ANDROID + least_macos, 'the storage is too small')
        answer = self.ui.ask('share', title='给安卓留多少空间？', text='拖动滑块，或者点下面的按钮。剩下的全部给 macOS。', button='下一步', total=room,
                             least=disk.LEAST_ANDROID, most=room - least_macos, value=disk.LEAST_ANDROID, back=True,
                             note='macOS 系统本身占 18 GB 左右，其余放你的文件。以后想改这个比例，只能重新安装。')
        self.network()
        lost = '安卓里的全部数据' if not tablet.mounted_macos() and not tablet.macos_in_userdata() else '安卓和现在这个 macOS 里的全部数据'
        self.ui.choose('最后确认', f'安卓 {answer["value"]} GB，macOS {room - answer["value"]} GB。\n{lost}都会清空，照片、文件和软件都找不回来。',
                       [dict(id='go', kind='danger', title='清空并安装', text='下载约 14 GB，时间主要看网速。')], back=True)
        self.do_install(answer['value'])

    def go_on(self):
        self.ready()
        self.network()
        if self.own_data():      # an update that stopped: the user's files are still there
            self.do_update()
        else:
            self.do_install(None)

    def own_data(self):
        """The seed and the number of the macOS in the boot partition, if the data on the storage are that macOS's."""
        if not self.tablet.present.macos or not self.tablet.storage.macos:
            return None
        try:
            blob, number = self.tablet.present.volume()
            target = system.System(self.tablet.macos_device, self.pack.system)
        except (Refused, subprocess.SubprocessError) as error:
            print('no data to keep:', error, flush=True)
            return None
        try:
            size, pages = seed.pages_of(blob)
            return (blob, number) if target.has_store(size, seed.identity(size, pages)) else None
        finally:
            target.close()

    def put_system(self, target, work):
        """Apple's system on the partition, read back. What is there already is only read."""
        there = target.is_there()
        if not there:
            target.write()
        work.next()
        try:
            target.check()
        except Refused as error:
            if not there:
                raise
            print('the system on the partition is damaged:', error, flush=True)
            work.at -= 2
            work.next()
            target.write()
            work.next()
            target.check()

    def do_install(self, android):
        """ANDROID: GiB for Android, None to go on with the partitions as they are."""
        tablet, pack = self.tablet, self.pack
        steps = ['划分存储', '从苹果下载并写入系统', '核对写入的内容', '制作这台平板的启动部分', '写入启动分区']
        work = Work(self.ui, '正在安装 macOS', steps, [1, 70, 12, 14, 3], 1, self.stop)
        number = self.number()
        work.next()
        if android is not None:
            writable(tablet.disk, True)
            tablet.changed.add('storage')
            tablet.storage.apply(tablet.storage.shared(android))
            tablet.open_storage()
            device = tablet.macos_device
            wipe(tablet.nodes['userdata'][0])
            wipe(tablet.nodes['metadata'][0])
        device = tablet.macos_device
        writable(device, True)
        work.next()
        target = system.System(device, pack.system, lambda name, done, total: work.report(done, total, unit='bytes'))
        try:
            self.put_system(target, work)
            work.next()
            blob, size, identity = seed.for_size(pack.seeds, system.largest_seed(target.bytes, pack.system['image_bytes']))
            target.new_store(size, identity)
            image = self.boot_image(blob, number, work)
            target.finish(pack.manifest())
        finally:
            target.close()
        self.write_boot(image, work)
        self.message('装好了', '点下面的按钮重新启动。开机会先出现选择页：不碰它，几秒后自动进 macOS；按音量键可以改选安卓。\n\n'
                     '第一次进 macOS 要多等一两分钟。账户是 admin，密码也是 admin，进去以后请马上改掉。', '重新启动')
        restart()

    def boot_image(self, blob, number, work):
        with bootimage.scratch() as folder:
            size = self.pack.info['kernelcache']['size']
            got = [0]

            def count(more):
                got[0] += more
                work.report(got[0], size * 3)
            volume = self.pack.volume(lambda start, length: self.fetch(start, length, count), folder)
        installer = bootimage.environment(self.pack, INITRD.read_bytes()) if INITRD.exists() else None
        return bootimage.build(self.pack, volume, blob, number, self.tablet.present.android, installer,
                               lambda done, total: work.report(total + 2 * done, 3 * total))

    def write_boot(self, image, work):
        tablet = self.tablet
        work.next()
        node, whole = tablet.nodes[tablet.slot]
        writable(whole, True)
        writable(node, True)
        tablet.changed.add('boot')
        bootimage.write(node, image)
        disk.mark_successful(whole, tablet.slot)
        work.report(1, 1, force=True)

    def update(self):
        self.ready(android=False)
        self.network()
        self.do_update()

    def do_update(self):
        tablet, pack = self.tablet, self.pack
        work = Work(self.ui, '正在更新 macOS', ['从苹果下载并写入系统', '核对写入的内容', '制作这台平板的启动部分', '写入启动分区'], [70, 12, 15, 3], 0, self.stop)
        work.next()
        own = self.own_data()
        need(own, "the user's data on the storage do not belong to the macOS in the boot partition")
        device = tablet.macos_device
        writable(device, True)
        target = system.System(device, pack.system, lambda name, done, total: work.report(done, total, unit='bytes'))
        try:
            self.put_system(target, work)
            work.next()
            image = self.boot_image(*own, work)
            target.finish(pack.manifest())
        finally:
            target.close()
        self.write_boot(image, work)
        self.message('更新好了', '你的文件、软件和设置都还在。点下面的按钮重新启动。', '重新启动')
        restart()

    # ---- giving everything back

    def android(self):
        tablet = self.tablet
        self.ready(android=False)
        self.ui.choose('最后确认', 'macOS 和里面的全部文件会删除，安卓里的数据也会清空。\n之后平板只有安卓，和刚买来时一样从头设置。',
                       [dict(id='go', kind='danger', title='清空并恢复安卓')], back=True)
        work = Work(self.ui, '正在恢复安卓', ['写回安卓的启动分区', '归还空间'], [60, 40], None, None, '不要关机，很快就好。')
        original = start_image.android_boot(self.present_image())
        self.write_boot(original, work)
        work.next()
        writable(tablet.disk, True)
        tablet.changed.add('storage')
        if tablet.storage.macos:
            tablet.storage.apply(tablet.storage.whole())
            tablet.open_storage()
        wipe(tablet.nodes['userdata'][0])
        wipe(tablet.nodes['metadata'][0])
        work.report(1, 1, force=True)
        self.message('安卓恢复好了', '点下面的按钮重新启动。第一次开机要多等一会儿。', '重新启动')
        restart()

    def present_image(self):
        with open(self.tablet.nodes[self.tablet.slot][0], 'rb') as boot:
            return boot.read()

    # ---- staged offline OTA (prepared inside macOS via liuqin-update)

    def staged_info(self):
        device = self.tablet.ota_device()
        return ota_stage.probe(device) if device else None

    def apply_staged(self, info=None):
        """离线读取、校验并启动 macOS 端提前暂存到保留区的 installer.img（自动清零头部防死循环）。"""
        device = self.tablet.ota_device()
        if not device:
            return False
        info = info or ota_stage.probe(device)
        if not info:
            return False
        writable(device, True)
        ver = info['version']
        work = Work(self.ui, f'正在准备已下载的更新 {ver}' if ver else '正在准备已下载的更新',
                    ['读取并校验本机暂存更新包'], [1], None, None, '正在离线校验，请勿关机。')
        work.next()
        path = Path('/run/installer.img')
        try:
            extracted = ota_stage.extract(device, path, lambda done, total: work.report(done, total, unit='bytes'))
        except (ValueError, OSError) as error:
            print('staged ota:', type(error).__name__, error, flush=True)
            self.message('本机暂存更新包无效',
                         f'已自动清除损坏的暂存包，避免重复启动失败。\n你可以重新联网检查更新，或回到 macOS 重新运行 sudo liuqin-update。\n\n{error}',
                         back=True)
            return False
        if not extracted:
            return False
        self.run(path)
        return True

    # ---- a newer installer from the internet

    def newer(self, allow_staged=True):
        if allow_staged:
            staged = self.staged_info()
            if staged:
                if self.apply_staged(staged):
                    return
        self.network()
        have = self.tablet.present.about.get('version') or '0'
        while True:
            self.ui.show('list', title='正在检查更新…', text='', items=[])
            try:
                info = json.loads(self.web('installer.json', 1 << 16))
                version, size, digest = info['version'], int(info['size']), info['sha256']
                newer = number_of(version) > number_of(have)
                break
            except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
                print('update:', type(error).__name__, error, flush=True)
                if isinstance(error, urllib.error.HTTPError) and error.code == 404:
                    self.message('没有找到新版本', '项目的发布页现在打不开，或者还没有发布过。', back=True)
                    return
            choice = self.ui.choose('检查更新没有成功', '连不上 GitHub。换个网络，或者填一个 HTTP 代理再试。\n也可以回 macOS 用终端运行 sudo liuqin-update（自动走系统代理）下载，或用电脑 fastboot 启动 installer.img。',
                                    [dict(id='again', kind='main', title='再试一次'), dict(id='network', title='换一个网络'),
                                     dict(id='proxy', title='填写 HTTP 代理', text=net.proxy())], back=True)
            if choice == 'proxy':
                self.proxy()
            elif choice == 'network':
                if self.wifi:
                    self.wifi.leave()
                self.network(always=True)
        if not newer:
            self.message('已经是最新版本', f'现在是 {have}。', back=True)
            return
        while True:
            action = self.ui.choose(
                f'有新版本 {version}', info.get('changes', ''),
                [dict(id='go', kind='main', title='下载并更新', text=f'下载 {size / 1e6:.0f} MB，接着更新。你的文件、软件和设置都保留。'),
                 dict(id='proxy', title='设置 HTTP 代理', text=net.proxy() or '直连慢时可先填代理再下载')],
                back=True,
            )
            if action == 'proxy':
                self.proxy()
                self.files, self.places = {}, {}
                continue
            break
        work = Work(self.ui, '正在下载新版本', ['下载安装程序'], [1], 0, self.stop, '断网会自动重试。')
        work.next()
        path = Path('/run/installer.img')
        apple.persistent(lambda: self.download('installer.img', path, size, work))
        with open(path, 'rb') as file:
            need(hashlib.file_digest(file, 'sha256').hexdigest() == digest, 'the download is damaged')
        self.run(path)

    def open(self, name, **headers):
        """A file of the newest release."""
        for _ in range(2):      # now and then a connection does not come about
            try:
                if not self.files:
                    with net.fetch(RELEASE) as reply:
                        self.files = {one['name']: one['url'] for one in json.load(reply)['assets']}
                return net.fetch(self.files[name], Accept='application/octet-stream', **headers)
            except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
                print("GitHub's interface:", type(error).__name__, error, flush=True)
                if isinstance(error, (urllib.error.HTTPError, ValueError, KeyError)):
                    break
        return net.fetch(LATEST + name, **headers)

    def web(self, name, most):
        self.files = {}      # a release that came out since is seen
        with self.open(name) as reply:
            return reply.read(most)

    def download(self, name, path, size, work):
        have = path.stat().st_size if path.exists() else 0
        part, place = {'Range': f'bytes={have}-'} if have else {}, self.places.get(name)
        try:
            reply = net.fetch(place, Accept='application/octet-stream', **part) if place else self.open(name, **part)
        except urllib.error.HTTPError as error:
            if place:      # where the file's address led holds for less than an hour
                del self.places[name]
                raise OSError('that address of the file does not hold any more') from error
            raise
        self.places[name] = reply.geturl()
        with reply, open(path, 'ab' if reply.status == 206 else 'wb') as out:
            while data := reply.read(1 << 18):
                out.write(data)
                work.report(out.tell(), size, unit='bytes')
        if path.stat().st_size < size:
            raise OSError('the connection ended early')

    def run(self, image):
        """Go on inside the new installer: its own programs, from its own first files."""
        root = Path('/run/new')
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir()
        initrd = start_image.boot_parts(image.read_bytes())[2]
        image.unlink()
        (root / 'initrd').write_bytes(initrd)
        with subprocess.Popen(['zstd', '-dcq', root / 'initrd'], stdout=subprocess.PIPE) as plain:
            unpack(plain.stdout, root)
        for name in ('proc', 'sys', 'dev', 'run'):
            (root / name).mkdir(exist_ok=True)
            subprocess.run(['mount', '--bind' if name == 'run' else '--rbind', f'/{name}', root / name], check=True)
        os.environ.update(INSTALLER_INITRD='/initrd', INSTALLER_WISH='update')
        self.ui.program.stdin.close()
        self.ui.program.wait(5)
        os.chroot(root)
        os.chdir('/')
        os.execv('/usr/bin/python3', ['python3', '/opt/installer/installer/tablet/setup.py'])


def main():
    global INITRD
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--pack', type=Path, default=Path('/pack'))
    parser.add_argument('--ui', default='/usr/bin/installer-ui --font /opt/installer/ui.otf')
    args = parser.parse_args()
    INITRD = Path(os.environ.get('INSTALLER_INITRD', INITRD))
    ui = Ui(args.ui.split())
    ui.show('list', title='正在准备…', text='', items=[])
    changed, wish = set(), wished()
    os.environ['INSTALLER_WISH'] = ''      # once: stop() begins with the first page
    while True:
        try:
            pack = bootimage.Pack(args.pack) if (args.pack / 'pack.json').exists() else None
            tablet = Tablet()
            tablet.changed = changed      # also what an attempt before this one wrote
            installer = Installer(ui, tablet, pack)
            while True:
                try:
                    if wish:
                        wish = ''
                        installer.asked()
                    installer.home()
                except Back:
                    pass
        except SystemExit:
            raise
        except Exception as error:   # everything ends on a page that says what is known
            traceback.print_exc()
            sys.stderr.flush()
            if isinstance(error, apple.Invalid):
                text = '下载的内容没有通过校验，没有使用它。再试一次；还是这样就换个网络。'
            elif isinstance(error, Refused):
                text = '这台平板的情况和安装程序认识的不一样，所以停下了。'
            elif isinstance(error, OSError):
                text = '网络断了太久，或者存储出错。已经写好的部分会留着，可以从那里接着来。'
            else:
                text = '出现了没有预料到的错误。'
            if not changed:
                text += '\n平板上什么都没有改。'
            elif 'boot' not in changed:
                text += '\n启动分区还没有写，平板开机的样子和之前一样；安卓的数据已经清空。再打开安装程序可以接着装。'
            else:
                text += '\n启动分区已经写过。请先不要重新启动，点“回到开始”再做一次。'
            choice = ui.choose('没有完成', f'{text}\n\n{type(error).__name__}: {error}'[:500],
                               [dict(id='again', kind='main', title='回到开始'), dict(id='restart', title='重新启动')])
            if choice == 'restart':
                restart()


if __name__ == '__main__':
    main()
