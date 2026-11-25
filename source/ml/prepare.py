"""Проверка корпуса и фиксация группового разбиения до обучения."""

import argparse
import csv
import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from sklearn.model_selection import GroupShuffleSplit, StratifiedGroupKFold

from notes_app.tag_model import TAGS, normalize_text

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "data" / "tag_notes.csv"
DEFAULT_SPLIT = ROOT / "ml" / "tag-split.json"
REFUSAL = ("Вне тем", "Неоднозначно")
COLUMNS = ["id", "text", "label", "source", "group_id"]


@dataclass(frozen=True)
class Example:
    id: str
    text: str
    label: str
    source: str
    group_id: str


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def load_corpus(path: Path) -> list[Example]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != COLUMNS:
            raise ValueError("Проверьте схему CSV.")
        examples = [Example(**row) for row in reader]
    ids, texts, groups = set(), set(), {}
    for example in examples:
        text = normalize_text(example.text)
        if not text or not example.id or not example.group_id or not example.source:
            raise ValueError(f"В корпусе пустое поле: {example.id}")
        if example.label not in (*TAGS, *REFUSAL):
            raise ValueError(f"Неизвестный класс: {example.id}")
        if example.id in ids or text in texts:
            raise ValueError(f"Повтор ID или нормализованного текста: {example.id}")
        if groups.setdefault(example.group_id, example.label) != example.label:
            raise ValueError(f"В группе смешаны классы: {example.group_id}")
        ids.add(example.id)
        texts.add(text)
    return sorted(examples, key=lambda row: (row.group_id, row.id))


def summarize(rows: list[Example]) -> dict:
    groups = {row.group_id: row.label for row in rows}
    return {
        "examples": dict(sorted(Counter(row.label for row in rows).items())),
        "groups": dict(sorted(Counter(groups.values()).items())),
    }


def split(path: Path) -> dict:
    examples = load_corpus(path)
    thematic = [x for x in examples if x.label in TAGS]
    refusal = [x for x in examples if x.label in REFUSAL]
    folds = [
        [thematic[i] for i in indices]
        for _, indices in StratifiedGroupKFold(
            n_splits=7, shuffle=True, random_state=42
        ).split(
            thematic,
            [x.label for x in thematic],
            [x.group_id for x in thematic],
        )
    ]
    dev, test = next(
        GroupShuffleSplit(n_splits=1, test_size=0.5, random_state=43).split(
            refusal,
            groups=[x.group_id for x in refusal],
        )
    )
    partitions = {
        "train": [row for fold in folds[2:] for row in fold],
        "validation": folds[1],
        "test": folds[0],
        "refusal_validation": [refusal[i] for i in dev],
        "refusal_test": [refusal[i] for i in test],
    }
    manifest = {
        "corpus_sha256": digest(path),
        "seed": 42,
        "refusal_seed": 43,
        "parts": {name: [row.id for row in rows] for name, rows in partitions.items()},
        "statistics": {name: summarize(rows) for name, rows in partitions.items()},
    }
    check_split(manifest, path)
    return manifest


def check_split(manifest: dict, path: Path) -> dict[str, list[Example]]:
    if manifest["corpus_sha256"] != digest(path):
        raise ValueError("CSV изменился после фиксации разбиения.")
    available = {row.id: row for row in load_corpus(path)}
    parts = manifest["parts"]
    if parts.keys() != {
        "train",
        "validation",
        "test",
        "refusal_validation",
        "refusal_test",
    }:
        raise ValueError("Разбиение должно описывать пять частей.")
    groups = {}
    seen = set()
    result = {}
    for name, ids in parts.items():
        rows = [available[identity] for identity in ids]
        for row in rows:
            if row.id in seen or groups.setdefault(row.group_id, name) != name:
                raise ValueError("Пример или группа пересекают части.")
            seen.add(row.id)
        allowed = REFUSAL if name.startswith("refusal_") else TAGS
        if set(row.label for row in rows) != set(allowed):
            raise ValueError(f"В части {name} отсутствуют нужные классы.")
        result[name] = rows
    if seen != available.keys():
        raise ValueError("Часть корпуса не вошла в разбиение.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--output", type=Path, default=DEFAULT_SPLIT)
    args = parser.parse_args()
    manifest = split(args.corpus)
    if (
        args.output.exists()
        and json.loads(args.output.read_text(encoding="utf-8")) != manifest
    ):
        parser.error(
            "Разбиение уже заморожено. Для другого эксперимента укажите новый --output."
        )
    write_json(args.output, manifest)
    for name, entry in manifest["statistics"].items():
        print(
            f"{name} {sum(entry['examples'].values())} записей, {sum(entry['groups'].values())} групп"
        )


if __name__ == "__main__":
    main()
