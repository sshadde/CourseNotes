"""Замер интерфейса после прогрева локальной модели, без сетевых вызовов."""

import argparse
import math
import platform
import socket
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, perf_counter_ns, sleep
from unittest.mock import patch

from PySide6 import __version__ as qt_version
from PySide6.QtWidgets import QApplication

from notes_app.__main__ import _configure_app
from notes_app.storage import VaultStore
from notes_app.tag_suggestion import UNAVAILABLE
from notes_app.vault_notes import VaultNotes
from notes_app.window import NotesWindow

from .prepare import ROOT, write_json

SAMPLES = (
    "Сдать отчёт по лабораторной. Повторить деревья поиска и подготовить вопросы к защите.",
    "На поезде пересесть в Воронеже. Сохранить обратный билет, адрес гостиницы и схему вокзала.",
    "Нужны хлеб, рис и зелень. В магазине сравнить цены и проверить массу упаковки.",
    "После разминки пробежать короткие отрезки и держать привычный темп. Затем заминка.",
    "Около окна просохла земля. Протереть листья и записать показания датчика влажности.",
)
INPUT_LIMIT = 2048


def timed_request(app, widget) -> float:
    widget.invalidate()
    start = perf_counter_ns()
    widget.request_button.click()
    deadline = perf_counter() + 15
    while widget.message.text() == "Подбираем тег…":
        app.processEvents()
        if perf_counter() > deadline:
            raise RuntimeError("Интерфейс не показал результат за 15 секунд.")
        if widget.message.text() == "Подбираем тег…":
            sleep(0.0005)
    elapsed = (perf_counter_ns() - start) / 1_000_000
    if not widget.message.text() or widget.message.text() == UNAVAILABLE:
        raise RuntimeError("Модель не ответила.")
    return elapsed


def measure(app):
    attempted = []

    def offline(*_args, **_kwargs):
        attempted.append(True)
        raise OSError("Сеть закрыта для замера.")

    with TemporaryDirectory() as root:
        store = VaultStore(Path(root) / "notes.sqlite3")
        notes = VaultNotes.start(store, "Синтетический пароль замера", create=True)
        window = NotesWindow(notes, secure=True)
        window.show()
        window._new_note()
        widget = window.tag_suggestion
        try:
            with (
                patch.object(socket.socket, "connect", offline),
                patch.object(socket.socket, "connect_ex", offline),
                patch.object(socket, "getaddrinfo", offline),
            ):
                window.body.setPlainText(SAMPLES[0])
                warmup = timed_request(app, widget)
                runs = []
                for index in range(30):
                    text = SAMPLES[index % len(SAMPLES)]
                    block = (text + "\n").encode("utf-8")
                    body = (block * (INPUT_LIMIT // len(block) + 1))[:INPUT_LIMIT]
                    window.body.setPlainText(body.decode("utf-8", errors="ignore"))
                    runs.append(timed_request(app, widget))
        finally:
            window.close()
            notes.close()
    if attempted:
        raise RuntimeError("Во время сценария обнаружена попытка сетевого подключения.")
    ordered = sorted(runs)
    return {
        "os": platform.platform(),
        "processor": platform.processor(),
        "python": platform.python_version(),
        "pyside6": qt_version,
        "max_input_utf8_bytes": INPUT_LIMIT,
        "warmup_ms_excluded": round(warmup, 3),
        "repetitions": len(runs),
        "median_ms": round(median(runs), 3),
        "p95_nearest_rank_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
        "raw_ms": [round(value, 3) for value in runs],
        "network_connection_and_dns_calls": len(attempted),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "ml" / "tag-latency.json")
    args = parser.parse_args()
    app = QApplication([])
    _configure_app(app)
    results = measure(app)
    write_json(args.output, results)
    print(f"Медиана {results['median_ms']} мс, p95 {results['p95_nearest_rank_ms']} мс")


if __name__ == "__main__":
    main()
