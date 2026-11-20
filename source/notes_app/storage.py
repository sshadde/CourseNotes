import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import astuple, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from uuid import uuid4

from .errors import VaultError
from .protection import Header, Version


@dataclass(frozen=True)
class NoteBase:
    working_id: str | None = None
    remote_revision: int = 0
    remote_id: str | None = None


@dataclass(frozen=True, repr=False)
class DraftUpdate:
    note_id: str
    base: NoteBase
    version: Version | None
    kind: str = "edit"


@contextmanager
def _connect(path: Path, mode: str = "rw"):
    try:
        connection = sqlite3.connect(
            path.as_uri() + f"?mode={mode}",
            uri=True,
            isolation_level=None,
            timeout=1.0,
        )
        with closing(connection):
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
    except sqlite3.Error:
        raise VaultError(
            "Не удалось прочитать или записать SQLite-хранилище."
        ) from None


def _header(db: sqlite3.Connection) -> Header:
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise VaultError("Версия базы не поддерживается. Исходные данные сохранены.")
    row = db.execute(
        "SELECT vault_id, format_version, kdf_salt, wrap_nonce, wrapped_dek "
        "FROM vault_header WHERE slot = 1"
    ).fetchone()
    if row is None:
        raise VaultError("В базе отсутствует заголовок хранилища.")
    return Header(*row)


def _read_base(db: sqlite3.Connection, note_id: str) -> NoteBase:
    row = db.execute(
        "SELECT working_version_id, remote_revision, remote_version_id "
        "FROM notes WHERE note_id = ?",
        (note_id,),
    ).fetchone()
    return NoteBase(*row) if row is not None else NoteBase()


def _current_base(db: sqlite3.Connection, note_id: str, expected: NoteBase) -> NoteBase:
    current = _read_base(db, note_id)
    if current == expected:
        return current
    if (
        expected.working_id is not None
        and current.working_id == current.remote_id == expected.working_id
        and current.remote_revision > expected.remote_revision
        and not db.execute(
            "SELECT 1 FROM conflicts WHERE note_id = ?", (note_id,)
        ).fetchone()
    ):
        return current
    raise VaultError("Запись изменилась после открытия. Сравните версии заметки.")


def _queue_version(db, version: Version, base: int) -> None:
    if (
        db.execute("SELECT server_origin FROM sync_state WHERE slot = 1").fetchone()[0]
        is None
    ):
        return
    ready = db.execute(
        "SELECT attempt_count FROM outbox WHERE note_id = ? AND slot = 'ready'",
        (version.note_id,),
    ).fetchone()
    if ready and ready["attempt_count"]:
        slot, revision = "pending", None
    else:
        slot, revision = "ready", base
    db.execute(
        "DELETE FROM outbox WHERE note_id = ? AND slot = ?", (version.note_id, slot)
    )
    if version.kind == "delete" and revision == 0:
        return
    db.execute(
        "INSERT INTO outbox (operation_id, note_id, version_id, slot, base_revision)"
        " VALUES (?, ?, ?, ?, ?)",
        (str(uuid4()), version.note_id, version.version_id, slot, revision),
    )


def _insert_version(db: sqlite3.Connection, version: Version) -> None:
    db.execute(
        "INSERT INTO note_versions "
        "(note_id, version_id, kind, format_version, writer_epoch, nonce, ciphertext) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        astuple(version),
    )


def _read_version(row: sqlite3.Row) -> Version:
    if row["version_id"] is None:
        raise VaultError("В базе отсутствует версия заметки.")
    return Version(
        row["note_id"],
        row["version_id"],
        row["kind"],
        row["format_version"],
        row["writer_epoch"],
        row["nonce"],
        row["ciphertext"],
    )


class VaultStore:
    """SQLite получает только конверты версий и открытые служебные поля."""

    def __init__(self, path: Path):
        self.path = path.absolute()

    def initialize(self, header: Header) -> None:
        if self.path.exists():
            raise VaultError("Хранилище уже существует. Откройте его паролем.")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            schema_path = (
                Path(__file__).resolve().parents[1]
                / "docs"
                / "design"
                / "client-v1.sql"
            )
            schema = schema_path.read_text(encoding="utf-8")
            with TemporaryDirectory(prefix=".new-", dir=self.path.parent) as temp:
                staged = Path(temp) / self.path.name
                with _connect(staged, "rwc") as db:
                    db.executescript(schema)
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(
                            "INSERT INTO vault_header "
                            "(slot, vault_id, format_version, kdf_salt, wrap_nonce, wrapped_dek)"
                            " VALUES (1, ?, ?, ?, ?, ?)",
                            astuple(header),
                        )
                        db.execute("INSERT INTO sync_state (slot) VALUES (1)")
                if os.name == "nt":
                    staged.rename(self.path)
                else:
                    os.link(staged, self.path)
        except FileExistsError:
            raise VaultError(
                "Хранилище уже существует. Откройте его паролем."
            ) from None
        except OSError:
            raise VaultError("Не удалось создать файл хранилища.") from None

    def header(self) -> Header:
        # SQLite may need write access to roll back an interrupted transaction.
        with _connect(self.path) as db:
            return _header(db)

    def read(
        self, header: Header
    ) -> tuple[list[tuple[NoteBase, Version]], list[DraftUpdate]]:
        with _connect(self.path, "ro") as db, db:
            db.execute("BEGIN")
            self._check_header(db, header)
            saved = [
                (
                    NoteBase(
                        row["working_version_id"],
                        row["remote_revision"],
                        row["remote_version_id"],
                    ),
                    _read_version(row),
                )
                for row in db.execute(
                    "SELECT n.note_id, n.working_version_id, n.remote_revision, n.remote_version_id,"
                    " v.version_id, v.kind, v.format_version, v.writer_epoch, v.nonce, v.ciphertext"
                    " FROM notes n LEFT JOIN note_versions v"
                    " ON v.note_id = n.note_id AND v.version_id = n.working_version_id"
                    " ORDER BY v.rowid"
                )
            ]
            drafts = [
                DraftUpdate(
                    row["note_id"],
                    NoteBase(
                        row["base_version_id"],
                        row["base_remote_revision"],
                        row["base_remote_version_id"],
                    ),
                    _read_version(row),
                    row["draft_kind"],
                )
                for row in db.execute(
                    "SELECT d.note_id, d.draft_kind, d.base_version_id, d.base_remote_revision,"
                    " d.base_remote_version_id, v.version_id, v.kind, v.format_version,"
                    " v.writer_epoch, v.nonce, v.ciphertext"
                    " FROM drafts d LEFT JOIN note_versions v"
                    " ON v.note_id = d.note_id AND v.version_id = d.version_id"
                    " ORDER BY d.modified_at_ms, d.note_id"
                )
            ]
        return saved, drafts

    @staticmethod
    def _check_header(db: sqlite3.Connection, expected: Header) -> None:
        if _header(db) != expected:
            raise VaultError("Хранилище изменилось. Требуется повторное открытие.")

    @contextmanager
    def _write(self, header: Header):
        with _connect(self.path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._check_header(db, header)
            yield db

    def save(self, header: Header, base: NoteBase, version: Version) -> None:
        with self._write(header) as db:
            if db.execute(
                "SELECT 1 FROM conflicts WHERE note_id = ?", (version.note_id,)
            ).fetchone():
                raise VaultError("Сравните версии заметки перед сохранением.")
            current = _current_base(db, version.note_id, base)
            self._save_version(db, current, version)

    @staticmethod
    def _save_version(db, current: NoteBase, version: Version) -> None:
        _insert_version(db, version)
        db.execute(
            "INSERT INTO notes (note_id, working_version_id) VALUES (?, ?)"
            " ON CONFLICT(note_id) DO UPDATE SET working_version_id=excluded.working_version_id",
            (version.note_id, version.version_id),
        )
        _queue_version(db, version, current.remote_revision)
        db.execute("DELETE FROM drafts WHERE note_id = ?", (version.note_id,))

    def store_drafts(self, header: Header, updates: tuple[DraftUpdate, ...]) -> None:
        if not updates:
            return
        with self._write(header) as db:
            bound = (
                db.execute(
                    "SELECT server_origin FROM sync_state WHERE slot = 1"
                ).fetchone()[0]
                is not None
            )
            for update in updates:
                if not bound:
                    _current_base(db, update.note_id, update.base)
                if update.version is None:
                    db.execute(
                        "DELETE FROM drafts WHERE note_id = ?", (update.note_id,)
                    )
                    continue
                _insert_version(db, update.version)
                db.execute(
                    "INSERT INTO drafts"
                    " (note_id, version_id, draft_kind, base_version_id,"
                    " base_remote_revision, base_remote_version_id, modified_at_ms)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(note_id) DO UPDATE SET version_id=excluded.version_id,"
                    " draft_kind=excluded.draft_kind, base_version_id=excluded.base_version_id,"
                    " base_remote_revision=excluded.base_remote_revision,"
                    " base_remote_version_id=excluded.base_remote_version_id, modified_at_ms=excluded.modified_at_ms",
                    (
                        update.note_id,
                        update.version.version_id,
                        update.kind,
                        *astuple(update.base),
                        time_ns() // 1_000_000,
                    ),
                )
