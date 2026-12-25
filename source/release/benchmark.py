"""Приёмочные замеры редактора и обмена на изолированном стенде Windows."""

import argparse
import json
import math
import platform
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, perf_counter_ns, sleep
from unittest.mock import patch

from PySide6 import __version__ as qt_version
from PySide6.QtWidgets import QApplication

from notes_app.__main__ import _configure_app
from notes_app.notes import Note
from notes_app.secure_window import SecureWindow
from notes_app.storage import VaultStore
from notes_app.sync_controller import SyncController
from notes_app.sync_engine import cycle, open_remote_header
from notes_app.sync_transport import Request
from notes_app.vault_notes import VaultNotes
from notes_app.window import NotesWindow

from .stand import temporary_server

RUNS = 30
WARMUPS = 3
PASSWORD = "Изолированный пароль приёмки"
MARKERS = (
    "Закрытая тема 33918",
    "Закрытый текст 55182",
    "Закрытый тег 88241",
    PASSWORD,
)


def sized(text: str, size: int) -> str:
    return text + "\n" + "x" * (size - len(text.encode("utf-8")) - 1)


def milliseconds(start) -> float:
    return (perf_counter_ns() - start) / 1_000_000


def wait(app, predicate, *, on_wait=None):
    until = perf_counter() + 15
    while not predicate():
        if on_wait:
            on_wait()
        app.processEvents()
        if perf_counter() >= until:
            raise TimeoutError("Не получен ожидаемый результат замера.")
        sleep(0.001)


def statistics(samples: list[float]) -> dict:
    kept = samples[WARMUPS:]
    ordered = sorted(kept)
    return {
        "warmup_ms_excluded": [round(x, 3) for x in samples[:WARMUPS]],
        "count": len(kept),
        "median_ms": round(median(kept), 3),
        "p95_nearest_rank_ms": round(ordered[math.ceil(0.95 * len(kept)) - 1], 3),
        "max_ms": round(ordered[-1], 3),
        "raw_ms": [round(x, 3) for x in kept],
    }


def save(notes, title, body, tags=(), note_id=None):
    text = Note(note_id or notes.create().id, title, body, tags)
    notes.edit(text)
    notes.save(text.id)
    return text.id


def run_local(app, path: Path) -> dict:
    store = VaultStore(path / "notes.sqlite3")
    initial = VaultNotes.start(store, PASSWORD, create=True)
    for index in range(1000):
        save(
            initial,
            f"Архивная заметка {index}",
            sized(
                f"{MARKERS[1]} группа{index % 10}клапан позиция{index:04d}срез",
                2048,
            ),
            (f"Тема {index % 12}",),
        )
    initial.close()
    window = SecureWindow(path)
    window.show()
    unlock, search, saves = [], [], []
    try:
        for _ in range(RUNS + WARMUPS):
            window.password.setText(PASSWORD)
            start = perf_counter_ns()
            window.submit.click()
            wait(app, lambda: window.editor is not None and window._job is None)
            unlock.append(milliseconds(start))
            assert window.editor.note_list.count() == 1000
            window.lock()

        window.password.setText(PASSWORD)
        window.submit.click()
        wait(app, lambda: window.editor is not None and window._job is None)
        editor = window.editor
        for index in range(RUNS + WARMUPS):
            if index % 3 == 0:
                query, count = f"позиция{index:04d}срез", 1
            elif index % 3 == 1:
                query, count = f"группа{index % 10}клапан", 100
            else:
                query, count = f"нет-совпадений-{index}", 0
            start = perf_counter_ns()
            editor.search.setText(query)
            assert editor.note_list.count() == count
            search.append(milliseconds(start))

        editor._new_note()
        editor.title.setText(MARKERS[0])
        editor.tags.setText(MARKERS[2])
        for index in range(RUNS + WARMUPS):
            editor.body.setPlainText(sized(f"{MARKERS[1]} правка {index}", 10240))
            start = perf_counter_ns()
            editor.save.click()
            assert editor.status.text() == "Сохранено на устройстве"
            saves.append(milliseconds(start))
    finally:
        window.close()
    return {
        "search_1000_notes_2048_bytes": statistics(search),
        "save_note_10240_bytes": statistics(saves),
        "unlock_1000_notes": statistics(unlock),
    }


def direct_cycle(notes, transport):
    runner = cycle(notes, transport.connection)
    try:
        request = next(runner)
        while True:
            request = runner.send(transport.send(request))
    except StopIteration:
        pass
    finally:
        runner.close()


def run_sync(app, root: Path, transports) -> dict:
    first, second = transports
    a = VaultNotes.start(
        VaultStore(root / "Профиль A" / "notes.sqlite3"),
        PASSWORD,
        create=True,
        vault_id=first.connection.vault_id,
    )
    identities = [
        save(a, MARKERS[0], sized(MARKERS[1], 2048), (MARKERS[2],)) for _ in range(10)
    ]
    direct_cycle(a, first)
    remote = open_remote_header(
        second.connection, second.send(Request("GET", "header"))
    )
    b = VaultNotes.start(
        VaultStore(root / "Профиль Б" / "notes.sqlite3"),
        PASSWORD,
        create=True,
        attached_header=remote,
    )
    b.sync.bind(second.connection.origin, second.connection.device_id)
    direct_cycle(b, second)

    window = NotesWindow(b)
    window.show()
    sender = SyncController(a, first, window)
    receiver = SyncController(b, second, window)
    disruptions = []
    samples = []

    for controller in (sender, receiver):
        controller.changed.connect(
            lambda message, _queue, _conflicts, _paused, blocked, _time: (
                disruptions.append(message) if blocked else None
            )
        )

    def refresh(*_args):
        if b.collection_changed:
            window.refresh_from_sync()
            b.collection_changed = False

    receiver.changed.connect(refresh)
    try:
        for index in range(RUNS + WARMUPS):
            marker = f"прогон-{index:03d}-обмен"
            for identity in identities:
                save(
                    a,
                    MARKERS[0],
                    sized(f"{MARKERS[1]} {marker}", 2048),
                    (MARKERS[2],),
                    identity,
                )
            window.search.setText(marker)
            assert window.note_list.count() == 0
            start = perf_counter_ns()
            sender.start()
            next_poll = perf_counter()

            def poll():
                nonlocal next_poll
                if disruptions:
                    raise RuntimeError(disruptions[0])
                if perf_counter() >= next_poll:
                    receiver.start()
                    next_poll = perf_counter() + 0.1

            wait(app, lambda: window.note_list.count() == 10, on_wait=poll)
            samples.append(milliseconds(start))
            wait(app, lambda: not (sender.running_request or receiver.running_request))
            sender.timer.stop()
            receiver.timer.stop()
            assert a.sync.state().queued == 0
            assert {note.id for note in b.list_notes(marker)} == set(identities)
    finally:
        sender.stop()
        receiver.stop()
        window.close()
        a.close()
        b.close()
    return {"sync_10_edits_2048_bytes": statistics(samples)}


def private_file_checks(root: Path) -> list:
    checked = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or (
            ".sqlite3" not in path.name and path.suffix != ".log"
        ):
            continue
        data = path.read_bytes()
        for marker in MARKERS:
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert marker.encode(encoding) not in data, str(path.relative_to(root))
        checked.append({"file": path.relative_to(root).as_posix(), "bytes": len(data)})
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-exe", type=Path)
    parser.add_argument(
        "--output", type=Path, default=Path("build/test-results/acceptance.json")
    )
    args = parser.parse_args()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _configure_app(app)
    attempted = []

    def offline(*_args, **_kwargs):
        attempted.append(True)
        raise OSError("Сетевые вызовы в локальном замере отключены.")

    revision = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], text=True
    ).strip()
    with TemporaryDirectory(prefix="CourseNotes-acceptance-") as directory:
        root = Path(directory)
        with (
            patch.object(socket.socket, "connect", offline),
            patch.object(socket.socket, "connect_ex", offline),
            patch.object(socket, "getaddrinfo", offline),
        ):
            results = run_local(app, root / "Локальный профиль")
        assert not attempted
        with temporary_server(root, args.server_exe) as transports:
            results.update(run_sync(app, root, transports))
        results["private_fields_scan"] = private_file_checks(root)

    results["environment"] = {
        "os": platform.platform(),
        "processor": platform.processor(),
        "python": sys.version.split()[0],
        "pyside6": qt_version,
        "sqlite": sqlite3.sqlite_version,
        "qt_platform": QApplication.platformName(),
        "git_base_revision": revision,
        "packaged_server": bool(args.server_exe),
        "receiver_poll_interval_ms": 100,
        "local_network_calls": len(attempted),
    }
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for name, result in results.items():
        if isinstance(result, dict) and "p95_nearest_rank_ms" in result:
            print(f"{name}: p95 {result['p95_nearest_rank_ms']} мс")


if __name__ == "__main__":
    main()
