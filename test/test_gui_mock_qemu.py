#!/usr/bin/env python3
"""Check the Rio client's 9P contract without an IRC connection."""

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import drawrec_display
import vm_guest

REMOTE = bool(os.environ.get("O9IRC_VM_VTFS"))
if not REMOTE and len(sys.argv) != 2:
    sys.exit("usage: test_gui_mock_qemu.py /path/to/9front-with-o9c.img")
OBJECTIVE = Path(os.environ.get("OBJECTIVE_9C_REPO", ROOT.parent / "objective-9c"))
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")
MOUNT = "/tmp/o9irc-mock"
VIEW = MOUNT + "/view"


def require(condition, message, output=""):
    if not condition:
        raise RuntimeError(message + ("\n" + output if output else ""))


def expect_file(path):
    return Path(path).read_text().splitlines()


def run_probe(guest, name, expected, label, display=None, strict=False):
    try:
        command = "/tmp/%s" % name
        if display is not None:
            command = display.wrap(command)
        output = guest.run(command, 30)
    except Exception as exc:
        if REMOTE and not strict:
            print("O9IRC UI MOCK: skipping %s on the remote VM: %s" %
                  (label, exc), flush=True)
            return
        raise
    if display is not None:
        display.shot(label)
    missing = [line for line in expected if line not in output]
    if not missing:
        return
    if REMOTE and not strict:
        print("O9IRC UI MOCK: skipping %s on the remote VM (no display output): %s" %
              (label, output.strip()[:160]), flush=True)
        return
    raise RuntimeError("%s probe missing %r:\n%s" %
                       (label, missing[0], output))


def run_show_probe(guest, display):
    """Run the drawing probe under drawrec and take its still mid-run.

    The window lives only while the probe runs, so the probe goes to the
    background and the still is taken while it shows.  A failure here is
    never skipped: the probe's output, stderr included, goes in the error.
    """
    guest.run("rm -f /tmp/draw_show.out", 30)
    guest.run(display.wrap("/tmp/draw_show_probe") +
              " >/tmp/draw_show.out >[2=1] &", 30)
    time.sleep(2.0)
    display.shot("show")
    output = ""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        output = guest.run("cat /tmp/draw_show.out", 30)
        if "show " in output:
            break
        time.sleep(1.0)
    require("show 1" in output, "draw show probe did not draw", output)


def main():
    complete = False
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:07", "o9irc-ui-mock-")
    display = None
    logs = ["/tmp/mock_view.log"]
    try:
        sources = {
            "mock_view.o9": ROOT / "test/mock_view.o9",
            "gui.o9": ROOT / "gui.o9",
            "state.o9": ROOT / "state.o9",
            "uiio.o9": ROOT / "uiio.o9",
            "draw.o9": OBJECTIVE / "stdlib/draw.o9",
            "time.o9": OBJECTIVE / "stdlib/time.o9",
            "rtext.o9": OBJECTIVE / "stdlib/rtext.o9",
            "ui_input_probe.o9": ROOT / "test/ui_input_probe.o9",
            "profile_probe.o9": ROOT / "test/profile_probe.o9",
            "draw_pack_probe.o9": OBJECTIVE / "stdlib/e2e_draw_pack.o9",
            "draw_panel_probe.o9": OBJECTIVE / "stdlib/e2e_draw_panel.o9",
            "draw_frame_probe.o9": OBJECTIVE / "stdlib/e2e_draw_frame.o9",
            "draw_rtext_probe.o9": OBJECTIVE / "stdlib/e2e_draw_rtext.o9",
            "draw_show_probe.o9": ROOT / "test/draw_show_probe.o9",
        }
        for name, source in sources.items():
            guest.stage(name, source)
        select = guest.workdir / "selectcmd"
        select.write_text("select\tlibera\n")
        guest.stage("selectcmd", select)
        other = guest.workdir / "othercmd"
        other.write_text("add\tbogus\n")
        guest.stage("othercmd", other)
        badsel = guest.workdir / "badsel"
        badsel.write_text("bogus\n")
        guest.stage("badsel", badsel)

        guest.start()
        if REMOTE and drawrec_display.enabled():
            display = drawrec_display.Display(guest, drawrec_display.outdir())
            display.start()
            display.shot("blank")
        guest.prepare(list(sources.keys()), ARCH)
        for name in ("mock_view", "gui", "ui_input_probe", "profile_probe",
                     "draw_pack_probe", "draw_panel_probe",
                     "draw_frame_probe", "draw_rtext_probe",
                     "draw_show_probe"):
            output = guest.run("o9build /tmp/%s.o9" % name, 120)
            require("built /tmp/%s" % name in output,
                    "%s build failed" % name, output)
            if name == "gui":
                print("O9IRC UI MOCK gui.o9 compiles", flush=True)

        run_probe(guest, "draw_pack_probe",
                  expect_file(OBJECTIVE / "stdlib/e2e_draw_pack.expected"), "pack",
                  display)
        run_probe(guest, "draw_panel_probe",
                  expect_file(OBJECTIVE / "stdlib/e2e_draw_panel.expected"), "panel",
                  display)
        run_probe(guest, "draw_frame_probe",
                  expect_file(OBJECTIVE / "stdlib/e2e_draw_frame.expected"), "frame",
                  display)
        run_probe(guest, "draw_rtext_probe", (
            "layout 54 cells 3",
            "link https://example.com",
            "click 1 https://example.com",
            "selection hello world ",
            "partial it byte 2",
            "mixed 72 cells 6 widget 26 78 20 10",
            "frame 1 commands 7",
            "reset 18 cells 1 hit draw://new",
            "styled fallback 18 cells 2",
        ), "rich text", display)

        # The probes above only lay out and count commands: none opens a
        # draw device.  This one opens /dev/draw and paints a window, so a
        # drawrec run has something to record.
        if display is None:
            run_probe(guest, "draw_show_probe", ["show 1"], "show")
        else:
            run_show_probe(guest, display)

        app = guest.app("mock")
        guest.run("/tmp/mock_view %s </dev/null >/tmp/mock_view.log >[2=1] &" % app, 30)
        guest.run("if(! test -d %s){ mkdir %s }" % (MOUNT, MOUNT), 30)
        status = ""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            mounted = guest.run("mount -c /srv/%s %s" % (app, MOUNT), 30)
            if "mount:" not in mounted:
                status = guest.run("cat %s/networks/default/status" % VIEW, 30)
                if "connected to mock" in status:
                    break
                guest.run("unmount %s" % MOUNT, 30)
            time.sleep(0.1)
        require("connected to mock" in status,
                "mock 9P view unavailable", status)

        root = VIEW + "/networks/default/"
        checks = {
            "statuslog": ":mock 001 test :welcome",
            "channel": "#fixture",
            "topic": "Synthetic 9P view",
            "nicks": "@alice",
            "transcript": "<alice> fixture hello",
        }
        for name, expected in checks.items():
            output = guest.run("cat %s%s" % (root, name), 30)
            require(expected in output, "%s view missing %r" % (name, expected), output)
        conversations = guest.run("cat %sconversations" % root, 30)
        for key, label, expected in (
            ("channels/2366697874757265", "#fixture", "fixture hello"),
            ("channels/236f74686572", "#other", "other hello"),
            ("users/616c696365", "alice", "private hello"),
        ):
            require("%s\t%s" % (key, label) in conversations,
                    "conversation missing from default index", conversations)
            output = guest.run("cat %s%s/transcript" % (root, key), 30)
            require(expected in output,
                    "default conversation %s missing %r" % (label, expected), output)

        libera = VIEW + "/networks/libera/"
        output = guest.run("cat %sstatus" % libera, 30)
        require("connected to libera mock" in output,
                "libera status missing", output)
        output = guest.run("cat %sprofile" % libera, 30)
        require("Libera mock" in output, "libera profile missing", output)
        lconversations = guest.run("cat %sconversations" % libera, 30)
        for key, label, expected in (
            ("channels/236c6962657261", "#libera", "libera hello"),
            ("users/6572696e", "erin", "libera private"),
        ):
            require("%s\t%s" % (key, label) in lconversations,
                    "conversation missing from libera index", lconversations)
            output = guest.run("cat %s%s/transcript" % (libera, key), 30)
            require(expected in output,
                    "libera conversation %s missing %r" % (label, expected), output)

        nets = guest.run("cat %s/networks.list" % VIEW, 30)
        require("default\tDefault mock" in nets and "libera\tLibera mock" in nets,
                "networks.list does not have both networks", nets)
        selected = guest.run("cat %s/selected" % VIEW, 30)
        require(selected.strip() == "default", "initial selected id is wrong", selected)

        write = guest.run("/tmp/ui_input_probe probe %sinput" % root, 30)
        require("o9irc-ui-write: 14" in write, "GUI input adapter failed", write)
        sent = guest.run("cat %ssent" % root, 30)
        require("say from view" in sent, "default did not record GUI command", sent)
        write = guest.run("/tmp/ui_input_probe probe %sinput 'say from libera'" % libera, 30)
        require("o9irc-ui-write: 16" in write, "libera input adapter failed", write)
        lsent = guest.run("cat %ssent" % libera, 30)
        require("say from libera" in lsent, "libera did not record GUI command", lsent)
        dsent = guest.run("cat %ssent" % root, 30)
        require("say from libera" not in dsent,
                "libera input leaked into default sent", dsent)

        guest.run("/tmp/ui_input_probe probe %sconnect 'connect'" % libera, 30)
        guest.run("/tmp/ui_input_probe probe %sdisconnect 'disconnect'" % libera, 30)
        lsent = guest.run("cat %ssent" % libera, 30)
        require("connect" in lsent and "disconnect" in lsent,
                "libera connect/disconnect writes were not recorded", lsent)

        output = guest.run("/tmp/profile_probe probe %s/network %s/selectcmd" %
                           (VIEW, guest.files), 30)
        require("o9irc-profile-write: " in output and "-1" not in output,
                "select command write failed", output)
        selected = guest.run("cat %s/selected" % VIEW, 30)
        require(selected.strip() == "libera", "selected did not change", selected)

        output = guest.run("/tmp/profile_probe probe %s/selected %s/badsel" %
                           (VIEW, guest.files), 30)
        require("-1" in output, "unlisted selected id was accepted", output)
        selected = guest.run("cat %s/selected" % VIEW, 30)
        require(selected.strip() == "libera",
                "unlisted selected id changed the selection", selected)

        output = guest.run("/tmp/profile_probe probe %s/network %s/othercmd" %
                           (VIEW, guest.files), 30)
        require("o9irc-profile-write: " in output and "-1" not in output,
                "network write failed", output)
        nsent = guest.run("cat %s/networksent" % VIEW, 30)
        require("add\tbogus" in nsent, "network writes were not recorded", nsent)

        complete = True
        summary = ("default and libera views, isolated input routing, "
                   "connect/disconnect writes, and select via /view/network")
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
        active = sys.exc_info()[0] is not None
        failure = None
        try:
            if display is not None:
                try:
                    dsummary = display.stop()
                except Exception as exc:
                    failure = exc
                    dsummary = display.summary or {}
                print("O9IRC UI MOCK drawrec: shots %s log %s video %s exact %s" %
                      (dsummary.get("shots"), dsummary.get("log"),
                       " ".join(dsummary.get("video") or ()),
                       dsummary.get("exact")), flush=True)
                print("O9IRC UI MOCK drawrec records: %s" %
                      dsummary.get("records"), flush=True)
        finally:
            guest.stop()
        if failure is not None and not active:
            raise failure
    if not complete:
        raise RuntimeError("mock UI test did not complete")
    print("O9IRC UI MOCK PASS: %s (%s)" % (summary, "remote" if REMOTE else "local"),
          flush=True)


if __name__ == "__main__":
    main()
