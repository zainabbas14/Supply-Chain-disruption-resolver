# ADR-005: Drift monitoring and the retrain trigger

**Status:** accepted · **Date:** 2026-12-19

## Context
The production signal that matters - did the shipment breach its SLA? - arrives when the shipment
arrives, days to months after the decision. M2.1 showed the SLM extractor never answers
`UNKNOWN`, so "the model can't read this" has to be measured indirectly. M6 replayed 4,548
notices (5 reference days + a port strike, a new customs code and a carrier format change)
through the real `TriageService` and evaluated one window per day.

## Findings that shaped the design
1. **Labels are late *and* biased.** One week after the strike began, 6 of 317 strike shipments
   had a known outcome; the real 19-point under-prediction (observed 0.65 vs predicted 0.46) was
   only measurable ~3 months later. The first labels to mature come from the shortest voyages,
   which breach anyway and which the model gets right.
2. **Aggregate calibration hides slice failures.** The overall gap stayed within ±0.06 for the
   whole simulation. Calibration must be checked per slice (extracted reason code).
3. **Raw-text drift tests flag ID churn.** MMD on unmodified notice text reported p=0.005 on days
   with zero drifted notices, because shipment IDs change prefix. Digits are masked first.
4. **Replay must be steady-state.** Replaying only recently departed shipments creates an
   artificial ramp-up that PSI and MMD correctly flag. The simulation replays every notice
   received in the reference period.
5. **"Enough new labels" must mean labels from the drifted traffic.** A week in, there were 817
   matured labels but almost none from strike shipments; retraining on them teaches nothing new.

## Decision
Signals, each with ok / warn / alert / insufficient_data:

| Signal | Needs labels | Alert when |
|---|---|---|
| extractor drift: SLM vs shadow-rules disagreement (UNKNOWN rate if rules are primary) | no | +0.15 vs reference |
| low-confidence rate (reason-token confidence < 0.9) | no | +0.15 vs reference |
| text MMD (char n-grams, digits masked, permutation test) | no | p < 0.01 |
| prediction PSI | no | > 0.25 |
| calibration, worst slice by reason code, matured labels only | yes | gap or ECE ≥ 0.10 |

Decision per window:
- `insufficient_data` - too few decisions (never silently `ok`)
- `ok` - nothing moved
- `investigate` - a label-free signal moved
- `collect_labels` - drift confirmed (≥2 label-free alerts, or a calibration alert) but fewer
  than `min_labels` labels from *suspect* decisions (UNKNOWN / shadow disagreement / low
  confidence) plus coordinator corrections since the last training run
- `retrain` - drift confirmed **and** enough suspect-traffic labels. This is M7's trigger.

## Result (simulation, reproducible: `make data train monitor-sim`)
Drift onset 3 Nov (drifted notices: 2% of traffic that day, 7% on 5 Nov, 16% on 6 Nov).
Pre-drift days: `ok`. `investigate` from **5 Nov** (+2 days), `collect_labels` **10 Nov**,
`retrain` **13 Nov** (219 suspect-traffic labels). Label-based calibration alone would not have
fired within the simulated window.

## Consequences
+ Drift is caught on label-free signals within days; labels gate retraining, not detection.
+ Every decision is explainable from one report (signal values, reference, reasons).
− Thresholds were set on simulated data; they need re-tuning on real traffic.
− Hashed n-gram MMD is cheap but shallow; sentence embeddings are a drop-in upgrade.
− With rules as primary extractor, UNKNOWN rate and low-confidence rate are nearly the same
  signal; they diverge once the SLM is primary (disagreement vs confidence).
