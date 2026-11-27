#!/usr/bin/env python3
"""Check the drawrec display adapter without a VM or drawsrv.

The fake guest records every rc line and reports success.  Display is
created with start_server=False, the documented way to check the mount,
wrap, and unmount lines locally.  Run with python3 -I; O9IRC_DRAWREC
defaults to the read-only harness copy in .drawrec-ref.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("O9IRC_DRAWREC", str(ROOT / ".drawrec-ref"))
import drawrec_display


class FakeGuest:
    """Record rc lines and report success, like RemoteVtfsGuest.run."""

    def __init__(self, root="/tmp/o9irc-fake"):
        self.root = root
        self.host_addr = "127.0.0.1"
        self.last_status = ""
        self.lines = []

    def run(self, command, timeout=60):
        self.lines.append(command)
        self.last_status = ""
        return ""


def main():
    guest = FakeGuest()
    display = drawrec_display.Display(guest, ROOT / "test" / "no-such-workdir",
                                      port=17010, start_server=False)
    assert display.server is None, "start_server=False must not start drawsrv"
    display.start()
    mnt = guest.root + "/drawrec/mnt"
    expected = display.harness.mount_rc(guest.host_addr, 17010, mnt)
    assert guest.lines == expected, "mount lines differ: %r" % (guest.lines,)
    assert display.mnt == mnt, "mount point is %s" % display.mnt
    wrapped = display.wrap("/tmp/pack_probe")
    assert wrapped == ("@{rfork n; bind -b %s /dev; /tmp/pack_probe}" % mnt), wrapped
    summary = display.stop()
    unmount = display.harness.cleanup_rc(mnt)[-1]
    assert guest.lines[-1] == unmount, "no unmount line: %r" % (guest.lines[-1],)
    assert summary["shots"] is None and summary["log"] is None, summary
    count = len(guest.lines)
    assert display.stop() == summary, "second stop changed the summary"
    assert len(guest.lines) == count, "second stop ran more commands"
    print("PASS: drawrec display mount, wrap, and stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
