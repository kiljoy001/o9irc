#!/usr/bin/env python3
"""Two live networks over one ircfs service: ids, isolation, removal, restart."""

import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_networks_qemu.py /path/to/9front-with-o9c.img")
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")
MOUNT = "/tmp/o9irc-net"
VIEW = MOUNT + "/view"
ALPHA_KEY = "".join("%02x" % b for b in "#alpha".encode())
BETA_KEY = "".join("%02x" % b for b in "#beta".encode())


def sanitize(value):
    out = ""
    for ch in value.lower():
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            out += ch
        elif out and out[-1] != "-":
            out += "-"
    out = out.rstrip("-")
    return out[:40].rstrip("-") or "net"


def is_ipv4(host):
    parts = host.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part.isdigit() or len(part) > 3 or int(part) > 255:
            return False
    return True


def slug_host(host):
    host = host.lower()
    if is_ipv4(host) or ":" in host:
        return sanitize(host)
    labels = host.split(".")
    if len(labels) >= 2 and labels[0] in ("irc", "chat"):
        labels = labels[1:]
    if len(labels) >= 2:
        labels = labels[:-1]
    return sanitize(labels[-1]) if labels else "net"


class FakeIrc:
    """Accepts repeated connections, registers, records lines, pushes lines."""

    def __init__(self, host, name):
        self.name = name
        self.lock = threading.Lock()
        self.lines = []
        self.conn = None
        self.conns = 0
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
                self.conns += 1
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


def wait_text(guest, path, needle, timeout=30):
    last = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        last = guest.run("cat %s" % path, 30)
        if needle in last:
            return last
        time.sleep(0.2)
    raise RuntimeError("timed out waiting for %r in %s; last:\n%s" % (needle, path, last))


def wait_server(server, needle, count=1, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server.count(needle) >= count:
            return
        time.sleep(0.05)
    raise RuntimeError("timed out waiting for server %s line %r x%d" %
                       (server.name, needle, count))


def wait_no_conn(server, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with server.lock:
            if server.conn is None:
                return
        time.sleep(0.05)
    raise RuntimeError("server %s did not see its connection close" % server.name)


def net_rows(guest):
    out = guest.run("cat %s/networks.list" % VIEW, 30)
    rows = []
    for line in out.splitlines():
        if "\t" not in line:
            continue
        fields = [f.strip() for f in line.split("\t")]
        if len(fields) >= 2:
            rows.append(fields)
    return rows, out


def wait_net(guest, predicate, label, timeout=30):
    last = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows, last = net_rows(guest)
        if predicate(rows):
            return rows
        time.sleep(0.2)
    raise RuntimeError("timed out waiting for networks.list %s; last:\n%s" % (label, last))


def require_net(guest, only_absent=None, present=None, timeout=30):
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        last = guest.run("ls %s/networks" % VIEW, 30)
        names = [w.rsplit("/", 1)[-1] for w in last.split()]
        if only_absent is not None and only_absent not in names:
            return names
        if present is not None and present in names:
            return names
        time.sleep(0.2)
    raise RuntimeError("networks listing did not settle; last:\n" + last)


def mount_app(guest, app):
    guest.run("if(! test -d %s){ mkdir %s }" % (MOUNT, MOUNT), 30)
    last = ""
    for _ in range(60):
        last = guest.run("mount -c /srv/%s %s" % (app, MOUNT), 30)
        if "mount:" not in last:
            return
        time.sleep(0.1)
    raise RuntimeError("9P mount failed:\n" + last)


def start_service(guest, app, address, nick, channel, log):
    if channel:
        args = "%s %s '%s'" % (address, nick, channel)
    else:
        args = "'' '' ''"
    out = guest.run("/tmp/ircfs %s %s >%s >[2=1] & echo O9IRC''_SVC_PID $apid" %
                    (app, args, log), 30)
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


def write_input(guest, probe, path, text):
    out = guest.run("/tmp/ui_input_probe %s %s '%s'" % (probe, path, text), 30)
    require("o9irc-ui-write: " in out and "-1" not in out,
            "write to %s failed" % path, out)


def main():
    complete = False
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:05", "o9irc-net-")
    servers = []
    logs = []
    try:
        host = guest.host_addr
        slug = slug_host(host)
        alpha_server = FakeIrc(guest.listen_addr, "a.test")
        beta_server = FakeIrc(guest.listen_addr, "b.test")
        gamma_server = FakeIrc(guest.listen_addr, "c.test")
        servers = [alpha_server, beta_server, gamma_server]

        sources = ("ircfs.o9", "protocol.o9", "state.o9", "history.o9",
                   "uiio.o9", "ui_input_probe.o9", "profile_probe.o9")
        for name in sources:
            source = ROOT / "test" / name if name in (
                "ui_input_probe.o9", "profile_probe.o9") else ROOT / name
            guest.stage(name, source)

        commands = {
            "addb": "add\t%s\t%d\tbetanick\t#beta\tBeta net\ttcp\t\n" %
                    (host, beta_server.port),
            "addc": "add\t%s\t%d\tgammanick\t#gamma\tGamma net\ttcp\t\n" %
                    (host, gamma_server.port),
            "remc": "remove\t%s-2\n" % slug,
            "remb": "remove\t%s\n" % slug,
        }
        for name, text in commands.items():
            path = guest.workdir / name
            path.write_text(text)
            guest.stage(name, path)

        guest.start()
        guest.prepare(sources, ARCH)
        for name in ("ircfs.o9", "ui_input_probe.o9", "profile_probe.o9"):
            build = guest.run("o9build /tmp/%s" % name, 60)
            stem = name[:-3]
            require("built /tmp/%s" % stem in build,
                    "o9build failed for %s" % name, build)

        app_a = guest.app("ircfs-net-a")
        pid_a = start_service(guest, app_a, "tcp!%s!%d" % (host, alpha_server.port),
                              "testnick", "#alpha", "/tmp/ircfs-net-a.log")
        logs.append("/tmp/ircfs-net-a.log")
        mount_app(guest, app_a)

        # 1. default connected, #alpha joined, first message recorded.
        wait_text(guest, VIEW + "/networks/default/status", "connected", 40)
        wait_server(alpha_server, "JOIN #alpha", timeout=40)
        alpha_server.send(":alice!u@h PRIVMSG #alpha :from alpha")
        wait_text(guest, "%s/networks/default/channels/%s/transcript" % (VIEW, ALPHA_KEY),
                  "from alpha", 30)

        # 2. add network B from the host slug id.
        app_probe = guest.app("probe")
        write_profile(guest, app_probe, VIEW + "/network",
                      guest.files + "/addb")
        rows = wait_net(guest, lambda rs: any(
            r[0] == slug and r[1] == "Beta net" for r in rs), "with beta")
        require(any(r[0] == "default" for r in rows), "default missing from networks.list", rows)
        wait_server(beta_server, "JOIN #beta", timeout=40)
        beta_server.send(":bob!u@h PRIVMSG #beta :from beta")
        wait_text(guest, "%s/networks/%s/channels/%s/transcript" % (VIEW, slug, BETA_KEY),
                  "from beta", 30)

        # 3. no cross-network leaks.
        conv_a = read_file(guest, "%s/networks/default/conversations" % VIEW)
        conv_b = read_file(guest, "%s/networks/%s/conversations" % (VIEW, slug))
        require(("channels/" + ALPHA_KEY) in conv_a and ("channels/" + BETA_KEY) not in conv_a,
                "default conversations are not isolated", conv_a)
        require(("channels/" + BETA_KEY) in conv_b and ("channels/" + ALPHA_KEY) not in conv_b,
                "beta conversations are not isolated", conv_b)
        alpha_text = read_file(guest, "%s/networks/default/channels/%s/transcript" %
                               (VIEW, ALPHA_KEY))
        beta_text = read_file(guest, "%s/networks/%s/channels/%s/transcript" %
                              (VIEW, slug, BETA_KEY))
        require("from alpha" in alpha_text and "from beta" not in alpha_text,
                "default transcript leaked beta", alpha_text)
        require("from beta" in beta_text and "from alpha" not in beta_text,
                "beta transcript leaked alpha", beta_text)
        write_input(guest, app_probe, VIEW + "/networks/default/input", "say to alpha")
        write_input(guest, app_probe, VIEW + "/networks/%s/input" % slug, "say to beta")
        wait_server(alpha_server, "PRIVMSG #alpha :to alpha")
        wait_server(beta_server, "PRIVMSG #beta :to beta")
        require(alpha_server.count("to beta") == 0, "alpha received beta's message")
        require(beta_server.count("to alpha") == 0, "beta received alpha's message")

        # 4. per-network history files.
        alpha_path = read_file(guest, "%s/networks/default/channels/%s/historypath" %
                               (VIEW, ALPHA_KEY))
        alpha_status = read_file(guest, "%s/networks/default/channels/%s/historystatus" %
                                 (VIEW, ALPHA_KEY))
        beta_path = read_file(guest, "%s/networks/%s/channels/%s/historypath" %
                              (VIEW, slug, BETA_KEY))
        beta_status = read_file(guest, "%s/networks/%s/channels/%s/historystatus" %
                                (VIEW, slug, BETA_KEY))
        require("/networks/default/" in alpha_path and "saved" in alpha_status,
                "default history path/status wrong: %r %r" % (alpha_path, alpha_status))
        require(("/networks/" + slug + "/") in beta_path and "saved" in beta_status,
                "beta history path/status wrong: %r %r" % (beta_path, beta_status))

        # 4b. disconnect must hang up the TCP connection, connect must rejoin.
        nick_before = beta_server.count("NICK betanick")
        user_before = beta_server.count("USER betanick")
        join_before = beta_server.count("JOIN #beta")
        write_input(guest, app_probe, VIEW + "/networks/%s/disconnect" % slug,
                    "disconnect")
        wait_no_conn(beta_server, 5)
        wait_text(guest, VIEW + "/networks/%s/status" % slug, "disconnected", 10)
        write_input(guest, app_probe, VIEW + "/networks/%s/connect" % slug,
                    "connect")
        wait_text(guest, VIEW + "/networks/%s/status" % slug, "connected", 20)
        wait_server(beta_server, "NICK betanick", count=nick_before + 1, timeout=20)
        wait_server(beta_server, "USER betanick", count=user_before + 1, timeout=20)
        wait_server(beta_server, "JOIN #beta", count=join_before + 1, timeout=20)

        # 5. same host/port family collides on -2 and can be removed.
        write_profile(guest, app_probe, VIEW + "/network", guest.files + "/addc")
        wait_net(guest, lambda rs: any(r[0] == slug + "-2" for r in rs), "with beta-2")
        wait_server(gamma_server, "NICK gammanick", timeout=40)
        write_profile(guest, app_probe, VIEW + "/network", guest.files + "/remc")
        wait_net(guest, lambda rs: not any(r[0] == slug + "-2" for r in rs), "without beta-2")
        require_net(guest, only_absent=slug + "-2")

        # 6. restart: both reconnect, histories survive.
        alpha_join = alpha_server.count("JOIN #alpha")
        beta_join = beta_server.count("JOIN #beta")
        kill_service(guest, pid_a)
        guest.run("unmount %s >[2]/dev/null" % MOUNT, 30)
        app_a2 = guest.app("ircfs-net-a2")
        pid_a2 = start_service(guest, app_a2, "tcp!%s!%d" % (host, alpha_server.port),
                               "testnick", "#alpha", "/tmp/ircfs-net-a2.log")
        logs.append("/tmp/ircfs-net-a2.log")
        mount_app(guest, app_a2)
        wait_text(guest, VIEW + "/networks/default/status", "connected", 40)
        rows = wait_net(guest, lambda rs: any(r[0] == slug for r in rs), "after restart")
        require(any(r[0] == "default" for r in rows),
                "default missing from networks.list after restart", rows)
        wait_server(alpha_server, "JOIN #alpha", count=alpha_join + 1, timeout=40)
        wait_server(beta_server, "JOIN #beta", count=beta_join + 1, timeout=40)
        wait_text(guest, "%s/networks/default/channels/%s/transcript" % (VIEW, ALPHA_KEY),
                  "from alpha", 30)
        wait_text(guest, "%s/networks/%s/channels/%s/transcript" % (VIEW, slug, BETA_KEY),
                  "from beta", 30)

        # 7. remove B; its files stay, the default still works.
        write_profile(guest, app_probe, VIEW + "/network", guest.files + "/remb")
        wait_no_conn(beta_server, 15)
        wait_net(guest, lambda rs: not any(r[0] == slug for r in rs), "without beta")
        require_net(guest, only_absent=slug)
        alpha_server.send(":alice!u@h PRIVMSG #alpha :still alive")
        wait_text(guest, "%s/networks/default/channels/%s/transcript" % (VIEW, ALPHA_KEY),
                  "still alive", 30)
        write_input(guest, app_probe, VIEW + "/networks/default/input", "say still here")
        wait_server(alpha_server, "PRIVMSG #alpha :still here")
        kept = guest.run("ls $home/lib/o9irc/networks/%s" % slug, 30)
        require("connection" in kept and ".o9h" in kept,
                "removed network lost its profile or history", kept)

        # 8. restart again: B stays gone, default history restores.
        kill_service(guest, pid_a2)
        guest.run("unmount %s >[2]/dev/null" % MOUNT, 30)
        app_a3 = guest.app("ircfs-net-a3")
        start_service(guest, app_a3, "tcp!%s!%d" % (host, alpha_server.port),
                      "testnick", "#alpha", "/tmp/ircfs-net-a3.log")
        logs.append("/tmp/ircfs-net-a3.log")
        mount_app(guest, app_a3)
        wait_text(guest, VIEW + "/networks/default/status", "connected", 40)
        wait_net(guest, lambda rs: not any(r[0] == slug for r in rs), "after second restart")
        wait_text(guest, "%s/networks/default/channels/%s/transcript" % (VIEW, ALPHA_KEY),
                  "from alpha", 30)

        complete = True
        summary = ("default+both ids live, isolated transcripts and outbound, "
                   "separate histories, slug collision %s-2 removed, restart "
                   "reconnects both, removal keeps history" % slug)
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
        for server in servers:
            server.stop()
        guest.stop()
    if not complete:
        raise RuntimeError("networks test did not complete")
    print("O9IRC NETWORKS VM PASS: " + summary, flush=True)


if __name__ == "__main__":
    main()
