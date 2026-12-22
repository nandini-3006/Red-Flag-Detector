# IN SIMPLE WORDS: Builds one container image with Python and all libraries; the same image runs the API, the worker and the setup step.
# One image for every backend process: the API (Agent 1 + Agent 2), the intelligence worker and the
# one-shot database initialisation. docker-compose.yml picks the command for each container.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/models

WORKDIR /app

# CPU-only PyTorch first: sentence-transformers would otherwise pull the much larger CUDA build.
COPY requirements.txt .
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch \
 && pip install -r requirements.txt

# Run as an unprivileged user. /models holds the Hugging Face cache (a named volume in compose).
RUN useradd --create-home --uid 1000 app \
 && mkdir -p /models \
 && chown app:app /models

COPY app ./app

USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
