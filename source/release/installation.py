"""Проверка установленного клиента на временном профиле."""

import json
import os
import socket
import sys
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from notes_app import local_sync, pairing, secure_window
from notes_app.__main__ import _configure_app
from notes_app.errors import VaultError
from notes_app.profile_picker import ProfilePicker
from notes_app.secure_window import SecureWindow
from notes_app.tag_model import DEFAULT_MODEL

PASSWORD = "Временный пароль проверки выпуска"
CASES = (
    ("До четверга сдать отчёт по лабораторной и повторить деревья поиска", "Учёба"),
    (
        "До выезда сохранить электронный билет на поезд и проверить пересадку в Воронеже.",
        "Поездки",
    ),
    ("Купить крупу, хлеб и зелень, сравнить цены упаковок.", "Покупки"),
    ("После разминки пробежать пять коротких отрезков и замерить темп.", "Спорт"),
    ("қыңһфщзщжъ", None),
)


def wait_until(app, predicate, *, timeout=15) -> None:
    deadline = monotonic() + timeout
    while not predicate():
        app.processEvents()
        if monotonic() > deadline:
            raise TimeoutError("Окно не достигло ожидаемого состояния.")
        sleep(0.005)


def shortcut(widget, key) -> None:
    widget.setFocus()
    QTest.keyClick(widget, key, Qt.KeyboardModifier.ControlModifier)


def capture(window, directory: Path, filename: str) -> None:
    if not window.grab().save(str(directory / filename)):
        raise OSError("Не удалось сохранить снимок проверки.")


def open_session(app, window, *, create=False) -> None:
    window.password.setText(PASSWORD)
    if create:
        window.confirm_password.setText(PASSWORD)
    QTest.keyClick(window.password, Qt.Key.Key_Return)
    wait_until(app, lambda: window.editor is not None)


def check_suggestions(app, editor) -> list:
    widget = editor.tag_suggestion
    answers = []
    for body, expected in CASES:
        editor.body.setPlainText(body)
        widget.request_button.click()
        wait_until(
            app,
            lambda: (
                widget.request_button.isEnabled() or widget.accept_button.isVisible()
            ),
        )
        shown = widget.message.text()
        target = (
            f"Предложенный тег – {expected}"
            if expected
            else "Недостаточно данных для подсказки"
        )
        assert shown == target, shown
        assert not editor.tags.text()
        answers.append(expected)
    editor.body.setPlainText(CASES[0][0])
    widget.request_button.click()
    wait_until(app, widget.accept_button.isVisible)
    return answers


def run_check(app, output: Path, profile: Path) -> dict:
    window = SecureWindow(profile)
    window.resize(1280, 700)
    window.show()
    window.activateWindow()
    app.processEvents()
    assert not window.windowIcon().pixmap(16, 16).isNull()
    capture(window, output, "01-create.png")
    try:
        open_session(app, window, create=True)
        editor = window.editor
        shortcut(editor.search, Qt.Key.Key_N)
        assert editor.note_id is not None
        answers = check_suggestions(app, editor)
        controls = [
            editor.title,
            editor.body,
            editor.tags,
            editor.search,
            editor.save,
            editor.tag_suggestion.accept_button,
            editor.tag_suggestion.reject_button,
        ]
        for control in controls:
            assert control.isVisible()
            assert window.rect().contains(
                QRect(control.mapTo(window, QPoint()), control.size())
            )
        frame = window.frameSize()
        capture(window, output, "02-tag.png")
        editor.tag_suggestion.accept_button.click()
        shortcut(editor.tags, Qt.Key.Key_S)
        assert editor.status.text() == "Сохранено на устройстве"
        shortcut(editor.body, Qt.Key.Key_F)
        assert editor.search.hasFocus()
        editor.search.setText("ДЕРЕВЬЯ")
        assert editor.note_list.count() == 1
        capture(window, output, "03-search.png")
        shortcut(editor.search, Qt.Key.Key_L)
        assert window.editor is None and window.access.isVisible()
        capture(window, output, "04-locked.png")

        before = (profile / "notes.sqlite3").read_bytes()
        window.password.setText("Неверный пароль учебного теста")
        window.submit.click()
        wait_until(app, lambda: window._job is None)
        assert (
            window.editor is None and (profile / "notes.sqlite3").read_bytes() == before
        )
    finally:
        window.close()

    reopen = SecureWindow(profile)
    reopen.show()
    try:
        open_session(app, reopen)
        assert reopen.editor.body.toPlainText() == CASES[0][0]
        assert reopen.editor.tags.text() == "Учёба"
        screen = reopen.screen()
        return {
            "ok": True,
            "python_frozen": bool(getattr(sys, "frozen", False)),
            "editor_window_icon": True,
            "qt_platform": QApplication.platformName(),
            "device_pixel_ratio": screen.devicePixelRatio(),
            "screen_logical_pixels": [screen.size().width(), screen.size().height()],
            "model_sha256": sha256(DEFAULT_MODEL.read_bytes()).hexdigest(),
            "model_answers": answers,
            "keyboard": ["Ctrl+N", "Ctrl+S", "Ctrl+F", "Ctrl+L"],
            "frame_logical_pixels": [frame.width(), frame.height()],
            "primary_controls_inside_window": True,
            "reopen": True,
            "wrong_password_unchanged": True,
        }
    finally:
        reopen.close()


def check_profile_picker(app, output: Path, data: Path) -> dict:
    keys = {}
    invitation = data / "device.notesinvite"
    host = os.environ.get("COURSE_NOTES_VERIFY_LAN")

    def get_existing_key(device_id):
        if device_id not in keys:
            raise VaultError("Ключ ещё не сохранён.")
        return keys[device_id]

    def pick_address(_parent, _title, _label, choices, *_options):
        if host is None:
            return choices[0], True
        return next(choice for choice in choices if choice.endswith(f" · {host}")), True

    with (
        patch.object(local_sync, "set_token", keys.__setitem__),
        patch.object(local_sync, "get_token", keys.__getitem__),
        patch.object(local_sync, "remove_token", keys.__delitem__),
        patch.object(secure_window, "get_token", keys.__getitem__),
        patch.object(pairing, "get_token", get_existing_key),
        patch.object(pairing, "set_token", keys.__setitem__),
        patch.object(pairing, "remove_token", keys.__delitem__),
        patch.object(QInputDialog, "getText", return_value=("Ноутбук", True)),
        patch.object(QInputDialog, "getItem", side_effect=pick_address),
        patch.object(
            QFileDialog, "getSaveFileName", return_value=(str(invitation), "")
        ),
        patch.object(
            QFileDialog, "getOpenFileName", return_value=(str(invitation), "")
        ),
    ):
        picker = ProfilePicker(data, idle_ms=300_000)
        receiver = (
            ProfilePicker(data.parent / "Второе устройство", idle_ms=300_000)
            if host
            else picker
        )
        picker.show()
        receiver.show()
        try:
            app.processEvents()
            assert not picker.windowIcon().pixmap(16, 16).isNull()
            capture(picker, output, "05-profiles.png")
            picker._open_selected()
            a = picker.windows[(data / "profile").resolve()]
            assert a.isVisible() and not (a.isMaximized() or a.isFullScreen())
            open_session(app, a, create=True)
            a.editor._new_note()
            a.editor.title.setText("Обмен заметками")
            a.editor.body.setPlainText("Заметка из профиля А")
            a.editor.save.click()
            picker.enable_sync.trigger()
            wait_until(app, lambda: bool(picker.services), timeout=30)
            service = next(iter(picker.services.values()))
            wait_until(app, lambda: service.header_ready)
            capture(picker, output, "06-sync-enabled.png")
            picker.invite_device.trigger()
            wait_until(app, lambda: picker.invitation_job is None, timeout=30)
            assert invitation.is_file(), picker.profile_status.text()
            receiver.join_vault.trigger()
            b = receiver.windows[(receiver.profiles_dir / "Ноутбук").resolve()]
            assert b.isVisible() and not (b.isMaximized() or b.isFullScreen())
            open_session(app, b)
            wait_until(
                app, lambda: b.editor.body.toPlainText() == "Заметка из профиля А"
            )
            assert (
                a.editor.notes.sync.state().device_id
                != b.editor.notes.sync.state().device_id
            )
            b.editor.body.setPlainText("Правка из второго клиента")
            b.editor.save.click()
            wait_until(
                app, lambda: a.editor.body.toPlainText() == "Правка из второго клиента"
            )
            process = service.process
            network_process = service.network.process if host else None
            if host:
                assert b.connection.origin.startswith(f"https://{host}:")
                assert not receiver.services
        finally:
            if picker.invitation_job is not None:
                picker.invitation_job.wait()
                wait_until(app, lambda: picker.invitation_job is None)
            for job in list(picker.jobs.values()):
                job.wait()
            wait_until(app, lambda: not picker.jobs)
            if receiver is not picker:
                assert receiver.close()
            assert picker.close()
        assert process.poll() is not None
        assert network_process is None or network_process.poll() is not None
    return {
        "separate_profiles": True,
        "profiles_window_icon": True,
        "editors_opened_in_normal_windows": True,
        "note_received_over_https": True,
        "invitation_imported": True,
        "note_returned_over_https": True,
        "lan_listener": host is not None,
        "service_stopped": True,
    }


def verify_installation(report: Path) -> int:
    report = report.absolute()
    report.parent.mkdir(parents=True, exist_ok=True)
    attempts = []

    def offline(*_args, **_kwargs):
        attempts.append(True)
        raise OSError("Сеть закрыта для проверки установки.")

    app = QApplication([])
    _configure_app(app)
    try:
        with TemporaryDirectory(prefix="CourseNotes-") as root:
            with ExitStack() as stack:
                stack.enter_context(patch.object(socket.socket, "connect", offline))
                stack.enter_context(patch.object(socket.socket, "connect_ex", offline))
                stack.enter_context(patch.object(socket, "getaddrinfo", offline))
                result = run_check(app, report.parent, Path(root) / "Профиль проверки")
                assert not attempts, (
                    "Приложение пыталось установить сетевое соединение."
                )
            result["profile_picker"] = check_profile_picker(
                app, report.parent, Path(root) / "Профили"
            )
    except (AssertionError, OSError, RuntimeError, KeyError) as error:
        result = {"ok": False, "error": str(error), "type": type(error).__name__}
    result["network_calls"] = len(attempts)
    report.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0 if result["ok"] else 1
