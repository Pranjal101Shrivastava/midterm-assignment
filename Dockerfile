# Hearth in a container: the agent gets its own sandbox, its own HOME, and only
# the credentials you pass in. Its state (data/) and workspace (workspace/) are volumes.
FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 agent

WORKDIR /app
COPY pyproject.toml README.md ./
COPY hearth ./hearth
RUN pip install --no-cache-dir .
COPY policy.json ./
RUN mkdir -p /app/data /app/workspace && chown -R agent:agent /app

USER agent
ENV HEARTH_HOME=/app/data \
    HEARTH_WORKSPACE=/app/workspace \
    HEARTH_POLICY=/app/policy.json \
    HEARTH_WEB_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1
VOLUME ["/app/data", "/app/workspace"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s CMD hearth status | grep -q "daemon:    up" || exit 1
CMD ["hearth", "run"]
