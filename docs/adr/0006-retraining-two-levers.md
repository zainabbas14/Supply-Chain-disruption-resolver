# ADR-006: Retraining after drift - a slow lever and a fast lever

**Status:** accepted · **Date:** 2026-12-19

## Context
M6 raises `retrain` on 13 Nov, ten days after a port strike, a new customs code and a carrier
format change begin. M7 has to decide what to retrain, on what data, and when a new model is
allowed to serve. All results below come from the M6 simulation logs (4,548 decisions).

## What the experiments showed
1. **Retraining the breach model right away doesn't help.** From 13 Nov to 4 Dec every
   challenger's Brier difference vs the champion had a 95% CI containing 0. Outcomes for the
   drifted shipments (long voyages) arrive last; the labels available early are the easy ones.
2. **Not even with perfect extraction.** Replaying the same traffic with ground-truth extraction
   (a stand-in for a fully retrained extractor) gave the same picture: no significant gain until
   ~6 weeks after onset. Label latency, not feature quality, is the binding constraint for the
   breach model.
3. **A plain "lower Brier wins" gate flip-flops.** It alternated reject/promote on differences of
   ~0.002 over a few hundred rows - noise. Promotions now need a paired bootstrap 95% CI below 0.
4. **Holdouts must be split by when the outcome became known**, not when the notice arrived.
   Splitting by arrival left the holdout empty because drifted shipments are the last to resolve.
5. **A global time split silently discards production data.** Production rows are the newest,
   so `temporal_split` put all of them in early-stopping/calibration/test and none in training;
   up-weighting them changed nothing. Each source is now split over its own time range.
6. **Production rows need up-weighting** (default 4x): ~3k drifted rows otherwise barely move a
   model fit on ~8k original rows. Tuned on simulated data - re-tune on real traffic.

## Decision
**Slow lever - breach model** (`resolver-retrain run`)
- data: original training set (minus the champion's test split) + production rows with the
  features *as served* (read from the inference log) and outcomes known by `as_of`
- gate (all must pass): enough recent rows; Brier improvement significant (paired bootstrap);
  recent ECE ≤ max(0.05, champion); worst reason-code slice not worse by > 0.02; baseline AUC
  drop ≤ 0.01 and ECE ≤ 0.05
- shadow on the latest traffic: tier agreement + agent-path rate; if the challenger raises the
  agent rate by > 10 points it is registered but needs human approval (coordinator workload is a
  business decision)
- MLflow aliases: `@champion`, `@challenger`, `@previous_champion`; `resolver-retrain rollback`
  swaps champion and previous champion

**Fast lever - extractor** (`resolver-retrain sft-v2`)
- coordinators review a budget of *suspect* notices (UNKNOWN / shadow disagreement / low
  confidence); here simulated with simulator ground truth
- SFT v2 = v1 + reviewed notices + abstention examples labelled `UNKNOWN`, so the SLM learns to
  abstain (M2.1: it never did, which blinded the UNKNOWN-rate signal)
- a correctly read `LABOR_STRIKE` triggers the deterministic strike playbook (planning delay x2)
  immediately - no breach-model retraining needed for the mitigation to change

## Result (simulation, `make monitor-sim retrain-sim`)
| As of | Outcome | Why |
|---|---|---|
| 13 Nov - 4 Dec (weekly) | held champion | Brier CI includes 0; 2,522 → 759 outcomes still pending |
| 15 Dec | **promoted** | Brier −0.023, 95% CI [−0.036, −0.011]; UNKNOWN-slice gap +0.155 → +0.104 |

## Addendum (2026-12-22): SLM v2 measured, extractor gate added
v2 (Colab T4, 4,471 rows) on the 125 held-out notices neither model trained on:

| Slice | n | rules | v1 | v2 |
|---|---|---|---|---|
| drift (strike, terse codes, CH7, hard baseline) | 75 | 0% | 77% | **93%** |
| unreadable / out-of-scope → `UNKNOWN` | 50 | 100% | 0% | **100%** |
| hand-written junk unlike any training template → `UNKNOWN` | 10 | - | - | 90% |

But on ordinary baseline traffic v2 made 4 errors in 216 where v1 made none, and 7 of its 9
errors across both sets were one confusion: ROLLOVER read as PORT_CONGESTION, on two long-tail
phrasings that appear 48 times in v2's training data. 93% hid a class losing recall - the same
failure aggregate calibration had in M6. Caveat: v1 was trained with Unsloth's sequence packing,
v2 without, so v1 → v2 changes the training recipe as well as the data.

**Decision: an extractor promotion gate, written before judging the next model**
(`retrain/extractor_gate.py`, `resolver-retrain extractor-eval | extractor-gate`). All must pass:
1. held-out drift reason accuracy ≥ champion + 10 pp
2. ≥ 80% `UNKNOWN` on 20 hand-written junk messages (not from the abstention templates)
3. accuracy on a **fresh** baseline suite (simulator seed 23, never trained on or inspected,
   ≤ 80 notices per class) ≥ champion − 1 pp
4. no class loses more than 5 pp recall on that suite
5. parse failures ≤ 1% on every suite

v3 = v2's data + 30 fresh examples per class spread over *every* long-tail template
(`make sft-v3`), trained with v2's recipe so the only v2 → v3 difference is the data. The fix is
generic, not tuned to the errors seen.

**Gate result** (fresh baseline = 640 notices, 80/class, seed 23; thresholds fixed before v3 was
trained):

| | v1 (champion) | v2 | v3 |
|---|---|---|---|
| held-out drift accuracy (n=75) | 77.3% | 93.3% ✓ | **94.7%** ✓ |
| `UNKNOWN` on held-out unreadable (n=50) | 0% | 100% | 100% |
| `UNKNOWN` on 20 hand-written junk | 5% | 85% ✓ | **95%** ✓ |
| fresh baseline accuracy | 99.8% | 98.1% ✗ | **99.8%** ✓ |
| worst class recall (ROLLOVER) | 100% | 88.8% ✗ | **98.8%** ✓ |
| parse failures | 0% | 0% | 0% ✓ |
| **decision** | - | **reject** | **promote** |

v1 → v3 is the promotion; v2 stays in MLflow (`extractor-gate` experiment) as the rejected run.
The v2 → v3 drift difference (one notice in 75) is noise; the class-balanced data is what fixed
ROLLOVER while keeping the drift and abstention gains.

## Consequences
+ No model is promoted on noise, and every hold or promotion is explained in its report.
+ The fast lever acts within days; the slow lever waits for evidence instead of guessing.
− The breach model stays miscalibrated on the drifted slice for weeks; mitigations in that window
  come from the extractor + deterministic playbooks, not from the model.
− Review budget and production weight are hyperparameters set on simulated data.
