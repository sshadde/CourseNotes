import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

import pytest

from notes_app.errors import NoteLimitError, PasswordError, VaultError
from notes_app.notes import Note
from notes_app.protection import create_header, unlock_header
from notes_app.storage import VaultStore
from notes_app.vault_notes import VaultNotes

PASSWORD = "  Пароль учебного профиля  "
TITLE = "Закрытый заголовок 735"
BODY = "Первая строка\nЛокальный фрагмент 816"
TAG = "Приватная метка 927"


@pytest.fixture
def profile(tmp_path):
    store = VaultStore(tmp_path / "профиль заметок" / "notes.sqlite3")
    session = VaultNotes.start(store, PASSWORD, create=True)
    yield store, session
    session.close()


def save_note(notes, title=TITLE, body=BODY, tags=(TAG,)):
    note = Note(notes.create().id, title, body, tags)
    notes.edit(note)
    notes.save(note.id)
    return note


def test_reopen_in_fresh_process_and_find_without_plaintext_files(profile):
    store, original = profile
    note = save_note(original)
    original.close()
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone() == (0,)
        assert (
            db.execute("SELECT LENGTH(ciphertext) FROM note_versions").fetchone()[0]
            > 16
        )

    for artifact in store.path.parent.iterdir():
        data = artifact.read_bytes()
        for field in (TITLE, "Локальный фрагмент 816", TAG, PASSWORD):
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert field.encode(encoding) not in data, artifact.name

    code = """
import json
import sys
from pathlib import Path
from notes_app.storage import VaultStore
from notes_app.vault_notes import VaultNotes

password, note_id, title, body = json.load(sys.stdin)
notes = VaultNotes.start(VaultStore(Path(sys.argv[1])), password)
found = notes.list_notes("ФРАГМЕНТ 816", "ПРИВАТНАЯ МЕТКА 927")
assert len(found) == 1
assert found[0].id == note_id
assert found[0].title == title
assert found[0].body == body
notes.close()
"""
    subprocess.run(
        [sys.executable, "-B", "-c", code, str(store.path)],
        input=json.dumps([PASSWORD, note.id, TITLE, BODY]),
        encoding="ascii",
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=20,
        capture_output=True,
    )


def test_wrong_password_and_existing_profile_do_not_modify_storage(profile):
    store, first = profile
    save_note(first)
    before = store.path.read_bytes()

    with pytest.raises(PasswordError):
        VaultNotes.start(store, PASSWORD.strip())
    with pytest.raises(VaultError, match="уже существует"):
        VaultNotes.start(store, "другой тестовый пароль", create=True)
    assert store.path.read_bytes() == before

    second = VaultNotes.start(store, PASSWORD)
    assert second.list_notes()[0].title == TITLE
    second.close()


def test_encrypted_draft_reopens_and_keeps_source_version(profile):
    store, first = profile
    note = save_note(first)
    edited = Note(note.id, "Черновой заголовок", "Новый текст до сохранения", note.tags)
    first.edit(edited)
    first.checkpoint(first.prepare_drafts())
    assert first.is_draft(note.id)
    assert first.draft_on_disk(note.id)
    assert edited.body.encode() not in store.path.read_bytes()
    with sqlite3.connect(store.path) as db:
        base, working = db.execute(
            "SELECT d.base_version_id, n.working_version_id FROM drafts d JOIN notes n "
            "ON d.note_id=n.note_id"
        ).fetchone()
        assert base == working
    first.close()

    second = VaultNotes.start(store, PASSWORD)
    assert second.is_draft(note.id) and second.get(note.id) == edited
    second.edit(note)
    second.checkpoint(second.prepare_drafts())
    second.close()

    third = VaultNotes.start(store, PASSWORD)
    assert not third.is_draft(note.id)
    assert third.get(note.id) == note
    third.close()


def test_local_conflict_rejects_stale_save_without_losing_draft(profile):
    store, first = profile
    note = save_note(first)
    second = VaultNotes.start(store, PASSWORD)
    older = Note(note.id, "Второй редактор", BODY)
    second.edit(older)
    first.edit(Note(note.id, "Подтверждённая версия", BODY))
    first.save(note.id)

    with pytest.raises(VaultError, match="изменилась"):
        second.save(note.id)
    assert second.is_draft(note.id) and second.get(note.id) == older
    second.close()
    third = VaultNotes.start(store, PASSWORD)
    assert third.get(note.id).title == "Подтверждённая версия"
    third.close()


def test_deletion_is_persistent_and_private_limits_are_enforced(profile):
    store, notes = profile
    note = save_note(notes)
    with pytest.raises(NoteLimitError):
        notes.edit(Note(note.id, TITLE, "ё" * 12289))
    assert notes.get(note.id) == note
    notes.delete(note.id)

    reopened = VaultNotes.start(store, PASSWORD)
    assert not reopened.list_notes()
    reopened.close()
    with sqlite3.connect(store.path) as db:
        assert db.execute(
            "SELECT kind, LENGTH(ciphertext) FROM note_versions WHERE kind='delete'"
        ).fetchone() == ("delete", 16)


def test_authenticated_ciphertext_rejects_corrupted_test_copy(profile, tmp_path):
    store, notes = profile
    save_note(notes)
    altered = tmp_path / "copy.sqlite3"
    copyfile(store.path, altered)
    with sqlite3.connect(altered) as db:
        db.execute("DROP TRIGGER client_note_version_immutable")
        (ciphertext,) = db.execute("SELECT ciphertext FROM note_versions").fetchone()
        changed = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
        db.execute("UPDATE note_versions SET ciphertext = ?", (changed,))
    before = altered.read_bytes()

    with pytest.raises(VaultError, match="целостности"):
        VaultNotes.start(VaultStore(altered), PASSWORD)
    assert altered.read_bytes() == before


def test_format_v1_roundtrip_uses_distinct_envelopes():
    header, cipher = create_header(PASSWORD)
    note = Note(str(uuid4()), TITLE, BODY, (TAG,))
    first, second = cipher.seal(note), cipher.seal(note)
    assert (first.writer_epoch, first.nonce) != (second.writer_epoch, second.nonce)
    assert first.ciphertext != second.ciphertext
    cipher.close()

    reopened = unlock_header(header, PASSWORD)
    assert reopened.open(first) == reopened.open(second) == note
    next_write = reopened.seal(note)
    assert next_write.writer_epoch != first.writer_epoch
    reopened.close()


def test_sqlite_rollback_journal_contains_no_plaintext(profile):
    store, notes = profile
    note = save_note(notes)
    updated = Note(note.id, "Второй секретный заголовок 536", BODY, (TAG,))
    notes.edit(updated)
    notes.save(note.id)

    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        (old_version, old_ciphertext), (_, new_ciphertext) = db.execute(
            "SELECT version_id, ciphertext FROM note_versions ORDER BY rowid"
        ).fetchall()
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TRIGGER client_note_version_immutable")
        db.execute(
            "UPDATE note_versions SET ciphertext = ? WHERE version_id = ?",
            (new_ciphertext, old_version),
        )
        journal = store.path.with_name(f"{store.path.name}-journal").read_bytes()
        assert old_ciphertext in journal
        for field in (TITLE, updated.title, "Локальный фрагмент 816", TAG, PASSWORD):
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert field.encode(encoding) not in journal
        db.rollback()

    reopened = VaultNotes.start(store, PASSWORD)
    assert reopened.get(note.id) == updated
    reopened.close()


def test_reopen_rolls_back_interrupted_sqlite_write(profile):
    store, original = profile
    note = save_note(original)
    updated = Note(note.id, "Последняя сохранённая версия", BODY, (TAG,))
    original.edit(updated)
    original.save(note.id)
    original.close()
    before = store.path.read_bytes()

    code = """
import os
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size = 8")
db.execute("BEGIN IMMEDIATE")
db.execute(
    "UPDATE notes SET working_version_id = "
    "(SELECT version_id FROM note_versions ORDER BY rowid LIMIT 1)"
)
db.execute("CREATE TABLE interrupted_write (padding BLOB)")
for _ in range(128):
    db.execute("INSERT INTO interrupted_write VALUES (zeroblob(4096))")
os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-B", "-c", code, str(store.path)],
        check=True,
        timeout=20,
        capture_output=True,
    )
    journal = store.path.with_name(f"{store.path.name}-journal")
    assert journal.stat().st_size > 512
    assert store.path.read_bytes() != before

    reopened = VaultNotes.start(store, PASSWORD)
    assert reopened.get(note.id) == updated
    reopened.close()
    assert not journal.exists()
