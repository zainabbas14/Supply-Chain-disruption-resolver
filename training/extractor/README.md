# Extractor SLM training (Colab, $0)

1. `make data sft` locally -> `data/sft/v1/{train,val,test}.jsonl` (time-ordered split).
2. Open `train_qlora.py` in Colab (or Kaggle: GPU T4, ~30 free h/week) (it is a `# %%` script; "Open as notebook" via Jupytext or paste
   the cells). T4 runtime. Upload `train.jsonl` + `val.jsonl`.
   **Check `torch.cuda.is_available()` first** - a busy free tier silently hands you a CPU runtime.
   Training: ~17 min on a T4 (packing on, 548 steps, 2 epochs).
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
`make sft-v2` writes `data/sft/v2/` = v1 + 225 reviewed suspect notices (incl. 49 strike, 53 terse-code, 11 CH7 in the 300-notice review) + 150 `UNKNOWN`
abstention examples (coordinator review simulated with simulator ground truth). Train it with the
same Colab script (upload `data/sft/v2/train.jsonl` + `val.jsonl`), serve the new GGUF, then
compare v1 vs v2 on drift neither has trained on:
```bash
resolver-train eval-extractor --data data/sft/v2/heldout --backend llm --mlflow
```
Rules score 40% reason accuracy on that held-out set. Expect v2 to read strike and terse-code
notices it previously guessed at, and to answer `UNKNOWN` on unreadable text instead of guessing.
