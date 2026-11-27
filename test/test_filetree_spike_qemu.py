#!/usr/bin/env python3
"""Live add/remove of mounted FileTree subtrees through a 9P view."""

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_guest

if not os.environ.get("O9IRC_VM_VTFS") and len(sys.argv) != 2:
    sys.exit("usage: test_filetree_spike_qemu.py /path/to/9front-with-o9c.img")
ARCH = os.environ.get("O9IRC_VM_ARCH", "386")
if ARCH not in ("386", "amd64"):
    sys.exit("O9IRC_VM_ARCH must be 386 or amd64")
NIC = os.environ.get("O9IRC_VM_NIC", "e1000" if ARCH == "amd64" else "ne2k_pci")
SOURCE = ROOT / "test" / "filetree_spike.o9"
MOUNT = "/tmp/spike-mnt"
VIEW = MOUNT + "/view"


def mark(name):
    """Split a literal so it cannot match itself in the echoed command line."""
    return name[:2] + "''" + name[2:]


def section(text, begin, end):
    b = text.find(begin)
    if b < 0:
        return None
    b += len(begin)
    e = text.find(end, b)
    if e < 0:
        return None
    return text[b:e]


def rest_of_line(text, marker):
    i = text.find(marker)
    if i < 0:
        return None
    i += len(marker)
    j = text.find("\n", i)
    if j < 0:
        j = len(text)
    return text[i:j].strip()


def words(text):
    return [w for w in (text or "").split() if w]


def base_names(text):
    # Plan 9 ls prints the operand path, not just the final element.
    return [w.rsplit("/", 1)[-1] for w in words(text)]


def require(condition, message, output=""):
    if not condition:
        detail = "\n" + output if output else ""
        raise RuntimeError(message + detail)


def read_text(run, path, marker):
    """Read one file through the view and return the text between markers."""
    out = run(f"echo {mark(marker + '_BEGIN')}; cat {path}; "
              f"echo {mark(marker + '_END')}", 30)
    body = section(out, marker + "_BEGIN", marker + "_END")
    require(body is not None, f"{path}: read markers missing", out)
    return body.strip()


def list_rows(run, marker):
    out = run(f"echo {mark(marker + '_BEGIN')}; cat {VIEW}/list; "
              f"echo {mark(marker + '_END')}", 30)
    body = section(out, marker + "_BEGIN", marker + "_END")
    require(body is not None, "list: markers missing", out)
    rows = {}
    for line in body.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        if fields[0] not in ("alpha", "beta", "gamma"):
            continue
        rows[fields[0]] = fields[1]
    return rows, out


def main():
    complete = False
    app = None
    guest = vm_guest.from_env(ARCH, NIC, "52:54:00:44:19:03", "o9irc-spike-")
    try:
        app = guest.app("spike")
        guest.stage("filetree_spike.o9", SOURCE)
        guest.start()
        guest.prepare(["filetree_spike.o9"], ARCH)
        build = guest.run("o9build /tmp/filetree_spike.o9", 60)
        if "built /tmp/filetree_spike" not in build:
            raise RuntimeError("o9build failed:\n" + build)
        guest.run(f"/tmp/filetree_spike {app} >/tmp/filetree_spike.log >[2=1] &", 30)
        guest.run(f"if(! test -d {MOUNT}){{ mkdir {MOUNT} }}", 30)
        mounted = ""
        for _ in range(40):
            mounted = guest.run(f"mount -c /srv/{app} {MOUNT}", 30)
            if "mount:" not in mounted:
                break
            time.sleep(0.1)
        if "mount:" in mounted:
            log = guest.run("cat /tmp/filetree_spike.log", 30)
            raise RuntimeError("9P mount failed:\n" + mounted + "\n" + log)

        # (a) a fresh view has an empty networks directory.
        out = guest.run(f"if(test -d {VIEW}/networks){{ echo {mark('SPIKE_A_DIR_OK')} }}; "
                        f"names=`{{ls {VIEW}/networks}}; "
                        f"echo {mark('SPIKE_A_COUNT')} $#names", 30)
        require("SPIKE_A_DIR_OK" in out, "view/networks is missing", out)
        count = rest_of_line(out, "SPIKE_A_COUNT")
        require(count == "0", f"initial networks listing is not empty: {count!r}", out)

        # (b) add two subtrees and read through both mounts.
        out = guest.run(f"echo add alpha 0 >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_B_ADD_ALPHA_ST')} $status; "
                        f"echo add beta 1 >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_B_ADD_BETA_ST')} $status; "
                        f"echo add delta 9 >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_B_BAD_ST')} $status", 30)
        names_out = guest.run(f"names=`{{ls {VIEW}/networks}}; "
                              f"echo {mark('SPIKE_B_NAMES')} $names", 30)
        names = base_names(rest_of_line(names_out, "SPIKE_B_NAMES"))
        require("alpha" in names and "beta" in names and "delta" not in names,
                f"add alpha/beta did not produce the expected listing: {names!r}",
                names_out)
        alpha = read_text(guest.run, f"{VIEW}/networks/alpha/status", "SPIKE_B_ALPHA")
        beta = read_text(guest.run, f"{VIEW}/networks/beta/status", "SPIKE_B_BETA")
        require(alpha == "slot 0", f"alpha status mismatch: {alpha!r}")
        require(beta == "slot 1", f"beta status mismatch: {beta!r}")
        rows, rows_out = list_rows(guest.run, "SPIKE_B_LIST")
        require(rows == {"alpha": "0", "beta": "1"},
                f"list mismatch after adds: {rows!r}", rows_out)

        # (c) remove beta while a cwd and an open fid point inside it.
        step_c = (
            f"v={VIEW}; cd $v/networks/beta; "
            f"echo {mark('C_CD_S')} $status; "
            f"{{sleep 4; cat}} <$v/networks/beta/status >/tmp/spike-held & "
            f"sleep 1; "
            f"echo remove beta >{VIEW}/ctl; "
            f"echo {mark('C_LS_B')}; ls; "
            f"echo {mark('C_LS_E')}; "
            f"echo {mark('C_LS_S')} $status; "
            f"echo {mark('C_CAT_B')}; cat status; "
            f"echo {mark('C_CAT_E')}; "
            f"echo {mark('C_CAT_S')} $status; "
            f"echo {mark('C_ABS_B')}; cat {VIEW}/networks/beta/status; "
            f"echo {mark('C_ABS_E')}; "
            f"echo {mark('C_ABS_S')} $status; "
            f"sleep 5; "
            f"echo {mark('C_H_B')}; cat /tmp/spike-held; "
            f"echo {mark('C_H_E')}; "
            f"echo {mark('C_H_S')} $status; "
            f"cd /; echo {mark('C_DONE')}"
        )
        out = guest.run(step_c, 60)
        print("SPIKE removed-directory raw output:\n" + out, flush=True)
        require(rest_of_line(out, "C_DONE") is not None,
                "removed-directory probe did not reach the end", out)
        require(rest_of_line(out, "C_CD_S") == "",
                "could not enter networks/beta before removal", out)
        raw_ls = section(out, "C_LS_B", "C_LS_E")
        raw_cat = section(out, "C_CAT_B", "C_CAT_E")
        raw_abs = section(out, "C_ABS_B", "C_ABS_E")
        raw_held = section(out, "C_H_B", "C_H_E")
        inside_ls = (raw_ls or "").strip()
        inside_ls_st = rest_of_line(out, "C_LS_S")
        inside_cat = (raw_cat or "").strip()
        inside_cat_st = rest_of_line(out, "C_CAT_S")
        abs_cat = (raw_abs or "").strip()
        abs_cat_st = rest_of_line(out, "C_ABS_S")
        held = (raw_held or "").strip()
        held_st = rest_of_line(out, "C_H_S")
        require(None not in (raw_ls, raw_cat, raw_abs, raw_held),
                "removed-directory probe output markers missing", out)
        require(inside_ls_st is not None and inside_cat_st is not None and
                abs_cat_st is not None and held_st is not None,
                "removed-directory probe status markers missing", out)

        # (d) only alpha remains and it still reads.
        names_out = guest.run(f"names=`{{ls {VIEW}/networks}}; "
                              f"echo {mark('SPIKE_D_NAMES')} $names", 30)
        names = base_names(rest_of_line(names_out, "SPIKE_D_NAMES"))
        require(names == ["alpha"], f"post-remove listing mismatch: {names!r}", names_out)
        alpha = read_text(guest.run, f"{VIEW}/networks/alpha/status", "SPIKE_D_ALPHA")
        require(alpha == "slot 0", f"alpha stopped reading after remove: {alpha!r}")
        rows, rows_out = list_rows(guest.run, "SPIKE_D_LIST")
        require(rows == {"alpha": "0"}, f"post-remove list mismatch: {rows!r}", rows_out)

        # (e) re-add beta on a different slot and gamma on beta's old slot.
        out = guest.run(f"echo add beta 2 >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_E_ADD_BETA_ST')} $status; "
                        f"echo add gamma 1 >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_E_ADD_GAMMA_ST')} $status", 30)
        names_out = guest.run(f"names=`{{ls {VIEW}/networks}}; "
                              f"echo {mark('SPIKE_E_NAMES')} $names", 30)
        names = base_names(rest_of_line(names_out, "SPIKE_E_NAMES"))
        require(sorted(names) == ["alpha", "beta", "gamma"],
                f"re-add listing mismatch: {names!r}", names_out)
        beta = read_text(guest.run, f"{VIEW}/networks/beta/status", "SPIKE_E_BETA")
        gamma = read_text(guest.run, f"{VIEW}/networks/gamma/status", "SPIKE_E_GAMMA")
        require(beta == "slot 2", f"beta slot mismatch after re-add: {beta!r}")
        require(gamma == "slot 1", f"gamma slot mismatch: {gamma!r}")
        rows, rows_out = list_rows(guest.run, "SPIKE_E_LIST")
        require(rows == {"alpha": "0", "beta": "2", "gamma": "1"},
                f"list mismatch after re-add: {rows!r}", rows_out)
        out = guest.run(f"echo remove alpha >{VIEW}/ctl; "
                        f"echo {mark('SPIKE_E_REMOVE_ALPHA_ST')} $status", 30)
        names_out = guest.run(f"names=`{{ls {VIEW}/networks}}; "
                              f"echo {mark('SPIKE_E_NAMES2')} $names", 30)
        names = base_names(rest_of_line(names_out, "SPIKE_E_NAMES2"))
        require(sorted(names) == ["beta", "gamma"],
                f"listing after alpha removal mismatch: {names!r}", names_out)
        beta = read_text(guest.run, f"{VIEW}/networks/beta/status", "SPIKE_E_BETA2")
        gamma = read_text(guest.run, f"{VIEW}/networks/gamma/status", "SPIKE_E_GAMMA2")
        require(beta == "slot 2", f"beta broken after removing alpha: {beta!r}")
        require(gamma == "slot 1", f"gamma broken after removing alpha: {gamma!r}")

        # (f) a fresh mount sees the same current state.
        out = guest.run(f"cd /; unmount {MOUNT}; "
                        f"echo {mark('SPIKE_F_UNMOUNT_ST')} $status; "
                        f"mount -c /srv/{app} {MOUNT}; "
                        f"echo {mark('SPIKE_F_MOUNT_ST')} $status", 30)
        unmount_st = rest_of_line(out, "SPIKE_F_UNMOUNT_ST")
        mount_st = rest_of_line(out, "SPIKE_F_MOUNT_ST")
        require(unmount_st == "", f"unmount failed: {unmount_st!r}", out)
        require(mount_st == "", f"remount failed: {mount_st!r}", out)
        names_out = guest.run(f"names=`{{ls {VIEW}/networks}}; "
                              f"echo {mark('SPIKE_F_NAMES')} $names", 30)
        names = base_names(rest_of_line(names_out, "SPIKE_F_NAMES"))
        require(sorted(names) == ["beta", "gamma"],
                f"fresh-mount listing mismatch: {names!r}", names_out)
        beta = read_text(guest.run, f"{VIEW}/networks/beta/status", "SPIKE_F_BETA")
        gamma = read_text(guest.run, f"{VIEW}/networks/gamma/status", "SPIKE_F_GAMMA")
        require(beta == "slot 2", f"beta mismatch after remount: {beta!r}")
        require(gamma == "slot 1", f"gamma mismatch after remount: {gamma!r}")
        rows, rows_out = list_rows(guest.run, "SPIKE_F_LIST")
        require(rows == {"beta": "2", "gamma": "1"},
                f"fresh-mount list mismatch: {rows!r}", rows_out)

        # (g) the service is still alive.
        rows, rows_out = list_rows(guest.run, "SPIKE_G_LIST")
        require(rows == {"beta": "2", "gamma": "1"},
                f"service did not survive live mutation: {rows!r}", rows_out)

        complete = True
        summary = (
            f"absolute walk st={abs_cat_st!r} out={abs_cat!r}; "
            f"cwd inside removed dir: ls st={inside_ls_st!r} out={inside_ls!r}, "
            f"cat status st={inside_cat_st!r} out={inside_cat!r}; "
            f"held fid st={held_st!r} out={held!r}"
        )
        print("O9IRC FILETREE SPIKE PASS: " + summary.replace("\n", " "), flush=True)
    except Exception:
        if guest is not None:
            print(guest.log_tail(4000), file=sys.stderr)
        raise
    finally:
        guest.stop()
    if not complete:
        raise RuntimeError("filetree spike did not complete")


if __name__ == "__main__":
    main()
