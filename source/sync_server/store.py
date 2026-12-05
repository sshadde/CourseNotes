from contextlib import contextmanager
from dataclasses import astuple
from hashlib import sha256
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

from notes_app.errors import VaultError
from notes_app.protection import Header, Version
from notes_app.storage import _connect
from notes_app.sync_protocol import Change, Operation, encode_token, now_ms

MESSAGES = {
    "bad_request": "Проверьте поля и формат запроса.",
    "invalid_cursor": "Указанный курсор отсутствует в журнале хранилища.",
    "invalid_token": "Ключ доступа устройства отсутствует или отозван.",
    "forbidden_vault": "Устройство не имеет доступа к этому хранилищу.",
    "header_missing": "Хранилище ещё не зарегистрировано.",
    "header_exists": "Хранилище уже зарегистрировано с другим заголовком.",
    "body_too_large": "Размер запроса превышает допустимый.",
    "unsupported_media_type": "Ожидается application/json.",
    "invalid_operation": "Нельзя удалить отсутствующую запись.",
    "service_unavailable": "Сервис сейчас недоступен. Повторите попытку.",
    "revision_conflict": "На сервере есть более новая версия заметки.",
    "server_state_behind": "Серверная ревизия ниже известной клиенту.",
    "operation_id_reused": "Идентификатор операции занят.",
    "envelope_reused": "Идентификатор или nonce версии занят.",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, **details):
        super().__init__(code)
        self.status = status
        self.code = code
        self.payload = {"code": code, "message": MESSAGES[code], **details}


def _change(row) -> Change:
    version = Version(
        *(
            row[key]
            for key in (
                "note_id",
                "version_id",
                "kind",
                "format_version",
                "writer_epoch",
                "nonce",
                "ciphertext",
            )
        )
    )
    return Change(
        Operation(row["operation_id"], row["base_revision"], version),
        row["seq"],
        row["device_id"],
        row["accepted_at_ms"],
    )


class ServerStore:
    def __init__(self, path: Path):
        self.path = path.absolute()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        schema = (
            Path(__file__).resolve().parents[1] / "docs" / "design" / "server-v1.sql"
        )
        # Избегаем запуска с путём клиентского профиля.
        with self.path.open("xb"):
            pass
        try:
            with _connect(self.path) as db:
                db.executescript(schema.read_text(encoding="utf-8"))
        except (OSError, VaultError):
            self.path.unlink(missing_ok=True)
            raise

    @contextmanager
    def transaction(self, *, write=False):
        with _connect(self.path) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _issue(db, vault_id: str) -> tuple[str, str]:
        device_id, token = str(uuid4()), token_bytes(32)
        db.execute(
            "INSERT INTO devices (vault_id, device_id, token_digest, issued_at_ms) VALUES (?, ?, ?, ?)",
            (vault_id, device_id, sha256(token).digest(), now_ms()),
        )
        return device_id, encode_token(token)

    def provision(self, vault_id: str) -> list[tuple[str, str]]:
        with self.transaction(write=True) as db:
            owner = str(uuid4())
            db.execute("INSERT INTO owners VALUES (?, ?)", (owner, now_ms()))
            db.execute("INSERT INTO vaults VALUES (?, ?)", (vault_id, owner))
            return [self._issue(db, vault_id), self._issue(db, vault_id)]

    def issue(self, vault_id: str) -> tuple[str, str]:
        with self.transaction(write=True) as db:
            return self._issue(db, vault_id)

    def revoke(self, vault_id: str, device_id: str) -> bool:
        with self.transaction(write=True) as db:
            return (
                db.execute(
                    "UPDATE devices SET revoked_at_ms = max(issued_at_ms, ?) "
                    "WHERE vault_id = ? AND device_id = ? AND revoked_at_ms IS NULL",
                    (now_ms(), vault_id, device_id),
                ).rowcount
                == 1
            )

    @staticmethod
    def _authorize(db, vault_id: str, token: bytes) -> str:
        row = db.execute(
            "SELECT vault_id, device_id, revoked_at_ms FROM devices WHERE token_digest = ?",
            (sha256(token).digest(),),
        ).fetchone()
        if row is None or row["revoked_at_ms"] is not None:
            raise ApiError(401, "invalid_token")
        if row["vault_id"] != vault_id:
            raise ApiError(403, "forbidden_vault")
        return row["device_id"]

    @staticmethod
    def _header(db, vault_id: str) -> Header | None:
        row = db.execute(
            "SELECT * FROM vault_headers WHERE vault_id = ?", (vault_id,)
        ).fetchone()
        return Header(*row) if row is not None else None

    def put_header(self, header: Header, token: bytes) -> bool:
        with self.transaction(write=True) as db:
            self._authorize(db, header.vault_id, token)
            existing = self._header(db, header.vault_id)
            if existing is None:
                db.execute(
                    "INSERT INTO vault_headers VALUES (?, ?, ?, ?, ?)", astuple(header)
                )
                return True
            if existing != header:
                raise ApiError(409, "header_exists")
            return False

    def get_header(self, vault_id: str, token: bytes) -> Header:
        with self.transaction() as db:
            self._authorize(db, vault_id, token)
            header = self._header(db, vault_id)
            if header is None:
                raise ApiError(404, "header_missing")
            return header

    def post(
        self, vault_id: str, token: bytes, operation: Operation
    ) -> tuple[Change, bool]:
        version = operation.version
        with self.transaction(write=True) as db:
            device = self._authorize(db, vault_id, token)
            if self._header(db, vault_id) is None:
                raise ApiError(404, "header_missing")
            row = db.execute(
                "SELECT * FROM changes WHERE vault_id = ? AND operation_id = ?",
                (vault_id, operation.id),
            ).fetchone()
            if row is not None:
                previous = _change(row)
                if previous.device_id != device or previous.operation != operation:
                    raise ApiError(409, "operation_id_reused")
                return previous, False

            head = db.execute(
                "SELECT c.* FROM note_heads h JOIN changes c ON c.seq = h.change_seq "
                "WHERE h.vault_id = ? AND h.note_id = ?",
                (vault_id, version.note_id),
            ).fetchone()
            current = head["revision"] if head is not None else 0
            if operation.base < current:
                raise ApiError(409, "revision_conflict", current=_change(head).json())
            if operation.base > current:
                raise ApiError(
                    409,
                    "server_state_behind",
                    requested_base_revision=operation.base,
                    server_revision=current,
                )
            if current == 0 and version.kind == "delete":
                raise ApiError(422, "invalid_operation")
            exists = db.execute(
                "SELECT 1 FROM changes WHERE vault_id = ? "
                "AND (version_id = ? OR (writer_epoch = ? AND nonce = ?))",
                (vault_id, version.version_id, version.writer_epoch, version.nonce),
            ).fetchone()
            if exists is not None:
                raise ApiError(409, "envelope_reused")

            timestamp = now_ms()
            seq = db.execute(
                "INSERT INTO changes (vault_id, operation_id, device_id, base_revision, revision, "
                "note_id, version_id, kind, format_version, writer_epoch, nonce, ciphertext, accepted_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    vault_id,
                    operation.id,
                    device,
                    current,
                    current + 1,
                    *astuple(version),
                    timestamp,
                ),
            ).lastrowid
            db.execute(
                "INSERT INTO note_heads VALUES (?, ?, ?) "
                "ON CONFLICT(vault_id, note_id) DO UPDATE SET change_seq = excluded.change_seq",
                (vault_id, version.note_id, seq),
            )
            return Change(operation, seq, device, timestamp), True

    def page(self, vault_id: str, token: bytes, after: int, limit: int) -> dict:
        with self.transaction() as db:
            self._authorize(db, vault_id, token)
            if self._header(db, vault_id) is None:
                raise ApiError(404, "header_missing")
            if (
                after
                and db.execute(
                    "SELECT 1 FROM changes WHERE vault_id = ? AND seq = ?",
                    (vault_id, after),
                ).fetchone()
                is None
            ):
                raise ApiError(400, "invalid_cursor")
            rows = db.execute(
                "SELECT * FROM changes WHERE vault_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (vault_id, after, limit + 1),
            ).fetchall()
        delivered = rows[:limit]
        return {
            "changes": [_change(row).json() for row in delivered],
            "next_cursor": delivered[-1]["seq"] if delivered else after,
            "has_more": len(rows) > limit,
        }
