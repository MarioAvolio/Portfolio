"""Deterministic hashing embedding: no model, no network, same vector everywhere."""

import hashlib
import math
import re

DIMENSIONS = 256


def embed(text: str) -> list[float]:
    """Bag-of-words hashing into a unit vector (all zeros for empty text)."""
    # ponytail: lexical similarity only; swap for a real embedding model when recall matters
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        digest = hashlib.sha256(word.encode()).digest()
        vector[int.from_bytes(digest[:4], "big") % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else vector


def to_pgvector(vector: list[float]) -> str:
    """Text form accepted by pgvector's ``::vector`` cast."""
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"
