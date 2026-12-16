from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDateTime, QEvent, QLockFile, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QFrame,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .conflict_dialog import ConflictDialog
from .credentials import get_token
from .errors import VaultError
from .storage import DraftUpdate, VaultStore
from .sync_controller import SyncController, state_text
from .sync_engine import open_remote_header
from .sync_transport import Connection, ExchangeError, Request, Transport
from .style import STYLE
from .vault_notes import VaultNotes
from .window import NotesWindow, label

ACTIVITY = {
    QEvent.Type.KeyPress,
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseMove,
    QEvent.Type.Wheel,
    QEvent.Type.TouchBegin,
}


class OpenVaultJob(QThread):
    opened = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[], VaultNotes], parent):
        super().__init__(parent)
        self.work = work

    def run(self) -> None:
        work, self.work = self.work, None
        try:
            notes = work()
        except VaultError as error:
            self.failed.emit(str(error))
        except Exception:
            self.failed.emit(
                "Не удалось открыть хранилище. Проверьте локальный профиль."
            )
        else:
            if self.isInterruptionRequested():
                notes.close()
            else:
                self.opened.emit(notes)


class SecureWindow(QMainWindow):
    """Форма доступа и редактор используют одно окно и один локальный профиль."""

    exchange_succeeded = Signal()
    closed = Signal()

    def __init__(
        self,
        profile: Path,
        *,
        idle_ms: int = 300_000,
        connection: Connection | None = None,
        ca: Path | None = None,
        join: bool = False,
    ):
        super().__init__()
        self.setWindowTitle("Заметки – защищённое хранилище")
        self.setMinimumSize(780, 520)
        self.resize(1180, 720)
        self.setStyleSheet(STYLE)
        self.store = VaultStore(profile / "notes.sqlite3")
        self.connection = connection
        self.ca = ca
        self.join = join
        self.sync_controller: SyncController | None = None
        self.editor: NotesWindow | None = None
        self._job: OpenVaultJob | None = None
        self._closing_after_job = False
        self._recovery: tuple[DraftUpdate, ...] = ()
        self._profile_lock = QLockFile(str(self.store.path.parent / "profile.lock"))
        self._profile_lock.setStaleLockTime(0)
        self._profile_error = ""
        try:
            self.store.path.parent.mkdir(parents=True, exist_ok=True)
            if not self._profile_lock.tryLock(0):
                self._profile_error = (
                    "Профиль занят другим окном или недоступен для записи."
                )
        except OSError:
            self._profile_error = "Не удалось открыть каталог профиля."

        self.idle_timer = QTimer(self, singleShot=True, interval=idle_ms)
        self.idle_timer.timeout.connect(self._automatic_lock)
        self.draft_timer = QTimer(self, singleShot=True, interval=750)
        self.draft_timer.timeout.connect(self._checkpoint)

        self.pages = QStackedWidget()
        self.setCentralWidget(self.pages)
        self.access = self._build_access()
        self.pages.addWidget(self.access)
        self._show_access(self._profile_error)
        QApplication.instance().installEventFilter(self)

    def _build_access(self) -> QWidget:
        panel = QWidget(objectName="access")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(26, 22, 26, 22)
        card = QFrame(objectName="accessCard")
        card.setFixedWidth(530)
        form = QVBoxLayout(card)
        form.setContentsMargins(30, 26, 30, 26)
        form.setSpacing(12)

        form.addWidget(label("Заметки", "brand"))
        self.form_title = label("", "panelTitle")
        form.addWidget(self.form_title)
        self.form_hint = label("", "muted")
        self.form_hint.setWordWrap(True)
        form.addWidget(self.form_hint)

        self.password = QLineEdit(placeholderText="Введите пароль")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAccessibleName("Пароль")
        password_label = label("Пароль", "fieldLabel")
        password_label.setBuddy(self.password)
        form.addWidget(password_label)
        form.addWidget(self.password)
        self.confirm_password = QLineEdit(placeholderText="Введите пароль ещё раз")
        self.confirm_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm_password.setAccessibleName("Подтверждение пароля")
        self.confirm_label = label("Подтвердите пароль", "fieldLabel")
        self.confirm_label.setBuddy(self.confirm_password)
        form.addWidget(self.confirm_label)
        form.addWidget(self.confirm_password)

        self.access_message = label("", "accessMessage")
        self.access_message.setWordWrap(True)
        form.addWidget(self.access_message)
        self.submit = QPushButton()
        self.submit.setProperty("primary", True)
        form.addWidget(self.submit)
        profile = label(f"Профиль – {self.store.path.parent}", "muted")
        profile.setWordWrap(True)
        form.addWidget(profile)

        self.submit.clicked.connect(self._submit_password)
        self.password.returnPressed.connect(self._submit_password)
        self.confirm_password.returnPressed.connect(self._submit_password)
        layout.addStretch()
        layout.addWidget(card, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        return panel

    def _show_access(self, message: str = "") -> None:
        self.pages.setCurrentWidget(self.access)
        self._creating = not self.store.path.exists()
        self.form_title.setText(
            "Создайте хранилище" if self._creating else "Разблокируйте хранилище"
        )
        self.form_hint.setText(
            "Без пароля восстановить доступ к заметкам не получится."
            if self._creating
            else "Пароль открывает заметки без сети."
        )
        joining = self._creating and self.join
        if joining:
            self.form_title.setText("Подключите этот профиль")
            self.form_hint.setText(
                "Введите пароль общего хранилища. Пароль останется на этом устройстве."
            )
        self.confirm_label.setVisible(self._creating and not joining)
        self.confirm_password.setVisible(self._creating and not joining)
        self.submit.setText(
            "Подключить профиль"
            if joining
            else "Создать хранилище"
            if self._creating
            else "Разблокировать"
        )
        self.access_message.setText(message)
        self._set_busy(False)
        self.password.setFocus()

    def _set_busy(self, busy: bool) -> None:
        enabled = not busy and not self._profile_error
        self.password.setEnabled(enabled)
        self.confirm_password.setEnabled(enabled)
        self.submit.setEnabled(enabled)

    def _submit_password(self) -> None:
        if self._job is not None or self._profile_error:
            return
        password = self.password.text()
        if not password:
            self.access_message.setText("Введите пароль.")
            return
        if (
            self._creating
            and not self.join
            and password != self.confirm_password.text()
        ):
            self.access_message.setText("Пароли не совпадают.")
            self.confirm_password.setFocus()
            return
        creating, recovery = self._creating, self._recovery
        self.password.setText("")
        self.confirm_password.setText("")
        self._set_busy(True)
        self.access_message.setText(
            "Создаём защищённое хранилище…" if creating else "Открываем хранилище…"
        )
        self._job = OpenVaultJob(
            lambda: self._open_notes(password, creating, recovery),
            self,
        )
        self._job.opened.connect(self._enter_editor)
        self._job.failed.connect(self._show_access)
        self._job.finished.connect(self._job_finished)
        self._job.start()

    def _open_notes(self, password: str, creating: bool, recovery):
        connection = self.connection
        attached_header = None
        if creating and self.join and connection is not None:
            transport = Transport(connection, get_token(connection.device_id), self.ca)
            try:
                attached_header = open_remote_header(
                    connection, transport.send(Request("GET", "header"))
                )
            except ExchangeError as error:
                if error.temporary:
                    raise VaultError(
                        "Сервис недоступен. Проверьте, что приложение открыто на "
                        "компьютере с хранилищем и оба устройства в одной сети."
                    ) from None
                raise
        notes = VaultNotes.start(
            self.store,
            password,
            create=creating,
            recovered=recovery,
            vault_id=connection.vault_id if connection else None,
            attached_header=attached_header,
        )
        if attached_header is not None:
            try:
                notes.sync.bind(connection.origin, connection.device_id)
            except VaultError:
                notes.close()
                raise
        return notes

    def _job_finished(self) -> None:
        if self._job is not None:
            self._job.deleteLater()
            self._job = None
        if self._closing_after_job:
            self.close()

    def _enter_editor(self, notes: VaultNotes) -> None:
        if self._closing_after_job:
            notes.close()
            return
        recovered = bool(self._recovery)
        self._recovery = ()
        self.editor = NotesWindow(notes)
        self.editor.lock_requested.connect(self.lock)
        self.editor.draft_changed.connect(self.draft_timer.start)
        self.editor.compare_requested.connect(self._compare)
        self.pages.addWidget(self.editor)
        self.pages.setCurrentWidget(self.editor)
        self.editor.search.setFocus()
        self.idle_timer.start()
        self._start_sync(notes)
        if recovered:
            self.editor.status.setText(
                "Черновики восстановлены. Выполняется локальная запись."
            )
            self.draft_timer.start()

    def enable_connection(self, connection: Connection, ca: Path) -> None:
        self.connection = connection
        self.ca = ca
        if self.editor is not None and self.sync_controller is None:
            self._start_sync(self.editor.notes)

    def _start_sync(self, notes: VaultNotes) -> None:
        editor = self.editor
        try:
            state = notes.sync.state()
            connection = self.connection
            if connection is None and state.origin is not None:
                connection = Connection.parse(
                    state.origin, notes.header.vault_id, state.device_id
                )
            if connection is None:
                return
            transport = Transport(connection, get_token(connection.device_id), self.ca)
        except (ValueError, VaultError) as error:
            editor.sync_status.setText(str(error))
            return
        controller = SyncController(notes, transport, self)
        self.sync_controller = controller
        controller.changed.connect(self._sync_update)
        editor.local_saved.connect(controller.local_saved)
        editor.sync_pause.setVisible(True)
        editor.sync_pause.clicked.connect(controller.toggle)
        editor.sync_retry.clicked.connect(controller.retry)
        editor.sync_retry.setVisible(bool(state.blocked))
        editor.sync_status.setText(state_text(state.blocked))
        controller.timer.start(0)

    def _sync_update(
        self,
        message: str,
        queued: int,
        conflicts: int,
        paused: bool,
        blocked: bool,
        last_success,
    ) -> None:
        editor = self.editor
        if editor is None:
            return
        if editor.notes.collection_changed:
            editor.refresh_from_sync()
            editor.notes.collection_changed = False
        editor.sync_status.setText(f"{message} В очереди: {queued}.")
        last_sync = (
            QDateTime.fromMSecsSinceEpoch(last_success).toString("dd.MM.yyyy HH:mm:ss")
            if last_success is not None
            else "ещё не выполнялся"
        )
        editor.sync_status.setToolTip(
            f"{editor.sync_status.text()}\nПоследний успешный обмен: {last_sync}"
        )
        editor.sync_pause.setText("Возобновить обмен" if paused else "Пауза обмена")
        editor.sync_retry.setVisible(blocked and not paused)
        editor.sync_compare.setVisible(conflicts > 0)
        editor.sync_compare.setText(f"Конфликты ({conflicts})")
        if message == "Обмен выполнен.":
            self.exchange_succeeded.emit()

    def _compare(self, note_id: str | None) -> None:
        editor = self.editor
        if editor is None:
            return
        notes = editor.notes
        try:
            if note_id is None:
                candidates = notes.sync.conflict_ids()
                if not candidates:
                    return
                if len(candidates) > 1:
                    labels = []
                    for index, candidate in enumerate(candidates, 1):
                        _, local, remote = notes.comparison(candidate)
                        version = local or remote
                        labels.append(
                            f"{index}. {version.display_title if version else 'Удаление'}"
                        )
                    chosen, accepted = QInputDialog.getItem(
                        editor,
                        "Конфликты заметок",
                        "Выберите заметку",
                        labels,
                        editable=False,
                    )
                    if not accepted or editor is not self.editor:
                        return
                    note_id = candidates[labels.index(chosen)]
                else:
                    note_id = candidates[0]
            comparison, local, remote = notes.comparison(note_id)
        except VaultError as error:
            editor.status.setText(str(error))
            return
        dialog = ConflictDialog(comparison, local, remote, editor)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        action = dialog.choice
        entered = dialog.edited()
        edited = (
            entered
            if action == "merge" or (not accepted and entered != dialog.initial)
            else None
        )
        dialog.clear_private_view()
        dialog.deleteLater()
        if editor is not self.editor:
            return
        if not accepted:
            if edited is not None:
                self._keep_merge(notes, editor, comparison, edited)
            return
        try:
            notes.resolve(comparison, action, local, remote, edited)
        except VaultError as error:
            if edited is not None:
                self._keep_merge(notes, editor, comparison, edited)
            editor.status.setText(str(error))
            return
        editor.refresh_from_sync()
        editor.local_saved.emit()

    def _keep_merge(self, notes, editor, comparison, edited) -> None:
        try:
            notes.keep_merge_draft(comparison, edited)
        except VaultError as error:
            editor.status.setText(str(error))
            return
        editor.refresh_from_sync()
        if editor.note_id == edited.id:
            editor._load_fields(edited)
        self._checkpoint()

    def eventFilter(self, watched, event):
        if (
            self.editor is not None
            and event.type() in ACTIVITY
            and isinstance(watched, QWidget)
            and (
                watched is self
                or watched.window() is self
                or self.editor.isAncestorOf(watched)
                or watched.window().parentWidget() is self.editor
            )
        ):
            self.idle_timer.start()
        return super().eventFilter(watched, event)

    def _checkpoint(self) -> None:
        if self.editor is None:
            return
        notes = self.editor.notes
        try:
            notes.checkpoint(notes.prepare_drafts())
        except VaultError:
            self.editor.status.setText(
                "Черновик в памяти. Запись черновика не удалась."
            )
        else:
            self.editor._update_status()

    def _drop_editor(self) -> None:
        if self.sync_controller is not None:
            self.sync_controller.stop()
            self.sync_controller.deleteLater()
            self.sync_controller = None
        self.idle_timer.stop()
        self.draft_timer.stop()
        editor = self.editor
        if editor is not None:
            self.editor = None
            self.pages.setCurrentWidget(self.access)
            editor.clear_private_view()
            editor.notes.close()
            self.pages.removeWidget(editor)
            editor.deleteLater()

    def lock(self) -> None:
        self._lock(automatic=False)

    def _automatic_lock(self) -> None:
        modal = QApplication.activeModalWidget()
        editor = self.editor
        if (
            editor is not None
            and modal is not None
            and (modal.parentWidget() is editor or editor.isAncestorOf(modal))
        ):
            modal.reject()
            QTimer.singleShot(0, self._automatic_lock)
            return
        self._lock(automatic=True)

    def _lock(self, *, automatic: bool) -> None:
        if self.editor is None:
            return
        notes = self.editor.notes
        self.draft_timer.stop()
        updates = ()
        message = ""
        try:
            updates = notes.prepare_drafts()
            notes.checkpoint(updates)
        except VaultError:
            if not automatic:
                self.editor.status.setText(
                    "Запись черновика не удалась. Хранилище пока открыто."
                )
                return
            self._recovery = updates
            message = (
                "Черновики зашифрованы в памяти. Разблокируйте хранилище для повтора записи."
                if updates
                else "Последняя запись черновиков не подтверждена."
            )
        self._drop_editor()
        self._show_access(message)

    def closeEvent(self, event) -> None:
        if self._job is not None:
            self._closing_after_job = True
            self._job.requestInterruption()
            self.access_message.setText("Завершаем текущую операцию…")
            event.ignore()
            return
        if self.editor is not None:
            notes = self.editor.notes
            try:
                notes.checkpoint(notes.prepare_drafts())
            except VaultError:
                self.editor.status.setText(
                    "Черновики ещё в памяти. Повторите запись перед закрытием."
                )
                event.ignore()
                return
        if (
            self._recovery
            and QMessageBox.question(
                self,
                "Незаписанные черновики",
                "Черновики ещё в памяти и исчезнут при закрытии. Закрыть окно?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            event.ignore()
            return
        self._recovery = ()
        self._drop_editor()
        QApplication.instance().removeEventFilter(self)
        self._profile_lock.unlock()
        event.accept()
        self.closed.emit()
