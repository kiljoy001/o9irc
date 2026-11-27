# Formal specs

The files here are tests for the C-bearing o9c modules.  They are small,
standalone models of the code paths that carry the IRC framing, pacing and
connection state.  The runner checks z3 scripts and TLA+ models:

```sh
python3 test/check_specs.py
python3 test/check_specs.py split_p1.smt2 Registry.cfg
python3 test/check_specs.py --timeout-z3 60 --timeout-tlc 300
```

It needs `z3`, Java, and `tla2tools.jar`.  `z3` comes from `$Z3`, `PATH`, or
`~/.local/bin/z3`; the jar comes from `$TLA2TOOLS` or
`~/.cache/z3-tla-mcp/tla2tools.jar`.  No network access is used.

## Expect lines

Every `spec/*.smt2` file starts with one line

```text
; expect: unsat unsat sat
```

listing, in order, the result z3 must print for each `(check-sat)`.  A
different count, order or value fails; `unknown`, a timeout, a nonzero exit
and any `(error` line also fail.

Every `spec/*.cfg` starts with

```text
\* expect: pass
\* spec: Supervisor
```

or

```text
\* expect: violation T5
\* spec: Supervisor
```

The runner parses SANY once per module, then runs TLC with deadlock checking
on (it does not pass `-deadlock`).  `pass` requires
`Model checking completed. No error has been found.`  An invariant violation
requires `Error: Invariant <Name> is violated.`  A temporal property requires
`Error: Temporal properties were violated.`, and `<Name>` must be the only
`PROPERTY` in the cfg.  A deadlock, another invariant, a parse error, a
timeout or a Java exception fails.  TLC runs with a temporary metadir.  The
runner lists `spec/` before and after every TLC run and fails if any new file
is left there; it never deletes such a file.

Some cfgs are deliberately expected violations: they are regression records
of old code or non-vacuity mutants.  The corresponding fixed-code cfg is the
one expected to pass.

## Proof-evidence gate

`test/check_proof_gate.py` requires retrieval evidence for each spec that
differs from `spec/evidence/baseline.json`:

```sh
python3 test/check_proof_gate.py                  # audit every spec, then replay
python3 test/check_proof_gate.py --no-run         # evidence only
python3 test/check_proof_gate.py --no-run --rag   # also resolve cited hits
python3 test/check_proof_gate.py --base HEAD~1
```

A spec whose blob hash matches the baseline passes unchanged.  Any other
`spec/*.smt2`, `spec/*.tla`, or `spec/*.cfg` must be named in a record under
`spec/evidence/`:

```json
{
  "files": ["spec/Supervisor.tla"],
  "queries": [
    {"category": "proof_textbooks", "q": "weak fairness liveness property"},
    {"category": "proof_textbooks", "q": "inductive invariant preservation"},
    {"category": "z3_tla_docs", "q": "TLC INVARIANT configuration"}
  ],
  "hits": [
    {"category": "z3_tla_docs", "title": "Specifying Systems: The TLA+ Language and Tools", "part": 578}
  ],
  "verified": ["spec/Supervisor.cfg"]
}
```

The gate requires at least three distinct queries in `proof_textbooks` or
`z3_tla_docs`, at least one hit with a book title and part number (or an
explicit `{"none": "reason"}` when the corpus has no match), and a record
that is not older than the spec it covers.  The optional `hashes` map pins
each covered file to its blob hash; a mismatch is stale.  `verified` is an
optional list of configs or files replayed for the record.  Under `--base`
the audit is limited to specs changed against that revision; by default it
audits every spec, so an edit older than the CI range still needs a record.
Finally the gate runs `test/check_specs.py` and requires `all specs passed`.

`--rag` also resolves every hit cited by a record for a spec that needs
evidence: it asks the rag9p index for the title and `Part N`, using
`http://192.168.2.113:9200` and `programming_docs` unless `--rag-url` or
`--rag-index` say otherwise.  A miss prints `rag: FAIL: ... Part N not found`
and fails the gate; an unreachable index prints `rag: lookup failed for ...`.
A record whose only hit is `{"none": "reason"}` is not looked up.  `--rag` is
the only mode that uses the network; the other runs do not.

Write or update the record after the spec edit.  A record left from an
earlier revision is stale and fails until it is updated.

## Message splitting

`spec/split_p1.smt2`, `split_p2.smt2`, `split_p3.smt2`, `split_p4.smt2`
model `state.o9` `IrcSplitRaw` (about lines 613-651).

- `split_p1.smt2` checks the piece bounds.  The cut-loop invariant, the
  `take = min(maximum, len-at)` step and the fallback `if(cut > 0) take = cut`
  are encoded with `cutpost`; initiation, consecution and exit are separate
  SMT queries.  P1 proves `1 <= take <= maximum`, `at + take <= len`, and that
  `at` strictly advances to `len`.
- `split_p2.smt2` checks concatenation.  Ghost arrays `pos` and `src` map
  every input byte to its output position; initiation, consecution and exit
  prove that the output is the input in order with exactly one `'\n'` after
  each piece.  It also records the caller finding: `sendFrames` splits on
  every newline, and a body containing `'\n'` can reach it through the 9P
  input file, so that newline becomes a separate frame.
- `split_p3.smt2` checks the inner cut loop.  Its invariant is that every
  index in `(cut, take0]` is a continuation byte.  The main query proves that
  with `maximum >= 4` and no four consecutive continuation bytes, no piece
  after the first starts with a continuation byte.  Two sat queries show the
  comment "a continuation byte never starts a chunk" is false without those
  assumptions: `maximum = 3` with the valid UTF-8 body `F0 9F 98 80`, and
  `maximum = 4` with a long continuation run.
- `split_p4.smt2` checks the allocation bound.  The old queries (labelled
  OLD) keep the original `size = len + len/maximum + 2` counterexample:
  `len = 25`, `maximum = 4`, ten pieces, written 35 > 34.  They also show the
  overflow at `maximum = 427`, the smallest room `sendFrames` passes: a
  1712-byte body of repeated `N N C^426` (C a continuation byte) writes 1720
  bytes into 1719.  The new-code inductive proof uses `size = 2*len` and
  proves written `<= 2*len+1`.

Non-vacuity: P1 has the guard-removed `take = cut` no-progress mutant; P2 has
a wrong-byte memmove; P3 has the no-cut-loop variant; P4 has the old
allocation and a two-separator accounting mutant.  Hypothesis-sat queries
accompany the proofs.

## Outbound pacer

`spec/pacer_rate.smt2`, `pacer_tokens.smt2`, `pacer_budget.smt2` model
`ircfs.o9` `IrcNetwork.pumpQueue` (about 1033-1056), `state.o9`
`IrcRateValueRaw` (about 1019), and the constructor's rate/burst defaults
(about 509-525).

- `pacer_rate.smt2` proves `IrcRateValueRaw` returns the fallback or a parsed
  `n` with `0 < n <= maximum`, and that the constructor's `rateLines` is in
  1..20 and `rateBurst` in 1..50.
- `pacer_tokens.smt2` proves Q1.  At the top of every iteration
  `0 <= rateTokens <= max(5000, rateBurst*1000)`; after a send
  `0 <= rateTokens <= rateBurst*1000 - 1000`.  The sleep path uses the fixed
  ceiling wait; Q1 does not depend on the wait.
- `pacer_budget.smt2` proves Q2 with a ghost window start.  The effective
  token count `e = min(cap, rateTokens)` is refined from the code; a window
  start can be captured between iterations.  Initiation, refill-only
  consecution, the fixed sleep consecution and the implication
  `1000*(S-S1) <= cap + L*(now-t1)` are unsat.  The old truncating-wait sleep
  consecution and the long-window arithmetic are kept as sat OLD-code
  regression records.  This is the pacer finding: the old wait was one or
  more milliseconds short and `rateTokens = 1000` granted tokens it had not
  earned.  The fix is the ceiling wait
  `(1000 - rateTokens + rateLines - 1) / rateLines`.

Non-vacuity: skip-subtract mutants for Q1/Q2, and the old truncating-wait
sleep query.  Hypothesis-sat queries check the consecution assumptions.

## Connection supervisor

`spec/Supervisor.tla` models `ircfs.o9` `IrcSupervise` (about 2755),
`IrcPump` (about 2728), `IrcWatchdog` (about 2718), and the `IrcNetwork`
control methods (`closeSocket`, `connected`, `markRegistered`,
`scheduleReconnect`, `linkLost`, `connectionFailed`, `connectionRejected`,
`retryDue`, `beginConnect`, `requestConnect`, `requestDisconnect`,
`requestReconnect`, `shutDownService`/`closed`, `markRemoved`,
`watchdogTick`, and `configure`'s connect branch).

The model has two networks, two model sockets, current or stale
reader/watchdog generations, and an abstract retry timer
(`retryDueFlag` plus `scheduledDelay`).  TLC checks TypeOK, T2 (one live
socket per network), T3 (backoff 1..60 and delay <= 62), T4 (trust rejection
does not retry without an explicit connect), T5 (stop requests are eventually
honoured), and T6 (attempts <= 3 and exhaustion stops dialling).

The cfgs are grouped:

- `Supervisor.cfg` (unlimited) and `SupervisorMax3.cfg` check the safety
  invariants and pass.
- `SupervisorLive.cfg` and `SupervisorLiveMax3.cfg` check T5 under weak
  fairness and pass on the fixed code.
- `SupervisorT5.cfg` and `SupervisorT5Max3.cfg` use `Mutant = "prefix"`, the
  old code that installed the dialed socket without rechecking
  `dialStillWanted`; they are expected T5 violations, the regression record.
- `SupervisorJitter.cfg` is expected to violate `T3DelayBound`: the real
  maximum scheduled delay is 60 + 2 = 62 seconds because `now % 3` is added
  after the 60-second backoff cap.
- `SupervisorReach60.cfg` is expected to violate `BackoffBelow60`, confirming
  the unlimited config can reach the 60-second cap.
- `SupervisorMutantT2.cfg` ... `SupervisorMutantT6.cfg` are non-vacuity
  mutants, one per safety/liveness property.  Each is expected to fail.

The T5 fix is `IrcNetwork.dialStillWanted()` and the check after the dial
returns in `IrcSupervise`; a stale dial is hung up and closed instead of
installed.  The model's `Mutant = "none"` implements the fixed code.

## Network registry

`spec/Registry.tla` models `IrcViews` (constructor, `nextFreeSlot`, `hasId`,
`appendId`, `loadIndex`, `saveIndex`, `isActive`, `startSupervisor`,
`mountNetwork`, `unmountNetwork`, `activateDefault`, `activateIndexed`,
`activeIds`, `addNetwork`, `removeNetwork`, `renameNetwork`, `selectNetwork`,
`networkCommand`, about 2840-3235), `IrcNetwork.attachSlot`, `markRemoved`
and `configure` (about 1535-1600), and `state.o9` `IrcSlugRaw`/`IrcUniqueIdRaw`
(about 1141/1239).

The model has eight slots, `network0` as `default`, a monotonically growing
`usedSlots`, a `removed` set, a directory set `dirs`, `slotUses`, and a
nondeterministic startup index.  It checks:

- R1: live ids are unique; `default` is live on `network0` and is never
  removed.  `Remove` is modelled for default, live, and ever-used ids and is
  a no-op unless `id != "default"` and the id is active.  The `R1d` mutant
  drops the default guard and is refuted by R1.
- R2: a remove step changes only the victim's record.  The monitor compares
  every other slot's `slotId`, `slotLive`, `slotRetired`, `slotUses` and
  `usedSlots` membership, and every other id's membership in `removed` and
  `dirs`.
- R3: at most seven non-default slots are used and a slot is handed out at
  most once (`slotUses <= 1`).
- R4: an add with no free slot leaves the registry unchanged.
- R5: the directory set never shrinks.  The model's `deleted` monitor records
  the mutant deletion.
- R6 is a finding, not a required invariant: a removed id can be added again
  and reuses its old directory.  `RegistryReadd.cfg` and
  `RegistryReaddExplicit.cfg` are expected to violate the R6 checks.

The cfgs are `Registry.cfg` (pass), `RegistryReadd.cfg`,
`RegistryReaddExplicit.cfg`, `RegistryReachX3.cfg` (shows the collision suffix
`x-3` is reachable), and `RegistryMutantR1`, `R1d`, `R2`, `R3`, `R4`, `R5`
(expected violations).

## Abstractions and assumptions

- Message splitting: bytes are unconstrained arrays/functions; lengths are
  mathematical integers; the cut loop's postcondition is proved, not assumed.
  P4 keeps the old allocation as a regression record.  The old maximum-427
  search bounds the pattern repetitions `R` to 1..8; the period lemmas are
  unbounded in `maximum`.  The valid-UTF-8 large counterexample was found by a
  bounded simulation (up to 199999 repetitions), not by the SMT file.
- Pacer: rate in 1..20 and burst in 1..50 are proved from `IrcRateValueRaw`;
  the clock is non-decreasing and `IrcSleepRaw(ms)` returns no earlier than
  `ms` after it began; time between reads/iterations is arbitrary.  One send
  is counted per loop iteration, which is conservative because the token is
  consumed before the write.  `e = min(cap, rateTokens)` is an exact
  refinement (proved).  The old truncating-wait queries are kept as sat
  regression records.
- Supervisor: two networks; abstract time (`retryDueFlag`, `scheduledDelay`,
  jitter 0..2) with no clock; reader/watchdog generations are current/stale
  booleans; the dial is split into `dialing`/`dialed`; the dial return,
  registration completion, supervisor handlers and task exits have weak
  fairness; server EOF, watchdog timeout, timer expiry and control requests
  have no fairness.  Only configured networks are modelled (`requestConnect`'s
  empty-address branch and profile edits are omitted); PING sending is not
  modelled; `attempt` is fixed at 1 when `MaxAttempts = 0` because the code
  never compares it.  A terminal stutter lets both supervisors return without
  a deadlock report.  The T3 jitter finding is unchanged.
- Registry: `IrcSlugRaw` is the finite `SlugOf` map; ids are strings and
  display names are modelled as ids; `configure`/mount failure are
  nondeterministic; `activateIndexed` ignores mount failure; the startup index
  is one of two finite ordered lists, one longer than seven; `renameNetwork`
  and `selectNetwork` are omitted because they cannot change ids, slots,
  removed flags, live records or directories; `appendId`/order/saveIndex and
  `startSupervisor`'s supervised set are omitted because they affect only
  persistence or duplicate-supervisor prevention in this run.  `dirs` is
  over-approximated: the model adds an id on every add path, while the code
  creates the directory inside `configure()`; a `confFail` before mkdir
  creates none.  This only over-approximates the file set and is harmless for
  R5.  R2/R4 are action monitors.  There is no terminal deadlock state, so
  deadlock checking stays on.

## Findings

- `IrcSplitRaw`'s old allocation overflowed: fixed with `size = 2*len`.
- The pacer's old wait truncated down and granted a token: fixed with the
  ceiling wait.
- The supervisor installed a dial that completed after a stop request: fixed
  with `dialStillWanted` and the stale-dial hangup.
- The backoff jitter can schedule 62 seconds, two seconds past the nominal
  60-second cap; this is reported, not fixed.
- An embedded `'\n'` in a body becomes a separate frame because `sendFrames`
  splits on every newline; the specification records the caller path.
- The UTF-8 "no continuation byte starts a chunk" claim holds only for
  `maximum >= 4` and valid UTF-8; the spec has counterexamples otherwise.
- A removed id can be added again in the same run and reuses its directory
  and history; this does not break R1-R5 and is reported, not fixed.
