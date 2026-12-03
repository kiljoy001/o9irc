#!/usr/bin/env python3
"""Mount the o9c IRC view in 9front and exercise its network actor."""

import hashlib
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_ircfs_qemu.py /path/to/9front-with-o9c.img")
OBJECTIVE = Path(os.environ.get("OBJECTIVE_9C_REPO", ROOT.parent / "objective-9c"))
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")
TEST_SOURCE = Path(os.environ.get("O9IRCFS_TEST_SOURCE", ROOT / "ircfs.o9"))


def _seq_pair(text):
    numbers = re.findall(r"\d+", text)
    if len(numbers) < 2:
        raise RuntimeError("event sequence file is not base<TAB>next:\n" + text)
    return int(numbers[0]), int(numbers[1])


def _read_view_file(guest, path, timeout=30):
    output = guest.run("echo RF''_B; cat %s; echo RF''_E" % path, timeout)
    begin = output.find("RF_B")
    end = output.find("RF_E", begin + 4)
    if begin < 0 or end < 0:
        raise RuntimeError("could not read %s:\n%s" % (path, output))
    return output[begin + 4:end].replace("\r", "").strip()


def _mount_when_ready(guest, app, mountpoint, timeout=20):
    deadline = time.monotonic() + timeout
    output = ""
    while time.monotonic() < deadline:
        output = guest.run("mount -c /srv/%s %s" % (app, mountpoint), 30)
        if "mount:" not in output:
            return output
        time.sleep(0.2)
    return output


def _event_lines(text):
    rows = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        seq, _ = line.split("\t", 1)
        if seq.isdigit():
            rows.append((int(seq), line))
    return rows


def run_cursor_mode(arch, nic):
    """Exercise lossless event cursors against a live service.

    A reader that slept through new lines resumes from its seq and loses
    none. A burst larger than the 32 KiB snapshot advances the retained base,
    so the same reader sees a gap instead of silent loss. A second service on
    the same history directory must not reuse any sequence number.
    """
    guest = vm_guest.from_env(arch, nic, "52:54:00:44:19:07", "o9irc-cursors-")
    failure = []
    conns = []
    ready = threading.Event()
    stop = threading.Event()
    complete = False
    with guest, socket.socket() as server:
        server.bind((guest.listen_addr, 0))
        server.listen(4)
        port = server.getsockname()[1]

        def serve():
            try:
                server.settimeout(120)
                for _ in range(2):
                    conn, _ = server.accept()
                    conn.settimeout(30)
                    pending = b""

                    def get_line():
                        nonlocal pending
                        while b"\r\n" not in pending:
                            data = conn.recv(4096)
                            if not data:
                                raise AssertionError("cursor client closed early")
                            pending += data
                        line, pending = pending.split(b"\r\n", 1)
                        return line

                    if not get_line().startswith(b"NICK "):
                        raise AssertionError("expected NICK")
                    if not get_line().startswith(b"USER "):
                        raise AssertionError("expected USER")
                    conn.sendall(b":vm.test 001 testnick :welcome\r\n")
                    conns.append(conn)
                    ready.set()
                stop.wait(180)
            except Exception as exc:  # noqa: BLE001 - reported below
                failure.append(exc)
                ready.set()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            sources = ("ircfs.o9", "protocol.o9", "state.o9", "history.o9",
                       "gui.o9", "uiio.o9", "draw.o9")
            for name in sources:
                if name == "ircfs.o9":
                    source = TEST_SOURCE
                elif name == "draw.o9":
                    source = OBJECTIVE / "stdlib/draw.o9"
                else:
                    source = ROOT / name
                guest.stage(name, source)
            guest.start()
            guest.prepare(sources, arch)
            build = guest.run("o9build /tmp/ircfs.o9", 30)
            if "built /tmp/ircfs" not in build:
                raise RuntimeError("o9build failed:\n" + build)
            gui_build = guest.run("o9build /tmp/gui.o9", 30)
            if "built /tmp/gui" not in gui_build:
                raise RuntimeError("GUI build failed:\n" + gui_build)
            guest.configure_network()
            root = "/tmp/o9irc-cursors"
            app = guest.app("cursor1")
            # cursor2 is only used for the restart check.
            guest.run(f"/tmp/ircfs {app} tcp!{guest.host_addr}!{port} testnick '#test' {root} 262144 >/tmp/cursor1.log >[2=1] &", 30)
            guest.run("mkdir /mnt/o9irc-cur", 30)
            mount = _mount_when_ready(guest, app, "/mnt/o9irc-cur")
            if "mount:" in mount:
                raise RuntimeError("cursor 9P mount failed:\n" + mount)
            view = "/mnt/o9irc-cur/view/networks/default"

            deadline = time.monotonic() + 20
            status = ""
            while time.monotonic() < deadline:
                status = _read_view_file(guest, view + "/status")
                if "connected" in status:
                    break
                time.sleep(0.1)
            if "connected" not in status:
                raise RuntimeError("cursor service did not connect: " + status)
            if not ready.wait(10):
                raise RuntimeError("cursor server did not register: %r" % (failure or []))

            # Wait for the welcome line to be published.
            seq_text = ""
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                seq_text = _read_view_file(guest, view + "/eventseq")
                if len(re.findall(r"\d+", seq_text)) >= 2:
                    base0, next0 = _seq_pair(seq_text)
                    if next0 > 0:
                        break
                time.sleep(0.1)
            base0, next0 = _seq_pair(seq_text)
            if next0 <= 0 or base0 <= 0:
                raise RuntimeError("eventseq did not start: %r" % seq_text)

            # A reader that slept through these lines resumes after next0.
            for i in range(12):
                conns[0].sendall(f":alice!u@h PRIVMSG #test :cursor {i:02d}\r\n".encode())
            deadline = time.monotonic() + 20
            events = ""
            while time.monotonic() < deadline:
                events = _read_view_file(guest, view + "/events")
                if "cursor 11" in events:
                    break
                time.sleep(0.1)
            rows = _event_lines(events)
            resumed = [line for seq, line in rows if seq > next0]
            if "cursor 11" not in events:
                raise RuntimeError("cursor lines were not published:\n" + events)
            for i in range(12):
                if not any(f"cursor {i:02d}" in line for line in resumed):
                    raise RuntimeError(
                        "cursor resume lost line %02d; cursor=%d base=%d\n%s" %
                        (i, next0, base0, events))
            base1, next1 = _seq_pair(_read_view_file(guest, view + "/eventseq"))
            if base1 > next0 + 1:
                raise RuntimeError(
                    "cursor resume reported a gap with only %d bytes: %d %d" %
                    (len(events), base1, next0))

            # A >32 KiB burst must advance the retained base. The first line
            # is evicted, so a client still at next1 sees an explicit gap.
            filler = "x" * 150
            for i in range(200):
                conns[0].sendall(
                    f":alice!u@h PRIVMSG #test :burst {i:04d} {filler}\r\n".encode())
            deadline = time.monotonic() + 40
            gap = False
            events = ""
            while time.monotonic() < deadline:
                base2, next2 = _seq_pair(_read_view_file(guest, view + "/eventseq"))
                events = _read_view_file(guest, view + "/events")
                if base2 > next1 + 1 and "burst 0199" in events:
                    gap = True
                    break
                time.sleep(0.2)
            if not gap:
                raise RuntimeError(
                    "burst did not signal a gap: base=%d next=%d\n%s" %
                    (base2, next2, events[-800:]))
            if "burst 0000" in events:
                raise RuntimeError("evicted burst line was still retained")
            rows = _event_lines(events)
            if not rows:
                raise RuntimeError("events snapshot has no sequence prefixes")
            if rows[0][0] < base2:
                raise RuntimeError(
                    "events retained seq %d below base %d" % (rows[0][0], base2))
            print(
                "O9IRCFS CURSOR resume=%d..%d gap base=%d next=%d bytes=%d" %
                (next0, next1, base2, next2, len(events)), flush=True)

            # A second service on the same history directory is the restart
            # case. Its first line must be above every id the first process
            # assigned, and a client from before the restart must see a gap.
            app2 = guest.app("cursor2")
            guest.run(f"/tmp/ircfs {app2} tcp!{guest.host_addr}!{port} testnick '#test' {root} 262144 >/tmp/cursor2.log >[2=1] &", 30)
            guest.run("mkdir /mnt/o9irc-cur2", 30)
            mount2 = _mount_when_ready(guest, app2, "/mnt/o9irc-cur2")
            if "mount:" in mount2:
                raise RuntimeError("restart 9P mount failed:\n" + mount2)
            view2 = "/mnt/o9irc-cur2/view/networks/default"
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and len(conns) < 2:
                time.sleep(0.1)
            if len(conns) < 2:
                raise RuntimeError("restart service did not connect: %r" % (failure or []))
            seq_restart = _read_view_file(guest, view2 + "/eventseq")
            base3, next3 = _seq_pair(seq_restart)
            if next3 > next2 and base3 <= next2 + 1:
                raise RuntimeError(
                    "restart advanced next without a gap base: %d next %d %d" %
                    (base3, next2, next3))
            if next3 < next2:
                raise RuntimeError(
                    "restart reused event ids: %d < %d" % (next3, next2))
            conns[1].sendall(b":bob!u@h PRIVMSG #test :after restart\r\n")
            deadline = time.monotonic() + 20
            restarted = ""
            while time.monotonic() < deadline:
                restarted = _read_view_file(guest, view2 + "/events")
                if "after restart" in restarted:
                    break
                time.sleep(0.1)
            rows = _event_lines(restarted)
            after = [seq for seq, line in rows if "after restart" in line]
            if not after:
                raise RuntimeError("restart event was not published:\n" + restarted)
            if after[0] <= next2:
                raise RuntimeError(
                    "restart reused id %d (first process reached %d)" %
                    (after[0], next2))
            print(
                "O9IRCFS CURSOR restart base=%d next=%d newseq=%d first-next=%d" %
                (base3, next3, after[0], next2), flush=True)
            complete = True
        except Exception:
            print(guest.log_tail(2500), file=sys.stderr)
            raise
        finally:
            stop.set()
            guest.stop()
            for conn in conns:
                try:
                    conn.close()
                except OSError:
                    pass
    if not complete:
        raise RuntimeError("cursor test did not complete")
    print("O9IRCFS CURSOR VM PASS: resume without loss, gap above 32 KiB, restart ids strictly increase")


def main():
    export_dir = os.environ.get("O9IRCFS_EXPORT_BINARIES")
    if export_dir and os.environ.get("O9IRC_VM_VTFS"):
        raise RuntimeError("O9IRCFS_EXPORT_BINARIES needs local QEMU mode")
    stress_count = int(os.environ.get("O9IRC_STRESS_COUNT", "0"))
    stress_batches = int(os.environ.get("O9IRC_STRESS_BATCHES", "1"))
    history_disabled = os.environ.get("O9IRC_NO_HISTORY") == "1"
    spawn_probe = os.environ.get("O9IRC_SPAWN_PROBE") == "1"
    string_probe = os.environ.get("O9IRC_STRING_PROBE") == "1"
    nick_conflict = os.environ.get("O9IRC_TEST_NICK_CONFLICT") == "1"
    cursor_mode = os.environ.get("O9IRC_TEST_CURSORS") == "1"
    setup_mode = os.environ.get("O9IRC_TEST_SETUP") == "1"
    tls_cli = os.environ.get("O9IRC_TEST_TLS_CLI") == "1"
    tls_mode = os.environ.get("O9IRC_TEST_TLS") == "1" or tls_cli
    if tls_mode and not (setup_mode or tls_cli):
        raise RuntimeError("O9IRC_TEST_TLS requires setup or TLS CLI mode")
    if cursor_mode:
        run_cursor_mode(ARCH, NIC)
        return
    tls_context = None
    accepted_nick = b"testnick_" if nick_conflict else b"testnick"
    complete = False
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:02", "o9ircfs-qemu-")
    failure = []
    received = []
    accepted = threading.Event()
    mismatch_seen = threading.Event()
    welcome_sent = threading.Event()
    guest_message = threading.Event()
    burst_processed = threading.Event()
    with guest, socket.socket() as server:
        server.bind((guest.listen_addr, 0))
        server.listen(2)
        port = server.getsockname()[1]

        def serve():
            try:
                server.settimeout(90)
                if tls_mode and setup_mode:
                    rejected_conn, _ = server.accept()
                    with tls_context.wrap_socket(rejected_conn, server_side=True) as rejected_tls:
                        rejected_tls.settimeout(20)
                        if rejected_tls.recv(1):
                            raise AssertionError("IRC bytes sent to untrusted TLS server")
                    mismatch_seen.set()
                conn, _ = server.accept()
                accepted.set()
                if tls_mode:
                    conn = tls_context.wrap_socket(conn, server_side=True)
                with conn:
                    conn.settimeout(30)
                    pending = b""

                    def get_line():
                        nonlocal pending
                        while b"\r\n" not in pending:
                            data = conn.recv(4096)
                            if not data:
                                raise AssertionError("IRC view closed connection early")
                            pending += data
                        line, pending = pending.split(b"\r\n", 1)
                        received.append(line.decode())
                        return line

                    assert get_line() == b"NICK testnick"
                    real_name = b"Setup Tester" if setup_mode else b"testnick"
                    assert get_line() == b"USER testnick 0 * :" + real_name
                    if nick_conflict:
                        conn.sendall(b":vm.test 433 * testnick :Nickname is already in use\r\n")
                        assert get_line() == b"NICK testnick_"
                    conn.sendall(b"@time=now :vm.test PING :view-token\r\n")
                    conn.sendall(b":vm.test 001 " + accepted_nick + b" :welcome\r\n")
                    assert get_line() == b"PONG :view-token"
                    assert get_line() == b"JOIN #test"
                    conn.sendall(b":vm.test 332 " + accepted_nick + b" #test :A topic from 9P\r\n")
                    conn.sendall(b":vm.test 353 " + accepted_nick + b" = #test :@alice bob " + accepted_nick + b"\r\n")
                    conn.sendall(b":vm.test 366 " + accepted_nick + b" #test :End of names\r\n")
                    conn.sendall(b":carol!u@h JOIN #test\r\n")
                    conn.sendall(b":bob!u@h PART #test :bye\r\n")
                    conn.sendall(b":dave!u@h JOIN #test\r\n")
                    conn.sendall(b":dave!u@h QUIT :gone\r\n")
                    conn.sendall(b":vm.test KICK #test carol :bye\r\n")
                    conn.sendall(b":vm.test MODE #test +o alice\r\n")
                    conn.sendall(b":vm.test TOPIC #test :New topic\r\n")
                    conn.sendall(b":vm.test NOTICE #test :server notice\r\n")
                    conn.sendall(b":alice!u@h PRIVMSG #test :view hello\r\n")
                    conn.sendall(b":alice!u@h PRIVMSG " + accepted_nick + b" :private hello\r\n")
                    welcome_sent.set()
                    assert get_line() == b"JOIN #other"
                    conn.sendall(b":vm.test 332 " + accepted_nick + b" #other :Other topic\r\n")
                    conn.sendall(b":vm.test 353 " + accepted_nick + b" = #other :@carol " + accepted_nick + b"\r\n")
                    conn.sendall(b":vm.test 366 " + accepted_nick + b" #other :End of names\r\n")
                    conn.sendall(b":carol!u@h PRIVMSG #other :other hello\r\n")
                    conn.sendall(b":bob!u@h PRIVMSG " + accepted_nick + b" :bob private\r\n")
                    assert get_line() == b"PRIVMSG #other :from view"
                    assert get_line() == b"PRIVMSG bob :reply"
                    assert get_line() == b"PRIVMSG #test :back to first"
                    assert get_line() == b"WHOIS bob"
                    conn.sendall(b":vm.test 311 testnick bob u h * :Bob Real\r\n")
                    conn.sendall(b":vm.test 318 testnick bob :End of whois\r\n")
                    assert get_line() == b"NOTICE bob :notice from view"
                    assert get_line() == b"PRIVMSG #other :\x01ACTION waves\x01"
                    assert get_line() == b"MODE #test +n"
                    conn.sendall(b":vm.test MODE #test +n\r\n")
                    assert get_line() == b"TOPIC #test :topic from view"
                    assert get_line() == b"AWAY :lunch"
                    assert get_line() == b"INVITE bob #other"
                    assert get_line() == b"KICK #test bob :bye"
                    guest_message.set()
                    for batch in range(stress_batches):
                        for i in range(stress_count):
                            number = batch * stress_count + i
                            conn.sendall(f":alice!u@h PRIVMSG #test :stress {number:04d}\r\n".encode())
                        if stress_count and not burst_processed.wait(120):
                            raise AssertionError("guest did not process IRC burst before disconnect")
                        burst_processed.clear()
            except Exception as exc:
                failure.append(exc)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            work = guest.workdir
            if tls_mode:
                cert = work / "server.crt"
                key = work / "server.key"
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                                "-sha256", "-nodes", "-subj", f"/CN={guest.host_addr}",
                                "-days", "1", "-keyout", str(key), "-out", str(cert)],
                               check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls_context.maximum_version = ssl.TLSVersion.TLSv1_2
                tls_context.load_cert_chain(cert, key)
                der = ssl.PEM_cert_to_DER_cert(cert.read_text())
                thumb = work / "trustedkeys"
                thumb.write_text("x509 sha256=" + hashlib.sha256(der).hexdigest() + "\n")
                bad_thumb = work / "badkeys"
                bad_thumb.write_text("x509 sha256=" + "0" * 64 + "\n")
            sources = ("ircfs.o9", "protocol.o9", "state.o9", "history.o9", "gui.o9",
                       "uiio.o9", "draw.o9", "ui_input_probe.o9", "profile_probe.o9",
                       "history_probe.o9")
            if spawn_probe:
                sources += ("spawn_memory_probe.o9",)
            if string_probe:
                sources += ("string_memory_probe.o9",)
            for name in sources:
                source = (OBJECTIVE / "stdlib" / name if name == "draw.o9" else
                          TEST_SOURCE if name == "ircfs.o9" else
                          ROOT / "test" / name if name in ("ui_input_probe.o9", "profile_probe.o9", "history_probe.o9", "spawn_memory_probe.o9", "string_memory_probe.o9") else
                          ROOT / name)
                guest.stage(name, source)
            if tls_mode:
                guest.stage("trustedkeys", thumb)
            if setup_mode:
                profile = f"{guest.host_addr}\t{port}\ttestnick\t#test\tSetup Tester"
                if tls_mode:
                    profile += "\ttls\t/tmp/trustedkeys"
                    guest.stage("badkeys", bad_thumb)
                commands = [("savecmd", "profile\t" + profile + "\n"),
                            ("connectcmd", "connect\t" + profile + "\n")]
                if tls_mode:
                    commands.append(("badcmd", "connect\t" +
                                     profile.replace("/tmp/trustedkeys", "/tmp/missingkeys") + "\n"))
                    commands.append(("mismatchcmd", "connect\t" +
                                     profile.replace("/tmp/trustedkeys", "/tmp/badkeys") + "\n"))
                for name, command in commands:
                    prepared = work / name
                    prepared.write_text(command)
                    guest.stage(name, prepared)
            guest.start()
            guest.prepare(sources, ARCH)
            if spawn_probe or string_probe:
                stem = "spawn_memory_probe" if spawn_probe else "string_memory_probe"
                tag = "SPAWN" if spawn_probe else "STRING"
                result = guest.run(f"o9build /tmp/{stem}.o9", 30)
                if f"built /tmp/{stem}" not in result:
                    raise RuntimeError(f"{tag} probe build failed:\n" + result)
                guest.run(f"/tmp/{stem} {guest.app('probe')} >/tmp/memory-probe.log >[2=1] &", 30)
                probe_sizes = []
                for marker in (f"{tag}_PROBE_START", f"{tag}_PROBE_DONE"):
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        output = guest.run("cat /tmp/memory-probe.log", 30)
                        if marker in output:
                            break
                        time.sleep(0.2)
                    else:
                        raise RuntimeError(f"spawn probe did not reach {marker}: {output!r}")
                    sizes = re.findall(r"\b(\d+)K\b", guest.run(f"ps | grep {stem}", 30))
                    print(f"O9IRC {tag} {marker} {sizes!r}", flush=True)
                    if not sizes:
                        raise RuntimeError(f"spawn probe process missing at {marker}")
                    probe_sizes.append(int(sizes[0]))
                if probe_sizes[1] - probe_sizes[0] > 128:
                    raise RuntimeError(f"{tag.lower()} probe memory grew: {probe_sizes!r} KiB")
                complete = True
                return
            build = guest.run("o9build /tmp/ircfs.o9", 30)
            if "built /tmp/ircfs" not in build:
                raise RuntimeError("o9build failed:\n" + build)
            gui_build = guest.run("o9build /tmp/gui.o9", 30)
            if "built /tmp/gui" not in gui_build:
                raise RuntimeError("GUI build failed:\n" + gui_build)
            probe_build = guest.run("o9build /tmp/ui_input_probe.o9", 30)
            if "built /tmp/ui_input_probe" not in probe_build:
                raise RuntimeError("GUI input probe build failed:\n" + probe_build)
            if setup_mode:
                profile_build = guest.run("o9build /tmp/profile_probe.o9", 30)
                if "built /tmp/profile_probe" not in profile_build:
                    raise RuntimeError("profile probe build failed:\n" + profile_build)
            history_build = guest.run("o9build /tmp/history_probe.o9", 30)
            if "built /tmp/history_probe" not in history_build:
                raise RuntimeError("history probe build failed:\n" + history_build)
            history_probe = guest.run(f"/tmp/history_probe {guest.app('history-probe')}", 30)
            if ("HISTORY_LIMIT_OK" not in history_probe or
                    "HISTORY_RAW_LIMIT_OK" not in history_probe or
                    "_FAIL" in history_probe):
                raise RuntimeError("compressed history probe failed:\n" + history_probe)
            if export_dir:
                guest.run(f"cp /tmp/ircfs {guest.files}/ircfs.{ARCH}", 30)
                guest.run(f"cp /tmp/gui {guest.files}/gui.{ARCH}", 30)
            if os.environ.get("O9IRCFS_COMPILE_ONLY"):
                complete = True
                print("O9IRCFS VM COMPILE PASS")
                return
            guest.configure_network()
            history_args = " /tmp/o9irc-history 0" if history_disabled else ""
            if tls_mode:
                guest.run(f"cp {guest.files}/trustedkeys /tmp/trustedkeys", 30)
            if setup_mode:
                if tls_mode:
                    guest.run(f"cp {guest.files}/badkeys /tmp/badkeys", 30)
                guest.run(f"/tmp/ircfs {guest.app('ircfs')} '' '' '' /tmp/o9irc-profile 262144 >/tmp/ircfs.log >[2=1] &", 30)
            elif tls_cli:
                guest.run(f"/tmp/ircfs {guest.app('ircfs')} tls!{guest.host_addr}!{port} testnick '#test' /tmp/o9irc-history 262144 /tmp/trustedkeys >/tmp/ircfs.log >[2=1] &", 30)
            else:
                guest.run(f"/tmp/ircfs {guest.app('ircfs')} tcp!{guest.host_addr}!{port} testnick '#test'{history_args} >/tmp/ircfs.log >[2=1] &", 30)
            guest.run("mkdir /mnt/o9irc", 30)
            mount = guest.run(f"mount -c /srv/{guest.app('ircfs')} /mnt/o9irc", 30)
            if "mount:" in mount:
                raise RuntimeError("9P mount failed:\n" + mount)
            if setup_mode:
                root = "/mnt/o9irc/view/networks/default"
                idle = guest.run(f"cat {root}/status", 30)
                if "disconnected" not in idle or accepted.is_set():
                    raise RuntimeError(f"service did not start disconnected: {idle!r}")
                saved = guest.run(f"/tmp/profile_probe {guest.app('probe')} {root}/input {guest.files}/savecmd", 30)
                if "o9irc-profile-write: " not in saved or "-1" in saved:
                    raise RuntimeError(f"profile save failed: {saved!r}")
                profile_view = guest.run(f"cat {root}/profile", 30)
                idle = guest.run(f"cat {root}/status", 30)
                if "Setup Tester" not in profile_view or "disconnected" not in idle:
                    raise RuntimeError(f"profile did not save without connecting: {profile_view!r} {idle!r}")
                if tls_mode:
                    rejected = guest.run(f"/tmp/profile_probe {guest.app('probe')} {root}/input {guest.files}/badcmd", 30)
                    bad_status = ""
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        bad_status = guest.run(f"cat {root}/statuslog", 30)
                        if "TLS trusted-keys file is missing" in bad_status:
                            break
                        time.sleep(0.2)
                    if ("o9irc-profile-write: " not in rejected or
                            "TLS trusted-keys file is missing" not in bad_status or
                            accepted.is_set()):
                        raise RuntimeError(f"TLS missing-key policy failed: {rejected!r} {bad_status!r}")
                    mismatch = guest.run(f"/tmp/profile_probe {guest.app('probe')} {root}/input {guest.files}/mismatchcmd", 30)
                    mismatch_status = ""
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        mismatch_status = guest.run(f"cat {root}/statuslog", 30)
                        if "TLS certificate does not match trusted keys" in mismatch_status:
                            break
                        time.sleep(0.2)
                    if ("o9irc-profile-write: " not in mismatch or
                            "TLS certificate does not match trusted keys" not in mismatch_status or
                            not mismatch_seen.wait(5) or accepted.is_set()):
                        raise RuntimeError(f"TLS mismatch policy failed: {mismatch!r} {mismatch_status!r} {failure!r}")
                started = guest.run(f"/tmp/profile_probe {guest.app('probe')} {root}/input {guest.files}/connectcmd", 30)
                if "o9irc-profile-write: " not in started or "-1" in started:
                    raise RuntimeError(f"profile connect failed: {started!r}")
            if not welcome_sent.wait(10):
                runtime = guest.run("cat /tmp/ircfs.log", 30)
                view_status = guest.run("cat /mnt/o9irc/view/networks/default/status", 30)
                view_queue = guest.run("cat /mnt/o9irc/view/networks/default/queue", 30)
                view_log = guest.run("cat /mnt/o9irc/view/networks/default/statuslog", 30)
                view_index = guest.run("cat /mnt/o9irc/view/networks/default/conversations", 30)
                raise RuntimeError(f"server handshake failed: accepted={accepted.is_set()} {failure or received}; runtime: {runtime}; view: {view_status}; queue: {view_queue}; index: {view_index}; log: {view_log}")
            deadline = time.monotonic() + 10
            status = ""
            while time.monotonic() < deadline:
                status = guest.run("cat /mnt/o9irc/view/networks/default/status", 30)
                if "connected" in status:
                    break
                if "view unavailable" in status:
                    guest.run("unmount /mnt/o9irc", 30)
                    guest.run(f"mount -c /srv/{guest.app('ircfs')} /mnt/o9irc", 30)
                time.sleep(0.1)
            if "connected" not in status:
                runtime = guest.run("cat /tmp/ircfs.log", 30)
                view_log = guest.run("cat /mnt/o9irc/view/networks/default/statuslog", 30)
                view_events = guest.run("cat /mnt/o9irc/view/networks/default/events", 30)
                root_listing = guest.run("ls /mnt/o9irc", 30)
                raise RuntimeError(f"9P status view missing:\n{status}\nruntime:\n{runtime}\nlog:\n{view_log}\nevents:\n{view_events}\nreceived:\n{received!r}\nfailure:\n{failure!r}\nroot:\n{root_listing}")
            deadline = time.monotonic() + 10
            events = ""
            while time.monotonic() < deadline:
                events = guest.run("cat /mnt/o9irc/view/networks/default/events", 30)
                if "view hello" in events and "private hello" in events:
                    break
                time.sleep(0.1)
            if "view hello" not in events or "private hello" not in events:
                raise RuntimeError("9P events view missing:\n" + events)
            topic = guest.run("cat /mnt/o9irc/view/networks/default/topic", 30)
            nicks = guest.run("cat /mnt/o9irc/view/networks/default/nicks", 30)
            modes = guest.run("cat /mnt/o9irc/view/networks/default/modes", 30)
            transcript = guest.run("cat /mnt/o9irc/view/networks/default/transcript", 30)
            statuslog = guest.run("cat /mnt/o9irc/view/networks/default/statuslog", 30)
            if "New topic" not in topic or "@alice" not in nicks or accepted_nick.decode() not in nicks:
                raise RuntimeError(f"9P topic/nicks missing: {topic!r} {nicks!r}")
            if "bob" in nicks or "carol" in nicks or "dave" in nicks:
                raise RuntimeError(f"part/quit/kick left stale nicks: {nicks!r}")
            if "+o" not in modes:
                raise RuntimeError(f"9P channel modes missing: {modes!r}")
            if "<alice> view hello" not in transcript:
                raise RuntimeError("9P transcript missing:\n" + transcript)
            for event in ("* carol joined", "* bob left (bye)",
                          "* dave quit (gone)", "* vm.test kicked carol (bye)",
                          "* vm.test changed the topic: New topic",
                          "-vm.test- server notice"):
                if event not in transcript:
                    raise RuntimeError(f"system event missing from transcript: {event!r}\n{transcript}")
            if f"332 {accepted_nick.decode()} #test" not in statuslog or "view hello" in statuslog:
                raise RuntimeError("9P status stream is not separated from chat:\n" + statuslog)
            if nick_conflict and "nickname in use; trying testnick_" not in statuslog:
                raise RuntimeError("nickname fallback was not shown in status:\n" + statuslog)
            if "private hello" in statuslog or "private hello" in transcript:
                raise RuntimeError("private message was mixed into another view")
            if f"332 {accepted_nick.decode()} #test" in transcript:
                raise RuntimeError("server replies leaked into chat transcript:\n" + transcript)
            index = guest.run("cat /mnt/o9irc/view/networks/default/conversations", 30)
            first = "channels/2374657374"
            alice = "users/616c696365"
            if first not in index or alice not in index:
                raise RuntimeError(f"conversation index missing: {index!r}")
            private = guest.run(f"cat /mnt/o9irc/view/networks/default/{alice}/transcript", 30)
            if "<alice> private hello" not in private:
                raise RuntimeError(f"private conversation missing: {private!r}")
            known = guest.run("cat /mnt/o9irc/view/networks/default/knownusers", 30)
            if "alice\tu\th" not in known or "carol\tu\th" not in known:
                raise RuntimeError(f"known-user table missing identities: {known!r}")
            user_field = guest.run(f"cat /mnt/o9irc/view/networks/default/{alice}/user", 30)
            host_field = guest.run(f"cat /mnt/o9irc/view/networks/default/{alice}/host", 30)
            if "u" not in user_field or "h" not in host_field:
                raise RuntimeError(f"per-user identity files missing: {user_field!r} {host_field!r}")
            queue_depth = guest.run("cat /mnt/o9irc/view/networks/default/queue", 30)
            if queue_depth.strip() not in ("0", "0\r"):
                raise RuntimeError(f"outbound queue did not drain: {queue_depth!r}")
            history_status = guest.run("cat /mnt/o9irc/view/networks/default/historystatus", 30)
            history_path = guest.run("cat /mnt/o9irc/view/networks/default/historypath", 30)
            if not history_disabled and ("saved" not in history_status or ".o9h" not in history_path):
                raise RuntimeError(f"history was not saved: {history_status!r} {history_path!r}")
            baseline_ps = guest.run("ps | grep ircfs", 30)
            baseline_sizes = [int(x) for x in re.findall(r"\b(\d+)K\b", baseline_ps)]
            write = guest.run(f"/tmp/ui_input_probe {guest.app('probe')} /mnt/o9irc/view/networks/default/input 'join #other'", 30)
            if "o9irc-ui-write: 12" not in write:
                raise RuntimeError("GUI join write failed:\n" + write)
            other = "channels/236f74686572"
            bob = "users/626f62"
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                index = guest.run("cat /mnt/o9irc/view/networks/default/conversations", 30)
                if other in index and bob in index:
                    break
                time.sleep(0.1)
            if other not in index or bob not in index:
                raise RuntimeError(f"multiple conversations missing: {index!r}")
            first_text = guest.run(f"cat /mnt/o9irc/view/networks/default/{first}/transcript", 30)
            other_text = guest.run(f"cat /mnt/o9irc/view/networks/default/{other}/transcript", 30)
            bob_text = guest.run(f"cat /mnt/o9irc/view/networks/default/{bob}/transcript", 30)
            if "view hello" not in first_text or "other hello" in first_text:
                raise RuntimeError(f"first channel was overwritten: {first_text!r}")
            if "other hello" not in other_text or "view hello" in other_text:
                raise RuntimeError(f"second channel routed incorrectly: {other_text!r}")
            if "bob private" not in bob_text or "bob private" in other_text:
                raise RuntimeError(f"private message routed incorrectly: {bob_text!r}")
            if not history_disabled:
                for conversation in (first, other, alice, bob):
                    saved = guest.run(f"cat /mnt/o9irc/view/networks/default/{conversation}/historystatus", 30)
                    path = guest.run(f"cat /mnt/o9irc/view/networks/default/{conversation}/historypath", 30)
                    if "saved" not in saved or ".o9h" not in path:
                        raise RuntimeError(f"compressed history missing for {conversation}: {saved!r} {path!r}")
            for command in ("say from view", "msg bob reply",
                            "msg #test back to first", "whois bob",
                            "notice bob notice from view", "me waves",
                            "mode #test +n", "topic #test topic from view",
                            "away lunch", "invite bob #other",
                            "kick #test bob :bye"):
                write = guest.run(f"/tmp/ui_input_probe {guest.app('probe')} /mnt/o9irc/view/networks/default/input '{command}'", 30)
                if "o9irc-ui-write:" not in write:
                    raise RuntimeError(f"GUI command write failed: {write!r}")
            if not guest_message.wait(20):
                raise RuntimeError(f"9P command not sent: {failure or received}")
            deadline = time.monotonic() + 10
            bob_text = ""
            while time.monotonic() < deadline:
                bob_text = guest.run(f"cat /mnt/o9irc/view/networks/default/{bob}/transcript", 30)
                if "notice from view" in bob_text and "Bob Real" in bob_text:
                    break
                time.sleep(0.1)
            if "notice from view" not in bob_text or "Bob Real" not in bob_text:
                raise RuntimeError(f"notice/whois did not reach the query transcript: {bob_text!r}")
            modes = guest.run(f"cat /mnt/o9irc/view/networks/default/{first}/modes", 30)
            if "+on" not in modes and "+no" not in modes:
                raise RuntimeError(f"outgoing MODE did not update channel modes: {modes!r}")
            if stress_count:
                previous_size = None
                for batch in range(stress_batches):
                    deadline = time.monotonic() + 120
                    needle = f"stress {(batch + 1) * stress_count - 1:04d}"
                    while time.monotonic() < deadline:
                        transcript = guest.run(f"cat /mnt/o9irc/view/networks/default/{first}/transcript", 30)
                        if needle in transcript:
                            break
                        time.sleep(0.2)
                    if needle not in transcript:
                        raise RuntimeError(f"IRC burst was not fully processed: {transcript[-300:]!r}")
                    current_ps = guest.run("ps | grep ircfs", 30)
                    current_sizes = [int(x) for x in re.findall(r"\b(\d+)K\b", current_ps)]
                    print(f"O9IRCFS MEMORY {baseline_sizes[0]} -> {current_sizes[0]} KiB after {(batch + 1) * stress_count} lines", flush=True)
                    if (previous_size is not None and stress_count >= 100 and
                            current_sizes[0] - previous_size > max(1024, 4 * stress_count)):
                        raise RuntimeError("IRC memory grew across repeated bursts")
                    previous_size = current_sizes[0]
                    burst_processed.set()
            thread.join(10)
            if thread.is_alive() or failure:
                raise RuntimeError(f"IRC server failed: {failure or 'timed out'}; received {received}")
            if history_disabled:
                complete = True
                return
            if setup_mode:
                guest.run(f"/tmp/ircfs {guest.app('replay')} '' '' '' /tmp/o9irc-profile 262144 >/tmp/ircfs-replay.log >[2=1] &", 30)
            elif tls_cli:
                guest.run(f"/tmp/ircfs {guest.app('replay')} tls!{guest.host_addr}!{port} testnick '#test' /tmp/o9irc-history 262144 /tmp/trustedkeys >/tmp/ircfs-replay.log >[2=1] &", 30)
            else:
                guest.run(f"/tmp/ircfs {guest.app('replay')} tcp!{guest.host_addr}!{port} testnick '#test' >/tmp/ircfs-replay.log >[2=1] &", 30)
            guest.run("mkdir /mnt/o9irc-replay", 30)
            if setup_mode:
                guest.run(f"mount -c /srv/{guest.app('replay')} /mnt/o9irc-replay", 30)
                restarted = guest.run(f"/tmp/profile_probe {guest.app('probe')} /mnt/o9irc-replay/view/networks/default/input {guest.files}/connectcmd", 30)
                if "o9irc-profile-write: " not in restarted or "-1" in restarted:
                    raise RuntimeError(f"restarted profile connect failed: {restarted!r}")
                guest.run("unmount /mnt/o9irc-replay", 30)
            replay = ""
            deadline = time.monotonic() + 10
            replay_path = "channels/2374657374/transcript" if setup_mode else "transcript"
            while time.monotonic() < deadline:
                guest.run(f"mount -c /srv/{guest.app('replay')} /mnt/o9irc-replay", 30)
                replay = guest.run(f"cat /mnt/o9irc-replay/view/networks/default/{replay_path}", 30)
                if "<alice> view hello" in replay:
                    break
                guest.run("unmount /mnt/o9irc-replay", 30)
                time.sleep(0.2)
            if "<alice> view hello" not in replay:
                raise RuntimeError("history did not survive service restart:\n" + replay)
            if setup_mode:
                restored_profile = guest.run("cat /mnt/o9irc-replay/view/networks/default/profile", 30)
                if "Setup Tester" not in restored_profile:
                    raise RuntimeError("connection profile did not survive service restart:\n" + restored_profile)
            for conversation, expected in ((other, "other hello"),
                                           (alice, "private hello"),
                                           (bob, "bob private")):
                restored = guest.run(f"cat /mnt/o9irc-replay/view/networks/default/{conversation}/transcript", 30)
                if expected not in restored:
                    raise RuntimeError(f"compressed history did not restore {conversation}: {restored!r}")
            complete = True
        except Exception:
            print(guest.log_tail(2500), file=sys.stderr)
            raise
        finally:
            guest.stop()
            if complete and export_dir:
                destination = Path(export_dir)
                destination.mkdir(parents=True, exist_ok=True)
                for name in ("ircfs", "gui"):
                    guest.fetch_staged(f"{name}.{ARCH}", destination / f"{name}.{ARCH}")
    mode = "TLS command line" if tls_cli else "TLS profile and pin rejection" if tls_mode else "plain TCP"
    print(f"O9IRCFS VM PASS ({mode}): multiple channels, private messages, 9P routing, compressed history")


if __name__ == "__main__":
    main()
