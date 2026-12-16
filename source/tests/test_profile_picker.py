from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QWidget

from notes_app import local_sync, pairing, profile_picker, secure_window
from notes_app.errors import VaultError
from notes_app.profile_picker import ProfilePicker

PASSWORD = "Пароль учебного профиля"
OTHER_PASSWORD = "Другой пароль для отдельных заметок"


def _submit(window, password):
    window.password.setText(password)
    if window.confirm_password.isVisible():
        window.confirm_password.setText(password)
    window.submit.click()


def _unlock(window, qtbot, password=PASSWORD):
    _submit(window, password)
    qtbot.waitUntil(lambda: window.editor is not None, timeout=8000)


def _delete(picker, button_text):
    def choose():
        dialog = QApplication.activeModalWidget()
        next(
            button for button in dialog.buttons() if button.text() == button_text
        ).click()

    QTimer.singleShot(0, choose)
    picker.delete_button.click()


def test_picker_opens_separate_local_profiles_without_duplicates(
    qtbot, tmp_path, monkeypatch
):
    picker = ProfilePicker(tmp_path, idle_ms=300_000)
    qtbot.addWidget(picker)
    picker.show()
    picker._open_selected()
    primary = picker.windows[tmp_path / "profile"]
    assert primary.isVisible() and not (primary.isMaximized() or primary.isFullScreen())
    _unlock(primary, qtbot)
    primary.editor._new_note()
    primary.editor.body.setPlainText("Заметка в основном профиле")
    primary.editor.save.click()

    monkeypatch.setattr(QInputDialog, "getText", lambda *_args: ("Второй", True))
    picker._new_profile()
    second = picker.windows[tmp_path / "profiles" / "Второй"]
    assert second.isVisible() and not (second.isMaximized() or second.isFullScreen())
    _unlock(second, qtbot, OTHER_PASSWORD)
    assert second.editor.note_list.count() == 0
    assert not primary.editor.sync_pause.isVisible()
    assert not second.editor.sync_pause.isVisible()
    second.showMaximized()
    picker._open_selected()
    assert len(picker.windows) == 2
    assert second.isMaximized()
    assert picker.close()


def test_picker_permanently_deletes_profile_after_confirmation(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args: ("Учёба", True))
    for i in range(4):
        (tmp_path / "profiles" / str(i)).mkdir(parents=True)
    picker = ProfilePicker(tmp_path, idle_ms=300_000)
    qtbot.addWidget(picker)
    picker.show()
    view = picker.profile_list
    assert view.viewport().rect().contains(view.visualItemRect(view.item(4)))
    assert not picker.delete_button.isEnabled()  # The default profile is still empty.
    picker._new_profile()
    path = tmp_path / "profiles" / "Учёба"
    window = picker.windows[path]
    _unlock(window, qtbot)
    window.editor._new_note()
    window.editor.body.setPlainText("Заметка в удаляемом профиле")
    window.editor.save.click()
    database = (path / "notes.sqlite3").read_bytes()
    _delete(picker, "Отмена")
    assert (path / "notes.sqlite3").read_bytes() == database and path in picker.windows
    _delete(picker, "Удалить")
    assert not path.exists() and path not in picker.windows
    assert not list(tmp_path.rglob("notes.sqlite3"))
    assert not list(tmp_path.glob(".remove-profile-*"))
    picker._new_profile()
    assert path.is_dir() and not (path / "notes.sqlite3").exists()
    assert picker.close()


def test_picker_syncs_selected_profile_and_keeps_offline_changes(
    qtbot, tmp_path, monkeypatch
):
    keys = {}
    monkeypatch.setattr(local_sync, "set_token", keys.__setitem__)
    monkeypatch.setattr(local_sync, "get_token", keys.__getitem__)
    monkeypatch.setattr(local_sync, "remove_token", keys.__delitem__)
    monkeypatch.setattr(secure_window, "get_token", keys.__getitem__)
    monkeypatch.setattr(profile_picker, "remove_token", keys.__delitem__)
    monkeypatch.setattr(pairing, "set_token", keys.__setitem__)
    monkeypatch.setattr(pairing, "remove_token", keys.__delitem__)

    def get_existing_key(device_id):
        if device_id not in keys:
            raise VaultError("Ключ ещё не сохранён.")
        return keys[device_id]

    monkeypatch.setattr(pairing, "get_token", get_existing_key)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args: ("Ноутбук", True))
    monkeypatch.setattr(
        QInputDialog, "getItem", lambda *_args: ("На этом компьютере", True)
    )
    invite_file = tmp_path / "device.notesinvite"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(invite_file), "")
    )
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_args: (str(invite_file), "")
    )
    picker = ProfilePicker(tmp_path, idle_ms=300_000)
    qtbot.addWidget(picker)
    picker.show()
    main_path = tmp_path / "profile"
    copy_path = tmp_path / "profiles" / "Ноутбук"
    try:
        assert picker.enable_sync.isVisible()
        assert not picker.invite_device.isVisible()
        picker.enable_sync.trigger()
        assert "разблокируйте" in picker.profile_status.text()
        assert not picker.jobs
        picker._open_selected()
        main = picker.windows[main_path]
        _unlock(main, qtbot)
        main.editor._new_note()
        main.editor.title.setText("Показ профилей")
        main.editor.body.setPlainText("Заметка, сохранённая до подключения")
        main.editor.save.click()

        picker.enable_sync.trigger()
        qtbot.waitUntil(lambda: bool(picker.services), timeout=30_000)
        assert not picker.enable_sync.isVisible()
        assert picker.invite_device.isVisible()
        service = next(iter(picker.services.values()))
        qtbot.waitUntil(lambda: service.header_ready, timeout=12_000)

        picker.invite_device.trigger()
        qtbot.waitUntil(lambda: picker.invitation_job is None, timeout=15_000)
        assert invite_file.is_file()
        picker.join_vault.trigger()
        copy = picker.windows[copy_path]
        assert not picker.invite_device.isVisible()
        assert not picker.enable_sync.isVisible()
        assert picker.join_vault.isVisible()
        assert not copy.confirm_password.isVisible()
        _submit(copy, OTHER_PASSWORD)
        qtbot.waitUntil(lambda: copy._job is None, timeout=8000)
        assert copy.editor is None and not copy.store.path.is_file()
        _unlock(copy, qtbot)
        qtbot.waitUntil(
            lambda: (
                copy.editor.body.toPlainText() == "Заметка, сохранённая до подключения"
            ),
            timeout=12_000,
        )
        assert main.editor.notes.header == copy.editor.notes.header
        assert (
            main.editor.notes.sync.state().device_id
            != copy.editor.notes.sync.state().device_id
        )
        new_device = copy.editor.notes.sync.state().device_id
        assert keys.keys() == set(service.config.device_ids) | {new_device}
        assert keys[new_device] not in (copy_path / "connection.json").read_text(
            encoding="utf-8"
        )
        invite_file.unlink()
        manifest = service.config.directory / "sync.json"
        assert not any(
            token in manifest.read_text(encoding="utf-8") for token in keys.values()
        )

        main.editor.sync_pause.click()
        assert main.editor.sync_status.text() == "Обмен приостановлен. В очереди: 0."
        main.editor.body.setPlainText("Правка из основного профиля")
        assert main.editor.notes.sync.state().queued == 0
        main.editor.save.click()
        assert main.editor.notes.sync.state().queued == 1
        assert main.editor.sync_status.text() == "Обмен приостановлен. В очереди: 1."
        assert copy.editor.body.toPlainText() == "Заметка, сохранённая до подключения"
        main.editor.sync_pause.click()
        qtbot.waitUntil(
            lambda: copy.editor.body.toPlainText() == "Правка из основного профиля",
            timeout=12_000,
        )
        copy.editor.body.setPlainText("Ответ из локальной копии")
        copy.editor.save.click()
        qtbot.waitUntil(
            lambda: main.editor.body.toPlainText() == "Ответ из локальной копии",
            timeout=12_000,
        )
        footer = main.editor.findChild(QWidget, "footer")
        original_size = footer.height()
        for message, paused, blocked, conflicts in (
            ("Выполняется обмен…", False, False, 0),
            ("Обмен приостановлен.", True, False, 0),
            ("Сервис недоступен. Правки сохранены на устройстве.", False, True, 1),
            ("Обмен выполнен.", False, False, 0),
        ):
            main._sync_update(message, 1, conflicts, paused, blocked, None)
            main.editor.centralWidget().layout().activate()
            assert footer.height() == original_size
            for button in (
                main.editor.sync_pause,
                main.editor.sync_retry,
                main.editor.sync_compare,
            ):
                if button.isVisible():
                    assert footer.contentsRect().contains(button.geometry())
            assert not main.editor.sync_status.wordWrap()
            assert "В очереди: 1." in main.editor.sync_status.toolTip()
    finally:
        for active_job in list(picker.jobs.values()):
            active_job.wait()
        qtbot.waitUntil(lambda: not picker.jobs, timeout=8000)
        assert picker.close()
    assert service.process.poll() is not None

    reopened = ProfilePicker(tmp_path, idle_ms=300_000)
    qtbot.addWidget(reopened)
    reopened.show()
    try:
        reopened._refresh_profiles(copy_path)
        reopened._open_selected()
        linked = reopened.windows[copy_path]
        _unlock(linked, qtbot)
        assert linked.editor.body.toPlainText() == "Ответ из локальной копии"
        qtbot.waitUntil(lambda: bool(reopened.services), timeout=20_000)
        new_service = next(iter(reopened.services.values()))
        reopened._refresh_profiles(main_path)
        _delete(reopened, "Удалить")
        assert new_service.process.poll() is not None
        assert not main_path.exists()
        assert not new_service.config.directory.exists()
        assert new_service.config.owner_id not in keys
        assert new_device in keys
        assert (copy_path / "notes.sqlite3").is_file()
        assert (copy_path / "connection-ca.pem").is_file()
        assert linked.editor.body.toPlainText() == "Ответ из локальной копии"
        assert linked.close()
        reopened._refresh_profiles(copy_path)
        reopened._open_selected()
        _unlock(reopened.windows[copy_path], qtbot)
        assert (
            reopened.windows[copy_path].editor.body.toPlainText()
            == "Ответ из локальной копии"
        )
        assert not reopened.services and not reopened.jobs
        assert not reopened.invite_device.isVisible()
        assert not reopened.enable_sync.isVisible()
    finally:
        for active_job in list(reopened.jobs.values()):
            active_job.wait()
        qtbot.waitUntil(lambda: not reopened.jobs, timeout=8000)
        assert reopened.close()
