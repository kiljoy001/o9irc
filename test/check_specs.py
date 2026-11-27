#!/usr/bin/env python3
"""Run the o9irc formal specs.

Every spec/*.smt2 file starts with a line like

    ; expect: unsat unsat sat

and is checked with z3.  Every spec/*.cfg starts with

    \\* expect: pass

or

    \\* expect: violation <Name>

followed by

    \\* spec: <Module>

and is checked with SANY once per module, then TLC.  Deadlock checking stays
on: a pass must say "Model checking completed. No error has been found."  An
expected invariant must produce exactly "Error: Invariant <Name> is violated."
An expected temporal property must produce "Error: Temporal properties were
violated." and <Name> must be the only PROPERTY in the cfg.

Run:

    python3 test/check_specs.py
    python3 test/check_specs.py split_p1.smt2 Registry.cfg
    python3 test/check_specs.py --timeout-z3 60 --timeout-tlc 300

Requirements: z3, Java, and tla2tools.jar.  The jar is taken from
$TLA2TOOLS, else ~/.cache/z3-tla-mcp/tla2tools.jar.  z3 is $Z3, PATH, or
~/.local/bin/z3.  No network access is used.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "spec"

CFG_KEYWORDS = {
    "CONSTANT", "CONSTANTS", "SPECIFICATION", "INVARIANT", "INVARIANTS",
    "PROPERTY", "PROPERTIES", "SYMMETRY", "VIEW", "CONSTRAINT",
    "CHECK_DEADLOCK", "ALIAS", "POSTCONDITION", "ACTION_CONSTRAINT",
}


def find_z3():
    env = os.environ.get("Z3")
    if env:
        return env
    found = shutil.which("z3")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "z3"
    if local.exists():
        return str(local)
    return None


def find_jar():
    env = os.environ.get("TLA2TOOLS")
    if env:
        return Path(env)
    return Path.home() / ".cache" / "z3-tla-mcp" / "tla2tools.jar"


def expect_z3(path):
    first = path.read_text().splitlines()[0].strip()
    if not first.startswith("; expect:"):
        raise ValueError("first line must start with '; expect:'")
    return first.split(":", 1)[1].split()


def expect_cfg(path):
    lines = path.read_text().splitlines()
    if len(lines) < 2:
        raise ValueError("cfg needs expect and spec lines")
    first = lines[0].strip()
    second = lines[1].strip()
    if not first.startswith("\\* expect:"):
        raise ValueError("line 1 must start with '\\* expect:'")
    if not second.startswith("\\* spec:"):
        raise ValueError("line 2 must start with '\\* spec:'")
    exp = first.split(":", 1)[1].strip()
    if exp == "pass":
        return ("pass", None, second.split(":", 1)[1].strip())
    if exp.startswith("violation "):
        return ("violation", exp.split(None, 1)[1], second.split(":", 1)[1].strip())
    raise ValueError("expect must be 'pass' or 'violation <Name>'")


def cfg_properties(path):
    words = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("\\*"):
            continue
        words.extend(line.split())
    section = None
    props = []
    for word in words:
        if word in CFG_KEYWORDS:
            section = word
        elif section in ("PROPERTY", "PROPERTIES"):
            props.append(word)
    return props


def run_cmd(args, cwd, timeout):
    return subprocess.run(args, cwd=cwd, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout)


def spec_entries():
    return {path.name for path in SPEC.iterdir()}


def new_spec_entries(before):
    return sorted(spec_entries() - before)


def check_z3(path, z3, timeout):
    start = time.time()
    expected = expect_z3(path)
    try:
        proc = run_cmd([z3, str(path)], ROOT, timeout)
    except subprocess.TimeoutExpired:
        return False, "timeout", time.time() - start
    out = proc.stdout or ""
    if proc.returncode != 0:
        return False, f"exit {proc.returncode}", time.time() - start
    if "(error" in out:
        return False, "z3 error", time.time() - start
    actual = [line.strip() for line in out.splitlines()
              if line.strip() in ("sat", "unsat", "unknown")]
    if "unknown" in actual:
        return False, "z3 unknown", time.time() - start
    if actual != expected:
        return False, f"expected {expected}, got {actual}", time.time() - start
    return True, f"{len(actual)} checks", time.time() - start


def check_sany(module, jar, timeout):
    try:
        proc = run_cmd(["java", "-cp", str(jar), "tla2sany.SANY",
                        f"{module}.tla"], SPEC, timeout)
    except subprocess.TimeoutExpired:
        return False, "SANY timeout"
    out = proc.stdout or ""
    bad = ("***Parse Error***" in out or "Semantic errors" in out or
           "Fatal errors" in out or "Error:" in out)
    if proc.returncode != 0 or bad:
        return False, "SANY parse/semantic error"
    return True, ""


def states_depth(out):
    # TLC prints progress lines before the final summary; use the last count.
    distincts = re.findall(r"([\d,]+) distinct states found", out)
    distinct = distincts[-1] if distincts else None
    depths = re.findall(r"depth of the complete state graph search is (\d+)", out)
    depth = depths[-1] if depths else None
    return distinct, depth


def check_tlc(cfg, module, jar, timeout):
    start = time.time()
    kind, name, expected_module = expect_cfg(cfg)
    if expected_module != module:
        return False, f"module mismatch: {expected_module} vs {module}", time.time() - start
    before = spec_entries()
    try:
        with tempfile.TemporaryDirectory(prefix="o9irc-tlc-") as metadir:
            # TLC 2.19 has no -noGenerateSpecTE.  SpecTE generation is
            # opt-in via -generateSpecTE, so omitting it writes no trace
            # spec.  The before/after listing below still fails on any new
            # file left in spec/.
            proc = run_cmd([
                "java", "-XX:+UseParallelGC", "-cp", str(jar),
                "tlc2.TLC", "-workers", "auto",
                "-config", cfg.name, "-metadir", metadir,
                f"{module}.tla",
            ], SPEC, timeout)
    except subprocess.TimeoutExpired:
        left = new_spec_entries(before)
        detail = "TLC timeout"
        if left:
            detail += f"; left files in spec: {left}"
        return False, detail, time.time() - start
    left = new_spec_entries(before)
    out = proc.stdout or ""
    distinct, depth = states_depth(out)
    extra = []
    if distinct:
        extra.append(f"distinct {distinct}")
    if depth:
        extra.append(f"depth {depth}")
    suffix = (" (" + ", ".join(extra) + ")") if extra else ""
    if left:
        return False, f"left files in spec: {left}" + suffix, time.time() - start
    if "Error: Deadlock reached." in out:
        return False, "deadlock" + suffix, time.time() - start
    if ("Exception in thread" in out or "java.lang." in out or
            "***Parse Error***" in out or "Fatal errors" in out):
        return False, "Java/parse error" + suffix, time.time() - start
    errors = [line.strip() for line in out.splitlines()
              if line.strip().startswith("Error:")]
    trace_headers = {
        "Error: The behavior up to this point is:",
        "Error: The following behavior constitutes a counter-example:",
    }
    real_errors = [e for e in errors if e not in trace_headers]
    if kind == "pass":
        if "Model checking completed. No error has been found." not in out:
            return False, "no pass line" + suffix, time.time() - start
        if real_errors:
            return False, f"unexpected {real_errors[0]}" + suffix, time.time() - start
        return True, "pass" + suffix, time.time() - start
    target = f"Error: Invariant {name} is violated."
    if target in real_errors:
        others = [e for e in real_errors if e != target]
        if others:
            return False, f"unexpected {others[0]}" + suffix, time.time() - start
        return True, f"violation {name}" + suffix, time.time() - start
    temporal = "Error: Temporal properties were violated."
    if temporal in real_errors:
        props = cfg_properties(cfg)
        if props != [name]:
            return False, (f"temporal property {name} but cfg has {props}") + suffix, time.time() - start
        others = [e for e in real_errors if e != temporal]
        if others:
            return False, f"unexpected {others[0]}" + suffix, time.time() - start
        return True, f"violation {name}" + suffix, time.time() - start
    return False, "wrong or missing violation" + suffix, time.time() - start


def selected(path, targets):
    if not targets:
        return True
    names = {path.name, path.stem, str(path), str(path.relative_to(ROOT))}
    return any(t in names for t in targets)


def main():
    ap = argparse.ArgumentParser(description="Run the o9irc formal specs.")
    ap.add_argument("--timeout-z3", type=float, default=120.0)
    ap.add_argument("--timeout-tlc", type=float, default=600.0)
    ap.add_argument("targets", nargs="*")
    args = ap.parse_args()

    smt2 = sorted(SPEC.glob("*.smt2"))
    cfgs = sorted(SPEC.glob("*.cfg"))
    smt2_sel = [p for p in smt2 if selected(p, args.targets)]
    cfg_sel = [p for p in cfgs if selected(p, args.targets)]
    if args.targets:
        matched = set()
        for path in smt2_sel + cfg_sel:
            for target in args.targets:
                if selected(path, [target]):
                    matched.add(target)
        missing = [t for t in args.targets if t not in matched]
        if missing:
            sys.exit("unknown spec target(s): " + ", ".join(missing))
    if not smt2_sel and not cfg_sel:
        sys.exit("no spec files selected")

    failed = 0

    if smt2_sel:
        z3 = find_z3()
        if not z3:
            print("z3: not found (set $Z3 or put z3 on PATH)")
            failed += len(smt2_sel)
        else:
            for path in smt2_sel:
                ok, detail, elapsed = check_z3(path, z3, args.timeout_z3)
                rel = path.relative_to(ROOT)
                print(f"{rel}: {'ok' if ok else 'FAIL'} ({detail}) [{elapsed:.2f}s]")
                if not ok:
                    failed += 1

    if cfg_sel:
        java = shutil.which("java")
        jar = find_jar()
        if not java:
            print("java: not found on PATH")
            failed += len(cfg_sel)
        elif not jar.exists():
            print(f"tla2tools.jar: missing {jar} (set $TLA2TOOLS)")
            failed += len(cfg_sel)
        else:
            modules = sorted({expect_cfg(p)[2] for p in cfg_sel})
            parsed = {}
            for module in modules:
                ok, detail = check_sany(module, jar, args.timeout_tlc)
                parsed[module] = ok
                if not ok:
                    print(f"spec/{module}.tla: FAIL ({detail})")
            for cfg in cfg_sel:
                kind, name, module = expect_cfg(cfg)
                if not parsed.get(module, False):
                    rel = cfg.relative_to(ROOT)
                    print(f"{rel}: FAIL (SANY failed for {module}) [0.00s]")
                    failed += 1
                    continue
                ok, detail, elapsed = check_tlc(cfg, module, jar, args.timeout_tlc)
                rel = cfg.relative_to(ROOT)
                print(f"{rel}: {'ok' if ok else 'FAIL'} ({detail}) [{elapsed:.2f}s]")
                if not ok:
                    failed += 1

    if failed:
        print(f"FAILED: {failed}")
        return 1
    print("all specs passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
