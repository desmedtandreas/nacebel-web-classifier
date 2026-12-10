"""Classification by nearest anchor, independently at every level (thesis 5.6, Listing 5.8).

- cosine similarity, the metric bge-m3 is trained for; on L2-normalised vectors it is a
  plain dot product;
- first-best similarity against fixed anchors, so each company is classified on its own
  and adding companies changes nothing (seeded k-means was set aside);
- flat, not a top-down cascade: the division chosen is not required to be a child of
  the section chosen. A near miss at section level (dental practice landing on I by
  0.012) then does not make the right subclass unreachable.

The `top_k` best candidates per level are stored, because the evaluation reports
top-1, top-3 and top-5.
"""

from __future__ import annotations

import sqlite3

import numpy as np

from nacebel_classifier.embed.anchors import LEVELS
from nacebel_classifier.embed.encode import load


def top_k(company: np.ndarray, anchors: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """Indices and similarities of the k most similar anchors, per company row."""
    similarity = company @ anchors.T
    k = min(k, anchors.shape[0])
    idx = np.argpartition(-similarity, k - 1, axis=1)[:, :k]
    part = np.take_along_axis(similarity, idx, axis=1)
    order = np.argsort(-part, axis=1)
    return np.take_along_axis(idx, order, axis=1), np.take_along_axis(part, order, axis=1)


def classify_all(conn: sqlite3.Connection, k: int = 5) -> int:
    conn.execute("DROP TABLE IF EXISTS classification")
    conn.execute(
        "CREATE TABLE classification (enterprise_number TEXT, level TEXT, rank INTEGER, code TEXT, "
        "similarity REAL, PRIMARY KEY (enterprise_number, level, rank))"
    )
    companies, company_vectors = load(conn, "summary")
    if not companies:
        return 0
    for level in LEVELS:
        codes, anchor_vectors = load(conn, f"anchor_{level}")
        if not codes:
            continue
        idx, sim = top_k(company_vectors, anchor_vectors, k)
        conn.executemany(
            "INSERT INTO classification VALUES (?, ?, ?, ?, ?)",
            [
                (company, level, rank + 1, codes[idx[row, rank]], float(sim[row, rank]))
                for row, company in enumerate(companies)
                for rank in range(idx.shape[1])
            ],
        )
    conn.commit()
    return len(companies)
