import json
from dataclasses import dataclass
from secrets import token_bytes
from uuid import UUID, uuid4

from argon2.exceptions import HashingError
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import NoteLimitError, PasswordError, VaultError
from .notes import Note

MAX_EPOCH_WRITES = 1_048_576


@dataclass(frozen=True, repr=False)
class Header:
    vault_id: str
    format_version: int
    kdf_salt: bytes
    wrap_nonce: bytes
    wrapped_dek: bytes


@dataclass(frozen=True, repr=False)
class Version:
    note_id: str
    version_id: str
    kind: str
    format_version: int
    writer_epoch: bytes
    nonce: bytes
    ciphertext: bytes


def _uuid_bytes(text: str) -> bytes:
    try:
        value = UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise VaultError("В хранилище обнаружен неверный идентификатор.") from None
    if value.version != 4 or str(value) != text:
        raise VaultError("В хранилище обнаружен неверный идентификатор.")
    return value.bytes


def _key_from_password(password: str, salt: bytes) -> bytes:
    if not password:
        raise VaultError("Введите пароль.")
    try:
        secret = password.encode("utf-8")
    except UnicodeError:
        raise VaultError("В пароле есть недопустимые символы.") from None
    try:
        return hash_secret_raw(
            secret,
            salt,
            time_cost=3,
            memory_cost=65536,
            parallelism=4,
            hash_len=32,
            type=Type.ID,
            version=19,
        )
    except HashingError:
        raise VaultError(
            "Вывод ключа завершился ошибкой. Хранилище не изменено."
        ) from None


def create_header(
    password: str, *, vault_id: str | None = None
) -> tuple[Header, "VaultCipher"]:
    vault_id = vault_id or str(uuid4())
    salt, nonce, dek = token_bytes(16), token_bytes(12), token_bytes(32)
    aad = b"notes:v1:header\x00" + _uuid_bytes(vault_id) + salt
    wrapped = AESGCM(_key_from_password(password, salt)).encrypt(nonce, dek, aad)
    return Header(vault_id, 1, salt, nonce, wrapped), VaultCipher(vault_id, dek)


def unlock_header(header: Header, password: str) -> "VaultCipher":
    if header.format_version != 1 or any(
        not isinstance(data, bytes) or len(data) != length
        for data, length in (
            (header.kdf_salt, 16),
            (header.wrap_nonce, 12),
            (header.wrapped_dek, 48),
        )
    ):
        raise VaultError("Формат заголовка хранилища повреждён или не поддерживается.")
    aad = b"notes:v1:header\x00" + _uuid_bytes(header.vault_id) + header.kdf_salt
    kek = _key_from_password(password, header.kdf_salt)
    try:
        dek = AESGCM(kek).decrypt(header.wrap_nonce, header.wrapped_dek, aad)
    except InvalidTag:
        raise PasswordError("Неверный пароль или повреждён заголовок.") from None
    return VaultCipher(header.vault_id, dek)


def note_payload(note: Note) -> bytes:
    if len(note.title) > 256:
        raise NoteLimitError("Заголовок ограничен 256 символами.")
    if len(note.tags) > 32 or any(len(tag) > 64 for tag in note.tags):
        raise NoteLimitError("Допустимо до 32 тегов по 64 символа.")
    try:
        body_size = len(note.body.encode("utf-8"))
        payload = json.dumps(
            {"title": note.title, "body": note.body, "tags": note.tags},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except UnicodeError:
        raise NoteLimitError("В заметке есть недопустимые символы.") from None
    if body_size > 24 * 1024 or len(payload) > 32 * 1024:
        raise NoteLimitError("Текст заметки ограничен 24 КиБ, вся запись – 32 КиБ.")
    return payload


class VaultCipher:
    """Конверты v1 из проектной спецификации, только в разблокированном сеансе."""

    def __init__(self, vault_id: str, dek: bytes):
        self._vault_bytes = _uuid_bytes(vault_id)
        self._dek: bytes | None = dek
        self._writer: AESGCM | None = None
        self._epoch = b""
        self._counter = 0

    def _record_key(self, epoch: bytes) -> AESGCM:
        if self._dek is None:
            raise VaultError("Хранилище заблокировано.")
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=epoch,
            info=b"notes:v1:record-key\x00" + self._vault_bytes,
        ).derive(self._dek)
        return AESGCM(key)

    def _aad(self, note_id: str, version_id: str, kind: str) -> bytes:
        return (
            b"notes:v1:record\x00"
            + self._vault_bytes
            + _uuid_bytes(note_id)
            + _uuid_bytes(version_id)
            + (b"\x00" if kind == "upsert" else b"\x01")
        )

    def seal(self, note: Note, *, deleted: bool = False) -> Version:
        kind = "delete" if deleted else "upsert"
        data = b"" if deleted else note_payload(note)
        if self._writer is None or self._counter >= MAX_EPOCH_WRITES:
            self._epoch = token_bytes(32)
            self._writer = self._record_key(self._epoch)
            self._counter = 0
        self._counter += 1
        nonce = self._counter.to_bytes(12, "big")
        version_id = str(uuid4())
        encrypted = self._writer.encrypt(
            nonce, data, self._aad(note.id, version_id, kind)
        )
        return Version(note.id, version_id, kind, 1, self._epoch, nonce, encrypted)

    def open(self, version: Version) -> Note | None:
        if (
            version.format_version != 1
            or version.kind not in {"upsert", "delete"}
            or len(version.writer_epoch) != 32
            or len(version.nonce) != 12
            or not 1 <= int.from_bytes(version.nonce, "big") <= MAX_EPOCH_WRITES
            or not 16 <= len(version.ciphertext) <= 32784
        ):
            raise VaultError("Формат сохранённой заметки не поддерживается.")
        try:
            payload = self._record_key(version.writer_epoch).decrypt(
                version.nonce,
                version.ciphertext,
                self._aad(version.note_id, version.version_id, version.kind),
            )
        except InvalidTag:
            raise VaultError("Проверка целостности заметки не пройдена.") from None
        if version.kind == "delete":
            if payload:
                raise VaultError("Повреждена отметка удаления заметки.")
            return None
        try:
            data = json.loads(payload.decode("utf-8"))
            if not isinstance(data, dict) or set(data) != {"title", "body", "tags"}:
                raise ValueError
            if not isinstance(data["title"], str) or not isinstance(data["body"], str):
                raise ValueError
            if not isinstance(data["tags"], list) or not all(
                isinstance(tag, str) for tag in data["tags"]
            ):
                raise ValueError
            note = Note(
                version.note_id, data["title"], data["body"], tuple(data["tags"])
            )
            note_payload(note)
        except (ValueError, UnicodeError, RecursionError, NoteLimitError):
            raise VaultError("Сохранённая заметка имеет недопустимый формат.") from None
        return note

    def close(self) -> None:
        self._dek = None
        self._writer = None
        self._epoch = b""
        self._counter = 0
