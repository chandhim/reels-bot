"""Duplicate detection with text embeddings (FR-DUP-1, FR-DUP-2)."""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable

RECENT_POSTED = 60


def pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def max_similarity(vector: list[float], others: Iterable[list[float]]) -> float:
    return max((cosine(vector, o) for o in others), default=0.0)


def is_duplicate(vector: list[float], others: Iterable[list[float]], threshold: float) -> bool:
    """FR-DUP-2: cosine similarity above the threshold to any recent posted script."""
    return max_similarity(vector, others) > threshold
