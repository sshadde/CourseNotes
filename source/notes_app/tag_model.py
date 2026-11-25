"""Чтение локального обученного артефакта и вывод одного тега."""

import json
from pathlib import Path

import numpy as np
from scipy.special import softmax
from sklearn.feature_extraction.text import TfidfVectorizer

from .notes import search_key

TAGS = ("Поездки", "Покупки", "Спорт", "Учёба")
MODEL_VERSION = "tag-v1"
DEFAULT_MODEL = Path(__file__).with_name("resources") / "tag-model-v1.json"
FEATURES = (("word", (1, 1)), ("word", (1, 2)), ("char_wb", (3, 5)))


def normalize_text(value: str) -> str:
    return " ".join(search_key(value).split())


def make_vectorizer(analyzer, ngrams, *, min_df=1, vocabulary=None):
    return TfidfVectorizer(
        analyzer=analyzer,
        ngram_range=ngrams,
        preprocessor=normalize_text,
        lowercase=False,
        token_pattern=r"(?u)\b\w+\b" if analyzer == "word" else None,
        min_df=min_df,
        vocabulary=vocabulary,
    )


class TagModel:
    """JSON содержит только словарь, выученные числовые параметры и порог."""

    def __init__(self, path: Path = DEFAULT_MODEL):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] != MODEL_VERSION or tuple(data["classes"]) != TAGS:
            raise ValueError("Формат модели не поддерживается.")
        self.threshold = data["threshold"]
        if self.threshold is not None and not 0.5 <= self.threshold <= 0.95:
            raise ValueError("Некорректный порог модели.")
        analyzer, ngrams = data["analyzer"], tuple(data["ngrams"])
        if (analyzer, ngrams) not in FEATURES:
            raise ValueError("Некорректные признаки модели.")

        vocabulary = data["features"]
        size = len(vocabulary)
        if not size or len(set(vocabulary)) != size:
            raise ValueError("Некорректный словарь модели.")
        self.vectorizer = make_vectorizer(analyzer, ngrams, vocabulary=vocabulary)
        idf = np.asarray(data["idf"], dtype="float64")
        self.weights = np.asarray(data["weights"], dtype="float64")
        self.bias = np.asarray(data["bias"], dtype="float64")
        for array, expected in (
            (idf, (size,)),
            (self.weights, (len(TAGS), size)),
            (self.bias, (len(TAGS),)),
        ):
            if array.shape != expected or not np.isfinite(array).all():
                raise ValueError("Некорректные коэффициенты модели.")
        if np.any(idf <= 0):
            raise ValueError("Некорректные веса признаков.")
        self.vectorizer.idf_ = idf

    def scores(self, texts: list[str]):
        vectors = self.vectorizer.transform(texts)
        probabilities = softmax(vectors @ self.weights.T + self.bias, axis=1)
        return probabilities, vectors.getnnz(axis=1) > 0

    def suggest(self, title: str, body: str) -> str | None:
        text = f"{title} {body}"
        if self.threshold is None or not text.strip():
            return None
        scores, known = self.scores([text])
        best = int(scores[0].argmax())
        if known[0] and scores[0, best] >= self.threshold:
            return TAGS[best]
        return None
