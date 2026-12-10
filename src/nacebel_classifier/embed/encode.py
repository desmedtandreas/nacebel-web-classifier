"""Embeddings of company summaries and NACEBEL anchors (thesis 5.5.2, 5.5.3, Listing 5.7).

- one model for both sides (bge-m3): cosine similarity is only meaningful between
  vectors from the same embedding function;
- multilingual, so English summaries can be compared with the Dutch subclass anchors;
- used off the shelf, loaded directly with Hugging Face `transformers` (Ollama is only
  used for summarisation);
- normalisation is a separate step after encoding: raw and L2-normalised vectors are
  both stored, so the distance metric stays a decision of the classification step.

Vectors are stored as float32 blobs in the ``embedding`` table, keyed by kind and id,
so a run can be interrupted and resumed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Protocol

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS embedding (
    kind TEXT, item_id TEXT, model TEXT, dim INTEGER, raw BLOB, normalized BLOB,
    PRIMARY KEY (kind, item_id));
"""


class Encoder(Protocol):
    name: str

    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


class BgeM3Encoder:
    """Dense bge-m3 embeddings: the [CLS] vector of the last hidden layer, un-normalised."""

    def __init__(self, model_name: str = "BAAI/bge-m3", max_length: int = 8192, batch_size: int = 16) -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.name = model_name
        self._torch = torch
        if torch.cuda.is_available():
            self.device = "cuda"
        elif torch.backends.mps.is_available():
            self.device = "mps"
        else:
            self.device = "cpu"
        self.tokenizer = AutoTokenizer.from_pretrained(model_name)
        self.model = AutoModel.from_pretrained(model_name).to(self.device).eval()
        self.max_length = max_length
        self.batch_size = batch_size

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        out = []
        with self._torch.no_grad():
            for i in range(0, len(texts), self.batch_size):
                batch = self.tokenizer(
                    list(texts[i : i + self.batch_size]), padding=True, truncation=True,
                    max_length=self.max_length, return_tensors="pt",
                ).to(self.device)
                hidden = self.model(**batch).last_hidden_state
                out.append(hidden[:, 0].float().cpu().numpy())
        return np.vstack(out).astype(np.float32)


def l2_normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.where(norms == 0, 1.0, norms)


def store(conn: sqlite3.Connection, kind: str, ids: Sequence[str], raw: np.ndarray, model: str) -> None:
    normalized = l2_normalize(raw).astype(np.float32)
    conn.executemany(
        "INSERT OR REPLACE INTO embedding VALUES (?, ?, ?, ?, ?, ?)",
        [(kind, i, model, raw.shape[1], r.tobytes(), n.tobytes()) for i, r, n in zip(ids, raw, normalized, strict=True)],
    )
    conn.commit()


def load(conn: sqlite3.Connection, kind: str, normalized: bool = True) -> tuple[list[str], np.ndarray]:
    column = "normalized" if normalized else "raw"
    rows = conn.execute(f"SELECT item_id, dim, {column} FROM embedding WHERE kind = ? ORDER BY item_id", (kind,)).fetchall()
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    ids = [r[0] for r in rows]
    matrix = np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows])
    return ids, matrix


def embed_anchors(conn: sqlite3.Connection, encoder: Encoder) -> dict[str, int]:
    """Embed every anchor, level by level (kind = 'anchor_<level>')."""
    conn.executescript(SCHEMA)
    counts = {}
    for level, in conn.execute("SELECT DISTINCT level FROM nace_anchor").fetchall():
        rows = conn.execute("SELECT code, text FROM nace_anchor WHERE level = ? ORDER BY code", (level,)).fetchall()
        store(conn, f"anchor_{level}", [r[0] for r in rows], encoder.encode([r[1] for r in rows]), encoder.name)
        counts[level] = len(rows)
    return counts


def embed_summaries(conn: sqlite3.Connection, encoder: Encoder, chunk_size: int = 256) -> int:
    """Embed every valid summary that has no embedding yet (kind = 'summary')."""
    conn.executescript(SCHEMA)
    rows = conn.execute(
        "SELECT s.enterprise_number, s.summary FROM summary s "
        "LEFT JOIN embedding e ON e.kind = 'summary' AND e.item_id = s.enterprise_number "
        "WHERE s.outcome = 'valid' AND e.item_id IS NULL ORDER BY s.enterprise_number"
    ).fetchall()
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i : i + chunk_size]
        store(conn, "summary", [r[0] for r in chunk], encoder.encode([r[1] for r in chunk]), encoder.name)
    return len(rows)
