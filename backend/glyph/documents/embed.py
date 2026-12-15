"""Embeddings via fastembed (lazy-loaded; downloads a small multilingual model once)."""
from __future__ import annotations

import numpy as np

# Small multilingual model (handles Danish); a valid fastembed model id.
_MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class Embedder:
    def __init__(self, model_name: str = _MODEL_NAME):
        self.model_name = model_name
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding  # lazy import + lazy download
            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        model = self._load()
        return [np.asarray(v, dtype=np.float32) for v in model.embed(list(texts))]
