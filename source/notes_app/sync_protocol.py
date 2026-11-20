"""Кодирование и проверка публичного JSON-контракта обмена v1."""

import json
from base64 import b64decode, b64encode, urlsafe_b64encode
from dataclasses import dataclass
from time import time_ns
from uuid import UUID

from .protection import Header, Version

MAX_NUMBER = 9_007_199_254_740_991
KDF_PROFILE = "argon2id-v19-m65536-t3-p4"
PAGE_LIMIT = 25


def now_ms() -> int:
    return time_ns() // 1_000_000


def fields(data, keys: str) -> dict:
    if not isinstance(data, dict) or data.keys() != set(keys.split()):
        raise ValueError("JSON fields")
    return data


def number(value, lower=0, upper=MAX_NUMBER) -> int:
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError("JSON integer")
    return value


def identifier(value) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("UUID")
    parsed = UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError("UUIDv4")
    return value


def encode(data: bytes) -> str:
    return b64encode(data).decode("ascii")


def binary(value, low: int, high: int | None = None) -> bytes:
    high = low if high is None else high
    if not isinstance(value, str) or len(value) > (high + 2) // 3 * 4:
        raise ValueError("Base64")
    data = b64decode(value, validate=True)
    if not low <= len(data) <= high or encode(data) != value:
        raise ValueError("Canonical Base64")
    return data


def encode_token(token: bytes) -> str:
    return urlsafe_b64encode(token).decode("ascii").rstrip("=")


def token_bytes(token: str) -> bytes:
    if not isinstance(token, str) or len(token) != 43:
        raise ValueError("Bearer token")
    raw = b64decode(token + "=", altchars=b"-_", validate=True)
    if len(raw) != 32 or encode_token(raw) != token:
        raise ValueError("Bearer token")
    return raw


def json_object(raw: bytes) -> dict:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON fields")
        return result

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Expected object")
    return data


def header_json(header: Header) -> dict:
    return {
        "format_version": header.format_version,
        "kdf_profile": KDF_PROFILE,
        "kdf_salt": encode(header.kdf_salt),
        "wrap_nonce": encode(header.wrap_nonce),
        "wrapped_dek": encode(header.wrapped_dek),
    }


def read_header(vault_id: str, data: dict) -> Header:
    fields(data, "format_version kdf_profile kdf_salt wrap_nonce wrapped_dek")
    if data["kdf_profile"] != KDF_PROFILE:
        raise ValueError("KDF profile")
    return Header(
        identifier(vault_id),
        number(data["format_version"], 1, 1),
        binary(data["kdf_salt"], 16),
        binary(data["wrap_nonce"], 12),
        binary(data["wrapped_dek"], 48),
    )


def payload_json(version: Version) -> dict:
    return {
        "version_id": version.version_id,
        "kind": version.kind,
        "format_version": version.format_version,
        "writer_epoch": encode(version.writer_epoch),
        "nonce": encode(version.nonce),
        "ciphertext": encode(version.ciphertext),
    }


def read_payload(note_id: str, data: dict) -> Version:
    fields(data, "version_id kind format_version writer_epoch nonce ciphertext")
    kind = data["kind"]
    if kind == "upsert":
        ciphertext = binary(data["ciphertext"], 17, 32784)
    elif kind == "delete":
        ciphertext = binary(data["ciphertext"], 16)
    else:
        raise ValueError("Change kind")
    return Version(
        identifier(note_id),
        identifier(data["version_id"]),
        kind,
        number(data["format_version"], 1, 1),
        binary(data["writer_epoch"], 32),
        binary(data["nonce"], 12),
        ciphertext,
    )


@dataclass(frozen=True)
class Operation:
    id: str
    base: int
    version: Version

    def json(self) -> dict:
        return {
            "operation_id": self.id,
            "note_id": self.version.note_id,
            "base_revision": self.base,
            "payload": payload_json(self.version),
        }

    @classmethod
    def read(cls, data: dict):
        fields(data, "operation_id note_id base_revision payload")
        return cls(
            identifier(data["operation_id"]),
            number(data["base_revision"], 0, MAX_NUMBER - 1),
            read_payload(data["note_id"], data["payload"]),
        )


@dataclass(frozen=True)
class Change:
    operation: Operation
    seq: int
    device_id: str
    accepted_at_ms: int

    @property
    def revision(self) -> int:
        return self.operation.base + 1

    def json(self) -> dict:
        return self.operation.json() | {
            "seq": self.seq,
            "device_id": self.device_id,
            "revision": self.revision,
            "accepted_at_ms": self.accepted_at_ms,
        }

    def ack(self) -> dict:
        return {
            "operation_id": self.operation.id,
            "note_id": self.operation.version.note_id,
            "version_id": self.operation.version.version_id,
            "revision": self.revision,
            "seq": self.seq,
        }

    @classmethod
    def read(cls, data: dict):
        fields(
            data,
            "operation_id note_id base_revision payload seq device_id revision accepted_at_ms",
        )
        operation = Operation.read(
            {
                key: data[key]
                for key in ("operation_id", "note_id", "base_revision", "payload")
            }
        )
        if number(data["revision"], 1) != operation.base + 1:
            raise ValueError("Revision sequence")
        if operation.base == 0 and operation.version.kind == "delete":
            raise ValueError("Initial tombstone")
        return cls(
            operation,
            number(data["seq"], 1),
            identifier(data["device_id"]),
            number(data["accepted_at_ms"]),
        )


def verify_ack(operation: Operation, data: dict) -> None:
    fields(data, "operation_id note_id version_id revision seq")
    if (
        data["operation_id"] != operation.id
        or data["note_id"] != operation.version.note_id
        or data["version_id"] != operation.version.version_id
        or number(data["revision"], 1) != operation.base + 1
    ):
        raise ValueError("Acknowledgement")
    number(data["seq"], 1)


def read_page(data: dict, after: int, limit: int) -> tuple[list[Change], int, bool]:
    fields(data, "changes next_cursor has_more")
    changes, cursor, more = (
        data["changes"],
        number(data["next_cursor"]),
        data["has_more"],
    )
    if not isinstance(changes, list) or len(changes) > limit or type(more) is not bool:
        raise ValueError("Page")
    result = []
    position = after
    for raw in changes:
        change = Change.read(raw)
        if change.seq <= position:
            raise ValueError("Page order")
        result.append(change)
        position = change.seq
    if cursor != position or (more and not result):
        raise ValueError("Page cursor")
    return result, cursor, more
