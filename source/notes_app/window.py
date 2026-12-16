from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .errors import VaultError
from .notes import Note, parse_tags, search_key
from .style import STYLE
from .tag_suggestion import TagSuggestion
from .vault_notes import VaultNotes

USER_ROLE = Qt.ItemDataRole.UserRole


def label(text: str, style: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setObjectName(style)
    return widget


class StatusLabel(QLabel):
    def __init__(self, text: str, name: str):
        super().__init__(text, objectName=name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event) -> None:
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, rect.width()
        )
        with QPainter(self) as painter:
            self.style().drawItemText(
                painter,
                rect,
                self.alignment(),
                self.palette(),
                self.isEnabled(),
                text,
                self.foregroundRole(),
            )


class NotesWindow(QMainWindow):
    draft_changed = Signal()
    lock_requested = Signal()
    local_saved = Signal()
    compare_requested = Signal(object)

    def __init__(self, notes: VaultNotes):
        super().__init__()
        self.notes = notes
        self.tag_suggestion: TagSuggestion | None = None
        self.note_id: str | None = None
        self.selected_tag = ""
        self.setWindowTitle("Заметки")
        self.setMinimumSize(780, 520)
        self.setStyleSheet(STYLE)

        workspace = QWidget(objectName="workspace")
        self.setCentralWidget(workspace)
        window_layout = QVBoxLayout(workspace)
        window_layout.setContentsMargins(0, 0, 0, 0)
        window_layout.setSpacing(0)
        window_layout.addWidget(self._build_header())

        columns = QHBoxLayout()
        columns.setSpacing(0)
        self.sidebar = self._build_sidebar()
        columns.addWidget(self.sidebar)
        columns.addWidget(self._build_list())
        columns.addWidget(self._build_editor(), 1)
        window_layout.addLayout(columns, 1)
        window_layout.addWidget(self._build_footer())

        self.search.textChanged.connect(self._refresh_notes)
        self.note_list.currentItemChanged.connect(self._select_note)
        self.tag_list.currentItemChanged.connect(self._select_sidebar_tag)
        self.tag_dropdown.currentIndexChanged.connect(self._select_dropdown_tag)
        for field in (self.title, self.body, self.tags):
            field.textChanged.connect(self._edit_note)
        for keys, handler in (
            ("Ctrl+N", self._new_note),
            ("Ctrl+S", self._save_note),
            ("Ctrl+F", self._focus_search),
        ):
            QShortcut(QKeySequence(keys), self).activated.connect(handler)
        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(self.lock_requested)

        self.resize(1180, 720)
        self._refresh_notes()
        self._focus_search()

    def _build_header(self) -> QWidget:
        header = QWidget(objectName="header")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(24, 15, 24, 15)
        layout.setSpacing(18)
        layout.addWidget(label("Заметки", "brand"))
        layout.addWidget(label("Защищённое хранилище", "notice"))
        layout.addStretch()
        lock = QPushButton("Заблокировать")
        lock.setToolTip("Заблокировать хранилище (Ctrl+L)")
        lock.clicked.connect(self.lock_requested)
        layout.addWidget(lock)
        new_note = QPushButton("+  Новая заметка")
        new_note.setProperty("primary", True)
        new_note.setAccessibleName("Новая заметка")
        new_note.setToolTip("Новая заметка (Ctrl+N)")
        new_note.clicked.connect(self._new_note)
        layout.addWidget(new_note)
        return header

    def _build_sidebar(self) -> QWidget:
        panel = QWidget(objectName="sidebar")
        panel.setFixedWidth(198)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 24, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(label("Коллекция", "fieldLabel"))
        self.tag_list = QListWidget()
        self.tag_list.setAccessibleName("Фильтр по тегу")
        self.tag_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        layout.addWidget(self.tag_list)
        return panel

    def _build_list(self) -> QWidget:
        panel = QWidget(objectName="listPanel")
        panel.setFixedWidth(300)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 19, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(label("Список заметок", "panelTitle"))
        self.search = QLineEdit(placeholderText="Поиск по заголовку и тексту")
        self.search.setAccessibleName("Поиск по заголовку и тексту")
        self.search.setToolTip("Поиск (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.tag_dropdown = QComboBox()
        self.tag_dropdown.setAccessibleName("Фильтр по тегу")
        self.tag_dropdown.hide()
        layout.addWidget(self.tag_dropdown)
        self.note_count = label("", "muted")
        layout.addWidget(self.note_count)

        self.note_list = QListWidget(objectName="noteList")
        self.note_list.setAccessibleName("Список заметок")
        self.note_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        layout.addWidget(self.note_list, 1)
        return panel

    def _build_editor(self) -> QWidget:
        stack = QStackedWidget()
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addStretch()
        self.empty_title = label("Выберите заметку", "emptyTitle")
        self.empty_hint = label("Или создайте новую.", "muted")
        for widget in (self.empty_title, self.empty_hint):
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(widget)
        empty_layout.addStretch()
        stack.addWidget(self.empty)

        self.editor = QWidget()
        layout = QVBoxLayout(self.editor)
        layout.setContentsMargins(30, 21, 28, 20)
        layout.setSpacing(10)
        self.title = QLineEdit(objectName="noteTitle", placeholderText="Без заголовка")
        self.body = QPlainTextEdit(placeholderText="Начните писать…")
        self.body.setTabChangesFocus(True)
        self.tags = QLineEdit(placeholderText="Введите теги через запятую")
        for text, widget, stretch in (
            ("Заголовок", self.title, 0),
            ("Текст заметки", self.body, 1),
            ("Теги", self.tags, 0),
        ):
            caption = label(text, "fieldLabel")
            caption.setBuddy(widget)
            widget.setAccessibleName(text)
            layout.addWidget(caption)
            layout.addWidget(widget, stretch)

        self.tag_suggestion = TagSuggestion()
        self.tag_suggestion.requested.connect(self._suggest_tag)
        self.tag_suggestion.accepted.connect(self._accept_tag)
        self.title.textChanged.connect(self.tag_suggestion.invalidate)
        self.body.textChanged.connect(self.tag_suggestion.invalidate)
        layout.addWidget(self.tag_suggestion)

        actions = QHBoxLayout()
        delete = QPushButton("Удалить")
        delete.clicked.connect(self._delete_note)
        self.save = QPushButton("Сохранить")
        self.save.setProperty("primary", True)
        self.save.setToolTip("Сохранить на устройстве (Ctrl+S)")
        self.save.clicked.connect(self._save_note)
        actions.addWidget(delete)
        actions.addStretch()
        actions.addWidget(self.save)
        layout.addLayout(actions)
        stack.addWidget(self.editor)
        self.editor_stack = stack
        return stack

    def _build_footer(self) -> QWidget:
        footer = QWidget(self.centralWidget(), objectName="footer")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(24, 8, 24, 8)
        self.status = StatusLabel("", "status")
        layout.addWidget(self.status, 1)
        self.sync_status = StatusLabel("Локальный профиль", "muted")
        self.sync_status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(self.sync_status, 3)
        self.sync_compare = QPushButton("Сравнить версии")
        self.sync_retry = QPushButton("Проверить сервис")
        self.sync_pause = QPushButton("Пауза обмена")
        self.sync_compare.clicked.connect(lambda: self.compare_requested.emit(None))
        buttons = (self.sync_compare, self.sync_retry, self.sync_pause)
        for button in buttons:
            layout.addWidget(button)
            button.hide()
            button.ensurePolished()
        row_height = max(
            self.status.fontMetrics().height(),
            *(button.sizeHint().height() for button in buttons),
        )
        footer.setFixedHeight(row_height + 20)
        return footer

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < 1000
        self.sidebar.setVisible(not compact)
        self.tag_dropdown.setVisible(compact)

    def _refresh_tags(self) -> None:
        tags = self.notes.tags()
        canonical = {search_key(tag): tag for tag in tags}
        self.selected_tag = canonical.get(search_key(self.selected_tag), "")
        with QSignalBlocker(self.tag_list), QSignalBlocker(self.tag_dropdown):
            self.tag_list.clear()
            self.tag_dropdown.clear()
            for tag in ["", *tags]:
                text = f"#  {tag}" if tag else "Все заметки"
                item = QListWidgetItem(text, self.tag_list)
                item.setData(USER_ROLE, tag)
                self.tag_dropdown.addItem(text, tag)
            index = tags.index(self.selected_tag) + 1 if self.selected_tag else 0
            self.tag_list.setCurrentRow(index)
            self.tag_dropdown.setCurrentIndex(index)

    def _refresh_notes(self) -> None:
        self._refresh_tags()
        results = self.notes.list_notes(self.search.text(), self.selected_tag)
        with QSignalBlocker(self.note_list):
            self.note_list.clear()
            selected = 0
            for row, note in enumerate(results):
                preview = next(
                    (line.strip() for line in note.body.splitlines() if line.strip()),
                    "",
                )
                item = QListWidgetItem(
                    f"{note.display_title}\n{preview or 'Пустая заметка'}",
                    self.note_list,
                )
                item.setData(USER_ROLE, note.id)
                item.setSizeHint(QSize(0, 62))
                if note.id == self.note_id:
                    selected = row
            if results:
                self.note_list.setCurrentRow(selected)

        self.note_count.setText(f"Заметок в списке – {len(results)}")
        if not results:
            filtered = bool(self.search.text().strip() or self.selected_tag)
            self.empty_title.setText(
                "Ничего не найдено" if filtered else "Коллекция пуста"
            )
            self.empty_hint.setText(
                "Измените запрос или снимите фильтр."
                if filtered
                else "Создайте первую заметку."
            )
        self._select_note(self.note_list.currentItem())

    def _select_sidebar_tag(self, item: QListWidgetItem | None) -> None:
        if item is not None:
            self.selected_tag = item.data(USER_ROLE)
            self._refresh_notes()

    def _select_dropdown_tag(self, index: int) -> None:
        if index >= 0:
            self.selected_tag = self.tag_dropdown.itemData(index)
            self._refresh_notes()

    def _select_note(self, item: QListWidgetItem | None) -> None:
        note_id = item.data(USER_ROLE) if item else None
        page_changed = (
            note_id != self.note_id
            or self.editor_stack.currentWidget() is not self.editor
        )
        if page_changed and self.tag_suggestion is not None:
            self.tag_suggestion.invalidate()
        self.note_id = note_id
        if self.note_id is None:
            self.editor_stack.setCurrentWidget(self.empty)
        elif page_changed:
            self._load_fields(self.notes.get(self.note_id))
            self.editor_stack.setCurrentWidget(self.editor)
        self._update_status()

    def _load_fields(self, note: Note) -> None:
        if self.tag_suggestion is not None and (
            self.title.text() != note.title or self.body.toPlainText() != note.body
        ):
            self.tag_suggestion.invalidate()
        with (
            QSignalBlocker(self.title),
            QSignalBlocker(self.body),
            QSignalBlocker(self.tags),
        ):
            self.title.setText(note.title)
            self.body.setPlainText(note.body)
            self.tags.setText(", ".join(note.tags))

    def _new_note(self) -> None:
        note = self.notes.create()
        self.selected_tag = ""
        with QSignalBlocker(self.search):
            self.search.clear()
        self._refresh_notes()
        for row in range(self.note_list.count()):
            if self.note_list.item(row).data(USER_ROLE) == note.id:
                self.note_list.setCurrentRow(row)
                break
        self.title.setFocus()
        self.draft_changed.emit()

    def _edit_note(self) -> None:
        if self.note_id is None:
            return
        try:
            self.notes.edit(
                Note(
                    self.note_id,
                    self.title.text(),
                    self.body.toPlainText(),
                    parse_tags(self.tags.text()),
                )
            )
        except VaultError as error:
            self._load_fields(self.notes.get(self.note_id))
            self.status.setText(str(error))
            return
        self._update_status()
        self.draft_changed.emit()

    def _suggest_tag(self) -> None:
        if self.note_id is not None:
            self.tag_suggestion.start(self.title.text(), self.body.toPlainText())

    def _accept_tag(self, tag: str) -> None:
        if self.note_id is None:
            return
        tags = parse_tags(self.tags.text())
        if all(search_key(existing) != search_key(tag) for existing in tags):
            self.tags.setText(", ".join((*tags, tag)))

    def _save_note(self) -> None:
        if self.note_id is not None and self.notes.is_draft(self.note_id):
            try:
                self.notes.save(self.note_id)
            except VaultError as error:
                self._save_failed(error)
                return
            self._refresh_notes()
            self.local_saved.emit()

    def _save_failed(self, error: VaultError) -> None:
        self.status.setText(str(error))
        if self.note_id is not None:
            try:
                compare = self.notes.needs_comparison(self.note_id)
            except VaultError:
                return
            if compare:
                self.compare_requested.emit(self.note_id)

    def refresh_from_sync(self) -> None:
        self._refresh_notes()
        if self.note_id is not None and not self.notes.is_draft(self.note_id):
            self._load_fields(self.notes.get(self.note_id))

    def _update_status(self) -> None:
        if self.note_id is None:
            text = "Заметка не выбрана"
            draft = False
        else:
            draft = self.notes.is_draft(self.note_id)
            if draft:
                on_disk = self.notes.draft_on_disk(self.note_id)
                text = (
                    "Черновик сохранён на устройстве"
                    if on_disk
                    else "Черновик в памяти"
                )
            else:
                text = "Сохранено на устройстве"
        self.status.setText(text)
        self.save.setEnabled(draft)

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _confirm(self, title: str, text: str, action: str) -> bool:
        dialog = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        accept = dialog.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is accept

    def _delete_note(self) -> None:
        message = "Удалить заметку из хранилища?"
        note_id = self.note_id
        if note_id is None or not self._confirm("Удаление заметки", message, "Удалить"):
            return
        if self.note_id != note_id:
            return

        try:
            self.notes.delete(note_id)
        except VaultError as error:
            self._save_failed(error)
            return
        self.note_id = None
        self._refresh_notes()
        self.local_saved.emit()

    def clear_private_view(self) -> None:
        if self.tag_suggestion is not None:
            self.tag_suggestion.invalidate()
        self.note_id = None
        self.selected_tag = ""
        with (
            QSignalBlocker(self.search),
            QSignalBlocker(self.note_list),
            QSignalBlocker(self.tag_list),
            QSignalBlocker(self.tag_dropdown),
        ):
            self.search.setText("")
            self.note_list.clear()
            self.tag_list.clear()
            self.tag_dropdown.clear()
        self._load_fields(Note("", "", ""))
        self.note_count.clear()
        self.editor_stack.setCurrentWidget(self.empty)
        self._update_status()
