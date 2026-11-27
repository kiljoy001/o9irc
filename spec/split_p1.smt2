; expect: unsat unsat unsat unsat unsat sat unsat sat sat sat
;
; P1 -- piece bounds and termination for IrcSplitRaw.
;
; Models state.o9:613-651:
;   state.o9:628      while(at < len)
;   state.o9:629-631  take = len - at; if take > maximum take = maximum
;   state.o9:632-638  if(at+take < len) { cut = take; while(cut>0 &&
;                     (p[at+cut]&0xC0)==0x80) cut--; if(cut>0) take=cut; }
;   state.o9:639-642  memmove, q += take, *q++='\n', at += take
;
; Invariant inv1: 0 <= at <= len, k is the number of completed pieces, and
; every completed piece's take is in [1,maximum].  The consecution query also
; proves the current piece's bounds take in [1,maximum] and at+take <= len.
; Since take >= 1 and at <= len, at strictly increases and is bounded by len,
; so the loop terminates; at exit at = len.
;
; The cut loop is proved first (initiation/consecution/exit, state.o9:632-638)
; so cutpost is discharged here, not assumed from another file.
;
(set-logic ALL)
(set-option :timeout 50000)

(define-fun cont ((x (_ BitVec 8))) Bool (= (bvand x #xC0) #x80))

; Inner-loop invariant: every index in (cut,take0] is a continuation byte.
(define-fun cutinv ((b (Array Int (_ BitVec 8))) (at Int) (take0 Int)
                    (cut Int)) Bool
  (and (<= 0 cut) (<= cut take0)
       (forall ((j Int))
         (=> (and (< cut j) (<= j take0))
             (cont (select b (+ at j)))))))

; Inner-loop exit summary.  cut=0 is the fallback (take stays take0); cut>0
; makes take=cut and proves b[at+cut] is not a continuation byte.
(define-fun cutpost ((b (Array Int (_ BitVec 8))) (at Int) (take0 Int)
                     (cut Int) (take Int)) Bool
  (or (and (= cut 0) (= take take0)
           (forall ((j Int))
             (=> (and (< 0 j) (<= j take0)) (cont (select b (+ at j))))))
      (and (< 0 cut) (<= cut take0) (= take cut)
           (not (cont (select b (+ at cut))))
           (forall ((j Int))
             (=> (and (< cut j) (<= j take0)) (cont (select b (+ at j))))))))

(define-fun inv1 ((len Int) (max Int) (at Int) (k Int)
                  (takes (Array Int Int))) Bool
  (and (<= 0 at) (<= at len)
       (<= 0 k)
       (forall ((i Int))
         (=> (and (<= 0 i) (< i k))
             (and (<= 1 (select takes i)) (<= (select takes i) max))))))

(declare-const len Int)
(declare-const max Int)
(declare-const at Int)
(declare-const at2 Int)
(declare-const take0 Int)
(declare-const cut Int)
(declare-const take Int)
(declare-const k Int)
(declare-const b (Array Int (_ BitVec 8)))
(declare-const takes (Array Int Int))
(declare-const takes2 (Array Int Int))

; ---------------------------------------------------------------------------
; Inner cut loop, state.o9:632-638.
; ---------------------------------------------------------------------------
; initiation
(push)
(assert (> take0 0))
(assert (= cut take0))
(assert (not (cutinv b at take0 cut)))
(check-sat)
(pop)

; consecution
(push)
(assert (cutinv b at take0 cut))
(assert (> cut 0))
(assert (cont (select b (+ at cut))))
(assert (not (cutinv b at take0 (- cut 1))))
(check-sat)
(pop)

; exit -> cutpost
(push)
(assert (> take0 0))
(assert (<= 0 at))
(assert (cutinv b at take0 cut))
(assert (not (and (> cut 0) (cont (select b (+ at cut))))))
(assert (= take (ite (> cut 0) cut take0)))
(assert (not (cutpost b at take0 cut take)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Main loop, state.o9:621-643.
; ---------------------------------------------------------------------------
; initiation
(push)
(assert (> len 0))
(assert (> max 0))
(assert (= at 0))
(assert (= k 0))
(assert (not (inv1 len max at k takes)))
(check-sat)
(pop)

; consecution: inv1 and one exact C step imply inv1 again, plus the current
; piece's bounds (1 <= take <= maximum and at+take <= len).
(push)
(assert (> len 0))
(assert (> max 0))
(assert (inv1 len max at k takes))
(assert (< at len))
(assert (= take0 (ite (< (- len at) max) (- len at) max)))
(assert (or (and (>= (+ at take0) len) (= take take0))
            (and (< (+ at take0) len) (cutpost b at take0 cut take))))
(assert (= at2 (+ at take)))
(assert (= takes2 (store takes k take)))
(assert (not (and (inv1 len max at2 (+ k 1) takes2)
                  (<= 1 take) (<= take max) (<= (+ at take) len))))
(check-sat)
(pop)

; consecution hypotheses are satisfiable (without negating the conclusion).
(push)
(assert (> len 0))
(assert (> max 0))
(assert (inv1 len max at k takes))
(assert (< at len))
(assert (= take0 (ite (< (- len at) max) (- len at) max)))
(assert (or (and (>= (+ at take0) len) (= take take0))
            (and (< (+ at take0) len) (cutpost b at take0 cut take))))
(assert (= at2 (+ at take)))
(assert (= takes2 (store takes k take)))
(check-sat)
(pop)

; exit: at = len and every completed piece is in [1,maximum].
(push)
(assert (> len 0))
(assert (> max 0))
(assert (inv1 len max at k takes))
(assert (>= at len))
(assert (not (and (= at len)
                  (forall ((i Int))
                    (=> (and (<= 0 i) (< i k))
                        (and (<= 1 (select takes i))
                             (<= (select takes i) max)))))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Non-vacuity: mutant with the if(cut > 0) guard removed, i.e. take = cut
; unconditionally.  The cut loop can return cut = 0, so take = 0, at does not
; advance, and the consecution conclusion is refuted (sat).
; ---------------------------------------------------------------------------
(push)
(assert (= len 2)) (assert (= max 1))
(assert (= at 0)) (assert (= k 0))
(assert (= take0 1)) (assert (= cut 0))
(assert (inv1 len max at k takes))
(assert (< at len))
(assert (< (+ at take0) len))
(assert (= (select b 1) #x80))
(assert (cutinv b at take0 cut))          ; cut = 0: b[1] is a continuation
(assert (not (and (> cut 0) (cont (select b (+ at cut))))))
(assert (= take cut))                     ; mutant: no if(cut > 0), so take = 0
(assert (= at2 (+ at take)))
(assert (= takes2 (store takes k take)))
(assert (not (and (inv1 len max at2 (+ k 1) takes2)
                  (<= 1 take) (<= take max) (<= (+ at take) len))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Hypotheses of the main proof are satisfiable.
; ---------------------------------------------------------------------------
(push)
(assert (> len 0))
(assert (> max 0))
(assert (= at 0))
(assert (= k 0))
(assert (inv1 len max at k takes))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Hypotheses of the cut-loop proof are satisfiable.
; ---------------------------------------------------------------------------
(push)
(assert (> take0 0))
(assert (<= 0 at))
(assert (= cut take0))
(assert (cutinv b at take0 cut))
(check-sat)
(pop)
