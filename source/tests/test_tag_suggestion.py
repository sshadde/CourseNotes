import socket
from threading import Event

from notes_app import tag_suggestion
from notes_app.secure_window import SecureWindow
from notes_app.tag_model import TagModel

PASSWORD = "Локальный пароль для проверки ML"
STUDY_TEXT = "До четверга сдать отчёт по лабораторной и повторить деревья поиска"


def open_editor(qtbot, tmp_path):
    window = SecureWindow(tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.password.setText(PASSWORD)
    window.confirm_password.setText(PASSWORD)
    window.submit.click()
    qtbot.waitUntil(lambda: window.editor is not None, timeout=8000)
    window.editor._new_note()
    return window, window.editor


def request(widget, qtbot, message):
    widget.request_button.click()
    qtbot.waitUntil(lambda: widget.message.text() == message, timeout=15000)


def test_loaded_artifact_classifies_new_russian_examples():
    model = TagModel()
    cases = (
        ("", STUDY_TEXT, "Учёба"),
        (
            "В дорогу",
            "До выезда сохранить электронный билет на поезд и проверить пересадку в Воронеже.",
            "Поездки",
        ),
        (
            "В магазин",
            "Купить крупу, хлеб и зелень, сравнить цены упаковок.",
            "Покупки",
        ),
        (
            "Тренировка",
            "После разминки пробежать пять коротких отрезков и замерить темп.",
            "Спорт",
        ),
        ("", "", None),
        ("", "қыңһфщзщжъ", None),
    )
    for title, body, expected in cases:
        assert model.suggest(title, body) == expected
    # NFC для ё и обычная нормализация пробелов дают тот же результат.
    assert model.suggest("УчЕ\u0308бный отчёт", "\n  " + STUDY_TEXT.upper()) == "Учёба"


def test_editor_uses_real_model_without_network(qtbot, tmp_path, monkeypatch):
    attempted = []

    def offline(*_args, **_kwargs):
        attempted.append(True)
        raise OSError("Сеть закрыта тестом")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    window, editor = open_editor(qtbot, tmp_path)
    widget = editor.tag_suggestion
    request(widget, qtbot, tag_suggestion.NO_SUGGESTION)

    editor.body.setPlainText(STUDY_TEXT)
    editor.tags.setText("Мой тег")
    request(widget, qtbot, "Предложенный тег – Учёба")
    widget.reject_button.click()
    assert editor.tags.text() == "Мой тег"
    assert not widget.message.isVisible()

    request(widget, qtbot, "Предложенный тег – Учёба")
    widget.accept_button.click()
    assert editor.tags.text() == "Мой тег, Учёба"
    assert editor.notes.is_draft(editor.note_id)
    editor.save.click()
    assert editor.status.text() == "Сохранено на устройстве"
    assert editor.notes.get(editor.note_id).tags == ("Мой тег", "Учёба")

    editor.body.setPlainText("қыңһфщзщжъ")
    request(widget, qtbot, tag_suggestion.NO_SUGGESTION)
    assert editor.tags.text() == "Мой тег, Учёба"
    assert not attempted
    assert window.close()


def test_stale_suggestion_is_discarded_on_edit_and_lock(qtbot, tmp_path, monkeypatch):
    class PausedModel:
        def suggest(self, _title, _body):
            started.set()
            released.wait(5)
            finished.set()
            return "Учёба"

    model = PausedModel()
    monkeypatch.setattr(tag_suggestion, "_load_model", lambda: model)
    window, editor = open_editor(qtbot, tmp_path)
    widget = editor.tag_suggestion
    try:
        for clear_input in (
            lambda: editor.body.setPlainText("Обновлённый текст"),
            window.lock,
        ):
            started, released, finished = Event(), Event(), Event()
            editor.body.setPlainText(STUDY_TEXT)
            widget.request_button.click()
            qtbot.waitUntil(started.is_set, timeout=3000)
            clear_input()
            released.set()
            qtbot.waitUntil(finished.is_set, timeout=3000)
            qtbot.wait(30)
            if window.editor is not None:
                assert not widget.accept_button.isVisible()
                assert not widget.message.text()
                assert not editor.tags.text()
        assert window.editor is None
        assert window.access.isVisible()
    finally:
        released.set()
        window.close()


def test_manual_tags_work_when_model_is_unavailable(qtbot, tmp_path, monkeypatch):
    def missing():
        raise FileNotFoundError

    monkeypatch.setattr(tag_suggestion, "_load_model", missing)
    window, editor = open_editor(qtbot, tmp_path)
    editor.body.setPlainText(STUDY_TEXT)
    request(editor.tag_suggestion, qtbot, tag_suggestion.UNAVAILABLE)
    editor.tags.setText("Заметка")
    editor.save.click()
    assert editor.notes.get(editor.note_id).tags == ("Заметка",)
    assert window.close()
