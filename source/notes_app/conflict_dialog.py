from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from .notes import Note, parse_tags


def _preview(note: Note | None) -> str:
    if note is None:
        return "Текст отсутствует или заметка удалена."
    tags = ", ".join(note.tags)
    return f"{note.display_title}\nТеги: {tags or '–'}\n\n{note.body}"


class ConflictDialog(QDialog):
    def __init__(self, comparison, local: Note | None, remote: Note | None, parent):
        super().__init__(parent)
        self.note_id = comparison.note_id
        self.choice = ""
        self.setWindowTitle("Сравнение версий заметки")
        self.resize(820, 560)
        layout = QVBoxLayout(self)
        heading = (
            "Ожидается подтверждение ранее отправленной правки."
            if comparison.awaiting
            else f"Известная ревизия сервера: {comparison.base.remote_revision}"
        )
        layout.addWidget(QLabel(heading))
        columns = QHBoxLayout()
        for caption, note in (("Ваш вариант", local), ("Полученный вариант", remote)):
            column = QVBoxLayout()
            column.addWidget(QLabel(caption))
            text = QPlainTextEdit(_preview(note))
            text.setReadOnly(True)
            text.setAccessibleName(caption)
            column.addWidget(text)
            columns.addLayout(column)
        layout.addLayout(columns, 1)
        candidate = self.initial = local or remote or Note(self.note_id, "", "")
        self.title = QLineEdit(
            candidate.title, placeholderText="Заголовок объединённой заметки"
        )
        self.body = QPlainTextEdit(candidate.body, placeholderText="Объединённый текст")
        self.tags = QLineEdit(
            ", ".join(candidate.tags), placeholderText="Теги через запятую"
        )
        self.title.setAccessibleName("Заголовок объединённой заметки")
        self.body.setAccessibleName("Объединённый текст")
        self.tags.setAccessibleName("Теги объединённой заметки")
        layout.addWidget(QLabel("Правки для ручного объединения"))
        for field in (self.title, self.body, self.tags):
            layout.addWidget(field)
            field.setEnabled(not comparison.awaiting)

        actions = QHBoxLayout()
        for choice, caption in (
            ("remote", "Принять полученный"),
            ("merge", "Сохранить объединение"),
            ("both", "Сохранить обе версии"),
        ):
            button = QPushButton(caption)
            button.setEnabled(not comparison.awaiting)
            button.clicked.connect(
                lambda _checked=False, value=choice: self._choose(value)
            )
            actions.addWidget(button)
        cancel = QPushButton("Закрыть")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        layout.addLayout(actions)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def edited(self) -> Note:
        return Note(
            self.note_id,
            self.title.text(),
            self.body.toPlainText(),
            parse_tags(self.tags.text()),
        )

    def clear_private_view(self) -> None:
        for field in self.findChildren(QPlainTextEdit) + self.findChildren(QLineEdit):
            field.clear()
