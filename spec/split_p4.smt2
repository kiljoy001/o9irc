; expect: sat sat unsat unsat sat sat sat unsat unsat unsat sat sat
;
; P4 -- IrcSplitRaw buffer bound, before and after the fix.
;
; OLD CODE (state.o9:622 before this fix):
;   size = len + (len / maximum + 2);  buf = malloc(size + 1);
;   q advances by take + 1 per piece; out = o9_string_new(buf, q - buf).
; So written = q - buf = len + (number of pieces), and the allocation was
; size+1 = len + floor(len/maximum) + 3 bytes.
;
; FINDING (kept as the OLD-code regression record, queries 1-7):
; the old bound written <= size+1 was FALSE.  Z3 found
;   len = 25, maximum = 4
; with 10 pieces, so written = 25 + 10 = 35 > size+1 = 25 + 6 + 3 = 34.
; A concrete model (query 1) has bytes
;   80 41 80 80 80 80 80 80 80 80 41 80
;   80 80 80 41 80 80 80 80 41 80 80 80 80
; and piece lengths 1,4,4,1,4,1,4,1,4,1.  Query 2 fixes that witness and
; checks written = 35 against OLD allocation only.
;
; Why the old bound failed: when at+maximum < len, the cut loop scans back
; only while the byte at at+cut is a continuation byte.  If it reaches cut=0,
; the fallback keeps take = maximum.  A short take=1 followed by a
; take=maximum therefore costs 2 pieces per maximum+1 bytes, denser than
; 1 piece per maximum bytes.  For a run of maximum-1 continuation bytes:
;     N N C^(maximum-1)  repeated
; gives takes 1, maximum, 1, maximum, ...
;
; OLD maximum >= 427 search (queries 3-5; sendFrames' smallest room is
; 510 - len("PRIVMSG ") - 64 - len(" :") - 9 = 427).  The pattern family was
; bounded to N N C^(maximum-1) repeated R times, R in [1,8], maximum fixed
; at 427.  Query 3 proves each full period contributes takes 1 and maximum;
; query 4 proves the last-period case; query 5 finds R = 4: len = 1712,
; pieces = 8, old size+1 = 1719, written = 1720.  So the OLD code also
; overflowed for maximum >= 427 (only R was bounded; the period lemmas are
; unbounded in maximum).  The OLD valid-UTF-8 case (F0 9F 98 80 repeated,
; maximum 427, len 121692, 288 pieces, written 121980 > 121979) was recorded
; in the previous version of this file and is not re-run here.
;
; FIX (state.o9:624 after this fix):
;   size = 2 * len;  buf = malloc(size + 1);
; Each piece takes at least one byte (P1), so after k pieces are complete
; k <= at <= len and written = q = at + k.  Hence
;   written <= 2*len < 2*len + 1 = size + 1
; for every len > 0 and maximum > 0.  No UTF-8 or maximum assumption is used.
;
; NEW-code proof (queries 8-12): p4inv is
;   0 <= at <= len, 0 <= k, k <= at, q = at + k.
; Initiation and consecution are unsat; exit proves q <= 2*len+1.  Query 11
; is the non-vacuity check: the same p4inv does not imply the OLD bound
; (sat with len=25, maximum=4, at=25, k=10, q=35).  Query 12 checks that the
; new proof's hypotheses are satisfiable.
;
(set-logic ALL)
(set-option :timeout 50000)

(define-fun cont ((x (_ BitVec 8))) Bool (= (bvand x #xC0) #x80))
(declare-const b (Array Int (_ BitVec 8)))

; Exact cut loop for len=25, maximum=4, written as a finite expression.
; (OLD-code counterexample only.)
(define-fun cutOf ((at Int) (t0 Int)) Int
  (let ((c1 (ite (and (> t0 0) (cont (select b (+ at t0)))) (- t0 1) t0)))
    (let ((c2 (ite (and (> c1 0) (cont (select b (+ at c1)))) (- c1 1) c1)))
      (let ((c3 (ite (and (> c2 0) (cont (select b (+ at c2)))) (- c2 1) c2)))
        (let ((c4 (ite (and (> c3 0) (cont (select b (+ at c3)))) (- c3 1) c3)))
          c4)))))

(define-fun takeOf ((at Int)) Int
  (let ((t0 (ite (< (- 25 at) 4) (- 25 at) 4)))
    (ite (< (+ at t0) 25)
         (let ((c (cutOf at t0)))
           (ite (> c 0) c t0))
         t0)))

; One real iteration: state.o9:639-642.  After at=25 the loop is done.
(define-fun step ((at Int) (at2 Int) (q Int) (q2 Int)) Bool
  (or (and (>= at 25) (= at2 at) (= q2 q))
      (and (< at 25)
           (= at2 (+ at (takeOf at)))
           (= q2 (+ q (takeOf at) 1)))))

(declare-const a0 Int) (declare-const a1 Int) (declare-const a2 Int)
(declare-const a3 Int) (declare-const a4 Int) (declare-const a5 Int)
(declare-const a6 Int) (declare-const a7 Int) (declare-const a8 Int)
(declare-const a9 Int) (declare-const a10 Int) (declare-const a11 Int)
(declare-const a12 Int) (declare-const a13 Int) (declare-const a14 Int)
(declare-const a15 Int) (declare-const a16 Int) (declare-const a17 Int)
(declare-const a18 Int) (declare-const a19 Int) (declare-const a20 Int)
(declare-const a21 Int) (declare-const a22 Int) (declare-const a23 Int)
(declare-const a24 Int) (declare-const a25 Int)
(declare-const q0 Int) (declare-const q1 Int) (declare-const q2 Int)
(declare-const q3 Int) (declare-const q4 Int) (declare-const q5 Int)
(declare-const q6 Int) (declare-const q7 Int) (declare-const q8 Int)
(declare-const q9 Int) (declare-const q10 Int) (declare-const q11 Int)
(declare-const q12 Int) (declare-const q13 Int) (declare-const q14 Int)
(declare-const q15 Int) (declare-const q16 Int) (declare-const q17 Int)
(declare-const q18 Int) (declare-const q19 Int) (declare-const q20 Int)
(declare-const q21 Int) (declare-const q22 Int) (declare-const q23 Int)
(declare-const q24 Int) (declare-const q25 Int)

(define-fun trace25 () Bool
  (and (= a0 0) (= q0 0)
       (step a0 a1 q0 q1) (step a1 a2 q1 q2) (step a2 a3 q2 q3)
       (step a3 a4 q3 q4) (step a4 a5 q4 q5) (step a5 a6 q5 q6)
       (step a6 a7 q6 q7) (step a7 a8 q7 q8) (step a8 a9 q8 q9)
       (step a9 a10 q9 q10) (step a10 a11 q10 q11) (step a11 a12 q11 q12)
       (step a12 a13 q12 q13) (step a13 a14 q13 q14) (step a14 a15 q14 q15)
       (step a15 a16 q15 q16) (step a16 a17 q16 q17) (step a17 a18 q17 q18)
       (step a18 a19 q18 q19) (step a19 a20 q19 q20) (step a20 a21 q20 q21)
       (step a21 a22 q21 q22) (step a22 a23 q22 q23) (step a23 a24 q23 q24)
       (step a24 a25 q24 q25)
       (= a25 25)))

; ---------------------------------------------------------------------------
; OLD QUERY 1: z3 finds an old-allocation counterexample.  Bytes are
; restricted to N=0x41 and C=0x80 so the model is readable.
; ---------------------------------------------------------------------------
(push)
(assert trace25)
(assert (> q25 34))                       ; old size+1 = 34
(assert (forall ((i Int))
          (=> (and (<= 0 i) (< i 25))
              (or (= (select b i) #x41) (= (select b i) #x80)))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; OLD QUERY 2: the concrete model from query 1, checked exactly against the
; old allocation arithmetic (written = 35, old size+1 = 34).
; ---------------------------------------------------------------------------
(push)
(assert trace25)
(assert (= (select b 0) #x80)) (assert (= (select b 1) #x41))
(assert (= (select b 2) #x80)) (assert (= (select b 3) #x80))
(assert (= (select b 4) #x80)) (assert (= (select b 5) #x80))
(assert (= (select b 6) #x80)) (assert (= (select b 7) #x80))
(assert (= (select b 8) #x80)) (assert (= (select b 9) #x80))
(assert (= (select b 10) #x41)) (assert (= (select b 11) #x80))
(assert (= (select b 12) #x80)) (assert (= (select b 13) #x80))
(assert (= (select b 14) #x80)) (assert (= (select b 15) #x41))
(assert (= (select b 16) #x80)) (assert (= (select b 17) #x80))
(assert (= (select b 18) #x80)) (assert (= (select b 19) #x80))
(assert (= (select b 20) #x41)) (assert (= (select b 21) #x80))
(assert (= (select b 22) #x80)) (assert (= (select b 23) #x80))
(assert (= (select b 24) #x80))
(assert (= q25 35))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Exact inner-loop result.  Its initiation/consecution/exit are discharged in
; split_p1.smt2 and split_p3.smt2 (same definition).
; ---------------------------------------------------------------------------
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

(declare-const len Int)
(declare-const maximum Int)
(declare-const at Int)

; ---------------------------------------------------------------------------
; OLD QUERY 3: period lemma for every maximum >= 2.  If one period is
; N N C^(maximum-1), then at the period start the take is 1, and at the next
; position the take is maximum.  (OLD-code piece-count record.)
; ---------------------------------------------------------------------------
(define-fun periodOK () Bool
  (and (<= 0 at)
       (>= maximum 2)
       (< (+ at maximum 1) len)
       (not (cont (select b (+ at 1))))
       (forall ((j Int))
         (=> (and (<= 2 j) (<= j maximum))
             (cont (select b (+ at j)))))
       (not (cont (select b (+ at (+ maximum 1)))))))

(push)
(assert periodOK)
(assert (not (and (cutpost b at maximum 1 1)
                  (cutpost b (+ at 1) maximum maximum maximum))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; OLD QUERY 4: last-period lemma.  At the last period start the first take
; is 1; after it the remaining length is exactly maximum, so state.o9:632's
; guard at+take < len is false and the final take is maximum with no cut.
; ---------------------------------------------------------------------------
(define-fun lastOK () Bool
  (and (<= 0 at)
       (>= maximum 2)
       (= len (+ at maximum 1))
       (not (cont (select b (+ at 1))))
       (forall ((j Int))
         (=> (and (<= 2 j) (<= j maximum))
             (cont (select b (+ at j)))))))

(push)
(assert lastOK)
(assert (not (and (cutpost b at maximum 1 1)
                  (= (+ at 1 maximum) len))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; OLD QUERY 5: maximum = 427, R in [1,8] periods.  The period lemmas give 2R
; pieces and length R*(maximum+1).  This is an OLD-allocation counterexample:
; written > len + floor(len/maximum) + 3.
; ---------------------------------------------------------------------------
(declare-const R Int)
(declare-const pieces Int)
(declare-const size Int)
(push)
(assert (= maximum 427))
(assert (>= R 1)) (assert (<= R 8))
(assert (= len (* R (+ maximum 1))))
(assert (= pieces (* 2 R)))
(assert (= size (+ len (+ (div len maximum) 2))))
(assert (> (+ len pieces) (+ size 1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; OLD QUERY 6 (non-vacuity of the old accounting): two separators per piece.
; The same len=25, 10-piece witness writes 25+20=45 > 34.
; ---------------------------------------------------------------------------
(push)
(assert (= len 25))
(assert (= pieces 10))
(assert (= size (+ len (+ (div len 4) 2))))
(assert (> (+ len (* 2 pieces)) (+ size 1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; OLD QUERY 7: hypotheses of the old period lemma are satisfiable for
; maximum=427 with the N N C^(maximum-1) pattern at at=0, len=1712.
; ---------------------------------------------------------------------------
(push)
(assert (= maximum 427))
(assert (= at 0))
(assert (= len 1712))
(assert (= (select b 1) #x41))
(assert (forall ((j Int))
          (=> (and (<= 2 j) (<= j maximum))
              (= (select b j) #x80))))
(assert (= (select b 428) #x41))
(assert periodOK)
(check-sat)
(pop)

; ===========================================================================
; NEW CODE: size = 2 * len; buf = malloc(size + 1).  The proof below is
; independent of the cut choice; it uses only the main loop step and P1's
; guarantee that each piece has take >= 1.
; ===========================================================================
(define-fun p4inv ((len Int) (at Int) (q Int) (k Int)) Bool
  (and (<= 0 at) (<= at len)
       (<= 0 k)
       (<= k at)
       (= q (+ at k))))

(declare-const at2 Int)
(declare-const q Int)
; q2 is already declared for the old trace above; reuse it for the new q'.
(declare-const k Int)
(declare-const k2 Int)
(declare-const take0 Int)
(declare-const cut Int)
(declare-const take Int)

; NEW QUERY 8: initiation.
(push)
(assert (> len 0)) (assert (> maximum 0))
(assert (= at 0)) (assert (= q 0)) (assert (= k 0))
(assert (not (p4inv len at q k)))
(check-sat)
(pop)

; NEW QUERY 9: consecution.  The step is exactly state.o9:629-642, with take
; taken from P1's cutpost (or the no-cut branch).
(push)
(assert (> len 0)) (assert (> maximum 0))
(assert (p4inv len at q k))
(assert (< at len))
(assert (= take0 (ite (< (- len at) maximum) (- len at) maximum)))
(assert (or (and (>= (+ at take0) len) (= take take0))
            (and (< (+ at take0) len) (cutpost b at take0 cut take))))
(assert (= at2 (+ at take)))
(assert (= q2 (+ q take 1)))
(assert (= k2 (+ k 1)))
(assert (not (p4inv len at2 q2 k2)))
(check-sat)
(pop)

; NEW QUERY 10: exit.  written = q (buf starts at offset 0), and the new
; allocation is size+1 = 2*len+1.
(push)
(assert (> len 0)) (assert (> maximum 0))
(assert (p4inv len at q k))
(assert (>= at len))
(assert (not (and (= at len) (<= q (+ (* 2 len) 1)))))
(check-sat)
(pop)

; NEW QUERY 11: non-vacuity.  The same p4inv does not imply the OLD bound
; len + floor(len/maximum) + 3; the old counterexample state refutes it.
(push)
(assert (= len 25)) (assert (= maximum 4))
(assert (= at 25)) (assert (= k 10)) (assert (= q 35))
(assert (p4inv len at q k))
(assert (not (<= q (+ len (+ (div len maximum) 2) 1))))
(check-sat)
(pop)

; NEW QUERY 12: hypotheses of the new proof are satisfiable.
(push)
(assert (> len 0)) (assert (> maximum 0))
(assert (= at 0)) (assert (= q 0)) (assert (= k 0))
(assert (p4inv len at q k))
(check-sat)
(pop)
