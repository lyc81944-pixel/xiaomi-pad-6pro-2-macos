"""The public sources of the Wi-Fi (Linux v7.0.14 and UniXNU/Ath12kWifi), fetched once at pinned commits and prepared for the two
scripts that build from them: build-liuqin-ath11k.py and build-wifi-userspace.py."""
import os
from pathlib import Path
import subprocess
import sys

# In the board's repository rather than the build tree: the supplicant is built from the repository, the kernel's part in the tree.
CACHE = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve() / '.cache/liuqin-wifi'
# Name: repository, commit, the directories needed (None: all).
SOURCES = {
    # v7.0.14 of the stable tree
    'linux': ('https://github.com/gregkh/linux.git', '458c6079fc1d41d564c37679c8ace02cd83ee817',
              ['drivers/net/wireless/ath', 'drivers/bus/mhi', 'include']),   # the rest is added by Ath12kWifi's fetch-sources.py
    'Ath12kWifi': ('https://github.com/UniXNU/Ath12kWifi.git', '247804bdb864f8ac7c7f3f105ed00954ebaae171', None),
}


def fetch(name):
    """The pinned tree of SOURCES, fetched once and unchanged."""
    url, commit, paths = SOURCES[name]
    tree = CACHE / name

    def git(*args):
        return subprocess.run(['git', '-C', str(tree), *args], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    if not (tree / '.git').is_dir():
        tree.mkdir(parents=True, exist_ok=True)
        git('init', '-q')
        git('remote', 'add', 'origin', url)
    if subprocess.run(['git', '-C', str(tree), 'rev-parse', '-q', '--verify', 'HEAD'], stdout=subprocess.PIPE,
                      text=True).stdout.strip() != commit:
        print(f'Fetching {url} {commit[:12]}')
        git('fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', commit)
        if paths:
            git('sparse-checkout', 'set', *paths)
        git('checkout', '-q', '--detach', commit)
    # Linux has netfilter headers whose names differ in case only: one of each pair is missing on a Mac's file system. Not used here.
    if git('status', '--porcelain', '--', '.', ':!include/uapi/linux/netfilter*'):
        raise SystemExit(f'{tree}: changed since it was fetched')
    return tree


def run_shared(shared, *args):
    """One of Ath12kWifi's own tools, without leaving Python's caches in its tree: fetch() would take them for changes."""
    r = subprocess.run([str(a) for a in args], cwd=shared, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f'Ath12kWifi {args[1]} failed:\n{(r.stdout + r.stderr)[-3000:]}')


def prepare_shared():
    """Ath12kWifi with everything its general part is built from: its own scripts check the locked sources and lay out out/."""
    shared = fetch('Ath12kWifi')
    fetch('linux')
    deps = shared / 'deps'
    deps.mkdir(exist_ok=True)
    if not (deps / 'linux').exists():
        (deps / 'linux').symlink_to('../../linux')
    run_shared(shared, sys.executable, 'tools/fetch-sources.py')
    run_shared(shared, 'bash', 'tools/pin-headers.sh')
    # apply-os-patches.py puts its copy of init.c into this directory; build-liuqin-ath11k.py stages the other MHI files.
    (shared / 'out/mhi-src').mkdir(parents=True, exist_ok=True)
    for tool in ('apply-os-patches', 'prepare-mac80211', 'prepare-crypto', 'prepare-cfg80211-native', 'prepare-cfg80211-events'):
        run_shared(shared, sys.executable, f'tools/{tool}.py')
        if tool == 'prepare-mac80211':
            run_shared(shared, sys.executable, f'tools/{tool}.py', '--subsystem', 'cfg80211')
    return shared
