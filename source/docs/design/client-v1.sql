-- Клиентская БД одного профиля. SQLite >= 3.37, новая база.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE vault_header (
    slot           INTEGER PRIMARY KEY CHECK (slot = 1),
    vault_id       TEXT NOT NULL UNIQUE CHECK (length(vault_id) = 36),
    format_version INTEGER NOT NULL CHECK (format_version = 1),
    kdf_salt       BLOB NOT NULL CHECK (length(kdf_salt) = 16),
    wrap_nonce     BLOB NOT NULL CHECK (length(wrap_nonce) = 12),
    wrapped_dek    BLOB NOT NULL CHECK (length(wrapped_dek) = 48)
) STRICT;

CREATE TABLE sync_state (
    slot                 INTEGER PRIMARY KEY REFERENCES vault_header(slot),
    server_origin        TEXT,
    device_id            TEXT,
    last_seq             INTEGER NOT NULL DEFAULT 0
                             CHECK (last_seq BETWEEN 0 AND 9007199254740991),
    last_success_at_ms   INTEGER CHECK (last_success_at_ms >= 0),
    blocked_code         TEXT CHECK (blocked_code IN (
                             'server_state_behind', 'invalid_cursor',
                             'inconsistent_change', 'header_missing')),
    CHECK (
        (server_origin IS NULL AND device_id IS NULL AND last_seq = 0
            AND last_success_at_ms IS NULL AND blocked_code IS NULL)
        OR
        (server_origin IS NOT NULL AND server_origin LIKE 'https://_%'
            AND device_id IS NOT NULL AND length(device_id) = 36)
    )
) STRICT;

CREATE TABLE note_versions (
    note_id        TEXT NOT NULL CHECK (length(note_id) = 36),
    version_id     TEXT NOT NULL UNIQUE CHECK (length(version_id) = 36),
    kind           TEXT NOT NULL CHECK (kind IN ('upsert', 'delete')),
    format_version INTEGER NOT NULL CHECK (format_version = 1),
    writer_epoch   BLOB NOT NULL CHECK (length(writer_epoch) = 32),
    nonce          BLOB NOT NULL CHECK (length(nonce) = 12),
    ciphertext     BLOB NOT NULL,
    PRIMARY KEY (note_id, version_id),
    UNIQUE (writer_epoch, nonce),
    CHECK (
        (kind = 'delete' AND length(ciphertext) = 16)
        OR (kind = 'upsert' AND length(ciphertext) BETWEEN 17 AND 32784)
    )
) STRICT;

CREATE TABLE notes (
    note_id            TEXT PRIMARY KEY NOT NULL CHECK (length(note_id) = 36),
    working_version_id TEXT NOT NULL,
    remote_revision    INTEGER NOT NULL DEFAULT 0
                           CHECK (remote_revision BETWEEN 0 AND 9007199254740991),
    remote_version_id  TEXT,
    FOREIGN KEY (note_id, working_version_id) REFERENCES note_versions(note_id, version_id),
    FOREIGN KEY (note_id, remote_version_id) REFERENCES note_versions(note_id, version_id),
    CHECK (
        (remote_revision = 0 AND remote_version_id IS NULL)
        OR (remote_revision > 0 AND remote_version_id IS NOT NULL)
    )
) STRICT;

CREATE TABLE drafts (
    note_id                TEXT PRIMARY KEY NOT NULL,
    version_id             TEXT NOT NULL,
    draft_kind             TEXT NOT NULL CHECK (draft_kind IN ('edit', 'merge')),
    base_version_id        TEXT,
    base_remote_revision   INTEGER NOT NULL
                               CHECK (base_remote_revision BETWEEN 0 AND 9007199254740991),
    base_remote_version_id TEXT,
    modified_at_ms         INTEGER NOT NULL CHECK (modified_at_ms >= 0),
    FOREIGN KEY (note_id, version_id) REFERENCES note_versions(note_id, version_id),
    FOREIGN KEY (note_id, base_version_id) REFERENCES note_versions(note_id, version_id),
    FOREIGN KEY (note_id, base_remote_version_id) REFERENCES note_versions(note_id, version_id),
    CHECK (
        (base_remote_revision = 0 AND base_remote_version_id IS NULL)
        OR (base_remote_revision > 0 AND base_remote_version_id IS NOT NULL)
    ),
    CHECK (base_version_id IS NOT NULL OR (draft_kind = 'edit' AND base_remote_revision = 0)),
    CHECK (draft_kind = 'edit' OR base_remote_revision > 0)
) STRICT;

CREATE TABLE outbox (
    operation_id       TEXT PRIMARY KEY NOT NULL CHECK (length(operation_id) = 36),
    note_id            TEXT NOT NULL REFERENCES notes(note_id),
    version_id         TEXT NOT NULL,
    slot               TEXT NOT NULL CHECK (slot IN ('ready', 'pending')),
    base_revision      INTEGER,
    attempt_count      INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at_ms INTEGER CHECK (next_attempt_at_ms >= 0),
    blocked_code       TEXT,
    FOREIGN KEY (note_id, version_id) REFERENCES note_versions(note_id, version_id),
    UNIQUE (note_id, slot),
    UNIQUE (version_id),
    CHECK (
        (slot = 'pending' AND base_revision IS NULL AND attempt_count = 0
            AND next_attempt_at_ms IS NULL AND blocked_code IS NULL)
        OR
        (slot = 'ready' AND base_revision IS NOT NULL
            AND base_revision BETWEEN 0 AND 9007199254740990)
    )
) STRICT;

CREATE TABLE conflicts (
    note_id           TEXT PRIMARY KEY NOT NULL REFERENCES notes(note_id),
    local_version_id  TEXT NOT NULL,
    remote_version_id TEXT NOT NULL,
    remote_revision   INTEGER NOT NULL CHECK (remote_revision BETWEEN 1 AND 9007199254740991),
    detected_at_ms    INTEGER NOT NULL CHECK (detected_at_ms >= 0),
    FOREIGN KEY (note_id, local_version_id) REFERENCES note_versions(note_id, version_id),
    FOREIGN KEY (note_id, remote_version_id) REFERENCES note_versions(note_id, version_id),
    CHECK (local_version_id <> remote_version_id)
) STRICT;

CREATE INDEX outbox_due ON outbox (slot, next_attempt_at_ms)
    WHERE blocked_code IS NULL;

CREATE TRIGGER client_header_immutable
BEFORE UPDATE ON vault_header
BEGIN
    SELECT RAISE(ABORT, 'The vault header is immutable in v1');
END;

CREATE TRIGGER client_note_version_immutable
BEFORE UPDATE ON note_versions
BEGIN
    SELECT RAISE(ABORT, 'A saved version is immutable');
END;

CREATE TRIGGER ready_operation_immutable
BEFORE UPDATE OF operation_id, note_id, version_id, slot, base_revision ON outbox
WHEN OLD.slot = 'ready'
BEGIN
    SELECT RAISE(ABORT, 'A ready operation is immutable');
END;

PRAGMA user_version = 1;
COMMIT;
