"""Итоговая оценка зафиксированного артефакта на отложенных данных."""

import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.dummy import DummyClassifier
from sklearn.metrics import classification_report, confusion_matrix

from notes_app.tag_model import DEFAULT_MODEL, TAGS, TagModel

from .prepare import (
    CORPUS,
    DEFAULT_SPLIT,
    REFUSAL,
    ROOT,
    check_split,
    digest,
    write_json,
)
from .train import SELECTION, suggestion_metrics, suggestions, vectors

RESULTS = ROOT / "ml" / "tag-results.json"
CHART = ROOT / "docs" / "figures" / "tag-evaluation.png"


def evaluate(model, parts) -> dict:
    texts, labels = vectors(parts["test"])
    target = np.asarray(labels)
    refusal_text, refusal_labels = vectors(parts["refusal_test"])
    refusal_labels = np.asarray(refusal_labels)
    train_labels = [row.label for row in parts["train"]]
    dummy = DummyClassifier(strategy="most_frequent").fit(
        np.zeros((len(train_labels), 1)), train_labels
    )
    baseline = dummy.predict(np.zeros((len(texts), 1)))

    scores, known = model.scores(texts)
    raw = np.asarray(TAGS)[scores.argmax(axis=1)]
    offered = suggestions(scores, known, model.threshold)
    outside, outside_known = model.scores(refusal_text)
    outside_offers = suggestions(outside, outside_known, model.threshold)
    return {
        "labels": list(TAGS),
        "test_total": len(texts),
        "classification": classification_report(
            target, raw, labels=TAGS, output_dict=True, zero_division=0
        ),
        "dummy": classification_report(
            target, baseline, labels=TAGS, output_dict=True, zero_division=0
        ),
        "confusion_true_rows_predicted_columns": confusion_matrix(
            target, raw, labels=TAGS
        ).tolist(),
        "threshold": model.threshold,
        "suggestions": suggestion_metrics(offered, target),
        "refusal": {
            label: {
                "total": int((refusal_labels == label).sum()),
                "false_offers": int(
                    ((refusal_labels == label) & (outside_offers != "")).sum()
                ),
            }
            for label in REFUSAL
        },
        "refusal_total": len(refusal_text),
        "refusal_false_offers": int((outside_offers != "").sum()),
        "test_predictions": [
            {
                "id": row.id,
                "expected": row.label,
                "raw": predicted,
                "offered": guess or None,
            }
            for row, predicted, guess in zip(
                parts["test"], raw.tolist(), offered.tolist(), strict=True
            )
        ],
        "refusal_predictions": [
            {"id": row.id, "expected": row.label, "offered": guess or None}
            for row, guess in zip(
                parts["refusal_test"], outside_offers.tolist(), strict=True
            )
        ],
    }


def render(results: dict, selection: dict, path: Path) -> None:
    from matplotlib import use

    use("Agg")
    from matplotlib import pyplot as plt

    fig, (left, right) = plt.subplots(1, 2, figsize=(10.8, 4.7), layout="constrained")
    fig.suptitle("Оценка подсказки тега на синтетическом корпусе", weight="bold")
    matrix = results["confusion_true_rows_predicted_columns"]
    left.imshow(matrix, cmap="Blues", vmin=0)
    left.set(
        title=f"Матрица ошибок · контроль, n={results['test_total']}",
        xticks=range(len(TAGS)),
        yticks=range(len(TAGS)),
        xticklabels=TAGS,
        yticklabels=TAGS,
        xlabel="Предсказанный класс",
        ylabel="Истинный класс",
    )
    left.tick_params(length=0)
    maximum = max(map(max, matrix))
    for true, row in enumerate(matrix):
        for predicted, count in enumerate(row):
            left.text(
                predicted,
                true,
                count,
                ha="center",
                va="center",
                color="white" if count > maximum / 2 else "#17324d",
            )
    logistic = max(
        row["validation_macro_f1"]
        for row in selection["model_grid"]
        if row["family"] == "logistic"
    )
    bayes = max(
        row["validation_macro_f1"]
        for row in selection["model_grid"]
        if row["family"] == "multinomial_nb"
    )
    scores = [selection["validation_dummy_macro_f1"], logistic, bayes]
    bars = right.bar(
        ("Dummy", "Лог. регрессия", "Наивный Байес"),
        scores,
        color=["#9ba9b5", "#7ca4cf", "#226ca7"],
        width=0.56,
    )
    right.bar_label(bars, labels=[f"{score:.3f}" for score in scores], padding=4)
    right.set(title="Сравнение моделей на валидации", ylabel="Macro-F1", ylim=(0, 1.08))
    right.grid(axis="y", alpha=0.23)
    right.set_axisbelow(True)
    right.spines[["top", "right"]].set_visible(False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--split", type=Path, default=DEFAULT_SPLIT)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--selection", type=Path, default=SELECTION)
    parser.add_argument("--results", type=Path, default=RESULTS)
    parser.add_argument("--chart", type=Path, default=CHART)
    args = parser.parse_args()
    selection = json.loads(args.selection.read_text(encoding="utf-8"))
    for name, path in (
        ("corpus", args.corpus),
        ("split", args.split),
        ("artifact", args.model),
    ):
        if selection[f"{name}_sha256"] != digest(path):
            parser.error(
                f"Отпечаток {name} не совпадает с зафиксированным при обучении."
            )
    parts = check_split(json.loads(args.split.read_text(encoding="utf-8")), args.corpus)
    model = TagModel(args.model)
    results = evaluate(model, parts)
    results.update(
        {"version": selection["version"], "selection_sha256": digest(args.selection)}
    )
    write_json(args.results, results)
    render(results, selection, args.chart)
    print(
        f"Контрольная macro-F1 {results['classification']['macro avg']['f1-score']:.4f}"
    )
    print(f"Dummy macro-F1 {results['dummy']['macro avg']['f1-score']:.4f}")
    print(results["suggestions"])
    print(
        f"Ошибочные подсказки на отказе: {results['refusal_false_offers']}/{results['refusal_total']}"
    )


if __name__ == "__main__":
    main()
