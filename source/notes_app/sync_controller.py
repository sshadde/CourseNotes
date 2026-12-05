from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from .errors import VaultError
from .sync_engine import PAUSES, cycle, retry_delay
from .sync_transport import ExchangeError, Request, Transport

PAUSED_MESSAGE = "Обмен приостановлен."


class NetworkJob(QRunnable):
    class Signals(QObject):
        result = Signal(object)

    def __init__(self, transport: Transport, request: Request):
        super().__init__()
        self.transport = transport
        self.request = request
        self.signals = self.Signals()

    def run(self) -> None:
        try:
            result = self.transport.send(self.request)
        except ExchangeError as error:
            result = error
        except Exception:
            result = ExchangeError("Обмен остановлен из-за ошибки сети.")
        self.signals.result.emit(result)


class SyncController(QObject):
    changed = Signal(str, int, int, bool, bool, object)

    def __init__(self, notes, transport: Transport, parent):
        super().__init__(parent)
        self.notes = notes
        self.transport = transport
        self.iterator = None
        self.running_request = False
        self.paused = False
        self.closed = False
        self.failures = 0
        self.recovering = False
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._run_scheduled)

    def _publish(self, message: str, *, blocked=False) -> None:
        try:
            state = self.notes.sync.state()
            queued, conflicts, last_success = (
                state.queued,
                state.conflicts,
                state.last_success,
            )
        except VaultError:
            queued = conflicts = 0
            last_success = None
        self.changed.emit(
            message, queued, conflicts, self.paused, blocked, last_success
        )

    def _cancel(self) -> None:
        self.timer.stop()
        if self.iterator is not None:
            self.iterator.close()
            self.iterator = None

    def stop(self) -> None:
        self.closed = True
        self._cancel()

    def toggle(self) -> None:
        self.paused = not self.paused
        if self.paused:
            self._cancel()
            self._publish(PAUSED_MESSAGE)
        else:
            self.start()

    def local_saved(self) -> None:
        if self.closed:
            return
        if self.paused:
            self._publish(PAUSED_MESSAGE)
        else:
            self.start()

    def retry(self) -> None:
        self.start(recover=True)

    def start(self, *, recover=False) -> None:
        if (
            self.closed
            or self.paused
            or self.iterator is not None
            or self.running_request
        ):
            return
        self.timer.stop()
        self.recovering = recover
        self.iterator = cycle(self.notes, self.transport.connection, recover=recover)
        self._advance()

    def _run_scheduled(self) -> None:
        self.start(recover=self.recovering)

    def _schedule(self, seconds: float) -> None:
        self.timer.start(min(2_147_483_647, int(seconds * 1000)))

    def _advance(self, result=None) -> None:
        try:
            if isinstance(result, ExchangeError):
                request = self.iterator.throw(result)
            else:
                request = self.iterator.send(result)
        except StopIteration:
            self.iterator = None
            self.failures = 0
            self.recovering = False
            self._publish("Обмен выполнен.")
            self._schedule(3)
            return
        except ExchangeError as error:
            self.iterator = None
            self._publish(str(error), blocked=not error.temporary)
            if error.temporary:
                self.failures += 1
                self._schedule(max(error.delay, retry_delay(self.failures)))
            else:
                self.recovering = False
            return
        except VaultError as error:
            self.iterator = None
            self._publish(str(error), blocked=True)
            return
        self.running_request = True
        self._publish("Выполняется обмен…")
        job = NetworkJob(self.transport, request)
        job.signals.result.connect(self._receive)
        QThreadPool.globalInstance().start(job)

    @Slot(object)
    def _receive(self, result) -> None:
        self.running_request = False
        if self.closed or self.paused:
            return
        if self.iterator is None:
            self.start()
        else:
            self._advance(result)


def state_text(code: str | None) -> str:
    return PAUSES.get(code, "Обмен ожидает запуска.")
