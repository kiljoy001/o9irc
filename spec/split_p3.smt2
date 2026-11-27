; expect: unsat unsat unsat unsat unsat sat sat sat sat sat
;
; P3 -- the inner cut loop and the UTF-8 "continuation byte never starts a
; chunk" claim.
;
; Models state.o9:611-651:
;   state.o9:611-612  the comment "Chunks are returned separated by newlines.
;                     A continuation byte never starts a chunk."
;   state.o9:632-638  if(at+take < len) { cut = take;
;                       while(cut > 0 && (p[at+cut] & 0xC0) == 0x80) cut--;
;                       if(cut > 0) take = cut; }
;   state.o9:639-642  copy, separator, advance.
;
; cont(x) is exactly (x & 0xC0) == 0x80.
;
; Inner-loop invariant cutinv: every index j with cut < j <= take0 is a
; continuation byte.  At exit, cutpost records the two cases:
;   cut = 0 : take = take0 and every j in (0,take0] is a continuation byte;
;   cut > 0 : take = cut, b[at+cut] is NOT a continuation byte, and every j
;             in (cut,take0] is a continuation byte.
; Thus after the loop every index in (take,take0] is a continuation byte
; (query 4), and when take < take0 the byte at at+take is a start byte.
;
; MAIN THEOREM (query 5): if maximum >= 4 and the input never has 4
; consecutive continuation bytes, then for a non-last piece (at+maximum < len,
; so take0 = maximum) the next piece starts on a non-continuation byte:
;     not cont(b[at+take]).
; The hypothesis "no 4 consecutive continuation bytes" is true of every valid
; UTF-8 string (a continuation byte follows a lead byte; the longest UTF-8
; sequence is 4 bytes, so at most 3 continuations can be adjacent).  It is an
; assumption on the caller's body, because IrcSplitRaw does not validate
; UTF-8.  The first piece is exempt: b[0] may be a continuation byte.
; Every later piece is the next start of its immediately preceding (therefore
; non-last) piece, so this one statement covers all pieces after the first.
;
; The comment at state.o9:612 is NOT true unconditionally.  Queries 6 and 7
; give sat counterexamples:
;   * maximum = 3 < 4, body F0 9F 98 80 (a valid 4-byte UTF-8 character):
;     the first piece is F0 9F 98 and the second starts with 80.
;   * maximum = 4, body 80 repeated: the 4-byte fallback run makes the second
;     piece start with 80.  This input has a run of 4 continuations.
; Query 8 drops the cut loop entirely (take = take0) on valid UTF-8 with
; maximum = 4; it also refutes the claim, so the cut loop is necessary.
;
(set-logic ALL)
(set-option :timeout 50000)

(define-fun cont ((x (_ BitVec 8))) Bool (= (bvand x #xC0) #x80))

(define-fun cutinv ((b (Array Int (_ BitVec 8))) (at Int) (take0 Int)
                    (cut Int)) Bool
  (and (<= 0 cut) (<= cut take0)
       (forall ((j Int))
         (=> (and (< cut j) (<= j take0))
             (cont (select b (+ at j)))))))

(define-fun cutpost ((b (Array Int (_ BitVec 8))) (at Int) (take0 Int)
                     (cut Int) (take Int)) Bool
  (or (and (= cut 0) (= take take0)
           (forall ((j Int))
             (=> (and (< 0 j) (<= j take0))
                 (cont (select b (+ at j))))))
      (and (< 0 cut) (<= cut take0) (= take cut)
           (not (cont (select b (+ at cut))))
           (forall ((j Int))
             (=> (and (< cut j) (<= j take0))
                 (cont (select b (+ at j))))))))

; No four consecutive continuation bytes anywhere in [0,len).
(define-fun norun4 ((b (Array Int (_ BitVec 8))) (len Int)) Bool
  (forall ((i Int))
    (=> (and (<= 0 i) (< (+ i 3) len))
        (not (and (cont (select b i))
                  (cont (select b (+ i 1)))
                  (cont (select b (+ i 2)))
                  (cont (select b (+ i 3))))))))

(declare-const len Int)
(declare-const max Int)
(declare-const at Int)
(declare-const take0 Int)
(declare-const cut Int)
(declare-const take Int)
(declare-const b (Array Int (_ BitVec 8)))

; ---------------------------------------------------------------------------
; Inner loop, state.o9:632-638.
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

; the postcondition stated directly: every index in (take,take0] is a
; continuation byte.
(push)
(assert (> take0 0))
(assert (<= 0 at))
(assert (cutinv b at take0 cut))
(assert (not (and (> cut 0) (cont (select b (+ at cut))))))
(assert (= take (ite (> cut 0) cut take0)))
(assert (not (forall ((j Int))
  (=> (and (< take j) (<= j take0))
      (cont (select b (+ at j)))))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Main theorem: maximum >= 4 and no run of 4 continuations => the next piece
; starts on a non-continuation byte.
; ---------------------------------------------------------------------------
(push)
(assert (>= max 4))
(assert (<= 0 at))
(assert (< (+ at max) len))          ; non-last piece, so take0 = maximum
(assert (= take0 max))
(assert (cutpost b at take0 cut take))
(assert (norun4 b len))
(assert (cont (select b (+ at take))))   ; negate the conclusion
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; maximum < 4: valid UTF-8 4-byte character F0 9F 98 80, second piece starts
; with the continuation byte 80.
; ---------------------------------------------------------------------------
(push)
(assert (= len 4))
(assert (= max 3))
(assert (= at 0)) (assert (= take0 3))
(assert (= cut 0)) (assert (= take 3))
(assert (= (select b 0) #xF0))
(assert (= (select b 1) #x9F))
(assert (= (select b 2) #x98))
(assert (= (select b 3) #x80))
(assert (cutpost b at take0 cut take))
(assert (norun4 b len))                 ; true: only 3 continuations
(assert (cont (select b (+ at take))))  ; 0x80 starts piece 2
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; maximum = 4 but the input has a longer run: 80 repeated.  The fallback
; cut=0 makes the second piece start with 80.
; ---------------------------------------------------------------------------
(push)
(assert (= len 10))
(assert (= max 4))
(assert (= at 0)) (assert (= take0 4))
(assert (= cut 0)) (assert (= take 4))
(assert (forall ((i Int))
          (=> (and (<= 0 i) (< i len))
              (= (select b i) #x80))))
(assert (cutpost b at take0 cut take))
(assert (cont (select b (+ at take))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Non-vacuity: drop the cut loop (take = take0) on valid UTF-8 with
; maximum = 4.  'A' followed by F0 9F 98 80: the first piece is A F0 9F 98,
; the second starts with 80.
; ---------------------------------------------------------------------------
(push)
(assert (= len 8))
(assert (= max 4))
(assert (= at 0)) (assert (= take0 4))
(assert (= take 4))                     ; no cut loop
(assert (= (select b 0) #x41))
(assert (= (select b 1) #xF0))
(assert (= (select b 2) #x9F))
(assert (= (select b 3) #x98))
(assert (= (select b 4) #x80))
(assert (norun4 b len))
(assert (cont (select b (+ at take))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Hypotheses of the theorem are satisfiable: maximum >= 4, a non-last piece,
; and no run of 4 continuations (ASCII body).
; ---------------------------------------------------------------------------
(push)
(assert (= len 10))
(assert (= max 4))
(assert (= at 0))
(assert (forall ((i Int))
          (=> (and (<= 0 i) (< i len))
              (= (select b i) #x41))))
(assert (norun4 b len))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Hypotheses of the inner-loop proof are satisfiable: cut is initialised to
; take0 and the invariant is vacuous.
; ---------------------------------------------------------------------------
(push)
(assert (> take0 0))
(assert (<= 0 at))
(assert (= cut take0))
(assert (cutinv b at take0 cut))
(check-sat)
(pop)
