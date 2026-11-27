#!/usr/bin/env python3
"""Guest layer shared by the o9irc QEMU tests.

Two implementations with the same interface:

  LocalQemuGuest   a disposable QEMU copy of a 9front disk image
  RemoteVtfsGuest  an already-running 9front VM reached through vtfs

Set O9IRC_VM_VTFS=host:port to use remote mode.  Only one remote test run is
supported at a time: everything for the run lives under O9IRC_VM_ROOT and the
cleanup step owns that directory.
"""

import functools
import hashlib
import http.server
import importlib.util
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
HALATHA = Path(os.environ.get("HALATHA_REPO", ROOT.parent / "halatha"))
BUILDER = HALATHA / "extras/9front/kernel/build-kernel.py"
OBJECTIVE = Path(os.environ.get("OBJECTIVE_9C_REPO", ROOT.parent / "objective-9c"))
VTFS_REPO = Path(os.environ.get("VTFS_REPO", ROOT.parent / "vtfs"))

ANSI = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"          # CSI
    r"|\x1b\][^\x07]*(?:\x07|\x1b\\)"     # OSC
    r"|\x1b[@-_]"                         # other two-byte escapes
)


def _vm_root():
    return os.environ.get("O9IRC_VM_ROOT", "/tmp/o9irc")


def _clean(data):
    text = ANSI.sub("", data.decode("utf-8", "replace"))
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_conn(conn):
    host, sep, port = conn.rpartition(":")
    if not sep or not host:
        raise SystemExit(f"O9IRC_VM_VTFS must be host:port, got {conn!r}")
    try:
        return host, int(port)
    except ValueError:
        raise SystemExit(f"O9IRC_VM_VTFS has a non-numeric port: {conn!r}")


def _vtfs_aname():
    token = os.environ.get("O9IRC_VM_VTFS_TOKEN")
    if token:
        return token
    token_file = os.environ.get("O9IRC_VM_VTFS_TOKEN_FILE")
    if token_file:
        try:
            with open(token_file) as source:
                return source.read().strip()
        except OSError as exc:
            raise SystemExit(f"cannot read O9IRC_VM_VTFS_TOKEN_FILE "
                             f"{token_file!r}: {exc}")
    return None


def _p9_connect(conn_info):
    host, port = _parse_conn(conn_info)
    sys.path.insert(0, str(VTFS_REPO))
    from p9client import P9
    return P9(host=host, port=port, aname=_vtfs_aname())


def _session_status(p, n):
    raw = p.readfile(f"/{n}/status").decode("utf-8", "replace")
    values = {}
    for line in raw.strip().splitlines():
        if " " in line:
            key, value = line.split(" ", 1)
            values[key] = value
    return values


def _clone_session(p):
    words = p.readfile("/clone").decode("utf-8", "replace").split()
    if not words:
        raise RuntimeError("vtfs /clone did not return a session number")
    return words[0]


def _session_run(p, n, command, timeout=60):
    """Run one rc command line in a vtfs session.

    Returns (output, status, found).  status is the word printed by the
    trailing ``echo marker $status``; an empty status is success.
    """
    st0 = _session_status(p, n)
    out0 = int(st0.get("out", "0"))
    marker = "__O9IRC_" + secrets.token_hex(6) + "__"
    p.writefile(f"/{n}/input", (command.rstrip("\n") + "\n").encode())
    p.writefile(f"/{n}/input", f"echo {marker} $status\n".encode())
    deadline = time.time() + timeout
    found = False
    st = st0
    while time.time() < deadline:
        st = _session_status(p, n)
        out = int(st.get("out", "0"))
        if out > out0:
            start = max(out0, out - 65536)
            if marker.encode() in p.read_range(f"/{n}/cons", start, out - start):
                found = True
                break
        if st.get("state") == "dead":
            break
        time.sleep(0.05)
    st = _session_status(p, n)
    out = int(st.get("out", "0"))
    data = p.read_range(f"/{n}/cons", out0, max(0, out - out0))
    text = _clean(data)
    idx = text.rfind(marker)
    if idx >= 0:
        status = text[idx + len(marker):].split("\n", 1)[0].strip()
        output = text[:idx].rstrip("\n")
        found = True
    else:
        status = "dead" if st.get("state") == "dead" else "unknown"
        output = text.rstrip("\n")
    return output, status, found


def _rc_ours(action, root):
    """Build rc that finds processes in this run's namespace and note groups."""
    pattern = f"{root}/run/tmp /tmp".replace(".", r"\.")
    return ("ids=(); "
            "for (p in /proc/[0-9]*) { "
            f"if (grep -s '{pattern}' $p/ns >[2]/dev/null) "
            "ids=($ids `{cat $p/noteid >[2]/dev/null}) }; "
            "for (p in /proc/[0-9]*) { "
            "n=`{cat $p/noteid >[2]/dev/null}; "
            "if (! ~ $#ids 0 && ~ $n $ids) { " + action + " } }")


def cleanup_guest(conn_info):
    """Remove leftovers from an earlier remote run, in a fresh vtfs session."""
    root = _vm_root()
    p = _p9_connect(conn_info)
    session = None
    try:
        session = _clone_session(p)
        nonce = "__O9IRC_CLEAN_" + secrets.token_hex(6) + "__"
        verify_procs = ("remain=(); "
                        + _rc_ours("echo REMAIN-PROC $p; remain=($remain $p)", root)
                        + f"; echo {nonce} $#remain")
        remaining = None
        output = ""
        for attempt in range(5):
            _session_run(p, session,
                         _rc_ours("echo kill >$p/ctl >[2]/dev/null", root), 60)
            output, _, _ = _session_run(p, session, verify_procs, 60)
            match = re.search(rf"^{re.escape(nonce)} (\d+)$", output, re.M)
            if not match:
                raise RuntimeError("guest cleanup verification produced no result:\n"
                                   + output)
            remaining = int(match.group(1))
            if not remaining:
                break
            if attempt < 4:
                time.sleep(1)
        if remaining:
            raise RuntimeError(f"guest cleanup left o9irc processes:\n{output}")
        _session_run(p, session, f"rm -rf {root}/run </dev/null", 60)
        _session_run(p, session, "rm -f /srv/o9irct-* </dev/null", 60)
        verify_srv = ("remain=(); "
                      "for (f in /srv/o9irct-*) { if (test -e $f) "
                      "{ echo REMAIN-SRV $f; remain=($remain $f) } }; "
                      f"echo {nonce} $#remain")
        output, _, _ = _session_run(p, session, verify_srv, 60)
        match = re.search(rf"^{re.escape(nonce)} (\d+)$", output, re.M)
        if not match:
            raise RuntimeError("guest cleanup verification produced no result:\n"
                               + output)
        if int(match.group(1)):
            raise RuntimeError(f"guest cleanup left o9irct service files:\n{output}")
    finally:
        if session is not None:
            try:
                p.writefile(f"/{session}/ctl", b"free\n")
            except (OSError, EOFError):
                pass
        p.close()


def _md5_file(path):
    digest = hashlib.md5()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_stdlib_clean(guest, tdir):
    """Refuse a toolchain whose shared stdlib holds build outputs.

    o9build binds the stdlib into the source directory with create
    permission, so a build of a source outside /tmp can write its .c, .6 and
    binary there, and later builds with the same stem then share one file.
    """
    listing = guest.run(f"ls {tdir}/stdlib </dev/null", 30)
    prefix = f"{tdir}/stdlib/"
    stray = []
    for line in listing.splitlines():
        line = line.strip()
        if not line.startswith(prefix):
            continue
        name = line[len(prefix):]
        if not (name.endswith(".o9") or name.endswith(".expected") or
                name == "README.md"):
            stray.append(name)
    if stray:
        # A build output named like one of these in /tmp would be written
        # into the shared stdlib copy instead; name outputs to avoid them.
        print(f"o9irc: WARNING: toolchain stdlib {tdir}/stdlib holds build "
              f"outputs {stray!r}; remove them", file=sys.stderr)


def ensure_toolchain(guest):
    """Install the private o9c toolchain built from O9IRC_TOOLCHAIN_REF."""
    obj = OBJECTIVE
    ref = os.environ.get("O9IRC_TOOLCHAIN_REF", "objective-9c-v0.4.0")
    obj_commit = subprocess.check_output(
        ["git", "-C", str(obj), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        text=True).strip()
    libtab_commit = subprocess.check_output(
        ["git", "-C", str(obj), "rev-parse", f"{obj_commit}:libtab"],
        text=True).strip()
    ident = f"{obj_commit[:12]}-{libtab_commit[:12]}"
    tdir = f"{guest.root}/toolchain/{ident}"

    guest.run(f"test -e {tdir}/O9IRC_TOOLCHAIN_OK </dev/null", 30)
    if guest.last_status == "":
        print(f"o9irc: toolchain {ident} already installed")
        _check_stdlib_clean(guest, tdir)
        return tdir

    obj_tar = guest.workdir / f"objective-9c-{ident}.tar"
    lib_tar = guest.workdir / f"libtab-{ident}.tar"
    merged = guest.workdir / f"toolchain-{ident}.tar"
    with obj_tar.open("wb") as out:
        subprocess.run(["git", "-C", str(obj), "archive", "--format=tar", obj_commit],
                       stdout=out, check=True)
    with lib_tar.open("wb") as out:
        subprocess.run(["git", "-C", str(obj / "libtab"), "archive", "--format=tar",
                        "--prefix=libtab/", libtab_commit], stdout=out, check=True)
    with tarfile.open(merged, "w") as out:
        for part in (obj_tar, lib_tar):
            with tarfile.open(part, "r:") as source:
                for member in source:
                    body = source.extractfile(member) if member.isfile() else None
                    out.addfile(member, body)

    print(f"o9irc: installing toolchain {ident} (ref {ref}, commit {obj_commit[:12]})")
    guest.run(f"rm -rf {tdir} </dev/null", 60)
    guest.run(f"mkdir -p {guest.root}/toolchain </dev/null", 60)
    guest.push(merged, f"{tdir}.tar")
    output = guest.run(f"rc {guest.root}/build-toolchain.rc {tdir}.tar {tdir} </dev/null", 1800)
    if "O9IRC_TOOLCHAIN_READY" not in output:
        raise RuntimeError(f"toolchain {ident} build failed:\n{output}")
    guest.run(f"echo {ident} >{tdir}/O9IRC_TOOLCHAIN_OK", 60)
    guest.run(f"rm {tdir}.tar </dev/null", 60)
    print(f"o9irc: toolchain {ident} installed")
    return tdir


class LocalQemuGuest:
    """A disposable QEMU copy of the image, driven over the serial console."""

    def __init__(self, image, arch="386", nic=None, mac=None, prefix="o9irc-qemu-"):
        self.image = Path(image)
        self.arch = arch
        self.nic = nic or ("e1000" if arch == "amd64" else "ne2k_pci")
        self.mac = mac or "52:54:00:44:19:02"
        self.host_addr = "10.0.2.2"
        self.listen_addr = "127.0.0.1"
        self.files = "/n/9fat/o9irc"
        self.last_status = ""

        spec = importlib.util.spec_from_file_location("builder", BUILDER)
        self.builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.builder)

        self._tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self.workdir = Path(self._tmp.name)
        self.disk = self.workdir / "test.img"
        subprocess.run(["cp", "--sparse=always", self.image, self.disk], check=True)
        self.fat = f"{self.disk}@@{self.builder.ninefat_offset(self.disk)}"
        subprocess.run(["mmd", "-i", self.fat, "::o9irc"], check=True)

        self.logpath = self.workdir / "serial.log"
        self.log = None
        self.proc = None
        self.console = None
        self._stopped = False

    def app(self, name):
        return name

    def stage(self, name, local_path):
        subprocess.run(["mcopy", "-i", self.fat, str(local_path),
                        f"::o9irc/{name}"], check=True)

    def start(self):
        qemu = [f"qemu-system-{'x86_64' if self.arch == 'amd64' else 'i386'}",
                "-m", "1024", "-display", "none",
                "-monitor", "none", "-serial", "stdio", "-no-reboot",
                "-netdev", "user,id=n0",
                "-device", f"{self.nic},netdev=n0,mac={self.mac}",
                "-drive", f"file={self.disk},format=raw,if=ide,index=0"]
        if os.access("/dev/kvm", os.R_OK | os.W_OK):
            qemu.insert(1, "-enable-kvm")
        self.log = self.logpath.open("w")
        self.proc = subprocess.Popen(qemu, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT)
        self.console = self.builder.Console(self.proc, self.log)
        if self.console.expect(["init: starting /bin/rc"], 180) is None:
            raise RuntimeError("9front VM did not boot")
        if self.console.expect(["term% "], 60) is None:
            raise RuntimeError("9front serial prompt unavailable")

    def prepare(self, sources, arch=None):
        arch = arch or self.arch
        self.run("9fs 9fat", 30)
        self.run("ramfs", 30)
        for name in sources:
            self.run(f"cp {self.files}/{name} /tmp/{name}", 30)
        self.run(f"bind -b /usr/glenda/bin/{arch} /bin", 30)
        self.run("bind -b /usr/glenda/include /sys/include", 30)
        self.run(f"bind -b /usr/glenda/lib/o9 /{arch}/lib", 30)

    def configure_network(self):
        self.run("ip/ipconfig ether /net/ether0 10.0.2.15 255.255.255.0 10.0.2.2", 30)

    def _type(self, text):
        for char in text:
            self.proc.stdin.write(char.encode())
            self.proc.stdin.flush()
            time.sleep(0.006)

    def run(self, command, timeout=60):
        self.log.flush()
        start = self.logpath.stat().st_size
        self._type(command + "\n")
        if self.console.expect(["term% "], timeout) is None:
            raise RuntimeError(f"guest command timed out: {command}")
        self.log.flush()
        return self.logpath.read_bytes()[start:].decode(errors="replace")

    def type(self, text):
        self._type(text)

    def expect(self, needles, timeout):
        return self.console.expect(needles, timeout)

    def wait_shell(self, timeout):
        return self.console.expect(["term% "], timeout) is not None

    def log_tail(self, nchars=2000):
        if self.log is not None:
            self.log.flush()
        try:
            return self.logpath.read_bytes()[-nchars:].decode(errors="replace")
        except FileNotFoundError:
            return ""

    def fetch_staged(self, name, dest):
        subprocess.run(["mcopy", "-o", "-i", self.fat, f"::o9irc/{name}",
                        str(dest)], check=True)

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
        if self.log is not None:
            self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.stop()
        finally:
            self._tmp.cleanup()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class RemoteVtfsGuest:
    """A running 9front VM reached through the vtfs 9P terminal server."""

    def __init__(self, arch="386", nic=None, mac=None, prefix="o9irc-vtfs-"):
        conn = os.environ.get("O9IRC_VM_VTFS")
        if not conn:
            raise SystemExit("O9IRC_VM_VTFS must be set to host:port of the vtfs 9P server")
        self.conn_info = conn
        self._vtfs_host, self._vtfs_port = _parse_conn(conn)
        host_addr = os.environ.get("O9IRC_HOST_ADDR")
        if not host_addr:
            raise SystemExit("O9IRC_HOST_ADDR must be this host's LAN address reachable from the guest")

        self.arch = arch
        self.host_addr = host_addr
        self.listen_addr = host_addr
        self.root = _vm_root()
        self.files = "/tmp/o9irc-files"
        self.toolchain = None
        self.session = None
        self.cursor = 0
        self.last_status = ""
        self._staged = {}
        self._stopped = False
        self._p = None
        self._httpd = None

        self._tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self.workdir = Path(self._tmp.name)
        try:
            self._start_http()
            self._connect()
            cleanup_guest(self.conn_info)
            setup = self._clone()
            self.session = setup
            try:
                self._must(f"mkdir -p {self.root}")
                self.push(DEPLOY / "build-toolchain.rc",
                          f"{self.root}/build-toolchain.rc")
                self.push(DEPLOY / "o9build-private.rc",
                          f"{self.root}/o9build-private.rc")
                self.toolchain = ensure_toolchain(self)
            finally:
                try:
                    self._free(setup)
                except Exception:
                    pass
                self.session = None
        except BaseException:
            self._close_transport()
            self._tmp.cleanup()
            raise

    # -- transport ---------------------------------------------------------

    def _start_http(self):
        serve = self.workdir / "serve"
        serve.mkdir()
        self._serve_dir = serve
        handler = functools.partial(_QuietHandler, directory=str(serve))
        self._httpd = http.server.ThreadingHTTPServer((self.host_addr, 0), handler)
        self._http_port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def _connect(self):
        if self._p is not None:
            try:
                self._p.close()
            except Exception:
                pass
        self._p = _p9_connect(self.conn_info)

    def _retry(self, action):
        if self._p is None:
            self._connect()
        try:
            return action()
        except (OSError, EOFError):
            self._connect()
            return action()

    def _close_transport(self):
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._p is not None:
            try:
                self._p.close()
            except Exception:
                pass
            self._p = None

    # -- sessions ----------------------------------------------------------

    def _clone(self):
        return self._retry(lambda: _clone_session(self._p))

    def _free(self, session):
        self._retry(lambda: self._p.writefile(f"/{session}/ctl", b"free\n"))

    # -- interface ---------------------------------------------------------

    def app(self, name):
        return "o9irct-" + name

    def stage(self, name, local_path):
        self._staged[name] = Path(local_path)

    def start(self):
        if self.session is not None:
            raise RuntimeError("guest already started")
        self.session = self._clone()
        self.cursor = 0
        self.last_status = ""
        self._must("rfork ens")
        self._must(f"mkdir -p {self.root}/run/tmp")
        self._must(f"bind -bc {self.root}/run/tmp /tmp")
        self._must("home=/tmp/o9irc-home")
        self._must("mkdir -p $home/lib")
        self._must(f"fn o9build {{ rc {self.root}/o9build-private.rc "
                   f"{self.toolchain} $* }}")
        self._must(f"mkdir -p {self.files}")
        for name, local in list(self._staged.items()):
            self.push(local, f"{self.files}/{name}")

    def prepare(self, sources, arch=None):
        for name in sources:
            output = self.run(f"cp {self.files}/{name} /tmp/{name} </dev/null", 60)
            if self.last_status != "":
                raise RuntimeError(f"guest prepare failed for {name}:\n{output}")

    def configure_network(self):
        pass

    def _must(self, command, timeout=60):
        output = self.run(command, timeout)
        if self.last_status != "":
            raise RuntimeError(f"guest command failed ({self.last_status}): "
                               f"{command}\n{output}")
        return output

    def run(self, command, timeout=60):
        if self.session is None:
            raise RuntimeError(f"guest session is not started: {command}")
        output, status, found = self._retry(
            lambda: _session_run(self._p, self.session, command, timeout))
        if not found:
            raise RuntimeError(f"guest command timed out: {command}")
        self.last_status = status
        end = self._retry(
            lambda: int(_session_status(self._p, self.session).get("out", "0")))
        self.cursor = max(self.cursor, end)
        return output

    def type(self, text):
        if self.session is None:
            raise RuntimeError("guest session is not started")
        self._retry(lambda: self._p.writefile(f"/{self.session}/input",
                                              text.encode()))

    def expect(self, needles, timeout):
        if self.session is None:
            return None
        wants = [(needle, needle.encode() if isinstance(needle, str) else needle)
                 for needle in needles]
        deadline = time.time() + timeout
        scan_from = self.cursor
        buffer = b""
        while time.time() < deadline:
            try:
                out = int(_session_status(self._p, self.session).get("out", "0"))
                if out > scan_from:
                    buffer += self._p.read_range(f"/{self.session}/cons",
                                                 scan_from, out - scan_from)
                    scan_from = out
            except (OSError, EOFError):
                self._connect()
                continue
            for original, needle in wants:
                pos = buffer.find(needle)
                if pos >= 0:
                    self.cursor = scan_from - len(buffer) + pos + len(needle)
                    return original
            time.sleep(0.05)
        return None

    def wait_shell(self, timeout):
        try:
            self.run("echo o9irc-shell </dev/null", timeout)
        except RuntimeError:
            return False
        return True

    def log_tail(self, nchars=2000):
        if self.session is None:
            return ""

        def read():
            out = int(_session_status(self._p, self.session).get("out", "0"))
            start = max(0, out - nchars)
            return _clean(self._p.read_range(f"/{self.session}/cons",
                                             start, out - start))
        try:
            return self._retry(read)
        except (OSError, EOFError):
            return ""

    def push(self, local, guest_path):
        local = Path(local)
        name = secrets.token_hex(8) + "-" + local.name
        shutil.copyfile(local, self._serve_dir / name)
        digest = _md5_file(local)
        url = f"http://{self.host_addr}:{self._http_port}/{name}"
        last = ""
        for _ in range(2):
            self.run(f"hget {url} >{guest_path} </dev/null", 120)
            last = self.run(f"md5sum {guest_path} </dev/null", 60)
            if digest in last.lower():
                return
        raise RuntimeError(f"guest file transfer failed for {local} -> "
                           f"{guest_path}: {last!r}")

    def fetch_staged(self, name, dest):
        raise RuntimeError("not supported in remote mode")

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        try:
            if self.session is not None:
                try:
                    self._free(self.session)
                except Exception as exc:
                    print(f"o9irc: warning: could not free guest session: {exc}",
                          file=sys.stderr)
                self.session = None
            try:
                cleanup_guest(self.conn_info)
            except Exception as exc:
                print(f"o9irc: warning: guest cleanup failed: {exc}",
                      file=sys.stderr)
        finally:
            self._close_transport()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.stop()
        finally:
            self._tmp.cleanup()


def from_env(arch, nic=None, mac=None, prefix="o9irc-vm-"):
    if os.environ.get("O9IRC_VM_VTFS"):
        return RemoteVtfsGuest(arch, nic, mac, prefix)
    return LocalQemuGuest(image=Path(sys.argv[1]), arch=arch, nic=nic,
                          mac=mac, prefix=prefix)


def main(argv):
    if len(argv) < 2 or argv[1] not in ("setup", "cleanup"):
        print("usage: vm_guest.py setup|cleanup", file=sys.stderr)
        return 2
    conn = os.environ.get("O9IRC_VM_VTFS")
    if not conn:
        raise SystemExit("O9IRC_VM_VTFS must be set to host:port of the vtfs 9P server")
    if argv[1] == "cleanup":
        cleanup_guest(conn)
        print("o9irc: guest cleanup complete")
        return 0
    with RemoteVtfsGuest() as guest:
        print(guest.toolchain)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
