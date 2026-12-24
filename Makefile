SHELL := /bin/bash
PY ?= python
export MLFLOW_TRACKING_URI ?= sqlite:///mlflow.db
export MLFLOW_DISABLE_TELEMETRY := true
export DO_NOT_TRACK := true
DRIFT := port_strike:NLRTM,new_customs_code,carrier_format_change

.PHONY: help install lint test data sft train eval-extractor serve up up-bus up-slm down smoke clean monitor-sim retrain-sim sft-v2 sft-v3 baseline-fresh \
	gateway-sim up-gateway gateway-demo gateway-report \
	tf-init tf-check tf-plan tf-apply tf-destroy tf-verify upload-model upload-slm \
	azure-demo azure-report azure-save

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

monitor-sim:  ## M6 drift demo: replay baseline tail + drift through the API code, evaluate day by day
	resolver-monitor simulate --out reports/drift_sim
	@echo "-> reports/drift_sim/{timeline.md,timeline.png,reports.json,summary.json}"

retrain-sim:  ## M7 demo: weekly retrain runs after the first `retrain` signal (needs monitor-sim)
	resolver-retrain simulate --out reports/retrain_sim

sft-v2:  ## M7 fast lever: reviewed drift notices + abstention examples -> data/sft/v2 for Colab
	resolver-retrain sft-v2 --as-of 2026-11-13 --budget 300

sft-v3:  ## v2 + class-balanced long-tail augmentation (30/class over every long-tail template)
	resolver-retrain sft-v2 --as-of 2026-11-13 --budget 300 --longtail 30 --out data/sft/v3

baseline-fresh:  ## extractor gate suite: baseline traffic from an unseen seed (never trained on)
	resolver-sim generate --days 20 --seed 23 --out data/raw/baseline_fresh

serve:  ## run API locally on :8000 (filesystem blob, in-memory queue)
	uvicorn resolver.serving.app:app --reload --port 8000

up:  ## compose: azurite + api
	docker compose up -d --build

up-bus:  ## compose: + Service Bus emulator + worker
	docker compose --profile bus up -d --build

up-slm:  ## compose: + llama.cpp serving models/extractor.gguf
	docker compose --profile slm up -d

up-gateway:  ## compose: + gateway :8088 + shadow revision (needs models/extractor{,-shadow}.gguf)
	# two llama servers share the CPU: primary 2 threads, shadow 2 (override LLAMA_/SHADOW_THREADS)
	LLAMA_THREADS=$${LLAMA_THREADS:-2} SHADOW_THREADS=$${SHADOW_THREADS:-2} \
	RESOLVER_EXTRACTOR_BACKEND=llm docker compose --profile slm --profile gateway up -d --build

gateway-sim:  ## M5 offline demo: 3 teams through the gateway, rate limit / quota / budget / shadow
	resolver-gateway simulate --out reports/gateway_sim

gateway-demo:  ## M5 live: replay drift notices through the running gateway as two teams
	resolver-sim replay --data data/raw/drift --limit 150 --api http://localhost:8088 --key dev-key-ops-emea
	resolver-sim replay --data data/raw/drift --limit 150 --api http://localhost:8088 --key dev-key-analytics

gateway-report:  ## M5: per-team showback + shadow vs primary (reads the compose blob store)
	docker compose exec gateway resolver-gateway report --policy /policy/policy.toml

down:  ## stop everything
	docker compose --profile bus --profile slm --profile mlops --profile gateway down

smoke:  ## end-to-end: data -> train -> replay 200 drift notices through the API
	$(MAKE) data train
	mkdir -p .local; ( uvicorn resolver.serving.app:app --port 8000 & echo $$! > .local/api.pid ); sleep 4
	resolver-sim replay --data data/raw/drift --limit 200; kill $$(cat .local/api.pid)

clean:  ## remove generated data/artifacts/tracking
	rm -rf data/raw data/sft artifacts/breach_model mlflow.db mlruns .local

# ---- Azure. Every session: tf-plan -> tf-apply -> upload-model [-> upload-slm] -> tf-verify -> tf-destroy ----
TF := terraform -chdir=infra/terraform

tf-init:  ## terraform init (local state, gitignored)
	$(TF) init -input=false

tf-check:  ## fmt + validate + checkov, no Azure calls
	$(TF) fmt -recursive
	$(TF) init -backend=false -input=false >/dev/null
	$(TF) validate
	checkov -d infra/terraform --framework terraform --quiet --compact --skip-download

tf-plan:  ## plan against terraform.tfvars (M8 phase 2: make tf-plan VARS="-var enable_slm=true")
	$(TF) plan -var-file=terraform.tfvars $(VARS) -out=tfplan

tf-apply:  ## apply the saved plan
	$(TF) apply tfplan

upload-model:  ## push the trained breach model bundle into private blob storage (Entra auth)
	az storage blob upload --auth-mode login --overwrite \
		--account-name $$($(TF) output -raw storage_account) \
		--container-name models --name breach_model/bundle.joblib \
		--file artifacts/breach_model/bundle.joblib

upload-slm:  ## M8: push the served (v3) and shadow (v2) GGUFs into private blob storage (~1 GB each)
	for v in v3 v2; do az storage blob upload --auth-mode login --overwrite --max-connections 8 \
		--account-name $$($(TF) output -raw storage_account) --container-name models \
		--name extractor/extractor-$$v.gguf --file models/extractor-$$v.gguf || exit 1; done

tf-verify:  ## API health; with APIM: direct calls refused (401), calls via APIM served
	@URL=$$($(TF) output -raw api_url); echo "API: $$URL"; \
	for i in $$(seq 1 30); do curl -sf $$URL/health && break; sleep 5; done; echo; \
	GW=$$($(TF) output -raw apim_gateway_url 2>/dev/null || true); \
	if [ -n "$$GW" ]; then \
	  KEY=$$($(TF) output -json apim_subscription_keys | python -c "import json,sys; print(json.load(sys.stdin)['ops-emea'])"); \
	  echo "direct, no gateway (expect 401): $$(curl -s -o /dev/null -w '%{http_code}' $$URL/version)"; \
	  echo "APIM, no key      (expect 401): $$(curl -s -o /dev/null -w '%{http_code}' $$GW/version)"; \
	  echo "APIM, ops-emea key:"; curl -sf -H "Ocp-Apim-Subscription-Key: $$KEY" $$GW/version; echo; \
	else curl -sf $$URL/version; echo; fi

azure-demo:  ## M8: drift traffic through APIM as two teams (ops-emea, analytics)
	@GW=$$($(TF) output -raw apim_gateway_url); KEYS=$$($(TF) output -json apim_subscription_keys); \
	for t in ops-emea analytics; do \
	  KEY=$$(echo $$KEYS | python -c "import json,sys; print(json.load(sys.stdin)['$$t'])"); \
	  echo "== $$t"; resolver-sim replay --data data/raw/drift --limit $${N:-150} --api $$GW --key $$KEY; \
	done

azure-report:  ## M8: showback (API usage log) + shadow verdict, read from the private storage account
	RESOLVER_BLOB_BACKEND=azure RESOLVER_BLOB_CONTAINER=resolver \
	RESOLVER_BLOB_ACCOUNT_URL=https://$$($(TF) output -raw storage_account).blob.core.windows.net/ \
	resolver-gateway report --source api $${COST:+--measured-cost-usd $$COST}

azure-save:  ## M8: copy the session's usage/inference/shadow logs to .local/w2 before destroy
	mkdir -p .local/w2
	for p in usage inference shadow; do az storage blob download-batch --auth-mode login -o none \
		--account-name $$($(TF) output -raw storage_account) -s resolver -d .local/w2 \
		--pattern "$$p/*"; done; find .local/w2 -name "*.jsonl" | wc -l
	# next day: RESOLVER_BLOB_BACKEND=local RESOLVER_BLOB_LOCAL_ROOT=.local/w2 \
	#   resolver-gateway report --source api --measured-cost-usd <Cost Management total>

tf-destroy:  ## tear everything down (run at the end of EVERY session)
	$(TF) destroy -var-file=terraform.tfvars $(VARS) -auto-approve
	az group list --query "[?starts_with(name,'rg-dr-')].name" -o tsv | grep . && \
		echo "!! resource groups still exist - check the portal" || echo "all rg-dr-* resource groups gone"
