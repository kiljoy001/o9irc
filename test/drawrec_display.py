#!/usr/bin/env python3
"""A drawrec display for the o9irc GUI tests on a remote VM.

drawrec is a separate checkout named by O9IRC_DRAWREC.  This adapter knows
only how to mount its server in the guest and how to ask the harness for
stills, replay verification, and video; every drawing and recording detail
stays in drawrec's harness/drawrec.py.
"""

import collections
import hashlib
import importlib.util
import os
import re
import subprocess
import time

# Read once: O9IRC_DRAWREC_PORT selects the port drawsrv binds to the guest.
DEFAULT_PORT = int(os.environ.get("O9IRC_DRAWREC_PORT") or 17010)
MNT = "drawrec/mnt"


def checkout(path=None):
    """The drawrec checkout from PATH or O9IRC_DRAWREC."""
    return path or os.environ.get("O9IRC_DRAWREC")


def harness_path(repo):
    """Locate drawrec.py in a checkout or in a bare copy of the harness.

    A checkout holds harness/drawrec.py.  .drawrec-ref keeps a flat copy of
    the harness, so a directory that is itself the harness directory is
    accepted too.
    """
    for path in (os.path.join(repo, "harness", "drawrec.py"),
                 os.path.join(repo, "drawrec.py")):
        if os.path.isfile(path):
            return os.path.abspath(path)
    raise RuntimeError("%s does not contain harness/drawrec.py" % repo)


def outdir():
    """Where a run keeps its stills, log and videos.

    O9IRC_DRAWREC_OUT if set, else a new directory under the drawrec
    checkout's git-ignored .scratch/o9irc.  Not the guest's work directory,
    which is removed when the guest stops.
    """
    out = os.environ.get("O9IRC_DRAWREC_OUT")
    if not out:
        out = os.path.join(checkout(), ".scratch", "o9irc",
                           time.strftime("%Y%m%d-%H%M%S") + "-%d" % os.getpid())
    os.makedirs(out, exist_ok=True)
    return out


def enabled():
    """True when O9IRC_DRAWREC names a usable drawrec checkout."""
    repo = checkout()
    if not repo:
        return False
    try:
        harness_path(repo)
    except RuntimeError:
        return False
    return os.path.isfile(os.path.join(repo, "devsrv", "drawsrv"))


def _import(repo):
    path = harness_path(repo)
    spec = importlib.util.spec_from_file_location("o9irc_drawrec_harness", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot import %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def count_records(repo, log):
    """Record counts by type letter from replay/drawrecdump on LOG."""
    dump = os.path.join(repo, "replay", "drawrecdump")
    out = subprocess.run([dump, str(log)], check=True, capture_output=True,
                         text=True, timeout=120).stdout
    counts = collections.Counter()
    for line in out.splitlines():
        match = re.match(r"^\d+\.\d+ (\w) ", line)
        if match:
            counts[match.group(1)] += 1
    return dict(counts)


def check_drawn(counts, shots):
    """Return the reasons a run did not really draw, empty when it did.

    COUNTS is count_records' result and SHOTS the list of still paths.  A
    run needs an N record (a client opened /dev/draw) and a D record (it
    sent draw data), and its stills must not all be the same bytes: stills
    that all match are drawterm's empty console.  When a still called
    blank.ppm was taken before any probe ran, some other still must differ
    from it.
    """
    problems = []
    for kind, what in (("N", "a client opening /dev/draw"),
                       ("D", "draw data")):
        if not counts.get(kind):
            problems.append("no %s record: the log has no %s (counts %r)" %
                            (kind, what, counts))
    digests = {}
    for path in shots:
        with open(path, "rb") as fh:
            digests[path] = hashlib.md5(fh.read()).hexdigest()
    if not digests:
        problems.append("no stills were taken")
    elif len(set(digests.values())) == 1:
        problems.append("all %d stills are identical (md5 %s)" %
                        (len(digests), next(iter(digests.values()))))
    blank = [d for p, d in digests.items()
             if os.path.basename(p) == "blank.ppm"]
    if blank and all(d == blank[0] for p, d in digests.items()):
        problems.append("no still differs from blank.ppm")
    return problems


class Display:
    """A drawsrv on the host, mounted in the guest for the GUI probes.

    Display(guest, workdir, port=DEFAULT_PORT, size="1024x768").  start()
    imports drawrec's harness from O9IRC_DRAWREC, starts Server on
    guest.host_addr:port, and runs drawrec.mount_rc at guest.root/drawrec/mnt
    through guest.run.  start_server=False skips drawsrv for the local unit
    test; start() still emits the mount lines and stop() still unmounts.
    stop() is safe after a partial start and more than once.
    """

    def __init__(self, guest, workdir, port=DEFAULT_PORT, size="1024x768",
                 start_server=True):
        self.guest = guest
        self.workdir = os.path.abspath(str(workdir))
        self.port = int(port)
        self.size = size
        self.start_server = start_server
        self.repo = checkout()
        if not self.repo:
            raise RuntimeError("O9IRC_DRAWREC is not set")
        self.harness = _import(self.repo)
        self.host = guest.host_addr
        self.mnt = str(guest.root) + "/" + MNT
        self.server = None
        self.summary = None
        self._mounted = False
        self._stopped = False

    def start(self):
        """Start drawsrv and mount it in the guest's namespace."""
        if self.server is not None or self._mounted:
            raise RuntimeError("display already started")
        try:
            if self.start_server:
                self.server = self.harness.Server(
                    self.workdir, addr="%s:%d" % (self.host, self.port),
                    size=self.size)
                self.server.start()
            for line in self.harness.mount_rc(self.host, self.port, self.mnt):
                output = self.guest.run(line, 60)
                status = getattr(self.guest, "last_status", "")
                if status:
                    raise RuntimeError("drawrec mount failed (%s): %s\n%s" %
                                       (status, line, output))
                if line.startswith("srv "):
                    self._mounted = True
        except Exception:
            try:
                self.stop()
            except Exception:
                pass
            raise
        return self

    def wrap(self, command):
        """rc line running COMMAND with the mounted devices first in /dev."""
        return "@{rfork n; bind -b %s /dev; %s}" % (self.mnt, command)

    def shot(self, name, timeout=10.0):
        """Wait for the screen to settle and take a still called NAME.

        Spaces and slashes in NAME become dashes so the control line stays
        one word and the still lands in the shots directory.
        """
        if self.server is None:
            raise RuntimeError("display is not running")
        self.harness.wait_for_draw(self.server, timeout=timeout,
                                   require_change=False)
        name = name.replace(" ", "-").replace("/", "-")
        return self.server.shot(name)

    def stop(self):
        """Unmount, quit drawsrv, verify the replay, and make a video.

        Always quits the server.  Returns a summary dict with shots, log,
        video, and exact entries.  Failures are collected and raised after
        the cleanup, so a broken mount cannot leave drawsrv running.  A
        second call returns the same summary and runs nothing.
        """
        if self._stopped:
            return self.summary
        self._stopped = True
        errors = []
        summary = {"shots": None, "log": None, "video": None, "exact": None,
                   "records": None}
        try:
            if self._mounted:
                line = self.harness.cleanup_rc(self.mnt)[-1]
                try:
                    self.guest.run(line, 60)
                except Exception as exc:
                    errors.append("unmount: %s" % exc)
                self._mounted = False
            server, self.server = self.server, None
            if server is not None:
                try:
                    server.quit()
                except Exception as exc:
                    errors.append("quit: %s" % exc)
                summary["shots"] = server.shotsdir
                summary["log"] = server.logpath
                if server.record:
                    try:
                        summary["records"] = count_records(self.repo,
                                                           server.logpath)
                        stills = sorted(
                            os.path.join(server.shotsdir, name)
                            for name in os.listdir(server.shotsdir)
                            if name.endswith(".ppm"))
                        errors.extend(check_drawn(summary["records"], stills))
                    except Exception as exc:
                        errors.append("record check: %s" % exc)
                    try:
                        summary["exact"] = self.harness.verify_exact(server)
                    except Exception as exc:
                        errors.append("replay: %s" % exc)
                    try:
                        summary["video"] = self.harness.video(
                            server.logpath,
                            os.path.join(server.workdir, "drawrec"))
                    except Exception as exc:
                        errors.append("video: %s" % exc)
        finally:
            self.summary = summary
        if errors:
            raise RuntimeError("drawrec display: " + "; ".join(errors))
        return summary
