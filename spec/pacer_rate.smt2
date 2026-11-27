; expect: unsat unsat unsat sat sat
;
; IrcRateValueRaw -- state.o9:1019-1032.
;
; The C body is:
;   out = fallback;
;   if(nonempty string){
;       n = strtoll(...);
;       if(*end == 0 && n > 0 && n <= maximum)
;           out = n;
;   }
; So the result is either fallback or a parsed n with 0 < n <= maximum.
; ok abstracts a complete nonempty strtoll parse (*end == 0).
; The constructor calls (ircfs.o9:519-520) use fallback=2, maximum=20 for
; rateLines and fallback=5, maximum=50 for rateBurst.
;
(set-logic ALL)
(set-option :timeout 30000)

(define-fun parsedRate ((fallback Int) (maximum Int) (ok Bool) (n Int)) Int
  (ite (and ok (> n 0) (<= n maximum)) n fallback))

(declare-const fallback Int)
(declare-const maximum Int)
(declare-const ok Bool)
(declare-const n Int)

; 1. General range lemma: a fallback in [1,maximum] keeps the result in range.
(push)
(assert (<= 1 fallback))
(assert (<= fallback maximum))
(assert (not (and (<= 1 (parsedRate fallback maximum ok n))
                  (<= (parsedRate fallback maximum ok n) maximum))))
(check-sat)
(pop)

; 2. rateLines: fallback 2, maximum 20.
(push)
(assert (not (and (<= 1 (parsedRate 2 20 ok n))
                  (<= (parsedRate 2 20 ok n) 20))))
(check-sat)
(pop)

; 3. rateBurst: fallback 5, maximum 50.
(push)
(assert (not (and (<= 1 (parsedRate 5 50 ok n))
                  (<= (parsedRate 5 50 ok n) 50))))
(check-sat)
(pop)

; 4. Non-vacuity: the unguarded mutant (no n>0 and n<=maximum check) can
; return 0 or fallback 0, outside 1..maximum.
(define-fun badRate ((fallback Int) (ok Bool) (n Int)) Int
  (ite ok n fallback))
(push)
(assert (= fallback 0))
(assert (= ok true))
(assert (= n 0))
(assert (not (and (<= 1 (badRate fallback ok n))
                  (<= (badRate fallback ok n) 20))))
(check-sat)
(pop)

; 5. Hypotheses of the range lemma are satisfiable.
(push)
(assert (= fallback 2))
(assert (= maximum 20))
(assert (= ok false))
(assert (= (parsedRate fallback maximum ok n) 2))
(check-sat)
(pop)
