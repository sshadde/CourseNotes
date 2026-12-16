"""Подсказка тега с отменой устаревшего результата."""

from functools import lru_cache
from threading import Lock

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

NO_SUGGESTION = "Недостаточно данных для подсказки"
UNAVAILABLE = "Модель подсказки недоступна"


@lru_cache(maxsize=1)
def _load_model():
    from .tag_model import TagModel

    return TagModel()


class SuggestionJob(QRunnable):
    class Signals(QObject):
        done = Signal(int, object, bool)

    def __init__(self, generation: int, title: str, body: str):
        super().__init__()
        self.generation = generation
        self.signals = self.Signals()
        self._text = (title, body)
        self._lock = Lock()

    def cancel(self) -> None:
        with self._lock:
            self._text = None

    def run(self) -> None:
        try:
            model = _load_model()
            with self._lock:
                text, self._text = self._text, None
            if text is None:
                return
            tag = model.suggest(*text)
        except (
            ImportError,
            OSError,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
            RuntimeError,
        ):
            self.cancel()
            self.signals.done.emit(self.generation, None, False)
        else:
            del text
            self.signals.done.emit(self.generation, tag, True)


class TagSuggestion(QWidget):
    requested = Signal()
    accepted = Signal(str)

    def __init__(self):
        super().__init__()
        self._generation = 0
        self._job: SuggestionJob | None = None
        self._tag: str | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.request_button = QPushButton("Предложить тег")
        self.request_button.clicked.connect(self.requested)
        self.message = QLabel(objectName="muted")
        self.message.setWordWrap(True)
        self.accept_button = QPushButton("Принять")
        self.accept_button.setAccessibleName("Принять предложенный тег")
        self.reject_button = QPushButton("Отклонить")
        self.reject_button.setAccessibleName("Отклонить предложенный тег")
        self.accept_button.clicked.connect(self._accept)
        self.reject_button.clicked.connect(self.invalidate)
        layout.addWidget(self.request_button)
        layout.addWidget(self.message, 1)
        layout.addWidget(self.accept_button)
        layout.addWidget(self.reject_button)
        self._show()

    def _show(self, message: str = "", *, busy=False) -> None:
        choice = self._tag is not None
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.request_button.setVisible(not choice)
        self.request_button.setEnabled(not busy)
        self.accept_button.setVisible(choice)
        self.reject_button.setVisible(choice)

    def start(self, title: str, body: str) -> None:
        self.invalidate()
        if not title.strip() and not body.strip():
            self._show(NO_SUGGESTION)
            return
        self._show("Подбираем тег…", busy=True)
        job = SuggestionJob(self._generation, title, body)
        self._job = job
        job.signals.done.connect(self._finished)
        QThreadPool.globalInstance().start(job)

    def invalidate(self) -> None:
        self._generation += 1
        if self._job is not None:
            self._job.cancel()
            self._job = None
        self._tag = None
        self._show()

    @Slot(int, object, bool)
    def _finished(self, generation: int, tag: str | None, available: bool) -> None:
        if generation != self._generation:
            return
        self._job = None
        self._tag = tag
        if not available:
            self._show(UNAVAILABLE)
        elif tag is None:
            self._show(NO_SUGGESTION)
        else:
            self._show(f"Предложенный тег – {tag}")

    def _accept(self) -> None:
        if self._tag is not None:
            tag = self._tag
            self.invalidate()
            self.accepted.emit(tag)
