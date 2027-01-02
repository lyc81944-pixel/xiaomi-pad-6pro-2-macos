#!/usr/bin/env python3
"""Host check of what LiuqinWifiPlatform.cpp leaves in the device tree: /chosen mac-address-wifi0 and /arm-io/wlan local-mac-address are
en0's address on macOS, and the fixed one on iPadOS. The functions are cut out of the driver and run on stand-ins for the registry."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'drivers/LiuqinWifi/LiuqinWifiPlatform.cpp').read_text()


def cut(start, end):
    if source.count(start) != 1:
        raise SystemExit(f'FAIL: {start!r} is in the driver {source.count(start)} times')
    at = source.index(start)
    return source[at:source.index(end, at)]


publish = cut('void publishMacDT(', 'void worker(void *,wait_result_t) {')
first = cut('void worker(void *,wait_result_t) {', ' native_wifi_stats[0] = 1;')

PROGRAM = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>
using wait_result_t = int;
static int current_thread() { return 0; }
static void thread_set_thread_name(int, const char *) {}
static int gIODTPlane;
static std::map<std::string, std::map<std::string, std::vector<uint8_t>>> tree;
static int held;
struct IORegistryEntry {
    std::string path;
    static IORegistryEntry *fromPath(const char *p, int) {
        if (!tree.count(p)) return nullptr;
        ++held;
        return new IORegistryEntry{p};
    }
    bool setProperty(const char *k, void *v, unsigned n) {
        const uint8_t *b = static_cast<const uint8_t *>(v);
        tree[path][k].assign(b, b + n);
        return true;
    }
    void release() { --held; delete this; }
};
static const uint8_t en0[6] = {0x02, 0x11, 0x22, 0x33, 0x44, 0x55};
extern "C" void sheng_ethernet_radio_address(uint8_t out[6]) { memcpy(out, en0, 6); }
''' + publish + first + r'''}
int main() {
    const std::vector<uint8_t> own(en0, en0 + 6), fixed{0x00, 0x03, 0x7f, 0x12, 0xbe, 0x80};
    const auto &want = XNU_TARGET_OS_OSX ? own : fixed;
    worker(nullptr, 0);                      // no such nodes: nothing happens
    assert(tree.empty() && !held);
    tree["/chosen"]["unique-chip-id"] = {1};
    worker(nullptr, 0);                      // a tree without the radio's node
    assert(tree["/chosen"]["mac-address-wifi0"] == want && tree.size() == 1 && !held);
    tree["/arm-io/wlan"];
    worker(nullptr, 0);
    assert(tree["/chosen"].size() == 2 && tree["/chosen"]["mac-address-wifi0"] == want);
    assert(tree["/arm-io/wlan"].size() == 1 && tree["/arm-io/wlan"]["local-mac-address"] == want && !held);
}
'''

with tempfile.TemporaryDirectory() as folder:
    work = Path(folder)
    (work / 'check.cpp').write_text(PROGRAM)
    for macos in (1, 0):
        program = work / f'check{macos}'
        subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-g', '-Wall', '-Wextra', '-fsanitize=address,undefined',
                        f'-DXNU_TARGET_OS_OSX={macos}', str(work / 'check.cpp'), '-o', str(program)], check=True)
        subprocess.run([str(program)], check=True, env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=0'})
print("PASS: the device tree has en0's address on macOS and the fixed one on iPadOS")
