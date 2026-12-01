## Task
After an overwrite the cache sometimes serves a stale value; the output also contains duplicates.

## Clarifications
Q: On which input does it reproduce?  A: overwrite a key, then read
Q: What does correct behaviour look like?  A: a read right after a write — the new value, no duplicates
Q: Which test will you use?  A: test_cache_ttl + test_no_duplicates

## Iteration 1
Phase gate: on

### F1 — baseline
| Field | Value |
|---|---|
| Kind | research |
| Scope | task |
| Responds to | — |
| Supersedes | — |
| Iteration | 1 |
| Outcome | BASELINE recorded |

FAILING TEST: pytest tests/test_cache_ttl.py -> failed
FAILING TEST: pytest tests/test_no_duplicates.py -> failed
BASELINE: 1652/1654, red: test_cache_ttl, test_no_duplicates; test_b (flaky)

### F2 — route
| Field | Value |
|---|---|
| Kind | route |
| Scope | task |
| Responds to | F1 |
| Supersedes | — |
| Iteration | 1 |
| Outcome | ROUTED: H0 created |

### H0 — The lock is not released after a write
| Field | Value |
|---|---|
| Rank | 1 |
| Status | derived (not edited) |
| Proposed | F2 |
| Origin | description |
| Mechanism | the error branch skips the unlock |
| Prediction | the logs show no unlock on the overwrite path |
| Discriminator | — (the only one so far) |

#### Records
- F2 → PROPOSED
- F3 → REFUTED

### F3 — Probe of H0: the unlock is there
| Field | Value |
|---|---|
| Kind | probe |
| Scope | H0 |
| Responds to | F2 |
| Supersedes | — |
| Iteration | 1 |
| Outcome | REFUTED |

| Test | What it checks | Metric | Before | After | Threshold | Verdict |
|---|---|---|---|---|---|---|
| test_cache_ttl | stale after a write | stale_hits | 7 | 7 | 0 | unchanged |

ФАКТ (RED): pytest tests/test_cache_ttl.py tests/test_no_duplicates.py -> 2 failed
ФАКТ (логи): the unlock is called on all four branches — the H0 mechanism is absent
Bug: stable
Attempt 1 consumed
Secrets scan: clean
ФАКТ (GREEN): pytest -> 1652 passed, 2 failed (the same two)
Revert: src/lock.py
NEW INFORMATION: the lock is not involved; the duplicates and the stale value remain — research needed

### F4 — research
| Field | Value |
|---|---|
| Kind | research |
| Scope | task |
| Responds to | F3 |
| Supersedes | — |
| Iteration | 1 |
| Outcome | RESEARCH: H1, H2 |

Merge: none — the H1 and H2 predictions differ

### H1 — Invalidation happens before the commit
| Field | Value |
|---|---|
| Rank | 2 |
| Status | derived (not edited) |
| Proposed | F4 |
| Origin | logs+search |
| Mechanism | invalidate() runs before the commit, so a reader sees the old value |
| Prediction | moving invalidate after the commit removes stale_hits |
| Discriminator | against H2: it fixes the stale value, not the order in the output |

#### Records
- F4 → PROPOSED
- F5 → REFUTED

### H2 — A second caller invalidates somebody else's key
| Field | Value |
|---|---|
| Rank | 3 |
| Status | derived (not edited) |
| Proposed | F4 |
| Origin | logs+search |
| Mechanism | caller B resets key A during its own write |
| Prediction | isolating the keys removes both the stale value and the duplicates |
| Discriminator | against H1: it fixes both symptoms through isolation, not through the invalidate order |

#### Records
- F4 → PROPOSED
- F6 → CONFIRMED

### F5 — Probe of H1: the stale value went away, the duplicates did not
| Field | Value |
|---|---|
| Kind | probe |
| Scope | H1 |
| Responds to | F4 |
| Supersedes | — |
| Iteration | 1 |
| Outcome | REFUTED |

| Test | What it checks | Metric | Before | After | Threshold | Verdict |
|---|---|---|---|---|---|---|
| test_cache_ttl | stale | stale_hits | 7 | 7 | 0 | unchanged |

ФАКТ (RED): pytest tests/test_cache_ttl.py tests/test_no_duplicates.py -> 2 failed
ФАКТ (логи): invalidate already runs after the commit — the H1 mechanism is absent
Bug: stable
Attempt 2 consumed
Secrets scan: clean
ФАКТ (GREEN): pytest -> 1652 passed, 2 failed
Revert: src/cache.py
Working on: H2

### F6 — Probe of H2: key isolation
| Field | Value |
|---|---|
| Kind | probe |
| Scope | H2 |
| Responds to | F5 |
| Supersedes | — |
| Iteration | 1 |
| Outcome | CONFIRMED: stale_hits 7 → 0, duplicates 4 → 0 |

| Test | What it checks | Metric | Before | After | Threshold | Verdict |
|---|---|---|---|---|---|---|
| test_cache_ttl | stale | stale_hits | 7 | 0 | 0 | fixed |
| test_no_duplicates | duplicates | dup_count | 4 | 0 | 0 | fixed |

ФАКТ (RED): pytest tests/test_cache_ttl.py tests/test_no_duplicates.py -> 2 failed
ФАКТ (логи): caller B no longer touches key A
Bug: stable
Attempt 3 consumed
Secrets scan: clean
ФАКТ (GREEN): pytest -> 1654 passed
Corner cases: none — the two targets cover both symptoms

STATUS: DONE

## Report
Summary: DONE — both symptoms closed, the suite is green.
Root cause: caller B was resetting somebody else's key — see F6 / H2.
What changed: src/cache.py — key isolation on invalidate.
Results table: in F6.
Refuted hypotheses: H0 (F3), H1 (F5).
Remainder: —
What is needed from the operator: —
Lessons: an e2e test with two keys would have caught it earlier.
