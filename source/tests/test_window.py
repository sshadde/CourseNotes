import pytest
from PySide6.QtCore import Qt

from notes_app.notes import Note
from notes_app.storage import VaultStore
from notes_app.vault_notes import VaultNotes
from notes_app.window import NotesWindow


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    notes = VaultNotes.start(
        VaultStore(tmp_path / "notes.sqlite3"),
        "Пароль для проверки редактора",
        create=True,
    )
    for title, tag in (
        ("Расписание тренировок", "Спорт"),
        ("Расписание поездки", "Поездки"),
        ("Список покупок", "Покупки"),
        ("Лабораторная работа", "Учёба"),
        ("Конспект к экзамену", "Учёба"),
    ):
        draft = notes.create()
        notes.edit(Note(draft.id, title, "Тестовый текст", (tag,)))
        notes.save(draft.id)
    widget = NotesWindow(notes)
    monkeypatch.setattr(widget, "_confirm", lambda *_args: True)
    qtbot.addWidget(widget)
    widget.show()
    widget.activateWindow()
    qtbot.waitUntil(widget.isVisible)
    yield widget
    widget.close()
    notes.close()


def test_create_save_and_find_note_from_keyboard(window, qtbot):
    qtbot.keyClick(window.search, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
    assert window.title.hasFocus()
    window.title.setText("Зачётная заметка")
    window.body.setPlainText("Первая строка\nУникальный фрагмент заметки")
    assert "Черновик" in window.status.text()

    qtbot.keyClick(window.title, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert window.status.text() == "Сохранено на устройстве"
    qtbot.keyClick(window.title, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert window.search.hasFocus()
    window.search.setText("ФРАГМЕНТ ЗАМЕТКИ")

    assert window.note_list.count() == 1
    assert window.title.text() == "Зачётная заметка"
    assert window.body.toPlainText() == "Первая строка\nУникальный фрагмент заметки"
    window.search.setText("Нет такого текста")
    assert window.note_list.count() == 0
    assert window.empty.isVisible()


def test_edit_survives_switching_notes_and_tag_changes(window):
    initial_title = window.title.text()
    content = "Незавершённый конспект"
    window.body.setPlainText(content)
    window.tags.setText("Учёба, Семинар")
    window.note_list.setCurrentRow(1)
    assert window.title.text() != initial_title
    window.note_list.setCurrentRow(0)
    assert window.body.toPlainText() == content
    assert window.status.text() == "Черновик в памяти"
    window.save.click()

    index = window.tag_dropdown.findData("Семинар")
    assert index > 0
    window.tag_dropdown.setCurrentIndex(index)
    assert window.note_list.count() == 1
    assert window.title.text() == initial_title

    window.tags.clear()
    window.save.click()
    assert window.tag_dropdown.findData("Семинар") == -1


def test_filter_remains_accessible_in_compact_layout(window, qtbot):
    window.resize(850, 560)
    qtbot.waitUntil(window.tag_dropdown.isVisible)
    assert not window.sidebar.isVisible()
    window.tag_dropdown.setCurrentIndex(window.tag_dropdown.findData("Учёба"))
    assert window.note_list.count() == 2
    window.resize(1180, 720)
    qtbot.waitUntil(window.sidebar.isVisible)
    assert not window.tag_dropdown.isVisible()
    assert window.tag_list.currentItem().text().endswith("Учёба")


def test_cancel_and_confirm_delete(window, monkeypatch):
    window.body.setPlainText("Черновик")
    monkeypatch.setattr(window, "_confirm", lambda *_args: False)
    window._delete_note()
    assert window.note_list.count() == 5
    assert window.body.toPlainText() == "Черновик"

    monkeypatch.setattr(window, "_confirm", lambda *_args: True)
    window._delete_note()
    assert window.note_list.count() == 4
    assert not window.notes.list_notes("Черновик")
