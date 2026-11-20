"""Транзакции очереди, курсора и конфликтов клиентского профиля."""

from dataclasses import dataclass

from .errors import VaultError
from .protection import Header, Version
from .storage import (
    NoteBase,
    VaultStore,
    _connect,
    _insert_version,
    _queue_version,
    _read_base,
    _read_version,
)
from .sync_protocol import Change, Operation, now_ms


@dataclass(frozen=True)
class SyncState:
    origin: str | None
    device_id: str | None
    cursor: int
    last_success: int | None
    blocked: str | None
    queued: int
    conflicts: int


@dataclass(frozen=True)
class Comparison:
    note_id: str
    base: NoteBase
    working: Version | None
    remote: Version | None
    conflict: bool
    awaiting: bool


def _state(db) -> SyncState:
    return SyncState(
        *db.execute(
            "SELECT server_origin, device_id, last_seq, last_success_at_ms, blocked_code,"
            " (SELECT count(*) FROM outbox), (SELECT count(*) FROM conflicts)"
            " FROM sync_state WHERE slot = 1"
        ).fetchone()
    )


def _ready(db, note_id: str):
    return db.execute(
        "SELECT * FROM outbox WHERE note_id = ? AND slot = 'ready'", (note_id,)
    ).fetchone()


def _version(db, version_id: str | None, *, missing_ok=False) -> Version | None:
    if version_id is None:
        return None
    row = db.execute(
        "SELECT * FROM note_versions WHERE version_id = ?", (version_id,)
    ).fetchone()
    if row is None:
        if missing_ok:
            return None
        raise VaultError("Снимок заметки отсутствует.")
    return _read_version(row)


def _remember(db, version: Version) -> None:
    previous = _version(db, version.version_id, missing_ok=True)
    if previous is None:
        reused = db.execute(
            "SELECT 1 FROM note_versions WHERE writer_epoch = ? AND nonce = ?",
            (version.writer_epoch, version.nonce),
        ).fetchone()
        if reused is not None:
            raise InconsistentChange("Сервер прислал уже использованный конверт.")
        _insert_version(db, version)
    elif previous != version:
        raise InconsistentChange("Сервер прислал другой снимок с известным ID.")


class InconsistentChange(VaultError):
    """Входящие снимки или ревизии несовместимы с локальным журналом."""


def _comparison(db, note_id: str) -> Comparison:
    base = _read_base(db, note_id)
    conflict = (
        db.execute("SELECT 1 FROM conflicts WHERE note_id = ?", (note_id,)).fetchone()
        is not None
    )
    ready = _ready(db, note_id)
    return Comparison(
        note_id,
        base,
        _version(db, base.working_id),
        _version(db, base.remote_id if conflict else base.working_id),
        conflict,
        bool(conflict and ready and ready["attempt_count"]),
    )


class SyncStore:
    def __init__(self, store: VaultStore, header: Header):
        self.store = store
        self.header = header

    def state(self) -> SyncState:
        with _connect(self.store.path, "ro") as db:
            self.store._check_header(db, self.header)
            return _state(db)

    def bind(self, origin: str, device_id: str) -> None:
        with self.store._write(self.header) as db:
            current = _state(db)
            if current.origin is not None:
                if current.origin != origin or current.device_id != device_id:
                    raise VaultError(
                        "Профиль уже подключён к другому адресу или устройству."
                    )
                return
            db.execute(
                "UPDATE sync_state SET server_origin = ?, device_id = ? WHERE slot = 1",
                (origin, device_id),
            )
            rows = db.execute(
                "SELECT v.* FROM notes n JOIN note_versions v ON v.version_id = n.working_version_id "
                "WHERE v.kind = 'upsert' ORDER BY v.rowid"
            ).fetchall()
            for row in rows:
                _queue_version(db, _read_version(row), 0)

    def claim(self, *, recovering=False) -> tuple[Operation | None, int]:
        with self.store._write(self.header) as db:
            state = _state(db)
            if state.origin is None or (state.blocked and not recovering):
                return None, 0
            row = db.execute(
                "SELECT q.*, v.kind, v.format_version, v.writer_epoch, v.nonce, v.ciphertext "
                "FROM outbox q JOIN note_versions v ON v.version_id = q.version_id "
                "WHERE q.slot = 'ready' AND q.blocked_code IS NULL "
                "AND (q.next_attempt_at_ms IS NULL OR q.next_attempt_at_ms <= ?) "
                "AND (q.attempt_count > 0 OR NOT EXISTS "
                "(SELECT 1 FROM conflicts c WHERE c.note_id=q.note_id)) ORDER BY q.rowid LIMIT 1",
                (now_ms(),),
            ).fetchone()
            if row is None:
                return None, 0
            db.execute(
                "UPDATE outbox SET attempt_count = attempt_count + 1 WHERE operation_id = ?",
                (row["operation_id"],),
            )
            return Operation(
                row["operation_id"], row["base_revision"], _read_version(row)
            ), row["attempt_count"] + 1

    def deferred_delay(self) -> float:
        with _connect(self.store.path, "ro") as db:
            self.store._check_header(db, self.header)
            deadline = db.execute(
                "SELECT min(next_attempt_at_ms) FROM outbox "
                "WHERE slot = 'ready' AND attempt_count > 0 AND next_attempt_at_ms > ?",
                (now_ms(),),
            ).fetchone()[0]
        return max(0, (deadline - now_ms()) / 1000) if deadline is not None else 0

    def defer(self, operation: Operation, until: int) -> None:
        with self.store._write(self.header) as db:
            db.execute(
                "UPDATE outbox SET next_attempt_at_ms = ? WHERE operation_id = ?",
                (until, operation.id),
            )

    def pause(self, code: str) -> None:
        with self.store._write(self.header) as db:
            db.execute("UPDATE sync_state SET blocked_code = ? WHERE slot = 1", (code,))

    def finish(self, *, recovered=False) -> None:
        with self.store._write(self.header) as db:
            db.execute(
                "UPDATE sync_state SET last_success_at_ms = ?, "
                "blocked_code = CASE WHEN ? THEN NULL ELSE blocked_code END WHERE slot = 1",
                (now_ms(), recovered),
            )

    def acknowledge(self, operation: Operation) -> None:
        with self.store._write(self.header) as db:
            self._confirm(db, operation)

    @staticmethod
    def _confirm(db, operation: Operation) -> None:
        note_id = operation.version.note_id
        ready = _ready(db, note_id)
        if ready is None or ready["operation_id"] != operation.id:
            return
        if (
            ready["base_revision"] != operation.base
            or _version(db, ready["version_id"]) != operation.version
            or ready["attempt_count"] == 0
        ):
            raise InconsistentChange("Подтверждена другая версия очереди.")
        base = _read_base(db, note_id)
        revision = operation.base + 1
        if (
            base.remote_revision == revision
            and base.remote_id != operation.version.version_id
        ):
            raise InconsistentChange("Подтверждение расходится с известной версией.")
        if base.remote_revision < revision:
            db.execute(
                "UPDATE notes SET remote_revision = ?, remote_version_id = ? WHERE note_id = ?",
                (revision, operation.version.version_id, note_id),
            )
        db.execute("DELETE FROM outbox WHERE operation_id = ?", (operation.id,))
        if not db.execute(
            "SELECT 1 FROM conflicts WHERE note_id = ?", (note_id,)
        ).fetchone():
            db.execute(
                "UPDATE outbox SET slot = 'ready', base_revision = ? WHERE note_id = ? AND slot = 'pending'",
                (max(base.remote_revision, revision), note_id),
            )

    def apply_page(self, after: int, changes: list[Change], cursor: int) -> None:
        with self.store._write(self.header) as db:
            state = _state(db)
            if state.cursor != after:
                raise VaultError("Курсор был обновлён другим циклом обмена.")
            for change in changes:
                self._apply(db, change, state.device_id)
            db.execute("UPDATE sync_state SET last_seq = ? WHERE slot = 1", (cursor,))

    def reject(self, operation: Operation, change: Change) -> None:
        note_id = operation.version.note_id
        with self.store._write(self.header) as db:
            ready = _ready(db, note_id)
            if ready is None or ready["operation_id"] != operation.id:
                return
            self._apply(db, change, _state(db).device_id, rejected=True)
            db.execute("DELETE FROM outbox WHERE operation_id = ?", (operation.id,))

    @staticmethod
    def _apply(db, change: Change, device_id: str, *, rejected=False) -> None:
        operation = change.operation
        version = operation.version
        note_id, revision = version.note_id, change.revision
        base = _read_base(db, note_id)
        ready = _ready(db, note_id)
        if not rejected and ready is not None and ready["operation_id"] == operation.id:
            if change.device_id != device_id:
                raise InconsistentChange("Подтверждение пришло от другого устройства.")
            SyncStore._confirm(db, operation)
            return
        if revision < base.remote_revision:
            return
        if revision == base.remote_revision:
            if (
                base.remote_id != version.version_id
                or _version(db, base.remote_id) != version
            ):
                raise InconsistentChange("Равная ревизия содержит разные снимки.")
            if not rejected:
                return
        elif not rejected and operation.base != base.remote_revision:
            raise InconsistentChange("В журнале пропущена ревизия заметки.")

        _remember(db, version)
        previous_conflict = db.execute(
            "SELECT 1 FROM conflicts WHERE note_id = ?", (note_id,)
        ).fetchone()
        queued = (
            ready
            or db.execute(
                "SELECT 1 FROM outbox WHERE note_id = ?", (note_id,)
            ).fetchone()
        )
        if base.working_id not in (None, version.version_id) and (
            queued or previous_conflict
        ):
            db.execute(
                "UPDATE notes SET remote_revision = ?, remote_version_id = ? WHERE note_id = ?",
                (revision, version.version_id, note_id),
            )
            db.execute(
                "INSERT INTO conflicts VALUES (?, ?, ?, ?, ?) ON CONFLICT(note_id) DO UPDATE SET "
                "local_version_id=excluded.local_version_id, remote_version_id=excluded.remote_version_id,"
                "remote_revision=excluded.remote_revision, detected_at_ms=excluded.detected_at_ms",
                (note_id, base.working_id, version.version_id, revision, now_ms()),
            )
            if ready and ready["attempt_count"] == 0:
                db.execute(
                    "DELETE FROM outbox WHERE operation_id = ?",
                    (ready["operation_id"],),
                )
        else:
            db.execute(
                "INSERT INTO notes VALUES (?, ?, ?, ?) ON CONFLICT(note_id) DO UPDATE SET "
                "working_version_id=excluded.working_version_id, remote_revision=excluded.remote_revision,"
                "remote_version_id=excluded.remote_version_id",
                (note_id, version.version_id, revision, version.version_id),
            )

    def conflict_ids(self) -> list[str]:
        with _connect(self.store.path, "ro") as db:
            self.store._check_header(db, self.header)
            return [
                row[0]
                for row in db.execute(
                    "SELECT note_id FROM conflicts ORDER BY detected_at_ms, note_id"
                )
            ]

    def comparison(self, note_id: str) -> Comparison:
        with _connect(self.store.path, "ro") as db, db:
            db.execute("BEGIN")
            self.store._check_header(db, self.header)
            return _comparison(db, note_id)

    def resolve(
        self, previous: Comparison, output: Version | None, copy: Version | None
    ) -> None:
        note_id = previous.note_id
        with self.store._write(self.header) as db:
            current = _comparison(db, note_id)
            if current != previous or current.awaiting:
                raise VaultError(
                    "Версии изменились или ожидают подтверждения. Откройте сравнение ещё раз."
                )
            if current.conflict:
                db.execute("DELETE FROM outbox WHERE note_id = ?", (note_id,))
                db.execute("DELETE FROM conflicts WHERE note_id = ?", (note_id,))
                db.execute(
                    "UPDATE notes SET working_version_id = remote_version_id WHERE note_id = ?",
                    (note_id,),
                )
            if output is not None:
                self.store._save_version(db, current.base, output)
            if copy is not None:
                self.store._save_version(db, NoteBase(), copy)
            db.execute("DELETE FROM drafts WHERE note_id = ?", (note_id,))
