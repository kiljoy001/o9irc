; expect: unsat unsat unsat sat sat sat
;
; Q1 -- token range for IrcNetwork.pumpQueue (ircfs.o9:1033-1056).
;
; Fields: rateTokens (tokens, 1/1000 line units), rateLast (last refill
; time).  Constructor ircfs.o9:509-525: rateTokens = 5000, rateLast = 0,
; rateLines in 1..20, rateBurst in 1..50 (the ranges are discharged in
; pacer_rate.smt2).  cap = rateBurst*1000.
;
; One iteration (ircfs.o9:1038-1054):
;   now = IrcNowMsRaw(); if(rateLast == 0) rateLast = now;
;   if(rateLines < 1) rateLines = 1;
;   tokens += (now - rateLast)*rateLines;
;   if(tokens > cap) tokens = cap;
;   rateLast = now;
;   if(tokens < 1000) {
;       wait = (1000 - tokens + rateLines - 1) / rateLines;  // round up
;       if(wait < 1) wait = 1;
;       sleep(wait); tokens = 1000; rateLast = IrcNowMsRaw();
;   }
;   tokens -= 1000;               // one send
; The wait now rounds up; Q1 only needs sent=0 on this branch, so the range
; proof is independent of the wait.
; The token is consumed before takeOutbound/writeOutbound; an empty queue or
; failed write still consumed it, so counting one send per iteration is
; conservative for the rate bound.
;
; Time assumptions: the clock is non-decreasing (now >= rateLast), and
; IrcSleepRaw(ms) returns no earlier than ms after it began (after >= now+wait).
;
(set-logic ALL)
(set-option :timeout 30000)

(define-fun cap ((B Int)) Int (* 1000 B))
(define-fun q1top ((tokens Int) (B Int)) Bool
  (and (<= 0 tokens)
       (<= tokens (ite (> 5000 (cap B)) 5000 (cap B)))))
(define-fun q1send ((tokens Int) (B Int)) Bool
  (and (<= 0 tokens) (<= tokens (- (cap B) 1000))))

(declare-const tokens Int)
(declare-const last Int)
(declare-const now Int)
(declare-const L Int)
(declare-const B Int)
(declare-const tokens1 Int)
(declare-const sent Int)
(declare-const lastmid Int)
(declare-const delta Int)
(declare-const wait Int)
(declare-const after Int)

; 1. Initiation: the constructor state is at the top of the first iteration.
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (= tokens 5000)) (assert (= last 0))
(assert (not (q1top tokens B)))
(check-sat)
(pop)

; 2. Consecution, refill-only path (tokens1 >= 1000, no sleep).
; The clock may advance arbitrarily; lastmid is the code's rateLast after
; the `if(rateLast == 0)` sentinel.
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (q1top tokens B))
(assert (>= last 0))
(assert (>= now last))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= tokens1 (ite (< (cap B) (+ tokens (* delta L)))
                        (cap B) (+ tokens (* delta L)))))
(assert (>= tokens1 1000))
(assert (= sent (- tokens1 1000)))
(assert (not (and (q1send sent B) (q1top sent B))))
(check-sat)
(pop)

; 3. Consecution, sleep path (tokens1 < 1000).
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (q1top tokens B))
(assert (>= last 0))
(assert (>= now last))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= tokens1 (ite (< (cap B) (+ tokens (* delta L)))
                        (cap B) (+ tokens (* delta L)))))
(assert (< tokens1 1000))
(assert (= wait (ite (< (div (+ (- 1000 tokens1) (- L 1)) L) 1)
                     1 (div (+ (- 1000 tokens1) (- L 1)) L))))
(assert (>= after (+ now wait)))
(assert (= sent 0))
(assert (not (and (q1send sent B) (q1top sent B))))
(check-sat)
(pop)

; 4. Non-vacuity: mutant that skips rateTokens -= 1000 (ircfs.o9:1053).
; With tokens1 = cap, the post-send bound is refuted.
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (q1top tokens B))
(assert (= last 0)) (assert (= now 0))
(assert (= tokens (cap B)))
(assert (= lastmid now))
(assert (= delta (- now lastmid)))
(assert (= tokens1 (ite (< (cap B) (+ tokens (* delta L)))
                        (cap B) (+ tokens (* delta L)))))
(assert (>= tokens1 1000))
(assert (= sent tokens1))                 ; mutant: no subtract
(assert (not (q1send sent B)))
(check-sat)
(pop)

; 5. Hypotheses of the refill-only consecution are satisfiable.
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (q1top tokens B))
(assert (>= last 0)) (assert (>= now last))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= tokens1 (ite (< (cap B) (+ tokens (* delta L)))
                        (cap B) (+ tokens (* delta L)))))
(assert (>= tokens1 1000))
(assert (= sent (- tokens1 1000)))
(assert (q1send sent B))
(check-sat)
(pop)

; 6. Hypotheses of the sleep consecution are satisfiable.
(push)
(assert (> B 0)) (assert (<= B 50))
(assert (> L 0)) (assert (<= L 20))
(assert (q1top tokens B))
(assert (>= last 0)) (assert (>= now last))
(assert (= lastmid (ite (= last 0) now last)))
(assert (= delta (- now lastmid)))
(assert (= tokens1 (ite (< (cap B) (+ tokens (* delta L)))
                        (cap B) (+ tokens (* delta L)))))
(assert (< tokens1 1000))
(assert (= wait (ite (< (div (+ (- 1000 tokens1) (- L 1)) L) 1)
                     1 (div (+ (- 1000 tokens1) (- L 1)) L))))
(assert (>= after (+ now wait)))
(assert (= sent 0))
(assert (q1send sent B))
(check-sat)
(pop)
