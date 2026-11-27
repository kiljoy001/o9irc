; expect: sat sat unsat unsat sat sat sat
;
; P4 -- the buffer bound for IrcSplitRaw.
;
; Models state.o9:613-651:
;   state.o9:622      size = len + (len / maximum + 2);
;   state.o9:623      buf = malloc(size + 1);
;   state.o9:639-642  q advances by take + 1 for every piece;
;   state.o9:645      out = o9_string_new((char*)buf, q - buf);
; so written = q - buf = len + (number of pieces).  The allocation is size+1
; = len + floor(len/maximum) + 3 bytes.
;
; FINDING: the claimed bound written <= size+1 is FALSE.  Z3 finds
;   len = 25, maximum = 4
; with 10 pieces, so written = 25 + 10 = 35 > size+1 = 25 + 6 + 3 = 34.
; One model (query 1) has bytes
;   80 41 80 80 80 80 80 80 80 80 41 80
;   80 80 80 41 80 80 80 80 41 80 80 80 80
; and piece lengths 1,4,4,1,4,1,4,1,4,1.  Query 2 fixes exactly this witness
; and checks written = 35.
;
; Why: when at+maximum < len, the cut loop scans back only while the byte at
; at+cut is a continuation byte.  If it reaches cut=0, the fallback keeps
; take = maximum.  A pattern with a short take=1 followed by a take=maximum
; therefore costs 2 pieces per maximum+1 bytes, which is denser than
; 1 piece per maximum bytes.  For a run of maximum-1 continuation bytes:
;     N N C^(maximum-1)  repeated
; gives takes 1, maximum, 1, maximum, ...
;
; BOUNDED SEARCH for maximum >= 427 (the smallest sendFrames room: 510 -
; len("PRIVMSG ") - 64 - len(" :") - 9 = 427).  We bounded the pattern family
; to N N C^(maximum-1) repeated R times, R in [1,8], maximum fixed at 427.
; The period lemma (query 3) proves that for every maximum >= 2, one full
; period contributes takes 1 and maximum.  Query 4 is the last-period lemma:
; at at+1 the remaining length is exactly maximum, so the guard at
; state.o9:632 is false and the final take is maximum without a cut.  Both
; lemmas are unbounded in maximum.  The arithmetic query (query 5) finds
; R = 4: len = 4*428 = 1712, pieces = 8, size+1 = 1712 + 4 + 3 = 1719,
; written = 1712 + 8 = 1720.  So a counterexample exists for maximum >= 427
; too (only R was bounded).
; The same phenomenon occurs with valid UTF-8: repeatedly writing the 4-byte
; character F0 9F 98 80 and maximum=427 gives take=424 per piece, and a
; bounded simulation over repetitions up to 199999 finds an overflow at
; len=121692 (pieces=288, written=121980 > 121979).  That search is not in
; this file; the N N C^(maximum-1) witness above is the machine-checked one.
;
; Non-vacuity: query 6 is a deliberately broken accounting (two separators
; per piece); it violates the bound even more strongly, so the bound depends
; on exactly one '\n' per piece.
;
(set-logic ALL)
(set-option :timeout 50000)

(define-fun cont ((x (_ BitVec 8))) Bool (= (bvand x #xC0) #x80))
(declare-const b (Array Int (_ BitVec 8)))

; Exact cut loop for len=25, maximum=4, written as a finite expression.
; The cut loop only runs when at+take0 < len (state.o9:632).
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
; Query 1: z3 finds a counterexample.  Bytes are restricted to N=0x41 and
; C=0x80 so the model is readable.
; ---------------------------------------------------------------------------
(push)
(assert trace25)
(assert (> q25 34))                       ; size+1 = 34
(assert (forall ((i Int))
          (=> (and (<= 0 i) (< i 25))
              (or (= (select b i) #x41) (= (select b i) #x80)))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Query 2: the concrete model from query 1, checked exactly.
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
; Query 3: period lemma for every maximum >= 2.  If one period is
; N N C^(maximum-1), then at the period start the take is 1, and at the next
; position the take is maximum.
; ---------------------------------------------------------------------------
; Exact inner-loop result.  Its initiation/consecution/exit are discharged in
; split_p1.smt2 and split_p3.smt2 (same definition).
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
; Query 4: last-period lemma.  At the last period start the first take is 1;
; after it the remaining length is exactly maximum, so state.o9:632's guard
; at+take < len is false and the final take is maximum with no cut.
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
; Query 5: maximum = 427 (the smallest sendFrames room), R in [1,8] periods.
; The period lemmas give 2R pieces and length R*(maximum+1).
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
; Query 6 (non-vacuity): a deliberately broken accounting with two separators
; per piece.  The same len=25, 10-piece witness writes 25+20=45 > 34.
; ---------------------------------------------------------------------------
(push)
(assert (= len 25))
(assert (= pieces 10))
(assert (= size (+ len (+ (div len 4) 2))))
(assert (> (+ len (* 2 pieces)) (+ size 1)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Query 7: hypotheses of the period lemma are satisfiable for maximum=427
; with the N N C^(maximum-1) pattern at at=0, len=1712.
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
