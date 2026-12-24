# Build context: apps/ai.  docker build apps/ai
# Python 3.12, as in .python-version and the MBD (§6.0.2). Change it on purpose, never automatically.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY eurus_ai eurus_ai
RUN uv sync --frozen --no-dev
USER 10001
EXPOSE 8090
# EURUS_AI_ROLE selects the process: api (default) or worker.
CMD ["sh", "-c", "if [ \"$EURUS_AI_ROLE\" = worker ]; then exec .venv/bin/python -m eurus_ai.worker; else exec .venv/bin/uvicorn eurus_ai.main:app --host 0.0.0.0 --port 8090; fi"]
