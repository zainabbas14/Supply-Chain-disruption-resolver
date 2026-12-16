SHELL := /bin/bash
PY ?= python
export MLFLOW_TRACKING_URI ?= sqlite:///mlflow.db
export MLFLOW_DISABLE_TELEMETRY := true
export DO_NOT_TRACK := true
DRIFT := port_strike:NLRTM,new_customs_code,carrier_format_change

.PHONY: help install lint test data sft train eval-extractor serve up up-bus up-slm down smoke clean

help:  ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install:  ## dev install (editable, all extras)
	$(PY) -m pip install -e ".[dev]"

lint:  ## ruff
	ruff check src tests training

test:  ## unit + integration tests (no network, no docker)
	$(PY) -m pytest

data:  ## simulate 60 baseline days + 20 drift days (strike + CH7 + carrier format change)
	resolver-sim generate --days 60 --seed 7 --out data/raw/baseline
	resolver-sim generate --days 20 --start-day 60 --seed 11 --scenario $(DRIFT) \
		--drift-start 63 --out data/raw/drift

sft:  ## build extractor SFT jsonl (time-ordered split) for Colab
	$(PY) -m resolver.data.sft --data data/raw/baseline --out data/sft/v1

train:  ## train breach model, eval on drift, log + register in MLflow as @champion
	resolver-train breach --data data/raw/baseline --eval-data data/raw/drift \
		--out artifacts/breach_model --mlflow --register --alias champion

eval-extractor:  ## rule-baseline extractor metrics on baseline + drift (logged to MLflow)
	resolver-train eval-extractor --data data/raw/baseline --mlflow
	resolver-train eval-extractor --data data/raw/drift --mlflow

serve:  ## run API locally on :8000 (filesystem blob, in-memory queue)
	uvicorn resolver.serving.app:app --reload --port 8000

up:  ## compose: azurite + api
	docker compose up -d --build

up-bus:  ## compose: + Service Bus emulator + worker
	docker compose --profile bus up -d --build

up-slm:  ## compose: + llama.cpp serving models/extractor.gguf
	docker compose --profile slm up -d

down:  ## stop everything
	docker compose --profile bus --profile slm --profile mlops down

smoke:  ## end-to-end: data -> train -> replay 200 drift notices through the API
	$(MAKE) data train
	mkdir -p .local; ( uvicorn resolver.serving.app:app --port 8000 & echo $$! > .local/api.pid ); sleep 4
	resolver-sim replay --data data/raw/drift --limit 200; kill $$(cat .local/api.pid)

clean:  ## remove generated data/artifacts/tracking
	rm -rf data/raw data/sft artifacts/breach_model mlflow.db mlruns .local
