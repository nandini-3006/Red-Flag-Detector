# IN SIMPLE WORDS: Image of the optional speech service. The model is not in the image: ./speech/models is mounted read-only.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /speech
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY service.py .

RUN useradd --create-home --uid 1000 app
USER app
EXPOSE 8096
CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "8096"]
