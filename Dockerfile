FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY web ./web
RUN uv sync --frozen --no-dev
RUN useradd --create-home scout
USER scout
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "scout.server:make_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
