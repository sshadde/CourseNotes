"""Выбор и заморозка модели на обучающей и валидационной частях."""

import argparse
import json
from itertools import product
from pathlib import Path

import numpy as np
import scipy
import sklearn
from sklearn.dummy import DummyClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline
from threadpoolctl import threadpool_limits

from notes_app.tag_model import (
    DEFAULT_MODEL,
    FEATURES,
    MODEL_VERSION,
    TAGS,
    TagModel,
    make_vectorizer,
)

from .prepare import CORPUS, DEFAULT_SPLIT, ROOT, check_split, digest, write_json

SELECTION = ROOT / "ml" / "tag-selection.json"


def vectors(rows):
    return [row.text for row in rows], [row.label for row in rows]


def masked_scores(pipeline, texts):
    features = pipeline["tfidf"].transform(texts)
    return pipeline["classifier"].predict_proba(features), features.getnnz(axis=1) > 0


def suggestions(scores, known, threshold):
    classes = np.asarray(TAGS)
    if threshold is None:
        return np.full(len(scores), "", dtype=classes.dtype)
    return np.where(
        known & (scores.max(axis=1) >= threshold), classes[scores.argmax(axis=1)], ""
    )


def suggestion_metrics(guesses, labels) -> dict:
    offered = guesses != ""
    count = int(offered.sum())
    correct = int(((guesses == labels) & offered).sum())
    return {
        "total": len(labels),
        "offered": count,
        "correct": correct,
        "coverage": count / len(labels),
        "accuracy_when_offered": correct / count if count else None,
    }


def choose_threshold(pipeline, dev_text, dev_labels, other_text):
    probabilities, known = masked_scores(pipeline, dev_text)
    outside, known_outside = masked_scores(pipeline, other_text)
    results = []
    for value in range(50, 100, 5):
        threshold = value / 100
        predictions = suggestions(probabilities, known, threshold)
        rates = suggestion_metrics(predictions, np.asarray(dev_labels))
        out = suggestions(outside, known_outside, threshold)
        false_offers = int((out != "").sum())
        results.append(
            {
                "threshold": threshold,
                **rates,
                "refusal_total": len(other_text),
                "refusal_false_offers": false_offers,
                "admissible": (
                    rates["accuracy_when_offered"] is not None
                    and rates["accuracy_when_offered"] >= 0.8
                    and false_offers / len(other_text) <= 0.10
                ),
            }
        )
    choices = [item for item in results if item["admissible"]]
    selected = (
        max(choices, key=lambda row: (row["offered"], row["threshold"]))
        if choices
        else None
    )
    return selected, results


def train(parts):
    train_text, train_labels = vectors(parts["train"])
    dev_text, dev_labels = vectors(parts["validation"])
    other_text, _ = vectors(parts["refusal_validation"])
    dummy = DummyClassifier(strategy="most_frequent").fit(
        np.zeros((len(train_text), 1)), train_labels
    )
    baseline = f1_score(
        dev_labels,
        dummy.predict(np.zeros((len(dev_text), 1))),
        average="macro",
        labels=TAGS,
    )

    candidates = []
    best = None
    parameters = (
        ("logistic", "C", (0.1, 1, 10), LogisticRegression),
        ("multinomial_nb", "alpha", (0.1, 0.5, 1), MultinomialNB),
    )
    for family, parameter, values, estimator in parameters:
        for (analyzer, ngrams), min_df, value in product(FEATURES, (1, 2), values):
            options = {parameter: value}
            if family == "logistic":
                options.update(max_iter=1000, random_state=42)
            model = Pipeline(
                [
                    ("tfidf", make_vectorizer(analyzer, ngrams, min_df=min_df)),
                    ("classifier", estimator(**options)),
                ]
            ).fit(train_text, train_labels)
            score = f1_score(
                dev_labels,
                model.predict(dev_text),
                average="macro",
                labels=TAGS,
                zero_division=0,
            )
            size = len(model["tfidf"].vocabulary_)
            entry = {
                "family": family,
                "analyzer": analyzer,
                "ngrams": list(ngrams),
                "min_df": min_df,
                "parameters": options,
                "vocabulary_size": size,
                "validation_macro_f1": float(score),
            }
            candidates.append(entry)
            rank = (round(score, 4), -size)
            if best is None or rank > best[0]:
                best = (rank, entry, model)

    _, winner, pipeline = best
    threshold, options = choose_threshold(pipeline, dev_text, dev_labels, other_text)
    return pipeline, winner, threshold, options, candidates, float(baseline)


def export(path: Path, pipeline, winner, threshold) -> None:
    vectorizer, classifier = pipeline["tfidf"], pipeline["classifier"]
    if winner["family"] == "logistic":
        weights, bias = classifier.coef_, classifier.intercept_
    else:
        weights, bias = classifier.feature_log_prob_, classifier.class_log_prior_
    data = {
        "version": MODEL_VERSION,
        "classes": classifier.classes_.tolist(),
        "threshold": threshold,
        "analyzer": winner["analyzer"],
        "ngrams": winner["ngrams"],
        "features": vectorizer.get_feature_names_out().tolist(),
        "idf": vectorizer.idf_.tolist(),
        "weights": weights.tolist(),
        "bias": bias.tolist(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--split", type=Path, default=DEFAULT_SPLIT)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--selection", type=Path, default=SELECTION)
    args = parser.parse_args()
    manifest = json.loads(args.split.read_text(encoding="utf-8"))
    parts = check_split(manifest, args.corpus)
    with threadpool_limits(limits=1):
        pipeline, winner, chosen, options, grid, baseline = train(parts)
        threshold = chosen["threshold"] if chosen else None
        export(args.model, pipeline, winner, threshold)
        model = TagModel(args.model)
        fixed = [row.text for row in parts["validation"] + parts["refusal_validation"]]
        expected, known = masked_scores(pipeline, fixed)
        reloaded, reloaded_known = model.scores(fixed)
        np.testing.assert_array_equal(known, reloaded_known)
        np.testing.assert_allclose(expected, reloaded, atol=1e-12, rtol=0)
        np.testing.assert_array_equal(
            suggestions(expected, known, threshold),
            suggestions(reloaded, reloaded_known, threshold),
        )
    write_json(
        args.selection,
        {
            "version": MODEL_VERSION,
            "corpus_sha256": digest(args.corpus),
            "split_sha256": digest(args.split),
            "artifact_sha256": digest(args.model),
            "artifact_bytes": args.model.stat().st_size,
            "versions": {
                "scikit-learn": sklearn.__version__,
                "numpy": np.__version__,
                "scipy": scipy.__version__,
            },
            "validation_dummy_macro_f1": baseline,
            "winner": winner,
            "threshold_choice": chosen,
            "threshold_grid": options,
            "model_grid": grid,
            "reload_comparison": {
                "examples": len(fixed),
                "max_probability_difference": float(abs(expected - reloaded).max()),
            },
        },
    )
    print(json.dumps({"winner": winner, "threshold": chosen}, ensure_ascii=False))


if __name__ == "__main__":
    main()
