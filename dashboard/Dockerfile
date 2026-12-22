# Human Support Dashboard image (Milestone 3).
# Responsibility: runs dashboard/server.py (Starlette): serves the static dashboard and proxies /api/* to the FastAPI
# support API with SUPPORT_API_KEY added server-side. No database driver, no frontend build step.
# Used by: the `dashboard` service in docker-compose.yml (build context: ./dashboard).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=8080

WORKDIR /dashboard
COPY requirements.txt .
RUN pip install -r requirements.txt && useradd --create-home --uid 1000 dash

COPY server.py .
COPY static ./static

USER dash
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --retries=5 --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"
CMD ["python", "server.py"]
