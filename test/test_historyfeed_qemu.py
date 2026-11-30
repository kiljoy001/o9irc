#!/usr/bin/env python3
"""Exercise the history manifest writer on a real 9front file server.

Runs HistoryAtomicRaw and openManifest in the guest:
  A  replace over an existing manifest (the 9front fallback when the server
     refuses a rename over an existing name)
  B  write where the old name is absent
  C  adopt a lone manifest.tab.tmp

Run against an existing VM with O9IRC_VM_VTFS, O9IRC_HOST_ADDR and
O9IRC_VM_VTFS_TOKEN_FILE, or with a local image argument as the other QEMU
tests do.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_historyfeed_qemu.py /path/to/9front-with-o9c.img")
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")

STAGED = (
    ("historymeta.o9", ROOT / "historymeta.o9"),
    ("historyfeed.o9", ROOT / "historyfeed.o9"),
    ("historyfeed_vm.o9", ROOT / "test/historyfeed_vm.o9"),
)


def require(condition, message, output=""):
    if not condition:
        detail = "\n" + output if output else ""
        raise RuntimeError(message + detail)


def find_row(log, prefix):
    for line in log.splitlines():
        if line.startswith(prefix):
            return line.strip()
    return None


def main():
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:04", "o9irc-hfvm-")
    try:
        for name, path in STAGED:
            guest.stage(name, path)
        guest.start()
        guest.prepare([name for name, _ in STAGED], ARCH)
        build = guest.run("o9build /tmp/historyfeed_vm.o9", 300)
        if "built /tmp/historyfeed_vm" not in build:
            raise RuntimeError("o9build failed:\n" + build)

        guest.run("/tmp/historyfeed_vm >/tmp/historyfeed_vm.log >[2=1]", 300)
        require(guest.last_status == "", "historyfeed_vm exited with "
                f"status {guest.last_status!r}", guest.log_tail())
        log = guest.run("cat /tmp/historyfeed_vm.log", 30)

        a = find_row(log, "A ")
        b = find_row(log, "B ")
        c = find_row(log, "C ")
        require(a == "A create=1 replace=1 match=1 tmp=0",
                f"replace over existing manifest failed: {a!r}", log)
        require(b == "B write=1 match=1 tmp=0",
                f"write with no old name failed: {b!r}", log)
        require(c == "C write=1 match=1 main=1 tmp=0",
                f"lone tmp adoption failed: {c!r}", log)
        require("DONE" in log.splitlines(), "guest test did not reach DONE", log)
        print("HISTFEED VM PASS (replace, absent, adopt)")
    finally:
        guest.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
