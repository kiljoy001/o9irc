---------------------------- MODULE Registry ----------------------------
EXTENDS Naturals, Sequences, FiniteSets, TLC

\* Model of the IrcViews network registry (ircfs.o9) and the IrcNetwork
\* calls it makes:
\*   IrcViews constructor 2840-2885, nextFreeSlot 2887, hasId 2903,
\*   appendId 2918, loadIndex 2924, saveIndex 2970, isActive 2995,
\*   startSupervisor 3001, mountNetwork 3010, unmountNetwork 3024,
\*   activateDefault 3043, activateIndexed 3064, activeIds 3116,
\*   addNetwork 3135, removeNetwork 3195, renameNetwork 3212,
\*   selectNetwork 3224, networkCommand 3234.
\*   IrcNetwork.attachSlot 1535, markRemoved 1576, configure 1600.
\*   state.o9 IrcSlugRaw 1141 (abstracted to SlugOf) and IrcUniqueIdRaw
\*   1239 (modelled exactly: base, base-2, base-3, ... skipping "default"
\*   and every id in activeIds(), i.e. the live ids).
\*
\* Slots: network0..network7; network0 is the primary "default".  usedSlots
\* is never cleared in a run, so a slot consumed by a failed add or a removed
\* network is not reused.  removed ids and per-id directories are not deleted:
\* dirs only grows.  The saved index is a nondeterministic choice from
\* StartupChoices (one list is longer than seven); activateIndexed processes
\* it in order, skipping default/already-live ids and ids that find no slot.
\* The queue is finite and processed one element per step before add/remove.
\*
\* Abstractions:
\*  * IrcSlugRaw is the finite map SlugOf: hosts hdef/hx/hx2/ha/hb/hc map to
\*    "default"/"x"/"x-2"/"a"/"b"/"c".  Adding hx after hx2 can hit the
\*    literal id "x-2" and produce the suffix "-3".
\*  * ids are strings; display names are modelled as the id (names never
\*    affect add/remove/slot decisions).
\*  * configure() is a nondeterministic success/configure-failure after the
\*    slot was marked used; failure leaves the slot consumed with no live
\*    registry entry.  mountNetwork failure in addNetwork reproduces its
\*    unmount + removed[id]="yes" path.  activateIndexed ignores
\*    mountNetwork's result, so startup activation is always live.
\*  * renameNetwork/selectNetwork are not modelled as actions: they change
\*    only display/selected, never ids, slots, removed flags, live records,
\*    or the directory set.  R1-R6 are unaffected.
\*  * appendId/order/saveIndex only deduplicate/omit the persisted index for
\*    a later restart; they do not change live ids or slots in this run.
\*  * startSupervisor's supervised set and the mount table itself are not
\*    modelled; only mountNetwork's success/failure effect in addNetwork is.
\*  * slotUses counts how many times a slot has been handed out (base <=1).
\*  * deleted is the R5 mutant monitor: base never deletes a directory, so
\*    R5 is deleted = {}; the mutant removes the id from dirs and records it.
\*  * mon.r2ok and mon.r4ok are action monitors for R2/R4: they compare the
\*    old and new registry for the corresponding action.
\*  * there is no terminal deadlock state: after startup, if a free slot
\*    exists Add is enabled; otherwise AddNoSlot is enabled (a clean no-op in
\*    the real code).  Deadlock checking therefore stays on.
\*
\* Mutant: "none" real code; "R1" unique-id search ignores the used list;
\* "R1d" remove drops the id # "default" guard; "R2" remove also changes
\* another id's flag; "R3" remove frees the slot; "R4" add with no free
\* slot uses a used slot anyway; "R5" remove deletes the directory.
\* R6 (removed id re-added) is a real-code finding checked by
\* RegistryReadd.cfg.
\*
\* The model adds an id to dirs on every add path.  The code creates the
\* directory inside configure() (FileMkdirAllRaw), so a configure failure
\* before mkdir creates no directory.  This over-approximates dirs only; it
\* is harmless for R5 because R5 only requires that dirs never shrinks.

CONSTANTS Mutant

Slots == {"network0", "network1", "network2", "network3",
          "network4", "network5", "network6", "network7"}
Hosts == {"hdef", "hx", "hx2", "ha", "hb", "hc"}

SlugOf ==
  [hdef |-> "default", hx |-> "x", hx2 |-> "x-2",
   ha |-> "a", hb |-> "b", hc |-> "c"]

StartupChoices ==
  { <<"default", "x", "x-2", "a", "b", "c", "d", "e", "f", "g">>,
    <<"x", "a", "b">> }

VARIABLES reg, mon

vars == <<reg, mon>>

NextFree(used) ==
  IF "network0" \notin used THEN "network0"
  ELSE IF "network1" \notin used THEN "network1"
  ELSE IF "network2" \notin used THEN "network2"
  ELSE IF "network3" \notin used THEN "network3"
  ELSE IF "network4" \notin used THEN "network4"
  ELSE IF "network5" \notin used THEN "network5"
  ELSE IF "network6" \notin used THEN "network6"
  ELSE IF "network7" \notin used THEN "network7"
  ELSE "none"

Candidate(base, k) ==
  IF k = 0 THEN base ELSE base \o "-" \o ToString(k)

UniqueId(base, used) ==
  LET valid(k) ==
        /\ Candidate(base, k) # "default"
        /\ (Mutant = "R1" \/ Candidate(base, k) \notin used)
      ks == {k \in ({0} \cup 2..12) : valid(k)}
  IN Candidate(base, CHOOSE k \in ks: \A j \in ks: k <= j)

LiveIds ==
  {reg.slotId[s] : s \in {t \in Slots : reg.slotLive[t]}}

IsActive(id) ==
  \E s \in Slots: reg.slotLive[s] /\ reg.slotId[s] = id

EverUsedIds ==
  {reg.slotId[s] : s \in Slots} \ {"none"}

\* removeNetwork can be called for default, live ids, and ids that still
\* have an attached (used/removed/failed) slot record.
RemoveCandidates == LiveIds \cup {"default"} \cup EverUsedIds

R1 ==
  /\ reg.slotLive["network0"]
  /\ reg.slotId["network0"] = "default"
  /\ "default" \notin reg.removed
  /\ \A s \in Slots: reg.slotLive[s] => reg.slotId[s] # "none"
  /\ \A s1, s2 \in Slots:
       (reg.slotLive[s1] /\ reg.slotLive[s2] /\
        reg.slotId[s1] = reg.slotId[s2]) => s1 = s2

R2 == mon.r2ok

R3 ==
  /\ Cardinality(reg.usedSlots) <= 8
  /\ Cardinality(reg.usedSlots \ {"network0"}) <= 7
  /\ \A s \in Slots: reg.slotUses[s] <= 1
  /\ \A s \in Slots: reg.slotLive[s] => s \in reg.usedSlots

R4 == mon.r4ok

R5 == reg.deleted = {}

\* R6 is a finding on the real code, not a required invariant.
R6NoReadd == reg.everRemoved \cap LiveIds = {}

\* Same finding restricted to explicit removeNetwork steps.
R6ExplicitNoReadd == mon.explicitRemoved \cap LiveIds = {}

\* Reachability witness for the collision: x, x-2, then x-3.
NoX3 == \A s \in Slots: reg.slotId[s] # "x-3"

Init ==
  \E q \in StartupChoices:
    /\ reg =
       [slotId |-> [s \in Slots |->
                      IF s = "network0" THEN "default" ELSE "none"],
        slotLive |-> [s \in Slots |-> s = "network0"],
        slotRetired |-> [s \in Slots |-> FALSE],
        usedSlots |-> {"network0"},
        slotUses |-> [s \in Slots |->
                        IF s = "network0" THEN 1 ELSE 0],
        removed |-> {},
        everRemoved |-> {},
        dirs |-> {"default"},
        deleted |-> {},
        queue |-> q,
        startupPos |-> 0]
    /\ mon = [r2ok |-> TRUE, r4ok |-> TRUE, explicitRemoved |-> {}]

StartupNext ==
  LET q == reg.queue
      pos == reg.startupPos
      id == q[pos + 1]
      slot == NextFree(reg.usedSlots)
  IN
  /\ reg.startupPos < Len(reg.queue)
  /\ IF id = "default" \/ id \in LiveIds
     THEN
       reg' = [reg EXCEPT !.startupPos = pos + 1]
     ELSE IF slot = "none"
          THEN
            reg' = [reg EXCEPT !.startupPos = pos + 1]
          ELSE
            reg' = [reg EXCEPT
              !.startupPos = pos + 1,
              !.usedSlots = reg.usedSlots \cup {slot},
              !.slotId = [reg.slotId EXCEPT ![slot] = id],
              !.slotLive = [reg.slotLive EXCEPT ![slot] = TRUE],
              !.slotRetired = [reg.slotRetired EXCEPT ![slot] = FALSE],
              !.slotUses =
                [reg.slotUses EXCEPT ![slot] = reg.slotUses[slot] + 1],
              !.removed = reg.removed \ {id},
              !.dirs = reg.dirs \cup {id}]

Add ==
  \E host \in Hosts, mode \in {"ok", "confFail", "mountFail"}:
    LET base == SlugOf[host]
        id == UniqueId(base, LiveIds)
        slot == NextFree(reg.usedSlots)
        confOk == mode # "confFail"
        mountOk == mode = "ok"
        newSlotLive == [reg.slotLive EXCEPT ![slot] = (confOk /\ mountOk)]
        newRemoved ==
          IF ~confOk THEN reg.removed
          ELSE IF ~mountOk THEN reg.removed \cup {id}
          ELSE reg.removed \ {id}
        newEverRemoved ==
          IF confOk /\ ~mountOk THEN reg.everRemoved \cup {id}
          ELSE reg.everRemoved
    IN
    /\ reg.startupPos = Len(reg.queue)
    /\ slot # "none"
    /\ reg' = [reg EXCEPT
         !.usedSlots = reg.usedSlots \cup {slot},
         !.slotId = [reg.slotId EXCEPT ![slot] = id],
         !.slotLive = newSlotLive,
         !.slotRetired = [reg.slotRetired EXCEPT ![slot] = FALSE],
         !.slotUses =
           [reg.slotUses EXCEPT ![slot] = reg.slotUses[slot] + 1],
         !.removed = newRemoved,
         !.everRemoved = newEverRemoved,
         !.dirs = reg.dirs \cup {id}]

AddNoSlot ==
  \E host \in Hosts:
    LET base == SlugOf[host]
        id == UniqueId(base, LiveIds)
    IN
    /\ reg.startupPos = Len(reg.queue)
    /\ NextFree(reg.usedSlots) = "none"
    /\ IF Mutant = "R4"
       THEN
         reg' = [reg EXCEPT
           !.slotId = [reg.slotId EXCEPT !["network7"] = id],
           !.slotLive = [reg.slotLive EXCEPT !["network7"] = TRUE],
           !.slotRetired = [reg.slotRetired EXCEPT !["network7"] = FALSE],
           !.slotUses =
             [reg.slotUses EXCEPT
               !["network7"] = reg.slotUses["network7"] + 1],
           !.removed = reg.removed \ {id},
           !.dirs = reg.dirs \cup {id}]
         /\ mon' = [mon EXCEPT !.r4ok = FALSE]
       ELSE
         /\ reg' = reg
         /\ mon' = [mon EXCEPT !.r4ok = TRUE]

Remove ==
  \E id \in RemoveCandidates:
    LET active == (Mutant = "R1d" \/ id # "default") /\ IsActive(id)
    IN
    /\ reg.startupPos = Len(reg.queue)
    /\ IF active
       THEN
         LET rs == CHOOSE s \in Slots:
                           reg.slotLive[s] /\ reg.slotId[s] = id
             newRemoved ==
               IF Mutant = "R2" THEN reg.removed \cup {id, "default"}
               ELSE reg.removed \cup {id}
             newDirs ==
               IF Mutant = "R5" THEN reg.dirs \ {id} ELSE reg.dirs
             newDeleted ==
               IF Mutant = "R5" THEN reg.deleted \cup {id}
               ELSE reg.deleted
             newUsed ==
               IF Mutant = "R3" THEN reg.usedSlots \ {rs}
               ELSE reg.usedSlots
             newSlotId == reg.slotId
             newLive == [reg.slotLive EXCEPT ![rs] = FALSE]
             newRetired == [reg.slotRetired EXCEPT ![rs] = TRUE]
             newSlotUses == reg.slotUses
         IN
         /\ reg' = [reg EXCEPT
              !.slotLive = newLive,
              !.slotRetired = newRetired,
              !.removed = newRemoved,
              !.everRemoved = reg.everRemoved \cup {id},
              !.dirs = newDirs,
              !.deleted = newDeleted,
              !.usedSlots = newUsed]
         /\ mon' = [mon EXCEPT
              !.r2ok =
                /\ (reg.removed \ {id}) = (newRemoved \ {id})
                /\ (reg.dirs \ {id}) = (newDirs \ {id})
                /\ \A s \in Slots \ {rs}:
                     newSlotId[s] = reg.slotId[s] /\
                     newLive[s] = reg.slotLive[s] /\
                     newRetired[s] = reg.slotRetired[s] /\
                     newSlotUses[s] = reg.slotUses[s] /\
                     ((s \in newUsed) = (s \in reg.usedSlots)),
              !.explicitRemoved = mon.explicitRemoved \cup {id}]
       ELSE
         /\ reg' = reg
         /\ mon' = mon

StartupStep == StartupNext /\ UNCHANGED mon
AddStep == Add /\ UNCHANGED mon

Next ==
  \/ StartupStep
  \/ AddStep
  \/ Remove
  \/ AddNoSlot

Spec == Init /\ [][Next]_vars

=============================================================================
