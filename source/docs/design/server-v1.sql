-- Серверная БД сервиса обмена. SQLite >= 3.37, новая база.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE owners (
    owner_id      TEXT PRIMARY KEY NOT NULL CHECK (length(owner_id) = 36),
    created_at_ms INTEGER NOT NULL CHECK (created_at_ms >= 0)
) STRICT;

CREATE TABLE vaults (
    vault_id TEXT PRIMARY KEY NOT NULL CHECK (length(vault_id) = 36),
    owner_id TEXT NOT NULL UNIQUE REFERENCES owners(owner_id)
) STRICT;

CREATE TABLE vault_headers (
    vault_id       TEXT PRIMARY KEY NOT NULL REFERENCES vaults(vault_id),
    format_version INTEGER NOT NULL CHECK (format_version = 1),
    kdf_salt       BLOB NOT NULL CHECK (length(kdf_salt) = 16),
    wrap_nonce     BLOB NOT NULL CHECK (length(wrap_nonce) = 12),
    wrapped_dek    BLOB NOT NULL CHECK (length(wrapped_dek) = 48)
) STRICT;

CREATE TABLE devices (
    vault_id      TEXT NOT NULL REFERENCES vaults(vault_id),
    device_id     TEXT NOT NULL CHECK (length(device_id) = 36),
    token_digest  BLOB NOT NULL UNIQUE CHECK (length(token_digest) = 32),
    issued_at_ms  INTEGER NOT NULL CHECK (issued_at_ms >= 0),
    revoked_at_ms INTEGER CHECK (revoked_at_ms >= issued_at_ms),
    PRIMARY KEY (vault_id, device_id)
) STRICT;

CREATE TABLE changes (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT
                       CHECK (seq BETWEEN 1 AND 9007199254740991),
    vault_id       TEXT NOT NULL REFERENCES vault_headers(vault_id),
    note_id        TEXT NOT NULL CHECK (length(note_id) = 36),
    operation_id   TEXT NOT NULL CHECK (length(operation_id) = 36),
    device_id      TEXT NOT NULL,
    base_revision  INTEGER NOT NULL CHECK (base_revision BETWEEN 0 AND 9007199254740990),
    revision       INTEGER NOT NULL CHECK (revision = base_revision + 1),
    version_id     TEXT NOT NULL CHECK (length(version_id) = 36),
    kind           TEXT NOT NULL CHECK (kind IN ('upsert', 'delete')),
    format_version INTEGER NOT NULL CHECK (format_version = 1),
    writer_epoch   BLOB NOT NULL CHECK (length(writer_epoch) = 32),
    nonce          BLOB NOT NULL CHECK (length(nonce) = 12),
    ciphertext     BLOB NOT NULL,
    accepted_at_ms INTEGER NOT NULL CHECK (accepted_at_ms >= 0),
    FOREIGN KEY (vault_id, device_id) REFERENCES devices(vault_id, device_id),
    UNIQUE (vault_id, operation_id),
    UNIQUE (vault_id, version_id),
    UNIQUE (vault_id, note_id, revision),
    UNIQUE (vault_id, note_id, seq),
    UNIQUE (vault_id, writer_epoch, nonce),
    CHECK (
        (kind = 'delete' AND base_revision > 0 AND length(ciphertext) = 16)
        OR (kind = 'upsert' AND length(ciphertext) BETWEEN 17 AND 32784)
    )
) STRICT;

CREATE TABLE note_heads (
    vault_id   TEXT NOT NULL,
    note_id    TEXT NOT NULL,
    change_seq INTEGER NOT NULL,
    PRIMARY KEY (vault_id, note_id),
    FOREIGN KEY (vault_id, note_id, change_seq) REFERENCES changes(vault_id, note_id, seq)
) STRICT;

CREATE INDEX changes_after ON changes (vault_id, seq);

CREATE TRIGGER server_header_immutable
BEFORE UPDATE ON vault_headers
BEGIN
    SELECT RAISE(ABORT, 'The vault header is immutable in v1');
END;

CREATE TRIGGER accepted_change_immutable
BEFORE UPDATE ON changes
BEGIN
    SELECT RAISE(ABORT, 'An accepted change is immutable');
END;

PRAGMA user_version = 1;
COMMIT;
