# Extractor SLM training (Colab, $0)

1. `make data sft` locally -> `data/sft/v1/{train,val,test}.jsonl` (time-ordered split).
2. Open `train_qlora.py` in Colab (or Kaggle: GPU T4, ~30 free h/week) (it is a `# %%` script; "Open as notebook" via Jupytext or paste
   the cells). T4 runtime. Upload `train.jsonl` + `val.jsonl`.
   **Check `torch.cuda.is_available()` first** - a busy free tier silently hands you a CPU runtime.
   Training: ~17 min on a T4 (v1: packing on, 548 steps, 2 epochs; v2/v3: `PACKING = False`).
3. Download `extractor-gguf_gguf/*.Q4_K_M.gguf` (~940 MB) -> `models/extractor.gguf`.
4. `docker compose --profile slm up -d llama` -> llama.cpp on `localhost:8081`.
5. Evaluate through the serving path and log to MLflow:
   ```bash
   resolver-train eval-extractor --data data/raw/drift --backend rules --limit 300 --mlflow
   resolver-train eval-extractor --data data/raw/drift --backend llm   --limit 300 --mlflow
   ```
   Evaluate on `data/raw/drift` only: `data/raw/baseline` contains the training notices (leakage).
   Its `baseline` slice is clean held-out data from the training distribution.
6. Compare against the rule baseline (`--backend rules`) in the MLflow `extractor-eval`
   experiment. The SLM ships only if it beats rules on baseline `reason_macro_f1` with
   `parse_fail_rate` < 1% and p95 latency inside budget (ADR-002).

Expected story: SLM >> rules on the long-tail baseline phrasing; **both** fail on the drift set
(strike vocabulary, CH7, terse carrier codes) - that failure is what M6 detects and M7 fixes by
retraining on human-corrected drift notices.

## v2 after drift (M7)
`make sft-v2` writes `data/sft/v2/` = v1 + 225 reviewed suspect notices (incl. 49 strike, 53
terse-code, 11 CH7 in the 300-notice review) + 150 `UNKNOWN` abstention examples (coordinator
review simulated with simulator ground truth). Held-out results: drift 77% → 93%, abstention
0% → 100% - but ROLLOVER recall fell to 89% on baseline traffic, so the gate rejected v2.
v3 (below) passed: drift 95%, junk abstention 95%, baseline 99.8%, ROLLOVER 99%
(ADR-006 addendum).

## v3 and the extractor gate
```bash
make sft-v3 baseline-fresh      # data/sft/v3 (v2 + 30 long-tail examples/class), gate suite
```
Train `data/sft/v3/{train,val}.jsonl` with `train_qlora.py` (Drive folder `.../v3`). Lessons from
the v2 run, now in the script: install Unsloth before importing torch; mount Drive before
writing under `/content/drive`; checkpoints on Drive every 100 steps with auto-resume; convert
the GGUF on local disk (the export needs ~8 GB scratch), copy only the quant to Drive.

Score each model while llama.cpp serves it, then gate:
```bash
resolver-retrain extractor-eval --name v1      # serving models/extractor-v1.gguf
resolver-retrain extractor-eval --name v3      # serving the v3 GGUF
resolver-retrain extractor-gate --champion v1 --challenger v3 --mlflow
```
