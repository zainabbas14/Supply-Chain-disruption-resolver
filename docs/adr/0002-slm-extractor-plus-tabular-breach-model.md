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

Ship gate for an extractor version: beats rules on baseline `reason_macro_f1`,
`parse_fail_rate` < 1%, p95 latency within budget on 2 vCPU.

## Consequences
+ Calibrated probabilities make thresholds, penalty math and drift checks meaningful.
+ Each model has its own natural label source, so retraining has real signal.
+ Breach model trains on *extractor output*, not ground truth → no train/serve skew.
− Two models to version and monitor; extractor errors propagate into breach features
  (monitored via `extraction_confidence` and UNKNOWN rate).
