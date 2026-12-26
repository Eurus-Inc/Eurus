# Build context: apps/ai.  docker build apps/ai
#
# Python 3.12, as in .python-version and the MBD (§6.0.2), pinned by digest (decision 0015, D-5k): a tag such as
# "3.12-slim" can be moved to different contents, a digest cannot. Change it on purpose, never automatically; take a new
# digest only once it is about a week old.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
# The installer is pinned too; the dependencies come only from uv.lock, with their hashes checked (--frozen).
RUN pip install --no-cache-dir uv==0.11.2
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY eurus_ai eurus_ai
RUN uv sync --frozen --no-dev
# Not root. Nothing is written at run time (bytecode is compiled above), so the root file system can be read-only.
USER 10001
EXPOSE 8090
# EURUS_AI_ROLE selects the process: api (default), worker or migrate. No shell in between (MBD §6.0.2): the process
# gets SIGTERM directly and can shut down in order.
CMD ["/app/.venv/bin/python", "-m", "eurus_ai"]
