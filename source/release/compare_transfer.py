"""Парный замер переноса десяти подготовленных правок через интерфейс Qt."""

import argparse
import json
import os
import platform
from contextlib import ExitStack
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from PySide6 import __version__ as qt_version
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from notes_app.__main__ import _configure_app
from notes_app.secure_window import SecureWindow
from notes_app.sync_transport import Transport

from .benchmark import save, sized, wait
from .stand import temporary_server

NOTES = 10
PAIRS = 5
SCREEN = (1366, 768)
PASSWORD = "Условный пароль учебного стенда сравнения"
CONTROL = Qt.KeyboardModifier.ControlModifier
LEFT = Qt.MouseButton.LeftButton
KEY = Qt.Key


def values(index, revision):
    return (
        f"NOTE-{index:02d} Редакция {revision}",
        sized(f"Учебная запись {index}, редакция {revision}", 2048),
        ("Учёба", f"Группа {revision}"),
    )


def snapshot(window):
    return sorted(
        (note.title, note.body, note.tags) for note in window.editor.notes.list_notes()
    )


def expected(revision):
    return [values(index, revision) for index in range(1, NOTES + 1)]


def launch(app, stack, path, *, connection=None, ca=None, join=False):
    window = SecureWindow(path, connection=connection, ca=ca, join=join)
    stack.callback(window.close)
    window.show()
    window.password.setText(PASSWORD)
    if not join:
        window.confirm_password.setText(PASSWORD)
    window.submit.click()
    wait(app, lambda: window.editor is not None and window._job is None)
    return window


def idle(window):
    controller = window.sync_controller
    return controller.iterator is None and not controller.running_request


def put_revision(window, revision):
    notes = window.editor.notes
    by_key = {note.title.split()[0]: note.id for note in notes.list_notes()}
    for index in range(1, NOTES + 1):
        save(notes, *values(index, revision), note_id=by_key.get(f"NOTE-{index:02d}"))
    window.editor.refresh_from_sync()
    assert snapshot(window) == expected(revision)


class Input:
    """Считает жесты интерфейса. Ввод одного поискового запроса считается одним."""

    def __init__(self):
        self.actions = 0

    def click(self, widget, position=None):
        if position is None:
            position = widget.rect().center()
        QTest.mouseClick(widget, LEFT, pos=position)
        self.actions += 1

    def shortcut(self, widget, key):
        QTest.keyClick(widget, key, CONTROL)
        self.actions += 1

    def find(self, editor, query):
        self.click(editor.search)
        self.shortcut(editor.search, KEY.Key_A)
        QTest.keyClicks(editor.search, query)
        self.actions += 1
        assert editor.note_list.count() == 1, (query, editor.search.text())
        item = editor.note_list.item(0)
        self.click(
            editor.note_list.viewport(), editor.note_list.visualItemRect(item).center()
        )
        assert editor.title.text().startswith(query + " ")

    def copy_field(self, source, target):
        self.click(source)
        self.shortcut(source, KEY.Key_A)
        self.shortcut(source, KEY.Key_C)
        self.click(target)
        self.shortcut(target, KEY.Key_A)
        self.shortcut(target, KEY.Key_V)


def result(window, revision, start, actions):
    observed = snapshot(window)
    elapsed = round((perf_counter() - start) * 1000, 3)
    target = expected(revision)
    keys = [title.split()[0] for title, _, _ in observed]
    missing = len(set(title.split()[0] for title, _, _ in target) - set(keys))
    duplicates = len(keys) - len(set(keys))
    exact = sum(item in observed for item in target)
    assert observed == target
    return {
        "elapsed_ms": elapsed,
        "actions": actions,
        "matching_notes": exact,
        "missing_notes": missing,
        "duplicates": duplicates,
    }


def manual_run(a, b, revision):
    put_revision(a, revision)
    assert snapshot(b) == expected(revision - 1)
    actions = Input()
    start = perf_counter()
    for index in range(1, NOTES + 1):
        key = f"NOTE-{index:02d}"
        actions.find(a.editor, key)
        actions.find(b.editor, key)
        for field in ("title", "body", "tags"):
            actions.copy_field(getattr(a.editor, field), getattr(b.editor, field))
        actions.click(b.editor.save)
        assert not b.editor.save.isEnabled(), (key, b.editor.status.text())
    return result(b, revision, start, actions.actions)


def automatic_run(app, a, b, revision):
    assert snapshot(b) == expected(revision - 1)
    assert a.sync_controller.paused
    put_revision(a, revision)
    assert a.editor.notes.sync.state().queued == NOTES
    # Начинаем после штатной проверки Б. Его следующий опрос запускает таймер Qt.
    wait(app, lambda: idle(b) and b.sync_controller.timer.isActive())
    b.sync_controller.timer.start(3000)
    actions = Input()
    start = perf_counter()
    actions.click(a.editor.sync_pause)
    wait(app, lambda: snapshot(b) == expected(revision))
    measurement = result(b, revision, start, actions.actions)
    wait(app, lambda: idle(a) and not a.editor.notes.sync.state().queued)
    a.editor.sync_pause.click()
    return measurement


def check_retry(app, a, b, revision):
    controller = a.sync_controller
    good_transport = controller.transport
    a.editor.sync_pause.click()
    wait(app, lambda: idle(a))
    a.editor.sync_pause.click()
    assert controller.paused
    put_revision(a, revision)
    controller.transport = Transport(good_transport.connection, good_transport._token)
    a.editor.sync_pause.click()
    wait(app, lambda: a.editor.sync_retry.isVisible() and idle(a))
    failure_status = a.editor.sync_status.text()
    assert "TLS" in failure_status
    assert a.editor.notes.sync.state().queued == NOTES
    retry_label = a.editor.sync_retry.text()
    controller.transport = good_transport
    a.editor.sync_retry.click()
    wait(
        app,
        lambda: (
            not a.editor.sync_retry.isVisible()
            and "Обмен выполнен" in a.editor.sync_status.text()
            and snapshot(b) == expected(revision)
        ),
    )
    assert a.editor.notes.sync.state().queued == 0
    return {
        "scenario": "temporary profile with untrusted test CA, then trusted transport",
        "error": failure_status,
        "retry_button": retry_label,
        "final_status": a.editor.sync_status.text(),
        "queue_preserved": NOTES,
        "matching_notes_after_retry": len(snapshot(b)),
    }


def check_screen(app, window):
    screen = app.primaryScreen()
    assert tuple(screen.size().toTuple()) == SCREEN
    assert screen.devicePixelRatio() == 1
    window.resize(*SCREEN)
    app.processEvents()
    editor = window.editor
    visible = {
        "search": editor.search,
        "notes": editor.note_list,
        "title": editor.title,
        "body": editor.body,
        "tags": editor.tags,
        "save": editor.save,
    }
    for name, widget in visible.items():
        first = widget.mapTo(window, QPoint(0, 0))
        last = first + widget.rect().bottomRight()
        assert widget.isVisible() and window.rect().contains(first), name
        assert window.rect().contains(last), name
    window.activateWindow()
    editor.search.setFocus()
    app.processEvents()
    QTest.keyClick(editor.search, KEY.Key_N, CONTROL)
    assert editor.title.hasFocus()
    editor.title.setText("Проверка экрана")
    QTest.keyClick(editor.title, KEY.Key_S, CONTROL)
    assert editor.status.text() == "Сохранено на устройстве"
    QTest.keyClick(editor.title, KEY.Key_F, CONTROL)
    assert editor.search.hasFocus()
    QTest.keyClick(editor.search, KEY.Key_L, CONTROL)
    wait(app, lambda: window.editor is None)
    return {
        "platform": app.platformName(),
        "screen_logical_pixels": list(screen.size().toTuple()),
        "device_pixel_ratio": screen.devicePixelRatio(),
        "window_client_logical_pixels": list(window.size().toTuple()),
        "visible_controls": list(visible),
        "shortcuts": ["Ctrl+N", "Ctrl+S", "Ctrl+F", "Ctrl+L"],
        "physical_display_checked": False,
    }


def run(app, root):
    results = []
    with temporary_server(root, None) as transports, ExitStack() as stack:
        first, second = transports
        tokens = {t.connection.device_id: t._token for t in transports}
        stack.enter_context(
            patch("notes_app.secure_window.get_token", tokens.__getitem__)
        )
        manual_a = launch(app, stack, root / "manual-a")
        manual_b = launch(app, stack, root / "manual-b")
        auto_a = launch(
            app,
            stack,
            root / "auto-a",
            connection=first.connection,
            ca=root / "tls" / "ca.pem",
        )
        wait(
            app,
            lambda: (
                idle(auto_a) and "Обмен выполнен" in auto_a.editor.sync_status.text()
            ),
        )
        auto_a.editor.sync_pause.click()
        for window in (manual_a, manual_b, auto_a):
            put_revision(window, 0)
        auto_a.editor.sync_pause.click()
        wait(app, lambda: idle(auto_a) and not auto_a.editor.notes.sync.state().queued)
        auto_b = launch(
            app,
            stack,
            root / "auto-b",
            connection=second.connection,
            ca=root / "tls" / "ca.pem",
            join=True,
        )
        wait(app, lambda: snapshot(auto_b) == expected(0))
        auto_a.editor.sync_pause.click()
        methods = {
            "manual": lambda revision: manual_run(manual_a, manual_b, revision),
            "automatic": lambda revision: automatic_run(app, auto_a, auto_b, revision),
        }
        for revision in range(1, PAIRS + 2):
            order = ["manual", "automatic"] if revision % 2 else ["automatic", "manual"]
            pair = {"revision": revision, "warmup": revision == 1, "order": order}
            for mode in order:
                pair[mode] = methods[mode](revision)
            results.append(pair)
        retry = check_retry(app, auto_a, auto_b, PAIRS + 2)
        screen = check_screen(app, manual_b)
    return results, retry, screen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, default=Path.cwd())
    options = parser.parse_args()
    output = options.output.resolve()
    with TemporaryDirectory(
        prefix=".transfer-", dir=options.work_root.resolve()
    ) as directory:
        root = Path(directory)
        config = root / "screen.json"
        config.write_text(
            json.dumps(
                {
                    "screens": [
                        {
                            "name": "CourseNotes test",
                            "x": 0,
                            "y": 0,
                            "width": SCREEN[0],
                            "height": SCREEN[1],
                            "dpr": 1.0,
                            "logicalDpi": 96,
                            "logicalBaseDpi": 96,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        relative_config = Path(os.path.relpath(config, Path.cwd())).as_posix()
        os.environ["QT_QPA_PLATFORM"] = "offscreen:configfile=" + relative_config
        os.environ["QT_SCALE_FACTOR"] = "1"
        app = QApplication([])
        _configure_app(app)
        pairs, retry, screen = run(app, root)
    summary = {}
    for mode in ("manual", "automatic"):
        readings = [pair[mode] for pair in pairs if not pair["warmup"]]
        times = [reading["elapsed_ms"] for reading in readings]
        summary[mode] = {
            "median_ms": round(median(times), 3),
            "min_ms": min(times),
            "max_ms": max(times),
            "actions_per_run": sorted({reading["actions"] for reading in readings}),
            "matching_notes_per_run": sorted(
                {reading["matching_notes"] for reading in readings}
            ),
        }
    payload = {
        "environment": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "qt": qt_version,
            "server": "packaged source code, HTTPS loopback",
        },
        "design": {
            "notes": NOTES,
            "body_bytes_each": 2048,
            "warmup_pairs": 1,
            "measured_pairs": PAIRS,
            "receiver_poll_ms": 3000,
            "input": "scripted UI, no reading or human reaction time",
        },
        "summary": summary,
        "paired_readings": pairs,
        "FR-15": retry,
        "NFR-06": screen,
    }
    output.parent.mkdir(exist_ok=True, parents=True)
    with output.open("x", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(
        json.dumps(
            {"summary": summary, "FR-15": retry, "NFR-06": screen},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
