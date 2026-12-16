# Same image runs locally (compose) and on Azure Container Apps (M4).
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MLFLOW_DISABLE_TELEMETRY=true \
    DO_NOT_TRACK=true

# libgomp is required by LightGBM
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[serve,azure]"

RUN useradd --create-home --uid 10001 app && mkdir -p /app/artifacts && chown -R app /app
USER app

EXPOSE 8000
CMD ["uvicorn", "resolver.serving.app:app", "--host", "0.0.0.0", "--port", "8000"]
