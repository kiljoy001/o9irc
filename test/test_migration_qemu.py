#!/usr/bin/env python3
"""Migrate the pre-registry flat history layout without losing or changing it."""

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_migration_qemu.py /path/to/9front-with-o9c.img")
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")
MOUNT = "/tmp/mig-mnt"
VIEW = MOUNT + "/view"
TEST_KEY = "".join("%02x" % b for b in "#test".encode())
OLD_REV = "fd63b59"
HOME = "$home/lib/o9irc"


class FakeIrc:
    """Accepts repeated connections, registers, records lines, pushes lines."""

    def __init__(self, host, name):
        self.name = name
        self.lock = threading.Lock()
        self.lines = []
        self.conn = None
        self.closed = 0
        self.nick = "testnick"
        self._stop = False
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(8)
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.conn = conn
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        buf = b""
        registered = False
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                buf += data
                while b"\r\n" in buf:
                    raw, buf = buf.split(b"\r\n", 1)
                    line = raw.decode("utf-8", "replace")
                    with self.lock:
                        self.lines.append(line)
                    upper = line.upper()
                    if upper.startswith("NICK"):
                        if " " in line:
                            with self.lock:
                                self.nick = line.split(" ", 1)[1].strip()
                    elif upper.startswith("USER"):
                        if not registered:
                            registered = True
                            self._send(conn, ":%s 001 %s :welcome" % (self.name, self.nick))
                    elif upper.startswith("PING"):
                        token = line[5:].strip() or ":o9irc"
                        self._send(conn, "PONG " + token)
        except OSError:
            pass
        finally:
            with self.lock:
                if self.conn is conn:
                    self.conn = None
                self.closed += 1
            try:
                conn.close()
            except OSError:
                pass

    def _send(self, conn, line):
        try:
            conn.sendall((line + "\r\n").encode())
        except OSError:
            pass

    def send(self, line):
        with self.lock:
            conn = self.conn
        if conn is None:
            raise RuntimeError("server %s has no connection" % self.name)
        self._send(conn, line)

    def count(self, needle):
        with self.lock:
            return sum(1 for line in self.lines if needle in line)

    def stop(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        with self.lock:
            conn = self.conn
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def require(condition, message, output=""):
    if not condition:
        raise RuntimeError(message + ("\n" + output if output else ""))


def section(text, begin, end):
    b = text.find(begin)
    if b < 0:
        return None
    b += len(begin)
    e = text.find(end, b)
    if e < 0:
        return None
    return text[b:e]


def read_file(guest, path):
    out = guest.run("echo RF''_B; cat %s; echo RF''_E" % path, 30)
    body = section(out, "RF_B", "RF_E")
    require(body is not None, "could not read %s" % path, out)
    return body.strip()


def wait_text(guest, path, needle, timeout=40):
    last = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        last = guest.run("cat %s" % path, 30)
        if needle in last:
            return last
        time.sleep(0.2)
    raise RuntimeError("timed out waiting for %r in %s; last:\n%s" % (needle, path, last))


def wait_server(server, needle, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server.count(needle) > 0:
            return
        time.sleep(0.05)
    raise RuntimeError("timed out waiting for server %s line %r" % (server.name, needle))


def mount_app(guest, app):
    guest.run("if(! test -d %s){ mkdir %s }" % (MOUNT, MOUNT), 30)
    last = ""
    for _ in range(60):
        last = guest.run("mount -c /srv/%s %s" % (app, MOUNT), 30)
        if "mount:" not in last:
            return
        time.sleep(0.1)
    raise RuntimeError("9P mount failed:\n" + last)


def start_service(guest, binary, app, log):
    out = guest.run("%s %s '' '' '' >%s >[2=1] & echo O9IRC''_SVC_PID $apid" %
                    (binary, app, log), 30)
    match = re.search(r"O9IRC_SVC_PID (\d+)", out)
    require(match is not None, "could not read the service pid", out)
    return int(match.group(1))


def kill_service(guest, pid):
    out = guest.run("echo NID''_B; cat /proc/%d/noteid >[2]/dev/null; "
                    "echo NID''_E" % pid, 30)
    body = section(out, "NID_B", "NID_E")
    noteid = (body or "").strip()
    if noteid and re.fullmatch(r"-?[0-9]+", noteid):
        guest.run("for(p in /proc/[0-9]*){ n=`{cat $p/noteid >[2]/dev/null}; "
                  "if(~ $n %s) echo kill >$p/ctl >[2]/dev/null }" % noteid, 30)
        for _ in range(80):
            out = guest.run("left=(); for(p in /proc/[0-9]*){ "
                            "n=`{cat $p/noteid >[2]/dev/null}; "
                            "if(~ $n %s) left=($left $p) }; "
                            "echo LEFT''_MARK $#left" % noteid, 30)
            match = re.search(r"LEFT_MARK (\d+)", out)
            if match is not None and int(match.group(1)) == 0:
                return
            time.sleep(0.1)
    else:
        guest.run("if(test -e /proc/%d){ echo kill >/proc/%d/ctl >[2]/dev/null }" %
                  (pid, pid), 30)
        for _ in range(80):
            out = guest.run("if(! test -e /proc/%d){ echo PID''_GONE }" % pid, 30)
            if "PID_GONE" in out:
                return
            time.sleep(0.1)
    status = guest.run("cat /proc/%d/status >[2]/dev/null" % pid, 30)
    procs = guest.run("ps | grep ircfs", 30)
    raise RuntimeError("service pid %d did not exit (noteid %r)\n"
                       "--- /proc/%d/status ---\n%s\n--- ps ---\n%s" %
                       (pid, noteid, pid, status, procs))


def write_profile(guest, probe, path, command_file):
    out = guest.run("/tmp/profile_probe %s %s %s" % (probe, path, command_file), 30)
    require("o9irc-profile-write: " in out and "-1" not in out,
            "write to %s failed" % path, out)


def top_files(guest):
    out = guest.run("echo TF''_B; for(f in %s/*){ if(! test -d $f){ echo $f } }; "
                    "echo TF''_E" % HOME, 30)
    body = section(out, "TF_B", "TF_E")
    require(body is not None, "could not list %s" % HOME, out)
    return [line.strip() for line in body.splitlines() if line.strip()]


def md5_of(guest, path):
    out = guest.run("md5sum " + path, 30)
    match = re.search(r"\b([0-9a-f]{32})\b", out)
    require(match is not None, "could not md5sum %s" % path, out)
    return match.group(1)


def require_binary(guest, path, digest, label):
    actual = md5_of(guest, path)
    require(actual == digest, "%s binary changed after build (%s != %s)" %
            (label, actual, digest))


def main():
    complete = False
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:06", "o9irc-mig-")
    server = None
    logs = []
    try:
        host = guest.host_addr
        server = FakeIrc(guest.listen_addr, "old.test")

        new_sources = ("ircfs.o9", "protocol.o9", "state.o9", "history.o9",
                       "uiio.o9", "profile_probe.o9")
        for name in new_sources:
            source = ROOT / "test" / name if name == "profile_probe.o9" else ROOT / name
            guest.stage(name, source)

        old_names = ("ircfs.o9", "protocol.o9", "state.o9", "history.o9")
        for name in old_names:
            try:
                data = subprocess.check_output(
                    ["git", "-C", str(ROOT), "show", "%s:%s" % (OLD_REV, name)])
            except subprocess.CalledProcessError as exc:
                raise RuntimeError("cannot read %s from git revision %s: %s" %
                                   (name, OLD_REV, exc))
            path = guest.workdir / ("old_" + name)
            path.write_bytes(data)
            guest.stage("old_" + name, path)

        profile = "connect\t%s\t%d\ttestnick\t#test\tOld Tester\n" % (host, server.port)
        command = guest.workdir / "oldcmd"
        command.write_text(profile)
        guest.stage("oldcmd", command)

        guest.start()
        guest.prepare(new_sources, ARCH)
        old_dir = "/tmp/o9irc-mig-old-" + os.urandom(4).hex()
        made = guest.run("mkdir %s; echo MKDIR''_STAT $status" % old_dir, 30)
        match = re.search(r"MKDIR_STAT(.*)", made)
        require(match is not None and match.group(1).strip() == "",
                "old build directory already exists or could not be created: %s" % old_dir,
                made)
        # o9build binds the shared toolchain stdlib into the source directory
        # with create permission, so outputs written next to a source outside
        # /tmp would land in that shared stdlib. The old build therefore gets
        # its own stem and an explicit output path in /tmp.
        # o9build creates <dir>/stdlib after its bind when it is missing,
        # which would also land in the shared stdlib; make it first.
        guest.run("mkdir %s/stdlib" % old_dir, 30)
        for name in old_names:
            target = "oldircfs.o9" if name == "ircfs.o9" else name
            guest.run("cp %s/old_%s %s/%s" %
                      (guest.files, name, old_dir, target), 30)

        old_source = old_dir + "/oldircfs.o9"
        old_binary = "/tmp/o9irc-mig-oldircfs"
        new_source = "/tmp/ircfs.o9"
        new_binary = "/tmp/ircfs"
        for label, path in (("old ircfs", old_source),
                            ("profile probe", "/tmp/profile_probe.o9"),
                            ("new ircfs", new_source)):
            if path == old_source:
                build = guest.run("o9build %s %s" % (path, old_binary), 90)
                stem = old_binary
            else:
                build = guest.run("o9build %s" % path, 90)
                stem = path[:-3]
            require("built %s" % stem in build, "o9build failed for %s" % label, build)
        probe = guest.app("probe")

        new_sum = md5_of(guest, new_binary)
        old_sum = md5_of(guest, old_binary)
        require(new_sum != old_sum,
                "new and old ircfs binaries are identical (new %s, old %s); "
                "the old sources were not used" % (new_sum, old_sum))

        # 1. Old service writes the flat layout.
        app_old = guest.app("mig-old")
        pid_old = start_service(guest, old_binary, app_old, "/tmp/mig-old.log")
        logs.append("/tmp/mig-old.log")
        mount_app(guest, app_old)
        write_profile(guest, probe, VIEW + "/networks/default/input",
                      guest.files + "/oldcmd")
        wait_text(guest, VIEW + "/networks/default/status", "connected", 40)
        wait_server(server, "JOIN #test")
        server.send(":alice!u@h PRIVMSG #test :old history line")
        wait_text(guest, "%s/networks/default/channels/%s/transcript" %
                  (VIEW, TEST_KEY), "old history line", 40)
        wait_text(guest, "%s/networks/default/channels/%s/historystatus" %
                  (VIEW, TEST_KEY), "saved", 40)
        kill_service(guest, pid_old)
        guest.run("unmount %s >[2]/dev/null" % MOUNT, 30)

        old_files = []
        deadline = time.time() + 20
        while time.time() < deadline:
            old_files = top_files(guest)
            if any(p.endswith(".o9h") for p in old_files):
                break
            time.sleep(0.2)
        require(any(p.endswith("/connection") for p in old_files),
                "old connection profile is missing: %r" % old_files)
        require(any(p.endswith(".o9h") for p in old_files),
                "old history file is missing: %r" % old_files)
        old_md5 = {path: md5_of(guest, path) for path in old_files}

        # 2. Leave a stale .tmp behind with no done marker.
        guest.run("if(! test -d %s/networks){ mkdir %s/networks }" % (HOME, HOME), 30)
        guest.run("if(! test -d %s/networks/default){ mkdir %s/networks/default }" %
                  (HOME, HOME), 30)
        guest.run("echo stale >%s/networks/default/connection.tmp" % HOME, 30)

        # 3. New service migrates, loads the old profile and history.
        require_binary(guest, new_binary, new_sum, "new ircfs")
        app_new = guest.app("mig-new")
        pid_new = start_service(guest, new_binary, app_new, "/tmp/mig-new.log")
        logs.append("/tmp/mig-new.log")
        mount_app(guest, app_new)
        wait_text(guest, VIEW + "/networks/default/profile", "Old Tester", 40)
        wait_text(guest, VIEW + "/networks/default/statuslog", "migrated", 40)
        migrated_dir = guest.run("ls %s/networks/default" % HOME, 30)
        require(".migrated" in migrated_dir, "done marker is missing", migrated_dir)
        require("connection.tmp" not in migrated_dir,
                "stale .tmp was not renamed away", migrated_dir)
        write_profile(guest, probe, VIEW + "/networks/default/input",
                      guest.files + "/oldcmd")
        wait_text(guest, VIEW + "/networks/default/status", "connected", 40)
        wait_text(guest, "%s/networks/default/channels/%s/transcript" %
                  (VIEW, TEST_KEY), "old history line", 40)
        legacy = read_file(guest, VIEW + "/networks/default/transcript")
        require("old history line" in legacy,
                "legacy transcript alias lost the history", legacy)

        # 4. The old flat files were not modified.
        after = top_files(guest)
        for path, digest in old_md5.items():
            require(path in after, "old file disappeared: %s" % path)
            require(md5_of(guest, path) == digest, "old file changed: %s" % path)

        # 5. A second start does not migrate again and still restores history.
        kill_service(guest, pid_new)
        guest.run("unmount %s >[2]/dev/null" % MOUNT, 30)
        require_binary(guest, new_binary, new_sum, "new ircfs")
        app_new2 = guest.app("mig-new2")
        start_service(guest, new_binary, app_new2, "/tmp/mig-new2.log")
        logs.append("/tmp/mig-new2.log")
        mount_app(guest, app_new2)
        wait_text(guest, VIEW + "/networks/default/profile", "Old Tester", 40)
        statuslog = read_file(guest, VIEW + "/networks/default/statuslog")
        require("migrated" not in statuslog, "migration ran twice:\n" + statuslog)
        wait_text(guest, "%s/networks/default/channels/%s/transcript" %
                  (VIEW, TEST_KEY), "old history line", 40)
        require(".migrated" in guest.run("ls %s/networks/default" % HOME, 30),
                "done marker disappeared")

        complete = True
        summary = ("flat profile+history copied to networks/default, stale .tmp "
                   "retried and renamed, old files unchanged, second start skipped "
                   "migration")
    except Exception:
        print(guest.log_tail(4000), file=sys.stderr)
        for path in logs:
            try:
                print("--- %s ---\n%s" % (path, guest.run("cat " + path, 30)),
                      file=sys.stderr)
            except Exception:
                pass
        raise
    finally:
        if server is not None:
            server.stop()
        guest.stop()
    if not complete:
        raise RuntimeError("migration test did not complete")
    print("O9IRC MIGRATION VM PASS: " + summary, flush=True)


if __name__ == "__main__":
    main()
