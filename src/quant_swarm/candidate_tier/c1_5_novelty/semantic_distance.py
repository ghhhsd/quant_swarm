"""
语义距离。
"""
import re
from typing import List


class SemanticDistance:
    """语义距离计算器。"""

    def __init__(self, embedding_fn=None):
        self.embedding_fn = embedding_fn

    def distance(self, text_a: str, text_b: str) -> float:
        if self.embedding_fn is not None:
            import numpy as np
            vec_a = self.embedding_fn(text_a)
            vec_b = self.embedding_fn(text_b)
            sim = float(np.dot(vec_a, vec_b) /
                        (np.linalg.norm(vec_a) * np.linalg.norm(vec_b) + 1e-9))
            return 1.0 - sim
        return self._token_jaccard_distance(text_a, text_b)

    @staticmethod
    def _token_jaccard_distance(a: str, b: str) -> float:
        ta = set(re.findall(r"[a-zA-Z_]+|\d+", a))
        tb = set(re.findall(r"[a-zA-Z_]+|\d+", b))
        if not ta or not tb:
            return 1.0
        return 1.0 - len(ta & tb) / len(ta | tb)

    def nearest(self, text: str, library_texts: List[str]) -> tuple:
        if not library_texts:
            return 1.0, None, -1
        min_d, nearest, idx = 1.0, None, -1
        for i, lib in enumerate(library_texts):
            d = self.distance(text, lib)
            if d < min_d:
                min_d, nearest, idx = d, lib, i
        return min_d, nearest, idx