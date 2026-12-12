FROM python:3.12-slim

ARG INSTALL_AGY_SDK=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Create non-root user for least-privilege execution
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash appuser

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --upgrade pip \
    && if [ "$INSTALL_AGY_SDK" = "true" ]; then \
         pip install ".[agy]"; \
       else \
         pip install "."; \
       fi

COPY config.yaml ./config.yaml

RUN mkdir -p /data /workspaces && chown -R appuser:appuser /app /data

USER appuser

EXPOSE 8000

CMD ["mcp-orchestrator"]
