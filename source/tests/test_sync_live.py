import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from threading import Thread
from uuid import uuid4

import pytest
import uvicorn
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from notes_app import secure_window, sync_engine
from notes_app.errors import VaultError
from notes_app.notes import Note
from notes_app.storage import VaultStore
from notes_app.sync_engine import cycle, open_remote_header
from notes_app.sync_transport import (
    Connection,
    ExchangeError,
    Request,
    Response,
    Transport,
)
from notes_app.vault_notes import VaultNotes
from notes_app.window import NotesWindow
from sync_server.api import create_app
from sync_server.store import ServerStore
from sync_server.tls import issue_demo_certificates

PASSWORD = "Пароль двух тестовых профилей"


@dataclass
class LiveStand:
    store: ServerStore
    transports: list[Transport]
    ca: Path
    devices: list[tuple[str, str]] = field(repr=False)


@pytest.fixture
def live(tmp_path):
    store = ServerStore(tmp_path / "service.sqlite3")
    store.initialize()
    vault_id = str(uuid4())
    devices = store.provision(vault_id)
    certs = tmp_path / "certs"
    issue_demo_certificates(certs)
    sock = socket(AF_INET, SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
    config = uvicorn.Config(
        create_app(store.path),
        ssl_certfile=str(certs / "server.pem"),
        ssl_keyfile=str(certs / "server.key"),
        access_log=False,
        ws="none",
        proxy_headers=False,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    worker.start()
    try:
        until = time.monotonic() + 8
        while not server.started and worker.is_alive() and time.monotonic() < until:
            time.sleep(0.01)
        assert server.started
        transports = [
            Transport(
                Connection.parse(origin, vault_id, device_id), token, certs / "ca.pem"
            )
            for device_id, token in devices
        ]
        yield LiveStand(store, transports, certs / "ca.pem", devices)
    finally:
        server.should_exit = True
        worker.join(timeout=8)
        sock.close()


def _run_cycle(notes, transport, *, recover=False, send=None):
    runner = cycle(notes, transport.connection, recover=recover)
    send = send or transport.send
    try:
        request = next(runner)
        while True:
            try:
                reply = send(request)
            except ExchangeError as error:
                request = runner.throw(error)
            else:
                request = runner.send(reply)
    except StopIteration:
        pass
    finally:
        runner.close()


def create_a(path: Path, transport: Transport) -> VaultNotes:
    return VaultNotes.start(
        VaultStore(path),
        PASSWORD,
        create=True,
        vault_id=transport.connection.vault_id,
    )


def join_b(path: Path, transport: Transport) -> VaultNotes:
    header = open_remote_header(
        transport.connection, transport.send(Request("GET", "header"))
    )
    notes = VaultNotes.start(
        VaultStore(path), PASSWORD, create=True, attached_header=header
    )
    notes.sync.bind(transport.connection.origin, transport.connection.device_id)
    return notes


def save(notes: VaultNotes, body: str, *, note_id=None) -> Note:
    note = Note(note_id or notes.create().id, "Приватная заметка", body, ("Учёба",))
    notes.edit(note)
    notes.save(note.id)
    return note


def sql(path, statement: str):
    with sqlite3.connect(path) as connection:
        return connection.execute(statement).fetchall()


def test_two_separate_profiles_exchange_in_both_directions(live, tmp_path):
    server = live.store
    first, second = live.transports
    a = create_a(tmp_path / "профиль A" / "notes.sqlite3", first)
    initial = save(a, "Указатели – уникальная строка первого профиля")
    assert a.sync.state().queued == 0
    _run_cycle(a, first)
    b = join_b(tmp_path / "профиль Б" / "notes.sqlite3", second)
    _run_cycle(b, second)
    assert b.list_notes("УКАЗАТЕЛИ", "учёба") == [initial]
    updated = save(b, "Правка чётко с устройства Б", note_id=initial.id)
    _run_cycle(b, second)
    _run_cycle(a, first)
    assert a.get(initial.id) == updated
    assert a.sync.state().cursor == b.sync.state().cursor > 0
    assert sql(server.path, "SELECT revision FROM changes ORDER BY seq") == [(1,), (2,)]
    for artifact in server.path.parent.glob("service.sqlite3*"):
        for text in (
            initial.body,
            updated.body,
            initial.title,
            initial.tags[0],
            PASSWORD,
        ):
            assert text.encode("utf-8") not in artifact.read_bytes()
    a.close()
    b.close()


def test_lost_reply_and_pending_edit_survive_restart(live, tmp_path, monkeypatch):
    server = live.store
    first, second = live.transports
    monkeypatch.setattr(sync_engine, "retry_delay", lambda _attempt: 0)
    a = create_a(tmp_path / "a.sqlite3", first)
    _run_cycle(a, first)
    note = save(a, "Первая версия до потери ответа")
    requests = []

    def lost_reply(request):
        reply = first.send(request)
        if request.method == "POST":
            assert reply.status == 201
            requests.append(request.data)
            raise ExchangeError("Тестовая потеря ответа.", temporary=True)
        return reply

    with pytest.raises(ExchangeError, match="потеря ответа"):
        _run_cycle(a, first, send=lost_reply)
    newest = save(a, "Поздняя офлайн-правка", note_id=note.id)
    assert sql(
        a.store.path, "SELECT slot, attempt_count FROM outbox ORDER BY rowid"
    ) == [
        ("ready", 1),
        ("pending", 0),
    ]
    store = a.store
    a.close()
    a = VaultNotes.start(store, PASSWORD)

    def verify_replay(request):
        reply = first.send(request)
        if request.method == "POST" and len(requests) == 1:
            assert request.data == requests[0]
            assert reply.status == 200
            requests.append(request.data)
        return reply

    _run_cycle(a, first, send=verify_replay)
    for _ in range(19):
        replay = first.send(Request("POST", "operations", requests[0]))
        assert replay.status == 200 and replay.data["revision"] == 1
    assert a.sync.state().queued == 0
    assert sql(server.path, "SELECT revision FROM changes ORDER BY seq") == [(1,), (2,)]
    b = join_b(tmp_path / "b.sqlite3", second)
    _run_cycle(b, second)
    assert b.get(note.id) == newest
    a.close()
    b.close()


def test_conflict_merge_draft_and_deletion_converge(live, tmp_path):
    server = live.store
    first, second = live.transports
    a = create_a(tmp_path / "a.sqlite3", first)
    original = save(a, "Основа семинара")
    _run_cycle(a, first)
    b = join_b(tmp_path / "b.sqlite3", second)
    _run_cycle(b, second)

    a_edit = save(a, "Пример из семинара", note_id=original.id)
    b_edit = save(b, "Схема из лекции", note_id=original.id)
    _run_cycle(a, first)
    _run_cycle(b, second)
    compare, local, remote = b.comparison(original.id)
    assert (local, remote) == (b_edit, a_edit)
    assert compare.conflict and not compare.awaiting
    combined = Note(original.id, "Объединённая заметка", f"{local.body}\n{remote.body}")
    b.resolve(compare, "merge", local, remote, combined)
    _run_cycle(b, second)
    _run_cycle(a, first)
    assert a.get(original.id) == b.get(original.id) == combined

    draft = Note(
        original.id, "Черновик", "Текст, написанный до удаления на другом устройстве"
    )
    b.edit(draft)
    b.checkpoint(b.prepare_drafts())
    a.delete(original.id)
    _run_cycle(a, first)
    _run_cycle(b, second)
    store = b.store
    b.close()
    b = VaultNotes.start(store, PASSWORD)
    assert b.get(original.id) == draft and b.needs_comparison(original.id)
    with pytest.raises(VaultError, match="изменилась"):
        b.save(original.id)
    compare, local, remote = b.comparison(original.id)
    assert local == draft and remote is None
    b.resolve(compare, "both", local, remote)
    _run_cycle(b, second)
    _run_cycle(a, first)
    assert a.list_notes() == b.list_notes()
    assert a.list_notes()[0].id != original.id and a.list_notes()[0].body == draft.body
    assert sql(server.path, "SELECT kind FROM changes WHERE revision = 4") == [
        ("delete",)
    ]
    a.close()
    b.close()


def test_server_rollback_preserves_pause_queue_and_cursor(live, tmp_path):
    server = live.store
    first, _ = live.transports
    a = create_a(tmp_path / "a.sqlite3", first)
    initial = save(a, "Основа")
    _run_cycle(a, first)
    old = server.path.read_bytes()
    save(a, "Вторая версия", note_id=initial.id)
    _run_cycle(a, first)
    current = server.path.read_bytes()
    queued = save(a, "Сохранённая офлайн-правка", note_id=initial.id)
    cursor = a.sync.state().cursor
    server.path.write_bytes(old)

    with pytest.raises(ExchangeError) as failure:
        _run_cycle(a, first)
    assert failure.value.code == "server_state_behind"
    store = a.store
    pending = sql(store.path, "SELECT operation_id, base_revision FROM outbox")
    a.close()
    a = VaultNotes.start(store, PASSWORD)
    state = a.sync.state()
    assert (
        state.blocked == "server_state_behind"
        and state.queued == 1
        and state.cursor == cursor
    )
    assert a.get(initial.id) == queued

    with pytest.raises(ExchangeError):
        _run_cycle(a, first, recover=True)
    assert a.sync.state().blocked == "invalid_cursor"
    assert sql(store.path, "SELECT operation_id, base_revision FROM outbox") == pending
    server.path.write_bytes(current)
    _run_cycle(a, first, recover=True)
    assert a.sync.state().blocked is None and a.sync.state().queued == 0
    assert a.get(initial.id) == queued
    a.close()


def test_tls_device_scope_and_revocation(live, tmp_path):
    server = live.store
    first, second = live.transports
    vault = first.connection.vault_id
    _, token = live.devices[0]
    untrusted = Transport(first.connection, token)
    with pytest.raises(ExchangeError, match="TLS") as failure:
        untrusted.send(Request("GET", "header"))
    assert not failure.value.temporary
    different = Transport(
        Connection.parse(
            first.connection.origin, str(uuid4()), first.connection.device_id
        ),
        token,
        live.ca,
    )
    assert different.send(Request("GET", "header")).status == 403
    assert second.send(Request("GET", "header")).status == 404
    a = create_a(tmp_path / "a.sqlite3", first)
    _run_cycle(a, first)
    assert server.revoke(vault, second.connection.device_id)
    assert second.send(Request("GET", "header")).status == 401
    a.close()


def test_native_qt_two_profiles_show_and_resolve_conflict(
    live, tmp_path, qtbot, monkeypatch
):
    first, second = live.transports
    keys = dict(live.devices)
    monkeypatch.setattr(secure_window, "get_token", keys.__getitem__)
    windows = []

    def launch(name, transport, *, join=False):
        window = secure_window.SecureWindow(
            tmp_path / name,
            connection=transport.connection,
            ca=live.ca,
            join=join,
        )
        windows.append(window)
        qtbot.addWidget(window)
        window.show()
        window.password.setText(PASSWORD)
        if not join:
            window.confirm_password.setText(PASSWORD)
        window.submit.click()
        qtbot.waitUntil(lambda: window.editor is not None, timeout=8000)
        return window

    def idle(window):
        return (
            window.sync_controller.iterator is None
            and not window.sync_controller.running_request
        )

    def save_from_editor(window, text):
        window.editor.body.setPlainText(text)
        window.editor._save_note()

    try:
        a = launch("Клиент A", first)
        qtbot.waitUntil(
            lambda: a.editor.notes.sync.state().origin is not None, timeout=8000
        )
        a.editor._new_note()
        a.editor.title.setText("Семинар на двух устройствах")
        save_from_editor(a, "Общий текст")
        qtbot.waitUntil(
            lambda: idle(a) and not a.editor.notes.sync.state().queued, timeout=8000
        )

        b = launch("Клиент Б", second, join=True)
        qtbot.waitUntil(
            lambda: idle(b) and b.editor.body.toPlainText() == "Общий текст",
            timeout=8000,
        )
        b.editor.sync_pause.click()
        save_from_editor(b, "Правка Б")
        save_from_editor(a, "Правка А")
        qtbot.waitUntil(
            lambda: idle(a) and not a.editor.notes.sync.state().queued, timeout=8000
        )
        b.editor.sync_pause.click()
        qtbot.waitUntil(lambda: b.editor.sync_compare.isVisible(), timeout=8000)

        clicked = []

        def accept():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, secure_window.ConflictDialog):
                dialog.body.setPlainText("Правка А и правка Б")
                dialog._choose("merge")
                clicked.append(True)
            elif dialog is not None:
                dialog.reject()

        QTimer.singleShot(100, accept)
        b.editor.sync_compare.click()
        assert clicked == [True]
        qtbot.waitUntil(
            lambda: idle(b) and b.editor.notes.sync.state().queued == 0, timeout=8000
        )
        a.sync_controller.start()
        qtbot.waitUntil(
            lambda: a.editor.body.toPlainText() == "Правка А и правка Б", timeout=8000
        )
        assert b.editor.body.toPlainText() == a.editor.body.toPlainText()
        assert not b.editor.sync_compare.isVisible()
    finally:
        for window in reversed(windows):
            window.close()


def test_page_is_atomic_when_a_synthetic_snapshot_fails_integrity(live, tmp_path):
    first, second = live.transports
    a = create_a(tmp_path / "a.sqlite3", first)
    left = save(a, "Первое событие")
    right = save(a, "Второе событие")
    _run_cycle(a, first)
    b = join_b(tmp_path / "b.sqlite3", second)

    def inconsistent_page(request):
        result = second.send(request)
        if request.endpoint == "changes":
            assert len(result.data["changes"]) == 2
            result.data["changes"][1]["payload"]["ciphertext"] = result.data["changes"][
                0
            ]["payload"]["ciphertext"]
            return Response(result.status, result.data)
        return result

    with pytest.raises(ExchangeError) as failure:
        _run_cycle(b, second, send=inconsistent_page)
    assert failure.value.code == "inconsistent_change"
    assert b.sync.state().cursor == 0
    assert b.list_notes() == []
    assert sql(b.store.path, "SELECT count(*) FROM note_versions") == [(0,)]
    _run_cycle(b, second, recover=True)
    assert set(b.list_notes()) == {left, right}
    a.close()
    b.close()


def test_never_sent_creation_can_be_removed_locally(live, tmp_path):
    server = live.store
    first, _ = live.transports
    a = create_a(tmp_path / "a.sqlite3", first)
    _run_cycle(a, first)
    note = save(a, "Удалено до первого обмена")
    assert a.sync.state().queued == 1
    a.delete(note.id)
    assert a.sync.state().queued == 0
    _run_cycle(a, first)
    assert sql(server.path, "SELECT count(*) FROM changes") == [(0,)]
    assert not a.list_notes()
    a.close()


def test_only_confirmed_and_saved_tag_reaches_other_profile(live, tmp_path, qtbot):
    first, second = live.transports
    a = create_a(tmp_path / "a.sqlite3", first)
    _run_cycle(a, first)
    b = join_b(tmp_path / "b.sqlite3", second)
    editor = NotesWindow(a)
    qtbot.addWidget(editor)
    editor.show()
    editor._new_note()
    editor.body.setPlainText(
        "До четверга сдать отчёт по лабораторной и повторить деревья поиска"
    )
    note_id = editor.note_id
    widget = editor.tag_suggestion

    widget.request_button.click()
    qtbot.waitUntil(widget.reject_button.isVisible, timeout=15000)
    widget.reject_button.click()
    editor.save.click()
    _run_cycle(a, first)
    _run_cycle(b, second)
    assert b.get(note_id).tags == ()

    widget.request_button.click()
    qtbot.waitUntil(widget.accept_button.isVisible, timeout=15000)
    widget.accept_button.click()
    assert a.get(note_id).tags == ("Учёба",)
    assert a.sync.state().queued == 0
    assert b.get(note_id).tags == ()

    editor.save.click()
    assert a.sync.state().queued == 1
    _run_cycle(a, first)
    _run_cycle(b, second)
    assert b.get(note_id).tags == ("Учёба",)
    assert editor.close()
    a.close()
    b.close()
