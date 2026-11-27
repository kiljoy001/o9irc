#!/usr/bin/env python3
"""Gate spec changes on rag9p retrieval evidence.

Every spec/*.smt2, spec/*.tla and spec/*.cfg file is either listed in
spec/evidence/baseline.json with its current blob hash, or covered by an
evidence record under spec/evidence/.  A record names the spec files, the
rag9p queries run against `proof_textbooks` and `z3_tla_docs`, the hits used
(or an explicit `none`), and optionally the spec hashes it was written
against.  The record must be at least as new as the spec it covers: one
written before the spec's last edit is stale and does not count.

Run:

    python3 test/check_proof_gate.py             # audit every spec, then replay
    python3 test/check_proof_gate.py --no-run    # evidence only
    python3 test/check_proof_gate.py --no-run --rag   # also resolve cited hits
    python3 test/check_proof_gate.py --base HEAD~1
    python3 test/check_proof_gate.py --timeout 300

The exit status is 0 only when every spec that differs from the baseline has
fresh evidence and test/check_specs.py passes.  --rag additionally resolves
each cited hit in the rag9p index and is the only mode that uses the network.
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "spec"
EVIDENCE = SPEC / "evidence"
BASELINE = EVIDENCE / "baseline.json"
CHECKER = "test/check_specs.py"
CATEGORIES = {"proof_textbooks", "z3_tla_docs"}
SUFFIXES = (".smt2", ".tla", ".cfg")
HIT_RE = re.compile(r"\(Part (\d+)\)\s*$")


def fail(message):
    print(f"proofgate: FAIL: {message}")
    raise SystemExit(1)


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def is_spec(path):
    return (path.startswith("spec/") and "/" not in path[len("spec/"):] and
            path.endswith(SUFFIXES))


def spec_files():
    return sorted(str(path.relative_to(ROOT)) for path in SPEC.iterdir()
                  if path.is_file() and path.suffix in SUFFIXES)


def blob_sha(path):
    proc = git("hash-object", path)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def load_json(path, what):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        fail(f"missing {what}: {path}")
    except json.JSONDecodeError as exc:
        fail(f"{what} is not valid JSON ({path}): {exc}")


def load_baseline():
    if not BASELINE.exists():
        return {}
    data = load_json(BASELINE, "baseline")
    exempt = data.get("exempt", {}) if isinstance(data, dict) else {}
    if not isinstance(exempt, dict):
        fail(f"{BASELINE.relative_to(ROOT)}: 'exempt' must map paths to blob hashes")
    return {str(key): str(value) for key, value in exempt.items()}


def validate_record(record, source):
    if not isinstance(record, dict):
        fail(f"{source}: a record must be a JSON object")
    files = record.get("files")
    if (not isinstance(files, list) or not files or
            not all(isinstance(f, str) and is_spec(f) for f in files)):
        fail(f"{source}: 'files' must be a non-empty list of spec paths")
    queries = record.get("queries")
    if not isinstance(queries, list) or len(queries) < 3:
        fail(f"{source}: 'queries' must list at least three queries")
    seen = set()
    for query in queries:
        if not isinstance(query, dict) or query.get("category") not in CATEGORIES:
            fail(f"{source}: every query needs category proof_textbooks or z3_tla_docs")
        text = query.get("q")
        if not isinstance(text, str) or len(text.strip()) < 3:
            fail(f"{source}: every query needs a non-empty 'q'")
        seen.add((query["category"], text.strip().lower()))
    if len(seen) < 3:
        fail(f"{source}: fewer than three distinct queries")
    hits = record.get("hits")
    if not isinstance(hits, list) or not hits:
        fail(f"{source}: 'hits' must name at least one hit or an explicit none")
    for hit in hits:
        if not isinstance(hit, dict):
            fail(f"{source}: every hit must be an object")
        if "none" in hit:
            if not isinstance(hit["none"], str) or len(hit["none"].strip()) < 3:
                fail(f"{source}: a none hit needs a reason")
            continue
        if hit.get("category") not in CATEGORIES:
            fail(f"{source}: hit category must be proof_textbooks or z3_tla_docs")
        if not isinstance(hit.get("title"), str) or not hit["title"].strip():
            fail(f"{source}: hit needs a title")
        if not isinstance(hit.get("part"), int) or hit["part"] <= 0:
            fail(f"{source}: hit needs a positive integer part")
    hashes = record.get("hashes", {})
    if not isinstance(hashes, dict):
        fail(f"{source}: 'hashes' must map spec paths to blob hashes")
    for path, value in hashes.items():
        if path not in files:
            fail(f"{source}: hashes entry {path!r} is not in 'files'")
        if not isinstance(value, str) or not value:
            fail(f"{source}: hash for {path!r} must be a non-empty string")
    verified = record.get("verified", [])
    if (not isinstance(verified, list) or
            not all(isinstance(item, str) and item for item in verified)):
        fail(f"{source}: 'verified' must be a list of paths when present")
    return record


def load_records():
    if not EVIDENCE.is_dir():
        return []
    records = []
    for path in sorted(EVIDENCE.glob("*.json")):
        if path.name == BASELINE.name:
            continue
        data = load_json(path, "evidence record")
        items = data if isinstance(data, list) else [data]
        for item in items:
            item = validate_record(item, str(path.relative_to(ROOT)))
            item["_source"] = str(path.relative_to(ROOT))
            records.append(item)
    return records


def last_touch(path):
    # A record and the spec it covers are "written together" when the record
    # is not older.  Commits order tracked files; mtime orders worktree edits.
    stamp = 0
    proc = git("log", "-1", "--format=%ct", "--", path)
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            stamp = int(proc.stdout.strip()) * 1_000_000_000
        except ValueError:
            stamp = 0
    if git("status", "--porcelain", "--", path).stdout.strip():
        try:
            stamp = max(stamp, (ROOT / path).stat().st_mtime_ns)
        except OSError:
            pass
    return stamp


def stale_reason(record, path):
    recorded = record.get("hashes", {}).get(path)
    if recorded:
        if recorded == blob_sha(path):
            return ""
        return f"recorded hash for {path} does not match"
    if last_touch(record["_source"]) < last_touch(path):
        return f"record predates the last change to {path}"
    return ""


def check_evidence(records, path):
    covering = [record for record in records if path in record["files"]]
    if not covering:
        return False, "no evidence record names this file"
    queries = set()
    hits = 0
    real_hits = 0
    for record in covering:
        for query in record["queries"]:
            queries.add((query["category"], query["q"].strip().lower()))
        for hit in record["hits"]:
            hits += 1
            if "none" not in hit:
                real_hits += 1
    if len(queries) < 3:
        return False, f"only {len(queries)} distinct queries"
    if hits < 1:
        return False, "no hit or none record"
    stale = []
    for record in covering:
        reason = stale_reason(record, path)
        if not reason:
            sources = ", ".join(sorted({item["_source"] for item in covering}))
            return True, (f"{len(queries)} queries, {hits} hits "
                          f"({real_hits} resolved) from {sources}")
        stale.append(f"{record['_source']}: {reason}")
    return False, "stale record (" + "; ".join(stale) + ")"


def diff_names(base, worktree):
    names = set()
    for spec in (f"{base}...HEAD", f"{base}..HEAD"):
        proc = git("diff", "--name-only", "--diff-filter=ACMR", spec)
        if proc.returncode == 0:
            names.update(line.strip() for line in proc.stdout.splitlines()
                         if line.strip())
            break
    if worktree:
        for args in (("diff", "--name-only", "--diff-filter=ACMR"),
                     ("diff", "--cached", "--name-only", "--diff-filter=ACMR"),
                     ("ls-files", "--others", "--exclude-standard")):
            proc = git(*args)
            if proc.returncode == 0:
                names.update(line.strip() for line in proc.stdout.splitlines()
                             if line.strip())
    return names


def run_checker(timeout):
    try:
        proc = subprocess.run([sys.executable, CHECKER], cwd=ROOT, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"verification: {CHECKER} timed out after {timeout:.0f}s")
        return False
    lines = [line.strip() for line in (proc.stdout or "").splitlines()
             if line.strip()]
    if proc.returncode != 0 or not lines or lines[-1] != "all specs passed":
        print(f"verification: {CHECKER} FAILED (exit {proc.returncode})")
        for line in lines[-30:]:
            print(f"  {line}")
        return False
    print(f"verification: {CHECKER} PASS")
    return True


def rag_lookup(endpoint, index, hit):
    title = hit["title"]
    part = hit["part"]
    body = json.dumps({
        "size": 5,
        "query": {"bool": {"must": [
            {"match_phrase": {"title": title}},
            {"match_phrase": {"title": f"Part {part}"}},
        ]}},
    }).encode()
    url = f"{endpoint.rstrip('/')}/{index}/_search"
    request = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        # This cluster stalls gzip responses to urllib3 and friends.
        "Accept-Encoding": "identity",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"rag: lookup failed for {title!r}: {exc}")
        return False
    for found in data.get("hits", {}).get("hits", []):
        found_title = found.get("_source", {}).get("title", "")
        if title.lower() in found_title.lower() and HIT_RE.search(found_title):
            if int(HIT_RE.search(found_title).group(1)) == part:
                return True
    return False


def main():
    ap = argparse.ArgumentParser(
        description="Gate the o9irc specs on retrieval evidence.")
    ap.add_argument("--base",
                    help="git revision to restrict the audit to changed specs")
    ap.add_argument("--all", action="store_true",
                    help="audit every spec file (default)")
    ap.add_argument("--no-worktree", action="store_true",
                    help="ignore uncommitted changes with --base")
    ap.add_argument("--no-run", action="store_true", help="check evidence only")
    ap.add_argument("--rag", action="store_true",
                    help="resolve every cited hit in rag9p")
    ap.add_argument("--rag-url", default="http://192.168.2.113:9200")
    ap.add_argument("--rag-index", default="programming_docs")
    ap.add_argument("--timeout", type=float, default=1800.0,
                    help="seconds allowed for test/check_specs.py")
    args = ap.parse_args()

    records = load_records()
    baseline = load_baseline()

    if args.base and not args.all:
        names = diff_names(args.base, not args.no_worktree)
        paths = sorted(path for path in names
                       if is_spec(path) and (ROOT / path).is_file())
        print(f"proofgate: base {args.base} ({len(paths)} changed spec files)")
    else:
        paths = spec_files()
        print(f"proofgate: all specs ({len(paths)} spec files)")

    if not paths:
        print("proofgate: no spec files to audit")
        if args.no_run:
            print("proofgate: PASS (evidence only)")
            return 0
        return 0 if run_checker(args.timeout) else 1

    failed = 0
    need_evidence = []
    for path in paths:
        expected = baseline.get(path)
        if expected and expected == blob_sha(path):
            print(f"{path}: exempt (unchanged since the gate baseline)")
            continue
        need_evidence.append(path)
        ok, detail = check_evidence(records, path)
        print(f"{path}: {'ok' if ok else 'FAIL'} ({detail})")
        if not ok:
            failed += 1

    if args.rag:
        cited = {}
        for path in need_evidence:
            for record in records:
                if path not in record["files"]:
                    continue
                for hit in record["hits"]:
                    if "none" not in hit:
                        cited[(hit["title"], hit["part"])] = hit
        for hit in cited.values():
            if not rag_lookup(args.rag_url, args.rag_index, hit):
                print(f"rag: FAIL: {hit['title']!r} Part {hit['part']} not found")
                failed += 1

    if failed:
        print(f"proofgate: FAIL ({failed})")
        return 1
    if args.no_run:
        print("proofgate: PASS (evidence only)")
        return 0
    if not run_checker(args.timeout):
        print("proofgate: FAIL (verification)")
        return 1
    print("proofgate: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
