#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""installer.img: the installer's Linux with the pack, started with `fastboot boot installer.img` on the tablet.

  build-installer.py --pack FOLDER --edk2 FOLDER [--inputs FOLDER] [--work FOLDER] OUTPUT

--pack is what make-installer-pack.py wrote, --edk2 the EDK II tree of the UniXNU build (out/feeds/mu_basecore-*), whose compressor the
tablet uses. The rest is downloaded as installer/inputs.toml says, or taken from --inputs by its name. Runs on Linux; needs
aarch64-linux-gnu-gcc, make, zstd, dpkg-deb, device-tree-compiler and fontTools."""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
import start_image  # noqa: E402

CROSS = 'aarch64-linux-gnu-'
# From the Ubuntu port's own command line, without its debugging: the clocks the bootloader left on stay on, the sensors' processor stays off.
# That kernel gives the screen to its log unless it is told otherwise; the installer draws on /dev/fb0.
LINE = ('console=tty0 quiet loglevel=3 vt.global_cursor_default=0 consoleblank=0 retain_initrd panic=20 clk_ignore_unused '
        'qcom_q6v5_pas.slpi_auto_boot=0 mem_sleep_default=s2idle initcall_blacklist=simplefb_driver_init drm_client_lib.active=fbdev')
# updates/ is where the kernel looks first; it has the radio's files with this tablet's calibration.
FIRMWARE = ('updates/ath11k', 'ath11k/WCN6855/hw2.0/board.bin', 'ath11k/WCN6855/hw2.1/board.bin', 'novatek', 'regulatory.db', 'regulatory.db.p7s', 'qcom/sm8475/liuqin/adsp')
EDK2 = ['TianoCompress/TianoCompress.c', *('Common/' + name + '.c' for name in (
    'EfiCompress Decompress EfiUtilityMsgs ParseInf CommonLib MemoryFile OsPath StringFuncs MyAlloc BinderFuncs SimpleFileParsing Crc32').split())]
# Parts of Python and of the packages that nothing here uses.
UNUSED = ('usr/share/doc usr/share/man usr/share/lintian usr/share/bug usr/share/locale usr/share/info usr/share/python3 usr/share/dbus-1 etc/dbus-1 '
          'usr/lib/systemd lib/systemd usr/lib/python3.12/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3,unittest,pydoc_data,distutils,asyncio,'
          'multiprocessing,sqlite3,curses,dbm,xml,wsgiref,xmlrpc,venv,__pycache__,config-3.12-aarch64-linux-gnu} usr/lib/aarch64-linux-gnu/{gconv,audit} '
          'etc/python3.12 usr/lib/python3.12/sitecustomize.py').split()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fetch_candidates(url):
    candidates = [url]
    prefix = 'https://ports.ubuntu.com/ubuntu-ports/'
    if url.startswith(prefix):
        tail = url[len(prefix):]
        candidates.extend([
            f'http://ports.ubuntu.com/ubuntu-ports/{tail}',
            f'https://mirrors.edge.kernel.org/ubuntu-ports/{tail}',
            f'https://mirrors.ocf.berkeley.edu/ubuntu-ports/{tail}',
        ])
    return candidates


def fetch(name, pin, folder):
    path = folder / pin['url'].rsplit('/', 1)[1]
    if path.exists() and sha(path.read_bytes()) == pin['sha256']:
        return path
    last_err = None
    for candidate in fetch_candidates(pin['url']):
        for attempt in range(3):
            req = urllib.request.Request(candidate, headers={'User-Agent': 'curl/8.5.0', 'Accept': '*/*'})
            try:
                with urllib.request.urlopen(req, timeout=120) as reply:
                    data = reply.read()
                if sha(data) != pin['sha256']:
                    raise SystemExit(f'{name}: sha256 mismatch from {candidate}')
                path.write_bytes(data)
                return path
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = f'{candidate}: {exc}'
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
    raise SystemExit(f'{name}: failed to download ({last_err})')


def run(*command, **options):
    subprocess.run([str(word) for word in command], check=True, **options)


def cpio(folder):
    """The folder as a newc archive that only depends on what is in it."""
    out, paths = bytearray(), [Path('.')] + sorted(p.relative_to(folder) for p in folder.rglob('*'))

    def add(name, mode, data=b'', links=1, number=0):
        raw = name.encode() + b'\0'
        out.extend(b'070701' + b''.join(b'%08X' % v for v in (number, mode, 0, 0, links, 0, len(data), 0, 0, 0, 0, len(raw), 0)) + raw)
        out.extend(bytes(-len(out) % 4) + data + bytes(-len(data) % 4))
    for number, path in enumerate(paths, 1):
        real = folder / path
        if real.is_symlink():
            add(str(path), 0o120777, os.readlink(real).encode(), number=number)
        elif real.is_dir():
            add(str(path), 0o040755, links=2, number=number)
        else:
            add(str(path), 0o100000 | (0o755 if os.access(real, os.X_OK) else 0o644), real.read_bytes(), number=number)
    add('TRAILER!!!', 0)
    return bytes(out)


def packed(data, level=19):
    return subprocess.run(['zstd', '-q', f'-{level}', '-T0', '-c'], input=data, capture_output=True, check=True).stdout


def unpack_cpio(data, folder, wanted):
    at = 0
    while data[at:at + 6] == b'070701':
        fields = [int(data[at + 6 + 8 * i:at + 14 + 8 * i], 16) for i in range(13)]
        name = data[at + 110:at + 110 + fields[11] - 1].decode()
        body = at + 110 + fields[11]
        body += -body % 4
        at = body + fields[6]
        at += -at % 4
        if not wanted(name):
            continue
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if fields[1] >> 12 == 8:
            path.write_bytes(data[body:body + fields[6]])
        elif fields[1] >> 12 == 10:
            path.unlink(missing_ok=True)
            path.symlink_to(data[body:body + fields[6]].decode())


def expand(pattern):
    if '{' not in pattern:
        return [pattern]
    head, rest = pattern.split('{', 1)
    names, tail = rest.split('}', 1)
    return [head + name + tail for name in names.split(',')]


def root(work, files, edk2, ubuntu_ramdisk):
    """The installer's file system."""
    top = work / 'root'
    shutil.rmtree(top, ignore_errors=True)
    (top / 'usr/bin').mkdir(parents=True)
    for name in ('bin', 'sbin', 'lib'):
        (top / 'usr' / name).mkdir(exist_ok=True)
        (top / name).symlink_to('usr/' + name)
    for name, path in files.items():
        if name.startswith('deb.'):
            run('dpkg-deb', '--fsys-tarfile', path, stdout=open(work / 'deb.tar', 'wb'))
            run('tar', '-C', top, '--keep-directory-symlink', '--no-same-owner', '-xf', work / 'deb.tar')
    for pattern in UNUSED:
        for name in expand(pattern):
            if (top / name).is_dir() and not (top / name).is_symlink():
                shutil.rmtree(top / name)
            else:
                (top / name).unlink(missing_ok=True)
    applets = ('sh mount umount mkdir sleep echo cat ls ip udhcpc setsid stty blockdev dmesg ln rm cp mv ps kill grep sed head tail hexdump vi less top free df du '
               'date sync uname test [ true false tr cut wc find sort xxd dd chmod reboot poweroff').split()
    box = next(p for p in (top / 'usr/bin/busybox', top / 'bin/busybox') if p.exists())
    for name in sorted(applets):
        if not (top / 'usr/bin' / name).exists() and not (top / 'usr/sbin' / name).exists():
            (top / 'usr/bin' / name).symlink_to(box.name)
    (top / 'usr/bin/python3').unlink(missing_ok=True)
    (top / 'usr/bin/python3').symlink_to('python3.12')
    # Certificates as one file, where OpenSSL looks for them.
    certificates = sorted((top / 'usr/share/ca-certificates').rglob('*.crt'))
    (top / 'usr/lib/ssl').mkdir(parents=True, exist_ok=True)
    (top / 'usr/lib/ssl/cert.pem').unlink(missing_ok=True)
    (top / 'usr/lib/ssl/cert.pem').write_bytes(b'\n'.join(p.read_bytes().strip() for p in certificates) + b'\n')
    shutil.rmtree(top / 'usr/share/ca-certificates')
    unpack_cpio(ubuntu_ramdisk, top / 'usr', lambda name: name.startswith(tuple('lib/firmware/' + part for part in FIRMWARE)))
    radio = top / 'usr/lib/firmware/updates/ath11k/WCN6855'      # the same files for both revisions of the chip
    for path in sorted((radio / 'hw2.1').iterdir()):
        if path.read_bytes() == (radio / 'hw2.0' / path.name).read_bytes():
            path.unlink()
            path.symlink_to(f'../hw2.0/{path.name}')
    for name in ('proc', 'sys', 'dev', 'run', 'tmp', 'etc'):
        (top / name).mkdir(exist_ok=True)
    (top / 'etc/resolv.conf').symlink_to('/run/resolv.conf')
    (top / 'etc/passwd').write_text('root:x:0:0:root:/run:/bin/sh\n')
    (top / 'etc/group').write_text('root:x:0:\n')
    (top / 'etc/hosts').write_text('127.0.0.1 localhost\n')
    (top / 'etc/nsswitch.conf').write_text('hosts: files dns\n')
    # The installer itself, in the layout of the repository.
    for name in ('installer/tablet', 'installer/udhcpc.script', 'scripts/start_image.py'):
        target = top / 'opt/installer' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if (REPO / name).is_dir():
            shutil.copytree(REPO / name, target, ignore=shutil.ignore_patterns('__pycache__'))
        else:
            shutil.copy(REPO / name, target)
    shutil.copy(REPO / 'installer/udhcpc.script', top / 'etc/udhcpc.script')
    (top / 'etc/udhcpc.script').chmod(0o755)
    shutil.copy(REPO / 'installer/init', top / 'init')
    (top / 'init').chmod(0o755)
    # The interface, its letters, and the compressor of the firmware's payload.
    source = work / 'lvgl'
    if not source.exists():
        with zipfile.ZipFile(files['lvgl']) as archive:
            archive.extractall(source)
    out = work / 'ui'
    out.mkdir(exist_ok=True)
    run('make', '-s', '-f', REPO / 'installer/ui/Makefile', f'-j{os.cpu_count()}', f'LVGL={next(source.iterdir())}', f'CJSON={files["cjson"].parent}', f'OUT={out}',
        f'CC={CROSS}gcc', 'FLAGS=-DUI_DEVICE', 'LINK=-static -s')
    shutil.copy(out / 'installer-ui', top / 'usr/bin/installer-ui')
    chars = set(range(0x20, 0x7f)) | set(range(0xa0, 0x180)) | set(range(0x2010, 0x2027)) | set(range(0x3000, 0x3100)) | set(range(0xff00, 0xff66))
    for first in range(0xa1, 0xf8):
        for second in range(0xa1, 0xff):
            chars.update(map(ord, bytes([first, second]).decode('gb2312', 'ignore')))
    (work / 'letters').write_text('\n'.join(f'U+{c:04X}' for c in sorted(chars)))
    run(sys.executable, '-m', 'fontTools.subset', files['font'], f'--unicodes-file={work / "letters"}', f'--output-file={top / "opt/installer/ui.otf"}',
        '--no-hinting', '--desubroutinize', '--layout-features=', '--name-IDs=')
    tools = edk2 / 'BaseTools/Source/C'
    run(CROSS + 'gcc', '-O2', '-w', '-static', '-s', '-fshort-wchar', '-ffunction-sections', '-Wl,--gc-sections', '-o', top / 'usr/bin/TianoCompress',
        *(f'-I{folder}' for folder in (edk2 / 'MdePkg/Include/AArch64', edk2 / 'MdePkg/Include', tools / 'Include', tools / 'Common', tools / 'Include/Common')),
        *(tools / name for name in EDK2))
    return top


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--pack', type=Path, required=True)
    parser.add_argument('--edk2', type=Path, required=True)
    parser.add_argument('--inputs', type=Path)
    parser.add_argument('--work', type=Path, default=REPO / 'build/installer')
    parser.add_argument('--level', type=int, default=19, help='of zstd; a lower one for a quick try')
    parser.add_argument('--changes', default='', help='what is new, in a line or two: the page that offers this version to an older one shows it')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    inputs = args.inputs or args.work / 'inputs'
    inputs.mkdir(parents=True, exist_ok=True)
    pins = tomllib.loads((REPO / 'installer/inputs.toml').read_text())
    pins = {**{k: v for k, v in pins.items() if k != 'deb'}, **{f'deb.{k}': v for k, v in pins['deb'].items()}}
    with ThreadPoolExecutor(3) as pool:
        files = dict(zip(pins, pool.map(lambda name: fetch(name, pins[name], inputs), pins)))

    page, kernel, ramdisk, dtb, _ = start_image.boot_parts(files['ubuntu'].read_bytes())
    image = start_image.gunzip(kernel)[0]
    ramdisk = subprocess.run(['zstd', '-dcq'] if ramdisk[:4] == b'\x28\xb5\x2f\xfd' else ['gzip', '-dc'], input=ramdisk, capture_output=True, check=True).stdout
    top = root(args.work, files, args.edk2, ramdisk)

    tree = args.work / 'installer.dtb'
    tree.write_bytes(dtb)
    run('fdtput', '-t', 's', tree, '/chosen', 'bootargs', LINE)
    initrd = packed(cpio(top), args.level)
    pack = args.work / 'pack'
    shutil.rmtree(pack, ignore_errors=True)
    shutil.copytree(args.pack, pack / 'pack')
    pack /= 'pack'
    (pack / 'linux.gz').write_bytes(gzip.compress(image, 9, mtime=0))
    (pack / 'installer.dtb').write_bytes(start_image.tree_with_room(tree.read_bytes()))
    run(REPO / 'scripts/build-start-stage.sh', pack / 'start.bin')
    info = json.loads((pack / 'pack.json').read_text())
    info['environment'] = dict(image=len(image), initrd=len(initrd), initrd_sha256=sha(initrd), cmdline=LINE)
    for name in ('linux.gz', 'installer.dtb', 'start.bin'):
        info['files'][name] = sha((pack / name).read_bytes())
    (pack / 'pack.json').write_text(json.dumps(info, indent=1, sort_keys=True) + '\n')
    both = initrd + packed(cpio(pack.parent), args.level)

    tree = tree.read_bytes()
    head = bytearray(page)
    struct.pack_into('<I', head, 8, len(kernel))
    struct.pack_into('<I', head, 16, len(both))
    struct.pack_into('<I', head, 1648, len(tree))
    out = b''.join(part + bytes(-len(part) % 4096) for part in (bytes(head), kernel, both, tree))
    if start_image.boot_parts(out)[1:4] != (kernel, both, tree):
        raise SystemExit('the image does not read back as it was put together')
    args.output.write_bytes(out)
    about = dict(version=info['version'], size=len(out), sha256=sha(out), changes=args.changes)
    args.output.with_suffix('.json').write_text(json.dumps(about, indent=1, ensure_ascii=False) + '\n')
    print(f'{args.output}: {len(out)} bytes, sha256 {about["sha256"]}\n  Linux {len(kernel)}, its files {len(initrd)}, the pack {len(both) - len(initrd)}')


if __name__ == '__main__':
    main()
