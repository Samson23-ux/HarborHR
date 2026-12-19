FROM python:3.15-slim

RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /HarborHR

COPY pyproject.toml uv.lock .

RUN uv sync --frozen --no-dev

ENV PATH="/HarborHR/.venv/bin:$PATH"

COPY . .

EXPOSE 8000