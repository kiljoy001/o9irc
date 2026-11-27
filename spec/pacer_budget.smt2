; expect: unsat unsat unsat unsat sat unsat unsat sat sat sat sat sat
;
; Q2 -- window rate bound for IrcNetwork.pumpQueue (ircfs.o9:1033-1056).
;
; State used below: e = min(cap, rateTokens) is the effective token count,
; last = rateLast, S = number of sends.  The refinement is proved by query 1:
; e tracks min(cap, rateTokens) through the refill and post-send update.
; cap = rateBurst*1000, rateLines in 1..20, rateBurst in 1..50 (pacer_rate.smt2).
; One loop iteration counts as one send; the token is consumed before the
; write, so an empty queue or failed write is already included conservatively.
; Time assumptions (same as pacer_tokens.smt2): the clock is non-decreasing
; (now >= last), and the after-sleep read is >= now+wait.  Clock advance
; between iterations/pumpQueue calls is folded into the transitions below:
; every query allows an arbitrary `now >= last`, and query 3 captures a ghost
; window start t1 anywhere in [last,now].
;
; Ghost window start: at any point choose t1 in [last,now], capture
;   S1 = S,
;   E1 = min(cap, e + rateLines*(t1 - last))     (virtual tokens at t1),
; and freeze them.  q2w has two cases, for the lazy refill:
;   last < t1 : no send has happened since t1, S=S1 and e <= E1
;               (or E1=cap when the virtual count was clamped);
;   t1 <= last: 1000*(S-S1) + e <= E1 + rateLines*(last-t1).
; q2inv also carries 0<=e<=cap, 0<=last<=now, 0<=S1<=S, t1<=now, 0<=E1<=cap.
;
; FIX (ircfs.o9:1046): the wait now rounds up:
;       waitMs = (1000 - rateTokens + rateLines - 1) / rateLines;
; so the sleep earns at least 1000-rateTokens tokens before ircfs.o9:1050
; assigns rateTokens = 1000.  The new sleep consecution (query 6) is proved
; for all B,L,e,last,now,t1,E1,S,S1 within q2inv and the ranges, with an
; arbitrary after >= now+wait.  Q2 is then proved by initiation (2), capture
; (3), refill consecution (4), new sleep consecution (6), and the implication
; (7).  The proved bound is
;   1000*(S-S1) <= cap + rateLines*(now - t1).
; While capf=false a step just leaves it false, so q2inv is immediate; query
; 3 is the only transition that sets it true.
;
; OLD-CODE FINDING (queries 5 and 10; kept as the regression record, still
; labelled OLD and still sat).  Before the fix ircfs.o9:1045 truncated:
;       waitMs = (1000 - rateTokens) / rateLines;
; and ircfs.o9:1049 set rateTokens = 1000 after only that many ms.  With
; rateLines = 3, rateTokens = 0, the old code slept 333 ms, earning only 999
; tokens, but set 1000: one token was granted that it did not earn.  Query 5
; is the concrete model (reachable after the first send at time 0 with
; rateBurst=1):
;   B=1, cap=1000, L=3, e=0, last=0, now=0, t1=0, E1=0, S=1, S1=1,
;   e1=0, wait=333, after=333, e2=0, last2=333, S2=2, now2=333.
; The post-state violated q2w by 1000 - 3*333 = 1 token.  In general the old
; truncation could grant up to rateLines-1 tokens per sleep.  Over a long
; window (t1=0, which excludes the initial send at time 0), N old sleep sends
; took T = 333*N ms and S = N; Q2 required
;   1000*N <= 1000*rateBurst + 3*333*N = 1000*rateBurst + 999*N,
; i.e. N <= 1000*rateBurst.  With rateBurst=1 the bound first failed at
; N=1001 (by 1 token); at N=2001 it was over by 1001 tokens, about one extra
; line (query 10).  With the default rateBurst=5 the first failure was at
; N=5001 and the one-line excess at N=6001.
;
(set-logic ALL)
(set-option :timeout 30000)

(define-fun cap ((B Int)) Int (* 1000 B))
(define-fun min2 ((x Int) (y Int)) Int (ite (< x y) x y))
(define-fun max2 ((x Int) (y Int)) Int (ite (> x y) x y))

(define-fun q2state ((C Int) (e Int) (last Int) (S Int) (now Int)) Bool
  (and (<= 0 e) (<= e C) (<= 0 last) (<= last now) (<= 0 S)))

(define-fun q2w ((C Int) (L Int) (e Int) (last Int) (S Int)
                 (t1 Int) (E1 Int) (S1 Int)) Bool
  (or (and (< last t1)
           (= S S1)
           (or (= E1 C)
               (<= (+ e (* L (- t1 last))) E1)))
      (and (<= t1 last)
           (<= (+ (* 1000 (- S S1)) e)
               (+ E1 (* L (- last t1)))))))

(define-fun q2inv ((C Int) (L Int) (e Int) (last Int) (S Int) (now Int)
                   (capf Bool) (t1 Int) (E1 Int) (S1 Int)) Bool
  (and (q2state C e last S now)
       (or (not capf)
           (and (<= 0 t1) (<= t1 now) (<= 0 E1) (<= E1 C)
                (<= 0 S1) (<= S1 S)
                (q2w C L e last S t1 E1 S1)))))

(declare-const B Int) (declare-const C Int) (declare-const L Int)
(declare-const e Int) (declare-const last Int) (declare-const S Int)
(declare-const now Int) (declare-const capf Bool)
(declare-const t1 Int) (declare-const E1 Int) (declare-const S1 Int)
(declare-const e1 Int) (declare-const e2 Int) (declare-const last2 Int)
(declare-const S2 Int) (declare-const now2 Int) (declare-const lastmid Int)
(declare-const delta Int) (declare-const wait Int) (declare-const after Int)
(declare-const capf2 Bool)
(declare-const tokens Int) (declare-const tokens1 Int)
(declare-const sent Int) (declare-const e1r Int) (declare-const e2r Int)
(declare-const Sin Int) (declare-const T Int)

; ---------------------------------------------------------------------------
; 1. Refinement: e = min(cap, rateTokens) and the post-send effective state
; is min(cap, sent).  (Arithmetic identity; the code's clamp is before send.)
; ---------------------------------------------------------------------------
(push)
(assert (>= C 0)) (assert (>= delta 0)) (assert (> L 0))
(assert (= e (min2 C tokens)))
(assert (= e1r (min2 C (+ e (* delta L)))))
(assert (= tokens1 (min2 C (+ tokens (* delta L)))))
(assert (= e2r (ite (>= e1r 1000) (- e1r 1000) 0)))
(assert (= sent (ite (>= tokens1 1000) (- tokens1 1000) 0)))
(assert (not (and (= e1r (min2 C tokens1))
                  (= e2r (min2 C sent)))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 2. Initiation: constructor state, no ghost window captured yet.
; e = min(cap,5000), last=0, S=0, now=0.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (= e (min2 C 5000))) (assert (= last 0))
(assert (= S 0)) (assert (= now 0)) (assert (= capf false))
(assert (not (q2inv C L e last S now capf t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 3. Ghost capture, including a t1 between iterations:
; last <= t1 <= now and E1 = min(cap, e + L*(t1-last)).
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf false))
(assert (>= t1 last)) (assert (<= t1 now))
(assert (= E1 (min2 C (+ e (* L (- t1 last))))))
(assert (= S1 S))
(assert (= capf2 true))
(assert (not (q2inv C L e last S now capf2 t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 4. Consecution, refill-only path (no sleep): preserves q2w.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (>= e1 1000))
(assert (= e2 (- e1 1000)))
(assert (= last2 now)) (assert (= S2 (+ S 1))) (assert (= now2 now))
(assert (not (q2inv C L e2 last2 S2 now2 capf t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 5. OLD CODE, before the fix: sleep-path consecution is SAT (FINDING).
; Old truncating wait; the clean model above: B=1, cap=1000, L=3,
; e=0,last=0,now=0,t1=0,E1=0,S=S1=1, wait=333, after=333.  The old code set
; e2=1000-1000=0 and advanced; the post-state violates q2w by one token.
; ---------------------------------------------------------------------------
(push)
(assert (= B 1)) (assert (= C (cap B))) (assert (= L 3))
(assert (= e 0)) (assert (= last 0)) (assert (= now 0))
(assert (= t1 0)) (assert (= E1 0))
(assert (= S 1)) (assert (= S1 1))
(assert (= capf true))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (< e1 1000))
(assert (= wait (max2 1 (div (- 1000 e1) L))))
(assert (= after (+ now wait)))          ; earliest sleep return
(assert (= e2 0)) (assert (= last2 after))
(assert (= S2 (+ S 1))) (assert (= now2 after))
(assert (not (q2inv C L e2 last2 S2 now2 capf t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 6. NEW CODE: sleep-path consecution with the ceiling wait, symbolic in
; B,L,e,last,now,t1,E1,S,S1 and with arbitrary after >= now+wait.
; wait = (1000 - e1 + L - 1) / L, so wait*L >= 1000 - e1; the sleep earns
; the tokens that ircfs.o9:1050 then assigns.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (< e1 1000))
(assert (= wait (max2 1 (div (+ (- 1000 e1) (- L 1)) L))))
(assert (>= after (+ now wait)))
(assert (= e2 0)) (assert (= last2 after))
(assert (= S2 (+ S 1))) (assert (= now2 after))
(assert (not (q2inv C L e2 last2 S2 now2 capf t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 7. The invariant implies the window bound (conditional on q2inv).
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (not (<= (* 1000 (- S S1)) (+ C (* L (- now t1))))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 8. Non-vacuity: mutant skips rateTokens -= 1000 (ircfs.o9:1054) on the
; refill-only path; the post-state violates q2w.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (<= t1 last))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (>= e1 1000))
(assert (= e2 e1))                        ; mutant: no subtract
(assert (= last2 now)) (assert (= S2 (+ S 1))) (assert (= now2 now))
(assert (not (q2inv C L e2 last2 S2 now2 capf t1 E1 S1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 9. Hypotheses of the refill-only consecution are satisfiable.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (>= e1 1000))
(assert (= e2 (- e1 1000)))
(assert (= last2 now)) (assert (= S2 (+ S 1))) (assert (= now2 now))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 10. OLD CODE, before the fix: long-window arithmetic (FINDING).
; rateLines=3, rateBurst=1, 2001 sleep sends at the old 333 ms each.
; Bound: 1000*2001 = 2001000 > 1000 + 3*666333 = 1999999, excess 1001
; tokens (about one line).  Kept as the old-code regression record.
; ---------------------------------------------------------------------------
(push)
(assert (= L 3)) (assert (= B 1)) (assert (= wait 333))
(assert (= Sin 2001)) (assert (= T (* wait Sin)))
(assert (> (* 1000 Sin) (+ (* 1000 B) (* L T))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 11. Hypotheses of the NEW sleep consecution (ceiling wait) are satisfiable.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (< e1 1000))
(assert (= wait (max2 1 (div (+ (- 1000 e1) (- L 1)) L))))
(assert (>= after (+ now wait)))
(assert (= e2 0)) (assert (= last2 after))
(assert (= S2 (+ S 1))) (assert (= now2 after))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; 12. Non-vacuity: the symbolic sleep consecution with the OLD truncating
; wait is SAT (same shape as query 6, old wait).  This is why the fix matters.
; ---------------------------------------------------------------------------
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (= C (cap B)))
(assert (> L 0)) (assert (<= L 20))
(assert (q2inv C L e last S now capf t1 E1 S1))
(assert (= capf true))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= e1 (min2 C (+ e (* delta L)))))
(assert (< e1 1000))
(assert (= wait (max2 1 (div (- 1000 e1) L))))
(assert (>= after (+ now wait)))
(assert (= e2 0)) (assert (= last2 after))
(assert (= S2 (+ S 1))) (assert (= now2 after))
(assert (not (q2inv C L e2 last2 S2 now2 capf t1 E1 S1)))
(check-sat)
(pop)
