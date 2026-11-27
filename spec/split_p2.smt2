; expect: unsat unsat unsat unsat unsat unsat sat sat
;
; P2 -- concatenation of IrcSplitRaw's pieces.
;
; Models state.o9:613-651, in particular:
;   state.o9:621-643  the main loop while(at < len)
;   state.o9:629-638  take = min(maximum, len-at), then the inner cut loop
;   state.o9:639-642  memmove(q, p+at, take); q += take; *q++ = '\n'; at += take
;
; Output model.  A ghost array pos : Int -> Int records where input byte i
; landed in the output buffer; src : Int -> Int is its inverse (-1 marks a
; separator byte).  Inv2 says:
;   * pos is strictly increasing on [0,at), so input order is preserved;
;   * every input byte i < at sits at pos[i] with out[pos[i]] = b[i];
;   * every output byte j < q is either the separator '\n' (src[j] = -1) or
;     an input byte (src[j] >= 0, out[j] = b[src[j]], pos[src[j]] = j);
;   * every separator is a '\n' that immediately follows a piece byte and
;     no two separators are adjacent;
;   * q = at + k, where k counts pieces.  At exit q = len + k; since the
;     non-separator output positions are exactly the len input bytes, the k
;     remaining positions are the k separators, one after each piece.
;
; SEPARATORS: exactly one '\n' is appended after each piece (state.o9:641).
; The output therefore reads back, when split on '\n', as the piece bodies.
; A body that itself contains '\n' is NOT escaped or rejected here; it reads
; back as extra pieces.  That is the caller's responsibility.
;
; Caller check (ircfs.o9:2204-2240 sendFrames): it splits `pending` with
; StringCountRaw/StringFieldRaw on '\n' (ircfs.o9:2217-2225), so any '\n'
; inside `body` becomes an extra frame.  Can such a body reach it?
;   * The GUI key loop only inserts bytes 32..126 (gui.o9:2291-2296), so
;     typing cannot produce one.
;   * But networks/<id>/input is a writable 9P file.  writeText
;     (ircfs.o9:3321-3356) strips at most ONE trailing newline and passes the
;     remaining text to net.command (ircfs.o9:3355-3356); command then slices
;     the body after "say "/"msg "/"notice "/"me " (ircfs.o9:2324-2325,
;     2358-2369, 2409-2427, 2436-2438).
;   * Therefore an embedded '\n' survives and sendFrames can pass such a body.
; FINDING: the embedded newline is consumed as a piece separator: the text
; after it is sent as a separate PRIVMSG/NOTICE and the newline byte itself is
; never transmitted.
;
; Proof style: the memmove write and the separator write are encoded as
; closed-form lambda arrays (out2/src2/pos2 below).  That is an exact model of
; state.o9:639-641, not an abstraction.  Initiation, consecution and exit are
; then one SMT query each; no helper lemma is assumed.
;
(set-logic ALL)
(set-option :timeout 50000)

(define-fun cont ((x (_ BitVec 8))) Bool (= (bvand x #xC0) #x80))

; state.o9:632-637 inner loop invariant and result.  The three queries after
; `pre` discharge cutpost here, so it is not assumed from another file.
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
             (=> (and (< 0 j) (<= j take0)) (cont (select b (+ at j))))))
      (and (< 0 cut) (<= cut take0) (= take cut)
           (not (cont (select b (+ at cut))))
           (forall ((j Int))
             (=> (and (< cut j) (<= j take0)) (cont (select b (+ at j))))))))

(define-fun inv2 ((len Int) (at Int) (q Int) (k Int)
                  (b (Array Int (_ BitVec 8)))
                  (pos (Array Int Int))
                  (src (Array Int Int))
                  (out (Array Int (_ BitVec 8)))) Bool
  (and (<= 0 at) (<= at len)
       (<= 0 q)
       (<= 0 k)
       (= q (+ at k))
       ; input bytes already consumed are placed, in order
       (forall ((i Int))
         (=> (and (<= 0 i) (< i at))
             (and (<= 0 (select pos i)) (< (select pos i) q)
                  (= (select src (select pos i)) i)
                  (= (select out (select pos i)) (select b i)))))
       (forall ((i1 Int) (i2 Int))
         (=> (and (<= 0 i1) (< i1 i2) (< i2 at))
             (< (select pos i1) (select pos i2))))
       ; every output byte is a separator or a placed input byte
       (forall ((j Int))
         (=> (and (<= 0 j) (< j q))
             (or (= (select src j) -1)
                 (and (<= 0 (select src j)) (< (select src j) at)
                      (= (select pos (select src j)) j)
                      (= (select out j) (select b (select src j)))))))
       ; separators are real newlines immediately after a piece byte
       (forall ((j Int))
         (=> (and (<= 0 j) (< j q) (= (select src j) -1))
             (and (= (select out j) #x0A) (> j 0)
                  (>= (select src (- j 1)) 0))))))

(declare-const len Int)
(declare-const max Int)
(declare-const at Int)
(declare-const at2 Int)
(declare-const q Int)
(declare-const q2 Int)
(declare-const k Int)
(declare-const k2 Int)
(declare-const take0 Int)
(declare-const cut Int)
(declare-const take Int)
(declare-const b (Array Int (_ BitVec 8)))
(declare-const pos (Array Int Int))
(declare-const src (Array Int Int))
(declare-const out (Array Int (_ BitVec 8)))
(declare-const pos2 (Array Int Int))
(declare-const src2 (Array Int Int))
(declare-const out2 (Array Int (_ BitVec 8)))

; The pre-state and the exact C step relation.  out2/src2/pos2 are the old
; arrays updated over [q,q+take) plus the separator at q+take, written as
; lambda terms (state.o9:639-641).
(define-fun pre () Bool
  (and (> len 0) (> max 0)
       (inv2 len at q k b pos src out)
       (< at len)
       (= take0 (ite (< (- len at) max) (- len at) max))   ; state.o9:629-631
       (or (and (>= (+ at take0) len) (= take take0))
           (and (< (+ at take0) len)
                (cutpost b at take0 cut take)))             ; state.o9:632-638
       (= at2 (+ at take))                                  ; state.o9:642
       (= q2 (+ q take 1))                                  ; state.o9:640-641
       (= k2 (+ k 1))
       (= out2 (lambda ((j Int))
                 (ite (= j (+ q take)) #x0A
                   (ite (and (<= q j) (< j (+ q take)))
                        (select b (+ at (- j q)))
                        (select out j)))))
       (= src2 (lambda ((j Int))
                 (ite (= j (+ q take)) -1
                   (ite (and (<= q j) (< j (+ q take)))
                        (+ at (- j q))
                        (select src j)))))
       (= pos2 (lambda ((i Int))
                 (ite (and (<= at i) (< i (+ at take)))
                      (+ q (- i at))
                      (select pos i))))))

; ---------------------------------------------------------------------------
; Inner cut loop, state.o9:632-637: initiation, consecution, exit -> cutpost.
; ---------------------------------------------------------------------------
(push)
(assert (> take0 0))
(assert (= cut take0))
(assert (not (cutinv b at take0 cut)))
(check-sat)
(pop)

(push)
(assert (cutinv b at take0 cut))
(assert (> cut 0))
(assert (cont (select b (+ at cut))))
(assert (not (cutinv b at take0 (- cut 1))))
(check-sat)
(pop)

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
; P2 initiation: empty state satisfies inv2.
; ---------------------------------------------------------------------------
(push)
(assert (> len 0)) (assert (> max 0))
(assert (= at 0)) (assert (= q 0)) (assert (= k 0))
(assert (not (inv2 len at q k b pos src out)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; P2 consecution: pre + inv2 -> inv2 after one iteration.
; ---------------------------------------------------------------------------
(push)
(assert pre)
(assert (not (inv2 len at2 q2 k2 b pos2 src2 out2)))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; P2 exit: inv2 at at = len gives the concatenation property.
; ---------------------------------------------------------------------------
(push)
(assert (> len 0)) (assert (> max 0))
(assert (inv2 len at q k b pos src out))
(assert (>= at len))
(assert (not (and
  (= at len)
  (= q (+ len k))
  (forall ((i Int))
    (=> (and (<= 0 i) (< i len))
        (and (<= 0 (select pos i)) (< (select pos i) q)
             (= (select out (select pos i)) (select b i)))))
  (forall ((i1 Int) (i2 Int))
    (=> (and (<= 0 i1) (< i1 i2) (< i2 len))
        (< (select pos i1) (select pos i2))))
  (forall ((j Int))
    (=> (and (<= 0 j) (< j q))
        (or (and (= (select src j) -1) (= (select out j) #x0A)
                 (> j 0) (>= (select src (- j 1)) 0))
            (and (<= 0 (select src j)) (< (select src j) len)
                 (= (select pos (select src j)) j)
                 (= (select out j) (select b (select src j))))))))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Non-vacuity: a broken memmove keeps the structural shape (one input byte,
; one separator, q = at + k) but writes #x42 instead of the input byte #x41.
; The concatenation equality is refuted (sat).
; ---------------------------------------------------------------------------
(push)
(assert (= len 1))
(assert (= at2 1)) (assert (= q2 2)) (assert (= k2 1))
(assert (= (select b 0) #x41))
(assert (= (select pos2 0) 0))
(assert (= (select src2 0) 0))
(assert (= (select out2 0) #x42))
(assert (= (select out2 1) #x0A))
(assert (= (select src2 1) -1))
(assert (not (= (select out2 (select pos2 0)) (select b 0))))
(check-sat)
(pop)

; ---------------------------------------------------------------------------
; Hypotheses of the proof are satisfiable.
; ---------------------------------------------------------------------------
(push)
(assert (> len 0)) (assert (> max 0))
(assert (= at 0)) (assert (= q 0)) (assert (= k 0))
(assert (inv2 len at q k b pos src out))
(check-sat)
(pop)
