# Extractor SLM training (Colab, $0)

1. `make data sft` locally -> `data/sft/v1/{train,val,test}.jsonl` (time-ordered split).
2. Open `train_qlora.py` in Colab (it is a `# %%` script; "Open as notebook" via Jupytext or paste
   the cells). T4 runtime. Upload `train.jsonl` + `val.jsonl`.
3. Download `extractor-gguf/*.gguf` -> `models/extractor.gguf` (rename the Q4_K_M file).
4. `docker compose --profile slm up -d llama` -> llama.cpp on `localhost:8081`.
5. Evaluate through the serving path and log to MLflow:
   ```bash
   resolver-train eval-extractor --data data/raw/baseline --backend llm --limit 1000 --mlflow
   resolver-train eval-extractor --data data/raw/drift    --backend llm --limit 1000 --mlflow
   ```
6. Compare against the rule baseline (`--backend rules`) in the MLflow `extractor-eval`
   experiment. The SLM ships only if it beats rules on baseline `reason_macro_f1` with
   `parse_fail_rate` < 1% and p95 latency inside budget (ADR-002).

Expected story: SLM >> rules on the long-tail baseline phrasing; **both** fail on the drift set
(strike vocabulary, CH7, terse carrier codes) - that failure is what M6 detects and M7 fixes by
retraining on human-corrected drift notices.
