# SPDX-License-Identifier: BSD-2-Clause-Patent
"""The firmware's payload inside the macOS boot image: a FAT32 volume with the kernel, the device tree and the data seed, stored in chunks of
1 MiB that are compressed one by one (UNXNFAT1, scripts/unixnu/ramdisk.py of UniXNU). Here the installer puts this tablet's own parts in."""
import os
import re
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from disk import need

MAGIC, CHUNK = b'UNXNFAT1', 1 << 20
SEED, TREE = 'EFI/UniXNU/Payloads/scratch-data.img', 'EFI/UniXNU/Payloads/kernel.macho.adt'
CONFIG = 'EFI/UniXNU/unixnu.toml'
TOOL = 'TianoCompress'


def _run(option, data, folder, number):
    source, target = Path(folder, f'{number}.in'), Path(folder, f'{number}.out')
    source.write_bytes(data)
    subprocess.run([TOOL, option, '--uefi', '-q', '-o', target, source], check=True, capture_output=True)
    out = target.read_bytes()
    source.unlink()
    target.unlink()
    return out


def ready():
    data = b'the compressor works' * 99
    with tempfile.TemporaryDirectory(dir='/tmp') as folder:
        need(_run('-d', _run('-e', data, folder, 0), folder, 1) == data, 'the compressor does not work')


def encode(volume, report=lambda done, total: None):
    """The volume as the firmware reads it."""
    chunks = [bytes(volume[at:at + CHUNK]) for at in range(0, len(volume), CHUNK)]
    out = bytearray(struct.pack('<8sQII', MAGIC, len(volume), CHUNK, len(chunks)) + bytes(8 * len(chunks)))
    known = {}
    with tempfile.TemporaryDirectory(dir='/tmp') as folder, ThreadPoolExecutor(os.cpu_count()) as pool:
        for number, data in enumerate(chunks):
            if data not in known:
                known[data] = pool.submit(_run, '-e', data, folder, number)
        for number, data in enumerate(chunks):
            packed = known[data].result()
            struct.pack_into('<II', out, 24 + 8 * number, len(out), len(packed))
            out += packed + bytes(-len(packed) % 8)
            report(number + 1, len(chunks))
    return bytes(out)


def decode(data):
    magic, size, chunk, count = struct.unpack_from('<8sQII', data)
    need(magic == MAGIC and chunk == CHUNK and count == -(-size // CHUNK) and count <= 1024, 'the payload is damaged')
    with tempfile.TemporaryDirectory(dir='/tmp') as folder, ThreadPoolExecutor(os.cpu_count()) as pool:
        def one(number):
            at, length = struct.unpack_from('<II', data, 24 + 8 * number)
            plain = _run('-d', data[at:at + length], folder, number)
            need(len(plain) == min(CHUNK, size - number * CHUNK), 'the payload is damaged')
            return plain
        return b''.join(pool.map(one, range(count)))


def split(raw):
    """(what is in front of the payload, the payload) of the macOS part of a boot image."""
    at = raw.find(MAGIC, 0x100000)
    while at > 0:
        size, chunk, count = struct.unpack_from('<QII', raw, at + 8)
        if chunk == CHUNK and count == -(-size // CHUNK) and count <= 1024:
            return raw[:at], raw[at:]
        at = raw.find(MAGIC, at + 1)
    need(False, 'this boot image has no payload')


def join(front, payload):
    raw = bytearray(front + payload + bytes(-len(payload) % 4096))
    need(raw[56:60] == b'ARM\x64', 'the firmware does not start like a kernel')
    struct.pack_into('<Q', raw, 16, len(raw))
    return bytes(raw)


class Fat:
    """Reading and replacing files of a FAT32 volume held in memory."""

    def __init__(self, volume):
        self.v = bytearray(volume)
        self.sector, per, reserved, self.fats = struct.unpack_from('<HBHB', self.v, 11)
        self.fat_bytes = struct.unpack_from('<I', self.v, 36)[0] * self.sector
        self.root = struct.unpack_from('<I', self.v, 44)[0]
        self.info = struct.unpack_from('<H', self.v, 48)[0] * self.sector
        self.cluster, self.fat = per * self.sector, reserved * self.sector
        self.data = self.fat + self.fats * self.fat_bytes
        total = struct.unpack_from('<I', self.v, 32)[0] * self.sector
        need(self.v[82:87] == b'FAT32' and self.sector == 512 and self.cluster and total <= len(self.v), 'the payload is not the expected volume')
        self.count = (total - self.data) // self.cluster + 2

    def _next(self, number, value=None):
        at = self.fat + 4 * number
        if value is None:
            return struct.unpack_from('<I', self.v, at)[0] & 0x0fffffff
        for copy in range(self.fats):
            struct.pack_into('<I', self.v, at + copy * self.fat_bytes, value)

    def _chain(self, number):
        out = []
        while 2 <= number < self.count:
            out.append(number)
            need(len(out) < self.count, 'the payload is damaged')
            number = self._next(number)
        return out

    def _place(self, number):
        return self.data + (number - 2) * self.cluster

    def _find(self, path):
        """Where the directory entry of PATH is."""
        folder = self.root
        parts = path.split('/')
        for depth, wanted in enumerate(parts):
            long, found = {}, None
            for number in self._chain(folder):
                for at in range(self._place(number), self._place(number) + self.cluster, 32):
                    entry = self.v[at:at + 32]
                    if entry[0] in (0, 0xe5):
                        long = {}
                    elif entry[11] == 15:
                        long[entry[0] & 63] = entry[1:11] + entry[14:26] + entry[28:32]
                    else:
                        name = b''.join(long[i] for i in sorted(long)).decode('utf-16-le').split('\0')[0]
                        base, ext = entry[:8].decode('latin-1').rstrip(), entry[8:11].decode('latin-1').rstrip()
                        long = {}
                        if wanted.lower() in (name.lower(), (base + ('.' + ext if ext else '')).lower()):
                            found = at
            need(found is not None, f'the payload has no {path}')
            if depth == len(parts) - 1:
                return found
            folder = self._first(found)

    def _first(self, at):
        return struct.unpack_from('<H', self.v, at + 20)[0] << 16 | struct.unpack_from('<H', self.v, at + 26)[0]

    def read(self, path):
        at = self._find(path)
        size = struct.unpack_from('<I', self.v, at + 28)[0]
        data = b''.join(self.v[self._place(n):self._place(n) + self.cluster] for n in self._chain(self._first(at)))
        need(len(data) >= size, 'the payload is damaged')
        return bytes(data[:size])

    def write(self, path, data):
        at = self._find(path)
        for number in self._chain(self._first(at)):
            self._next(number, 0)
            self.v[self._place(number):self._place(number) + self.cluster] = bytes(self.cluster)
        wanted, free = -(-len(data) // self.cluster), []
        for number in range(2, self.count):
            if len(free) == wanted:
                break
            if not self._next(number):
                free.append(number)
        need(len(free) == wanted, 'the payload has no room for the data seed')
        for index, number in enumerate(free):
            self._next(number, free[index + 1] if index + 1 < wanted else 0x0fffffff)
            part = data[index * self.cluster:(index + 1) * self.cluster]
            self.v[self._place(number):self._place(number) + len(part)] = part
        first = free[0] if free else 0
        struct.pack_into('<H', self.v, at + 20, first >> 16)
        struct.pack_into('<H', self.v, at + 26, first & 0xffff)
        struct.pack_into('<I', self.v, at + 28, len(data))
        if self.info and self.v[self.info:self.info + 4] == b'RRaA':
            struct.pack_into('<II', self.v, self.info + 488, 0xffffffff, 0xffffffff)


def property_at(tree, name):
    """Offset and size of the only property NAME of an Apple device tree (32-byte names, then a size)."""
    key = name.encode().ljust(32, b'\0')
    at = tree.find(key)
    need(at >= 0 and tree.find(key, at + 1) < 0, f'the device tree has no single {name}')
    return at + 36, struct.unpack_from('<I', tree, at + 32)[0] & 0x7fffffff


def number_of(tree):
    at, size = property_at(tree, 'unique-chip-id')
    need(size == 8, 'the device number has the wrong size')
    return int.from_bytes(tree[at:at + 8], 'little')


def with_number(tree, number):
    """The device tree with this tablet's own number and fresh random bytes for the kernel."""
    tree = bytearray(tree)
    at, size = property_at(tree, 'unique-chip-id')
    need(size == 8 and 0 < number < 1 << 64, 'the device number has the wrong size')
    tree[at:at + 8] = number.to_bytes(8, 'little')
    at, size = property_at(tree, 'random-seed')
    tree[at:at + size] = os.urandom(size)
    return bytes(tree)


def with_kernel_args(config_bytes, overrides):
    """安全替换 EFI/UniXNU/unixnu.toml 中所有 args = "..." 行的指定内核参数，并校验 1000 字节上限。"""
    if not overrides:
        return config_bytes
    text = config_bytes.decode('utf-8')
    replaced = 0

    def patch_line(match):
        nonlocal replaced
        prefix, body, suffix = match.group(1), match.group(2), match.group(3)
        tokens = body.split()
        out = []
        seen = set()
        for token in tokens:
            key = token.split('=', 1)[0]
            if key in overrides:
                if key not in seen:
                    val = overrides[key]
                    out.append(key if val is None else f'{key}={val}')
                    seen.add(key)
            else:
                out.append(token)
        for key, val in overrides.items():
            if key not in seen:
                out.append(key if val is None else f'{key}={val}')
        line = ' '.join(out)
        need(len(line.encode('ascii')) <= 1000, 'the kernel command line exceeds 1000 bytes')
        replaced += 1
        return f'{prefix}{line}{suffix}'

    updated = re.sub(r'^(args\s*=\s*")([^"]*)(")$', patch_line, text, flags=re.MULTILINE)
    need(replaced > 0, 'EFI/UniXNU/unixnu.toml has no args entry to update')
    return updated.encode('utf-8')

