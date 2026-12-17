# ADR-002: SLM extractor + calibrated tabular breach model (not one SLM for everything)

**Status:** accepted · **Date:** 2026-12-16

## Context
The first design had one fine-tuned SLM extract fields, predict SLA-breach probability and learn
from approved rerouting decisions. Those are three different problems with different labels.

## Decision
- **Extractor (SLM):** unstructured notice → strict JSON (`reason_code, port, est_delay_hours,
  hold_code`). Qwen2.5-1.5B-Instruct, QLoRA on Colab, Q4_K_M GGUF on CPU via llama.cpp,
  grammar-constrained decoding, pydantic validation, rule fallback. Labels: human-corrected
  extractions (`/v1/feedback`).
- **Breach model (LightGBM + isotonic calibration):** shipment features + extracted fields →
  P(breach). Labels: actual arrival vs SLA, which mature days after the prediction.
- **Rule extractor** stays as fallback and as the baseline the SLM must beat.

Ship gate for an extractor version, measured through the serving path (llama.cpp) on held-out data:
- beats rules on the baseline slice (`reason_acc`, `reason_macro_f1`)
- `parse_fail_rate` < 1%
- **p95 ≤ 5 s on the async queue path.** Notices arrive via Service Bus and nobody waits on a single
  one; the synchronous `/v1/triage` path keeps the rule extractor as default.
- does not regress any drift slice it was previously retrained on (M7)

## Update 2026-12-17 (M2.1 results)
First SLM (Qwen2.5-1.5B, Q4_K_M) passed the gate: 100% vs 86.6% baseline reason accuracy, 0% parse
failures, p95 ≈ 3 s on 4 threads. Two consequences:
1. **The SLM never abstains.** It answered 0% `UNKNOWN` on unseen strike notices (rules: 100%) and
   the all-token confidence stayed at 0.99. UNKNOWN rate is therefore not a usable drift signal
   once the SLM is primary. **Decision:** run the rule extractor in shadow and log disagreement
   (9% on baseline vs 68-100% on drift slices); compute confidence over the `reason_code` tokens only.
2. Training data needs explicit abstention examples so the model can say `UNKNOWN` (M7 backlog).

## Consequences
+ Calibrated probabilities make thresholds, penalty math and drift checks meaningful.
+ Each model has its own natural label source, so retraining has real signal.
+ Breach model trains on *extractor output*, not ground truth → no train/serve skew.
− Two models to version and monitor; extractor errors propagate into breach features
  (monitored via `extraction_confidence` and UNKNOWN rate).
