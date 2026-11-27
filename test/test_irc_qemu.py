#!/usr/bin/env python3
"""Exercise the o9c IRC client against a local server from a 9front VM."""

import os
import socket
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_irc_qemu.py /path/to/9front.img")


def main():
    nick_conflict = os.environ.get("O9IRC_TEST_NICK_CONFLICT") == "1"
    accepted_nick = b"testnick_" if nick_conflict else b"testnick"
    guest = vm_guest.from_env("386", "ne2k_pci", "52:54:00:44:19:01", "o9irc-qemu-")
    received = []
    failure = []
    guest_message = threading.Event()
    with guest, socket.socket() as server:
        server.bind((guest.listen_addr, 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve():
            try:
                server.settimeout(90)
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(30)
                    pending = b""

                    def get_line():
                        nonlocal pending
                        while b"\r\n" not in pending:
                            data = conn.recv(4096)
                            if not data:
                                raise AssertionError("client disconnected before expected IRC line")
                            pending += data
                        line, pending = pending.split(b"\r\n", 1)
                        received.append(line.decode())
                        return line

                    assert get_line() == b"NICK testnick"
                    assert get_line() == b"USER testnick 0 * :testnick"
                    if nick_conflict:
                        conn.sendall(b":vm.test 433 * testnick :Nickname is already in use\r\n")
                        assert get_line() == b"NICK testnick_"
                    conn.sendall(b"PING :split-")
                    conn.sendall(b"token\r\n:vm.test 001 " + accepted_nick + b" :welcome\r\n")
                    assert get_line() == b"PONG :split-token"
                    assert get_line() == b"JOIN #test"
                    conn.sendall(b":alice!u@h PRIVMSG #test :hello from server\r\n")
                    assert get_line() == b"PRIVMSG #test :hello from guest"
                    guest_message.set()
                    assert get_line() == b"QUIT :leaving"
            except Exception as exc:
                failure.append(exc)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            guest.stage("irc.o9", ROOT / "irc.o9")
            guest.stage("protocol.o9", ROOT / "protocol.o9")
            guest.start()
            guest.prepare(["irc.o9", "protocol.o9"], "386")
            build = guest.run("o9build /tmp/irc.o9", 120)
            if "built /tmp/irc" not in build:
                raise RuntimeError("o9build failed")
            guest.configure_network()
            guest_command = f"/tmp/irc {guest.app('irc')} tcp!{guest.host_addr}!{port} testnick '#test'"
            guest.type(guest_command + "\n")
            if guest.expect(["irc: connected;"], 40) is None:
                raise RuntimeError("IRC connection did not start")
            if guest.expect(["hello from server"], 30) is None:
                raise RuntimeError("server PRIVMSG was not displayed")
            guest.type("hello from guest\n")
            if not guest_message.wait(10):
                raise RuntimeError(f"guest PRIVMSG was not sent; received {received}")
            guest.type("/quit\n")
            if not guest.wait_shell(40):
                raise RuntimeError("IRC client did not quit")
            thread.join(10)
            if thread.is_alive() or failure:
                raise RuntimeError(f"IRC server failed: {failure or 'timed out'}; received {received}")
            output = guest.log_tail(1 << 20)
            if "hello from server" not in output:
                raise RuntimeError("server PRIVMSG was not displayed")
        except Exception:
            print(guest.log_tail(8000), file=sys.stderr)
            raise
    print("O9IRC VM PASS: registration, fragmented PING/PONG, JOIN, receive, send, quit")


if __name__ == "__main__":
    main()
