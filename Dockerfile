FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLASK_ENV=production \
    APP_PORT=8080

WORKDIR /app

# Install dependencies first for better layer caching
COPY src/requirements.txt /app/src/requirements.txt
RUN pip install --no-cache-dir -r /app/src/requirements.txt

# Copy application source (see .dockerignore for exclusions)
COPY src/ /app/src/
# Optional: .env is gitignored, so it may not exist on a fresh clone —
# the wildcard keeps the build working without it (pass env vars via
# docker-compose instead in that case).
COPY .env* /app/

WORKDIR /app/src

# Run as non-root; data/instance dirs are chowned so the named volumes
# (initialized from the image on first mount) are writable.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/src/app/data /app/src/instance \
    && chown -R app:app /app/src/app/data /app/src/instance /app/src
USER app

# Data (JSON stores) and instance (logs, secret key) live outside the
# container layer. docker-compose.yml bind-mounts them from ./data and
# ./instance in the repo; the VOLUME fallback covers plain `docker run`:
#   -v $(pwd)/data:/app/src/app/data -v $(pwd)/instance:/app/src/instance
VOLUME ["/app/src/app/data", "/app/src/instance"]

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/', timeout=4)" || exit 1

# Single worker: the in-process event manager (push notification scheduler)
# must not be duplicated across workers.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "wsgi:app"]
