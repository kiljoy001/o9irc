#!/usr/bin/env python3
"""Check HistoryStore delta blocks on a real 9front file server.

Staged for the next vm5 pass; it is not part of the host-only run.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_historydelta_qemu.py /path/to/9front-with-o9c.img")
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")

STAGED = (
    ("historymeta.o9", ROOT / "historymeta.o9"),
    ("historyfeed.o9", ROOT / "historyfeed.o9"),
    ("historystore.o9", ROOT / "historystore.o9"),
    ("historydelta_vm.o9", ROOT / "test/historydelta_vm.o9"),
)


def main():
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:05", "o9irc-hdvm-")
    try:
        for name, path in STAGED:
            guest.stage(name, path)
        guest.start()
        guest.prepare([name for name, _ in STAGED], ARCH)
        build = guest.run("o9build /tmp/historydelta_vm.o9", 300)
        if "built /tmp/historydelta_vm" not in build:
            raise RuntimeError("o9build failed:\n" + build)
        guest.run("/tmp/historydelta_vm >/tmp/historydelta_vm.log >[2=1]", 300)
        if guest.last_status != "":
            raise RuntimeError("historydelta_vm exited with status "
                               f"{guest.last_status!r}\n{guest.log_tail()}")
        log = guest.run("cat /tmp/historydelta_vm.log", 30)
        row = next((line.strip() for line in log.splitlines()
                    if line.startswith("D ")), None)
        if row != "D open=1 a=1 b=1 start=0 count=2 bytes=60 verify=1 rebuild=1":
            raise RuntimeError(f"delta rebuild failed: {row!r}\n{log}")
        if "DONE" not in log.splitlines():
            raise RuntimeError("delta guest test did not reach DONE\n" + log)
        print("HISTDELTA VM PASS (two deltas, rebuild)")
    finally:
        guest.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
