"""IN SIMPLE WORDS:
The optional speech service: a small separate program that turns a voice note into text (Faster-Whisper). The model
runs on this computer; no audio is sent to the internet. The main API works without it: if this program is not
running, only the voice buttons stop working.
FLOW: app/routes/voice.py -> POST /transcribe (audio) -> text
WHAT'S INSIDE (technical, in easy words):
- It is separate so that the large model does not sit in the memory of the main API (own environment: speech/.venv).
- Engine: loads its model on first use (one copy, one request at a time) and frees the memory after
  SPEECH_IDLE_UNLOAD_SECONDS without use.
- decode(): audio bytes -> 16 kHz samples, in memory only (no temporary files). The format comes from the first bytes
  of the file, never from the sender, so FFmpeg cannot be tricked into opening playlists, other files or URLs.
  It stops as soon as the recording is longer than the limit.
- POST /transcribe?language=ta&hint=hi  body: audio -> {text, language, language_probability, confidence,
  duration_seconds}. language = known (no detection, about half the time); hint = used only when detection is unsure.
- GET /health -> model files present? model in memory?
- Nothing that was said is logged or stored.
Run (from the speech folder):  .venv\\Scripts\\python -m uvicorn service:app --host 127.0.0.1 --port 8096"""

from __future__ import annotations

import gc
import io
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import av
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

HERE = Path(__file__).resolve().parent
STT_DIR = Path(os.getenv("SPEECH_STT_MODEL_DIR") or HERE / "models" / "whisper-large-v3-turbo")
COMPUTE_TYPE = os.getenv("SPEECH_COMPUTE_TYPE") or "int8"
THREADS = int(os.getenv("SPEECH_CPU_THREADS") or 4)
IDLE_UNLOAD_SECONDS = int(os.getenv("SPEECH_IDLE_UNLOAD_SECONDS") or 600)
MAX_AUDIO_BYTES = int(os.getenv("SPEECH_MAX_AUDIO_BYTES") or 5_000_000)
MAX_AUDIO_SECONDS = int(os.getenv("SPEECH_MAX_AUDIO_SECONDS") or 120)

SAMPLE_RATE = 16_000
LANGUAGES = ("en", "hi", "mr", "ta", "bn")
# Whisper often calls spoken Hindi "Urdu" (same spoken language): counted as Hindi, so the text is in Devanagari.
_SAME_LANGUAGE = {"ur": "hi"}
# Measured on 27 clips (synthetic voices): English, Hindi and Tamil are detected with 0.86-1.0; Marathi and Bengali were
# always taken for Hindi, with 0.25-0.78. Below this value the detected language must not be trusted.
SURE_LANGUAGE = 0.8

logger = logging.getLogger("speech")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("faster_whisper").setLevel(logging.WARNING)


class Engine:
    """One model: loaded on first use, used by one request at a time, unloaded when idle."""

    def __init__(self, name: str, load: Callable[[], Any]) -> None:
        self.name, self._load = name, load
        self._lock = threading.Lock()
        self._model: Any = None
        self._last_used = 0.0

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def run(self, work: Callable[[Any], Any]) -> Any:
        with self._lock:
            if self._model is None:
                started = time.monotonic()
                self._model = self._load()
                logger.info("model_loaded name=%s seconds=%.1f", self.name, time.monotonic() - started)
            try:
                return work(self._model)
            finally:
                self._last_used = time.monotonic()

    def unload_if_idle(self) -> None:
        if self._model is None or not self._lock.acquire(blocking=False):
            return
        try:
            if time.monotonic() - self._last_used >= IDLE_UNLOAD_SECONDS:
                self._model = None
                gc.collect()
                logger.info("model_unloaded name=%s", self.name)
        finally:
            self._lock.release()


def _load_whisper() -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(str(STT_DIR), device="cpu", compute_type=COMPUTE_TYPE, cpu_threads=THREADS, local_files_only=True)


stt = Engine("whisper", _load_whisper)


def _unload_loop(stop: threading.Event) -> None:
    while not stop.wait(30):
        stt.unload_if_idle()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    threading.Thread(target=_unload_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Red Flag Detector speech service", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _format(data: bytes) -> str | None:
    """Audio container from the file's own first bytes -> FFmpeg demuxer name."""
    if data[:4] == b"\x1aE\xdf\xa3":
        return "matroska"  # WebM (browsers)
    if data[:4] == b"OggS":
        return "ogg"  # WhatsApp voice notes
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[4:8] == b"ftyp":
        return "mp4"  # M4A (Safari, iPhone)
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2):
        return "mp3"
    return None


def decode(data: bytes) -> np.ndarray:
    fmt = _format(data)
    if fmt is None:
        raise HTTPException(415, "unsupported_format")
    limit, total, chunks = MAX_AUDIO_SECONDS * SAMPLE_RATE, 0, []
    try:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        with av.open(io.BytesIO(data), mode="r", format=fmt) as container:
            for frame in container.decode(audio=0):
                for out in resampler.resample(frame):
                    chunks.append(out.to_ndarray().reshape(-1))
                    total += chunks[-1].size
                if total > limit:
                    raise HTTPException(413, "too_long")
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    except (av.FFmpegError, IndexError, ValueError):
        raise HTTPException(422, "unreadable_audio") from None
    if not chunks:
        raise HTTPException(422, "no_speech")
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def _detect(model: Any, audio: np.ndarray, hint: str | None) -> tuple[str, float]:
    _, _, probs = model.detect_language(audio, vad_filter=True)
    scores = dict.fromkeys(LANGUAGES, 0.0)
    for code, p in probs:
        code = _SAME_LANGUAGE.get(code, code)
        if code in scores:
            scores[code] += p
    best = max(scores, key=scores.get)
    if scores[best] < SURE_LANGUAGE and hint in scores:
        return hint, scores[best]  # unsure: the language of the conversation so far is the better guess
    return best, min(scores[best], 1.0)


def _transcribe(model: Any, audio: np.ndarray, language: str | None, hint: str | None) -> dict:
    probability = 1.0
    if language not in LANGUAGES:
        language, probability = _detect(model, audio, hint)
    # temperature=0: never guess creatively; no context between segments: less repetition of invented text.
    segments, _ = model.transcribe(
        audio, language=language, beam_size=5, temperature=0.0, vad_filter=True, condition_on_previous_text=False)
    parts = [(s.text.strip(), s.avg_logprob, max(s.end - s.start, 0.1)) for s in segments if s.text.strip()]
    if not parts:
        raise HTTPException(422, "no_speech")
    seconds = sum(p[2] for p in parts)
    return {
        "text": " ".join(p[0] for p in parts),
        "language": language,
        "language_probability": round(probability, 3),
        "confidence": round(math.exp(sum(p[1] * p[2] for p in parts) / seconds), 3),
        "duration_seconds": round(audio.size / SAMPLE_RATE, 1),
    }


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "stt": {"available": (STT_DIR / "model.bin").is_file(), "loaded": stt.loaded},
    }


@app.post("/transcribe")
async def transcribe(request: Request, language: str | None = None, hint: str | None = None) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "too_large")
    if not data:
        raise HTTPException(422, "empty_audio")
    audio = await run_in_threadpool(decode, bytes(data))
    return await run_in_threadpool(stt.run, lambda model: _transcribe(model, audio, language, hint))
