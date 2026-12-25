"""График исходных измерений."""

import argparse
import json
from pathlib import Path

from matplotlib import use

use("Agg")
from matplotlib import pyplot as plt

SERIES = (
    ("search_1000_notes_2048_bytes", "Поиск | 1 000 записей", 300),
    ("save_note_10240_bytes", "Локальное сохранение | 10 КиБ", 500),
    ("unlock_1000_notes", "Разблокировка | 1 000 записей", None),
    ("sync_10_edits_2048_bytes", "Обмен | 10 правок", 5000),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, default=Path("build/test-results/acceptance.json")
    )
    parser.add_argument("--output", type=Path, default=Path("build/test-results/latency.png"))
    args = parser.parse_args()
    measured = json.loads(args.input.read_text(encoding="utf-8"))
    figure, panels = plt.subplots(2, 2, figsize=(10.5, 6.2), layout="constrained")
    figure.suptitle("Время отклика на локальном стенде Windows", weight="bold")
    for axis, (key, title, target) in zip(panels.flat, SERIES, strict=True):
        result = measured[key]
        samples = result["raw_ms"]
        p95 = result["p95_nearest_rank_ms"]
        axis.plot(
            range(1, len(samples) + 1),
            samples,
            color="#246b9c",
            alpha=0.8,
            marker=".",
            linewidth=1,
        )
        axis.axhline(p95, color="#435162", linestyle="--", linewidth=1.1)
        text = f"p95 {p95:,.1f} мс".replace(",", " ").replace(".", ",")
        if target is not None:
            text += f"  ·  критерий ≤ {target:,} мс".replace(",", " ")
        axis.set_title(f"{title}\n{text}", fontsize=10)
        axis.set(xlabel="Номер прогона", ylabel="мс")
        axis.grid(axis="y", alpha=0.25)
        axis.spines[["top", "right"]].set_visible(False)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    figure.savefig(args.output, dpi=145)
    plt.close(figure)


if __name__ == "__main__":
    main()
