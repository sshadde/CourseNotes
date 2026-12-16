from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from notes_app.errors import VaultError
from notes_app.secure_window import SecureWindow

PASSWORD = "Проверка доступа 418"


def open_session(window, qtbot, *, create=False):
    window.password.setText(PASSWORD)
    if create:
        window.confirm_password.setText(PASSWORD)
    window.submit.click()
    qtbot.waitUntil(
        lambda: window.editor is not None and window._job is None, timeout=8000
    )


def make_window(qtbot, path, **options):
    window = SecureWindow(path, **options)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    return window


def test_manual_lock_wrong_password_and_reopen_in_new_window(qtbot, tmp_path):
    first = make_window(qtbot, tmp_path)
    open_session(first, qtbot, create=True)
    editor = first.editor
    qtbot.keyClick(editor.search, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
    editor.title.setText("Семинар")
    editor.body.setPlainText("Тестовая строка техникой поиск")
    editor.tags.setText("Учёба")
    qtbot.keyClick(editor.title, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert editor.status.text() == "Сохранено на устройстве"
    editor.search.setText("ТЕХНИКОЙ")
    assert editor.note_list.count() == 1
    qtbot.keyClick(editor.search, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
    assert first.editor is None and first.access.isVisible()
    assert not editor.title.text() and not editor.body.toPlainText()
    assert not editor.search.text() and editor.note_list.count() == 0
    assert not editor.body.document().isUndoAvailable()

    first.password.setText("неправильный тестовый")
    first.submit.click()
    qtbot.waitUntil(lambda: first._job is None, timeout=8000)
    assert "Неверный пароль" in first.access_message.text()
    assert first.editor is None
    assert first.close()

    second = make_window(qtbot, tmp_path)
    open_session(second, qtbot)
    second.editor.search.setText("ТЕХНИКОЙ")
    assert second.editor.note_list.count() == 1
    assert second.editor.title.text() == "Семинар"
    assert second.editor.body.toPlainText() == "Тестовая строка техникой поиск"
    assert second.close()


def test_idle_lock_and_restores_unsaved_draft(qtbot, tmp_path):
    window = make_window(qtbot, tmp_path, idle_ms=900)
    open_session(window, qtbot, create=True)
    editor = window.editor
    editor._new_note()
    editor.title.setText("Черновик из редактора")
    editor.body.setPlainText("Эта правка не была сохранена как заметка.")
    qtbot.waitUntil(lambda: window.editor is None, timeout=5000)
    assert window.access.isVisible()
    open_session(window, qtbot)
    assert window.editor.title.text() == "Черновик из редактора"
    assert (
        window.editor.body.toPlainText() == "Эта правка не была сохранена как заметка."
    )
    assert window.editor.save.isEnabled()
    assert window.close()


def test_failed_disk_write_blocks_manual_lock_and_auto_lock_recovers(
    qtbot, tmp_path, monkeypatch
):
    window = make_window(qtbot, tmp_path)
    open_session(window, qtbot, create=True)
    window.editor._new_note()
    window.editor.title.setText("Черновик при сбое")
    window.editor.body.setPlainText("Ввод сохранился в зашифрованном резерве.")

    def unavailable(*_args):
        raise VaultError("Синтетический сбой записи.")

    with monkeypatch.context() as transient:
        transient.setattr(window.store, "store_drafts", unavailable)
        window.lock()
        assert window.editor is not None
        assert (
            window.editor.body.toPlainText()
            == "Ввод сохранился в зашифрованном резерве."
        )
        window._automatic_lock()
        assert window.editor is None
        assert window._recovery

    open_session(window, qtbot)
    assert window.editor.title.text() == "Черновик при сбое"
    assert not window._recovery
    assert window.close()


def test_idle_lock_dismisses_delete_confirmation(qtbot, tmp_path):
    window = make_window(qtbot, tmp_path)
    open_session(window, qtbot, create=True)
    editor = window.editor
    editor._new_note()
    editor.title.setText("Заметка при блокировке")
    editor._save_note()
    assert editor.status.text() == "Сохранено на устройстве"
    dismissed_dialogs = []

    def expire_timer():
        dialog = QApplication.activeModalWidget()
        window._automatic_lock()
        if isinstance(dialog, QMessageBox):
            dismissed_dialogs.append(not dialog.isVisible())
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, expire_timer)
    editor._delete_note()
    assert dismissed_dialogs == [True]
    qtbot.waitUntil(lambda: window.editor is None)
    open_session(window, qtbot)
    assert window.editor.title.text() == "Заметка при блокировке"
    assert window.close()
