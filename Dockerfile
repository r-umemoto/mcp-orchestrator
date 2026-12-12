FROM python:3.12-slim

ARG INSTALL_AGY_SDK=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Install git for cloning/inspecting repositories and create non-root user
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 appuser \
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

RUN mkdir -p /data /workspaces \
      /home/appuser/.gemini/config \
      /home/appuser-personal/.gemini/config \
      /home/appuser-gcp/.gemini/config \
    && chown -R appuser:appuser /app /data /home/appuser/.gemini /home/appuser-personal /home/appuser-gcp

USER appuser

EXPOSE 8000

CMD ["mcp-orchestrator"]
