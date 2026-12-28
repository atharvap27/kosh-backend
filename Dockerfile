FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.14-slim AS build
COPY --from=uv /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.14-slim AS kosh
RUN useradd --create-home kosh
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY alembic.ini start-online.sh ./
COPY migrations migrations
COPY kosh kosh
RUN .venv/bin/python -m compileall -q kosh migrations
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app PYTHONUNBUFFERED=1
# Photos on the laptop. compose.yaml keeps this folder.
RUN mkdir /files && chown kosh /files
USER kosh
CMD ["uvicorn", "kosh.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# Only for `kosh check-ai`. What goes online is the last stage.
FROM kosh AS check-ai
COPY evaluations evaluations

FROM kosh
