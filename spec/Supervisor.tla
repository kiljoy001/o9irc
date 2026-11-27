---------------------------- MODULE Supervisor ----------------------------
EXTENDS Naturals, FiniteSets, TLC

\* Model of ircfs.o9 IrcSupervise (2755), IrcPump (2728), IrcWatchdog (2718),
\* and the IrcNetwork control methods.  Two networks by config.
\*
\* Concurrency: one proc; tasks switch where they block.  Control requests are
\* atomic and may occur at every state, including between beginConnect and the
\* dial returning, and during registration.  The dial is split into
\* "dialing" (blocked) and "dialed" (local fd returned, before connected()).
\* reader/watchdog task generations are abstracted by "current"/"stale" booleans
\* per task (a boolean is enough; no unbounded counter).  A generation bump
\* makes every current task stale.
\*
\* Time is abstract: retryDueFlag is an environment-set timer-expiry bit, and
\* scheduledDelay records only the delay value (backoffSec + jitter), where the
\* jitter abstracts now % 3.  A server may keep a link open forever (no fairness
\* on ServerEOF / WatchdogTimeout).
\*
\* Mutant selects a deliberately broken variant for non-vacuity:
\*   "none"   fixed code: HandleDialSuccess rechecks wantConnected,
\*            shuttingDown and retired before installing the dialed socket;
\*   "prefix" old code before the fix: installs the dialed socket regardless
\*            (the T5 regression record);
\*   "T2" keeps old fd on linkLost and appends on connected, "T3" removes the
\*   60 s backoff clamp, "T4" leaves wantConnected set on connectionRejected,
\*   "T5" stop requests do not close the socket, "T6" never checks the cap.
\*
\* FIX for the T5 finding: IrcNetwork.dialStillWanted() = wantConnected &&
\* !shuttingDown && !retired.  IrcSupervise now checks it after the dial
\* returns; when false it hangs up/NetClose's the fresh fd and goes round the
\* loop instead of calling connected().  Model "none" reflects that.
\*
\* FINDING (unchanged): T3 jitter.  backoffSec caps at 60, but nextAttemptSec
\* uses now + delay + (now % 3), so the real maximum scheduled delay is 62 s;
\* T3 itself allows 62, while T3DelayBound (<= 60) is violated.
\*
\* Abstractions, all chosen to keep the model finite without changing the
\* properties checked:
\*  * attempt is fixed at 1 when MaxAttempts = 0.  With the unlimited setting
\*    the code never compares attempt, so its exact value is irrelevant; for
\*    MaxAttempts = 3 attempt ranges 0..4 to expose the no-cap mutant.
\*  * networks are configured: the empty-address branches of
\*    requestConnect/requestReconnect are not modelled, and profile edits are
\*    not modelled (only the connectNow effect of configure).
\*  * the PING send in watchdogTick is not modelled; only the 120 s timeout
\*    matters for these properties.
\*  * time is abstracted: retryDueFlag is an environment-set timer-expiry bit
\*    and scheduledDelay records only delay + jitter (jitter 0..2); there is no
\*    clock.  Time may advance arbitrarily between reads/iterations.
\*  * reader/watchdog generations are current/stale booleans; a generation bump
\*    stales both tasks.  Sockets is a two-element model set, enough for T2.
\*  * control requests are atomic and have no fairness; the dial return, the
\*    supervisor's handlers and the task exits have weak fairness.  Server EOF,
\*    watchdog timeout and timer expiry have no fairness (a server may keep a
\*    link open forever).  Control requests cannot reach a retired network
\*    (its ctl files are unmounted).

CONSTANTS Networks, MaxAttempts, Mutant

VARIABLES net

Sockets == {"s1", "s2"}
PCC == {"idle", "waitRetry", "dialing", "dialed", "dialFailed",
        "registering", "running", "exited"}
TaskStates == {"none", "current", "stale"}
ErrKinds == {"none", "transient", "trust", "exhausted"}
BackoffValues == 1..120
ScheduledDelays == 0..120
Attempts == 0..4
Jitters == 0..2

vars == <<net>>

NetRecord ==
  [pc |-> "idle", fd |-> {}, dialSock |-> "none", linkUp |-> FALSE,
   registered |-> FALSE, wantConnected |-> FALSE, shuttingDown |-> FALSE,
   retired |-> FALSE, attempt |-> 0, backoffSec |-> 1,
   retryDueFlag |-> FALSE, scheduledDelay |-> 0, lastErrorKind |-> "none",
   trustBarrier |-> FALSE, stopPending |-> FALSE, removeReq |-> FALSE,
   exhaustedBarrier |-> FALSE, reader |-> "none", watchdog |-> "none",
   supCurrent |-> FALSE]

Init == net = [n \in Networks |-> NetRecord]

NextBackoff(a) ==
  IF Mutant = "T3"
  THEN IF a * 2 > 120 THEN 120 ELSE a * 2
  ELSE IF a * 2 > 60 THEN 60 ELSE IF a * 2 < 1 THEN 1 ELSE a * 2

AttemptNext(a) ==
  IF Mutant = "T6"
  THEN IF a < 4 THEN a + 1 ELSE 4
  ELSE IF MaxAttempts = 0
       THEN 1
       ELSE IF a < MaxAttempts THEN a + 1 ELSE a

WantsConnection(n) ==
  net[n].wantConnected /\ ~net[n].shuttingDown

RetryDue(n) ==
  /\ net[n].wantConnected
  /\ ~net[n].shuttingDown
  /\ ~net[n].linkUp
  /\ (net[n].scheduledDelay = 0 \/ net[n].retryDueFlag)

StaleTask(t) == IF t = "current" THEN "stale" ELSE t

LiveSockets(n) ==
  LET s == net[n] IN
  s.fd \cup (IF s.pc = "dialed" /\ s.dialSock # "none"
             THEN {s.dialSock} ELSE {})

Stopped(n) ==
  LET s == net[n] IN
  /\ s.fd = {}
  /\ ~s.linkUp
  /\ (~s.removeReq \/ (s.retired /\ s.pc = "exited"))

TypeOK ==
  \A n \in Networks:
    LET s == net[n] IN
    /\ s.pc \in PCC
    /\ s.fd \subseteq Sockets
    /\ s.dialSock \in Sockets \cup {"none"}
    /\ s.linkUp \in BOOLEAN
    /\ s.registered \in BOOLEAN
    /\ s.wantConnected \in BOOLEAN
    /\ s.shuttingDown \in BOOLEAN
    /\ s.retired \in BOOLEAN
    /\ s.attempt \in Attempts
    /\ s.backoffSec \in BackoffValues
    /\ s.retryDueFlag \in BOOLEAN
    /\ s.scheduledDelay \in ScheduledDelays
    /\ s.lastErrorKind \in ErrKinds
    /\ s.trustBarrier \in BOOLEAN
    /\ s.stopPending \in BOOLEAN
    /\ s.removeReq \in BOOLEAN
    /\ s.exhaustedBarrier \in BOOLEAN
    /\ s.reader \in TaskStates
    /\ s.watchdog \in TaskStates
    /\ s.supCurrent \in BOOLEAN

T2 == \A n \in Networks: Cardinality(LiveSockets(n)) <= 1

T3 == \A n \in Networks:
  net[n].backoffSec \in 1..60 /\ net[n].scheduledDelay \in 0..62

T3DelayBound == \A n \in Networks: net[n].scheduledDelay <= 60

\* Reachability witness: the unlimited config must be able to reach 60.
BackoffBelow60 == \A n \in Networks: net[n].backoffSec < 60

T4 == \A n \in Networks: net[n].trustBarrier => net[n].pc # "dialing"

T6 ==
  (MaxAttempts > 0) =>
    \A n \in Networks:
      /\ net[n].attempt <= MaxAttempts
      /\ (net[n].exhaustedBarrier =>
            (~net[n].wantConnected /\ net[n].pc # "dialing"))

T5 ==
  \A n \in Networks:
    net[n].stopPending ~> (Stopped(n) \/ ~net[n].stopPending)

\* All supervisors have returned: legitimate terminal state, not a deadlock.
Terminated == \A n \in Networks: net[n].pc = "exited"

\* ---------------------------------------------------------------------------
\* State-update fragments.  Exact record updates; fields not mentioned are
\* unchanged.
\* ---------------------------------------------------------------------------

LoopStep(n) ==
  LET s == net[n] IN
  /\ s.pc \in {"idle", "waitRetry"}
  /\ \/ s.retired
        /\ net' = [net EXCEPT ![n] = [s EXCEPT !.pc = "exited"]]
     \/ ~s.retired /\ ~WantsConnection(n)
        /\ net' = [net EXCEPT ![n] = [s EXCEPT !.pc = "idle"]]
     \/ ~s.retired /\ WantsConnection(n) /\ ~RetryDue(n)
        /\ net' = [net EXCEPT ![n] = [s EXCEPT !.pc = "waitRetry"]]
     \/ ~s.retired /\ WantsConnection(n) /\ RetryDue(n)
        /\ net' = [net EXCEPT ![n] =
             [s EXCEPT !.pc = "dialing", !.scheduledDelay = 0,
                       !.retryDueFlag = FALSE, !.lastErrorKind = "none"]]

DialResult(n) ==
  LET s == net[n] IN
  /\ s.pc = "dialing"
  /\ \/ \E sock \in Sockets \ s.fd:
          net' = [net EXCEPT ![n] =
            [s EXCEPT !.pc = "dialed", !.dialSock = sock,
                      !.lastErrorKind = "none"]]
     \/ net' = [net EXCEPT ![n] =
          [s EXCEPT !.pc = "dialFailed", !.dialSock = "none",
                    !.lastErrorKind = "transient"]]
     \/ net' = [net EXCEPT ![n] =
          [s EXCEPT !.pc = "dialFailed", !.dialSock = "none",
                    !.lastErrorKind = "trust"]]

ScheduleReconnect(n, kind, jitter, a0, b0, newpc, newreader, newwatchdog,
                  newTrust) ==
  LET s == net[n]
      exh == (MaxAttempts > 0 /\ a0 >= MaxAttempts /\ Mutant # "T6")
      newWant == IF exh THEN FALSE ELSE s.wantConnected
      newAttempt == IF exh THEN s.attempt ELSE AttemptNext(a0)
      newBackoff == IF exh THEN s.backoffSec ELSE NextBackoff(b0)
      newDelay == IF exh THEN 0 ELSE b0 + jitter
      newErr == IF exh THEN "exhausted" ELSE kind
      newExh == IF exh THEN TRUE ELSE s.exhaustedBarrier
      newFd == IF Mutant = "T2" THEN s.fd ELSE {}
  IN
  net' = [net EXCEPT ![n] =
    [s EXCEPT !.pc = newpc, !.fd = newFd, !.linkUp = FALSE,
              !.supCurrent = FALSE, !.reader = newreader,
              !.watchdog = newwatchdog, !.registered = FALSE,
              !.wantConnected = newWant, !.attempt = newAttempt,
              !.backoffSec = newBackoff, !.retryDueFlag = FALSE,
              !.scheduledDelay = newDelay, !.lastErrorKind = newErr,
              !.exhaustedBarrier = newExh, !.trustBarrier = newTrust]]

LinkLostNoSchedule(n, newpc, newreader, newwatchdog) ==
  LET s == net[n]
      newFd == IF Mutant = "T2" THEN s.fd ELSE {}
  IN
  net' = [net EXCEPT ![n] =
    [s EXCEPT !.pc = newpc, !.fd = newFd, !.linkUp = FALSE,
              !.reader = newreader, !.watchdog = newwatchdog]]

LinkLostCurrent(n, kind, newpc, newreader, newwatchdog) ==
  LET s == net[n] IN
  IF s.shuttingDown \/ ~s.wantConnected
  THEN LinkLostNoSchedule(n, newpc, newreader, newwatchdog)
  ELSE \E jitter \in Jitters:
         ScheduleReconnect(n, kind, jitter, s.attempt, s.backoffSec,
                           newpc, newreader, newwatchdog, s.trustBarrier)

ConnectionFailed(n, kind, newpc, newreader, newwatchdog) ==
  LET s == net[n] IN
  IF s.shuttingDown \/ ~s.wantConnected
  THEN
    net' = [net EXCEPT ![n] =
      [s EXCEPT !.pc = newpc, !.fd = {}, !.linkUp = FALSE,
                !.reader = newreader, !.watchdog = newwatchdog,
                !.lastErrorKind = kind]]
  ELSE \E jitter \in Jitters:
         ScheduleReconnect(n, kind, jitter, s.attempt, s.backoffSec,
                           newpc, newreader, newwatchdog, s.trustBarrier)

ConnectionRejected(n) ==
  LET s == net[n] IN
  IF Mutant = "T4"
  THEN \E jitter \in Jitters:
         ScheduleReconnect(n, "trust", jitter, 0, 1, "idle", "none", "none",
                           TRUE)
  ELSE
    net' = [net EXCEPT ![n] =
      [s EXCEPT !.pc = "idle", !.fd = {}, !.linkUp = FALSE,
                !.wantConnected = FALSE, !.attempt = 0, !.backoffSec = 1,
                !.lastErrorKind = "trust", !.trustBarrier = TRUE,
                !.reader = "none", !.watchdog = "none"]]

HandleDialSuccess(n) ==
  LET s == net[n]
      wanted == Mutant = "prefix"
                \/ (s.wantConnected /\ ~s.shuttingDown /\ ~s.retired)
      newFd == IF Mutant = "T2" THEN s.fd \cup {s.dialSock}
               ELSE {s.dialSock}
  IN
  /\ s.pc = "dialed"
  /\ s.dialSock # "none"
  /\ IF wanted
     THEN net' = [net EXCEPT ![n] =
            [s EXCEPT !.pc = "registering", !.fd = newFd, !.linkUp = TRUE,
                      !.dialSock = "none", !.registered = FALSE,
                      !.supCurrent = TRUE, !.reader = StaleTask(s.reader),
                      !.watchdog = StaleTask(s.watchdog)]]
     ELSE net' = [net EXCEPT ![n] =
            [s EXCEPT !.pc = "idle", !.dialSock = "none"]]

HandleDialFailure(n) ==
  LET s == net[n] IN
  /\ s.pc = "dialFailed"
  /\ IF s.lastErrorKind = "trust"
     THEN ConnectionRejected(n)
     ELSE ConnectionFailed(n, "transient", "idle", "none", "none")

RegSuccess(n) ==
  LET s == net[n] IN
  /\ s.pc = "registering"
  /\ net' = [net EXCEPT ![n] =
       [s EXCEPT !.pc = "running",
                 !.reader = IF s.supCurrent THEN "current" ELSE "stale",
                 !.watchdog = IF s.supCurrent THEN "current" ELSE "stale"]]

RegFail(n) ==
  LET s == net[n] IN
  /\ s.pc = "registering"
  /\ IF s.supCurrent
     THEN LinkLostCurrent(n, "transient", "idle", "none", "none")
     ELSE net' = [net EXCEPT ![n] = [s EXCEPT !.pc = "idle"]]

Receive001(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.reader = "current"
  /\ s.linkUp
  /\ net' = [net EXCEPT ![n] =
       [s EXCEPT !.registered = TRUE, !.attempt = 0, !.backoffSec = 1,
                 !.scheduledDelay = 0, !.retryDueFlag = FALSE,
                 !.lastErrorKind = "none"]]

ServerEOF(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.reader = "current"
  /\ s.linkUp
  /\ LinkLostCurrent(n, "transient", s.pc, "none",
                     IF s.watchdog = "current" THEN "stale" ELSE s.watchdog)

ReaderExit(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.reader # "none"
  /\ (s.reader = "stale" \/ ~s.linkUp)
  /\ net' = [net EXCEPT ![n] = [s EXCEPT !.reader = "none"]]

WatchdogTimeout(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.watchdog = "current"
  /\ s.linkUp
  /\ \E jitter \in Jitters:
       ScheduleReconnect(n, "transient", jitter, s.attempt, s.backoffSec,
                         s.pc, IF s.reader = "current" THEN "stale" ELSE s.reader,
                         "none", s.trustBarrier)

WatchdogExit(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.watchdog # "none"
  /\ (s.watchdog = "stale" \/ ~s.linkUp)
  /\ net' = [net EXCEPT ![n] = [s EXCEPT !.watchdog = "none"]]

FinishRunning(n) ==
  LET s == net[n] IN
  /\ s.pc = "running"
  /\ s.reader = "none"
  /\ s.watchdog = "none"
  /\ net' = [net EXCEPT ![n] = [s EXCEPT !.pc = "idle"]]

TimerFires(n) ==
  LET s == net[n] IN
  /\ s.wantConnected
  /\ ~s.shuttingDown
  /\ ~s.linkUp
  /\ s.scheduledDelay > 0
  /\ ~s.retryDueFlag
  /\ s.pc \in {"idle", "waitRetry"}
  /\ net' = [net EXCEPT ![n] = [s EXCEPT !.retryDueFlag = TRUE]]

RequestConnect(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ net' = [net EXCEPT ![n] =
    [s EXCEPT !.shuttingDown = FALSE, !.wantConnected = TRUE,
              !.attempt = IF ~s.wantConnected THEN 0 ELSE s.attempt,
              !.backoffSec = IF ~s.wantConnected THEN 1 ELSE s.backoffSec,
              !.trustBarrier = FALSE, !.stopPending = FALSE,
              !.exhaustedBarrier = FALSE]]

RequestDisconnect(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ net' = [net EXCEPT ![n] =
    [s EXCEPT !.wantConnected = FALSE, !.shuttingDown = FALSE,
              !.attempt = 0, !.backoffSec = 1, !.scheduledDelay = 0,
              !.retryDueFlag = FALSE, !.supCurrent = FALSE,
              !.reader = StaleTask(s.reader), !.watchdog = StaleTask(s.watchdog),
              !.fd = IF Mutant = "T5" THEN s.fd ELSE {},
              !.linkUp = IF Mutant = "T5" THEN s.linkUp ELSE FALSE,
              !.stopPending = TRUE, !.removeReq = FALSE]]

RequestReconnect(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ net' = [net EXCEPT ![n] =
    [s EXCEPT !.wantConnected = TRUE, !.shuttingDown = FALSE,
              !.attempt = 0, !.backoffSec = 1, !.scheduledDelay = 0,
              !.retryDueFlag = FALSE, !.supCurrent = FALSE,
              !.reader = StaleTask(s.reader), !.watchdog = StaleTask(s.watchdog),
              !.fd = {}, !.linkUp = FALSE, !.stopPending = FALSE,
              !.removeReq = FALSE, !.trustBarrier = FALSE,
              !.exhaustedBarrier = FALSE]]

ShutDownService(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ net' = [net EXCEPT ![n] =
    [s EXCEPT !.shuttingDown = TRUE, !.wantConnected = FALSE,
              !.supCurrent = FALSE, !.reader = StaleTask(s.reader),
              !.watchdog = StaleTask(s.watchdog),
              !.fd = IF Mutant = "T5" THEN s.fd ELSE {},
              !.linkUp = IF Mutant = "T5" THEN s.linkUp ELSE FALSE,
              !.stopPending = TRUE, !.removeReq = FALSE]]

MarkRemoved(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ net' = [net EXCEPT ![n] =
    [s EXCEPT !.retired = TRUE, !.shuttingDown = TRUE,
              !.wantConnected = FALSE, !.supCurrent = FALSE,
              !.reader = StaleTask(s.reader), !.watchdog = StaleTask(s.watchdog),
              !.fd = IF Mutant = "T5" THEN s.fd ELSE {},
              !.linkUp = IF Mutant = "T5" THEN s.linkUp ELSE FALSE,
              !.stopPending = TRUE, !.removeReq = TRUE]]

ConfigureConnect(n) ==
  LET s == net[n] IN
  /\ ~s.retired
  /\ ~s.linkUp
  /\ ~s.wantConnected
  /\ net' = [net EXCEPT ![n] =
       [s EXCEPT !.shuttingDown = FALSE, !.wantConnected = TRUE,
                 !.attempt = 0, !.backoffSec = 1,
                 !.scheduledDelay = 0, !.retryDueFlag = FALSE,
                 !.stopPending = FALSE, !.trustBarrier = FALSE,
                 !.exhaustedBarrier = FALSE, !.registered = FALSE]]

Next ==
  \/ ( \E n \in Networks:
         \/ LoopStep(n) \/ DialResult(n) \/ HandleDialSuccess(n)
         \/ HandleDialFailure(n) \/ RegSuccess(n) \/ RegFail(n)
         \/ Receive001(n) \/ ServerEOF(n) \/ ReaderExit(n)
         \/ WatchdogTimeout(n) \/ WatchdogExit(n) \/ FinishRunning(n)
         \/ TimerFires(n)
         \/ RequestConnect(n) \/ RequestDisconnect(n) \/ RequestReconnect(n)
         \/ ShutDownService(n) \/ MarkRemoved(n) \/ ConfigureConnect(n) )
  \/ (Terminated /\ UNCHANGED vars)

Fairness ==
  \A n \in Networks:
    /\ WF_vars(DialResult(n))
    /\ WF_vars(HandleDialSuccess(n))
    /\ WF_vars(HandleDialFailure(n))
    /\ WF_vars(RegSuccess(n) \/ RegFail(n))
    /\ WF_vars(LoopStep(n))
    /\ WF_vars(FinishRunning(n))
    /\ WF_vars(ReaderExit(n))
    /\ WF_vars(WatchdogExit(n))

Spec == Init /\ [][Next]_vars /\ Fairness

=============================================================================
