"""IN SIMPLE WORDS:
Turns text into embeddings: a list of 384 numbers that captures meaning, so 'bijli kat jayegi' and
'electricity will be cut' end up close together. Uses a free multilingual model that runs locally.
FLOW: text -> load model (first time) -> 384 numbers (embedding) -> stored / compared
WHAT'S INSIDE (technical, in easy words):
- class EmbeddingService(settings): turns text into a 384-number vector (multilingual-e5-small) for
  meaning-based search.
  .embed(texts) -> list[vector] | None, .embed_one(text) -> vector | None (None if the model is unavailable).
  .enabled / .available / .model_name.
- get_embedding_service(settings) -> EmbeddingService: shared, loads the model lazily.

Sentence Transformers embeddings (multilingual).

Default model: intfloat/multilingual-e5-small (384 dimensions, ~100 languages including Hindi, Marathi,
Bengali, Tamil and English; romanized Hinglish works reasonably). E5 models expect a "query: " prefix;
we embed messages, observations and reports with the same prefix because all comparisons here are
symmetric (message <-> message / report).

The model loads lazily on first use (first run downloads it from Hugging Face). If loading or encoding
fails, the service reports itself unavailable for a cool-down period and callers fall back to keyword
search. It never raises into the request path.
"""

from __future__ import annotations

import logging
import threading
import time

from app.config import Settings

logger = logging.getLogger(__name__)

_RETRY_AFTER_FAILURE_S = 600


class EmbeddingService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model = None
        self._lock = threading.Lock()
        self._failed_at: float | None = None
        self.last_error: str | None = None

    @property
    def model_name(self) -> str:
        return self._settings.embedding_model

    @property
    def enabled(self) -> bool:
        return self._settings.embedding_enabled

    @property
    def available(self) -> bool:
        if not self.enabled:
            return False
        if self._model is not None:
            return True
        return self._failed_at is None or time.monotonic() - self._failed_at > _RETRY_AFTER_FAILURE_S

    def _prefix(self, text: str) -> str:
        return f"query: {text}" if "e5" in self.model_name.lower() else text

    def _load(self):
        with self._lock:
            if self._model is not None:
                return self._model
            started = time.monotonic()
            try:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(self.model_name, device="cpu")
                get_dim = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
                dim = get_dim()
                if dim != self._settings.embedding_dim:
                    raise ValueError(f"model dimension {dim} != EMBEDDING_DIM {self._settings.embedding_dim}")
                self._model = model
                self._failed_at = None
                self.last_error = None
                logger.info("embedding_model_loaded model=%s dim=%s load_ms=%d", self.model_name, dim, int((time.monotonic() - started) * 1000))
                return model
            except Exception as exc:  # noqa: BLE001
                self._failed_at = time.monotonic()
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                logger.warning("embedding_model_unavailable model=%s error=%s", self.model_name, self.last_error)
                return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        """Normalized embeddings, or None if embeddings are disabled or failing."""
        if not texts or not self.available:
            return None
        model = self._model or self._load()
        if model is None:
            return None
        try:
            vectors = model.encode(
                [self._prefix(t[:2000]) for t in texts],
                normalize_embeddings=True,
                batch_size=16,
                show_progress_bar=False,
            )
            return [[float(x) for x in v] for v in vectors]
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}"
            logger.warning("embedding_failed error=%s", self.last_error)
            return None

    def embed_one(self, text: str) -> list[float] | None:
        vectors = self.embed([text])
        return vectors[0] if vectors else None


_instance: EmbeddingService | None = None
_instance_lock = threading.Lock()


def get_embedding_service(settings: Settings) -> EmbeddingService:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = EmbeddingService(settings)
        return _instance
