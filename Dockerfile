FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the project plus the Exa server extra. Copy only what the build needs
# so source changes in docs/tests do not invalidate the dependency layer.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[exa]"

COPY servers ./servers

# Run as an unprivileged user. Supply EXA_API_KEY at runtime.
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER appuser

# Exa MCP server over stdio. Supply EXA_API_KEY at runtime.
ENTRYPOINT ["python", "servers/exa_web_search.py"]
