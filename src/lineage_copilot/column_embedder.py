"""Local sentence embeddings for columns (no API key needed).

Text embedded per column is "table.column: description" — the spike showed
that bare descriptions rank poorly with small models, the name helps a lot.
The model is loaded lazily and cached so query-time `resolve` reuses it.
"""

from __future__ import annotations

from functools import lru_cache

EMBEDDING_MODEL = "all-MiniLM-L6-v2"  # 384 dims, ~90 MB, runs on CPU


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer  # heavy import, keep lazy

    try:  # cached copy first: skips the HF Hub round-trips (~15 s) on every process start
        return SentenceTransformer(EMBEDDING_MODEL, local_files_only=True)
    except Exception:  # noqa: BLE001 - not cached yet (first run): download it
        return SentenceTransformer(EMBEDDING_MODEL)


def column_text(column_id: str, description: str) -> str:
    return f"{column_id}: {description}" if description else column_id


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Normalized embeddings as plain float lists (what Relate stores)."""
    if not texts:
        return []
    vectors = _model().encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return [[float(x) for x in v] for v in vectors]
