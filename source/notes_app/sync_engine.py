"""Один ограниченный цикл обмена. Сеть и локальные транзакции разделены."""

from collections.abc import Generator
from random import uniform

from .errors import VaultError
from .sync_protocol import (
    MAX_NUMBER,
    PAGE_LIMIT,
    Change,
    fields,
    header_json,
    now_ms,
    number,
    read_header,
    read_page,
    verify_ack,
)
from .sync_storage import InconsistentChange
from .sync_transport import Connection, ExchangeError, Request, Response, error_response
from .vault_notes import VaultNotes

PAUSES = {
    "server_state_behind": "Сервер отстаёт от известной версии. Восстановите актуальную базу сервиса.",
    "invalid_cursor": "На сервисе отсутствует известный курсор. Проверьте актуальность его базы.",
    "inconsistent_change": "Получены несогласованные версии. Проверьте базу сервиса.",
    "header_missing": "Сервис потерял заголовок хранилища. Проверьте его базу.",
}


def retry_delay(attempt: int) -> float:
    return min(60, (2 ** min(6, max(0, attempt - 1))) * uniform(0.95, 1.05))


def _required(response: Response, *statuses: int) -> dict:
    if response.status not in statuses:
        raise error_response(response)
    return response.data


def open_remote_header(connection: Connection, response: Response):
    try:
        return read_header(connection.vault_id, _required(response, 200))
    except (ValueError, RecursionError):
        raise ExchangeError("Сервис вернул неверный заголовок хранилища.") from None


def authenticate_change(notes: VaultNotes, change: Change) -> None:
    try:
        notes.cipher.open(change.operation.version)
    except VaultError:
        raise InconsistentChange(
            "Проверка целостности входящей версии не пройдена."
        ) from None


def cycle(
    notes: VaultNotes,
    connection: Connection,
    *,
    recover=False,
) -> Generator[Request, Response, None]:
    db = notes.sync
    state = db.state()
    if notes.header.vault_id != connection.vault_id or (
        state.origin is not None
        and (state.origin, state.device_id) != (connection.origin, connection.device_id)
    ):
        raise ExchangeError("Параметры подключения не совпадают с локальным профилем.")
    if state.blocked and not recover:
        raise ExchangeError(PAUSES[state.blocked], code=state.blocked)

    try:
        if state.origin is None:
            response = yield Request("PUT", "header", header_json(notes.header))
            confirmed = read_header(connection.vault_id, _required(response, 200, 201))
            if confirmed != notes.header:
                raise ExchangeError("Сервис подтвердил другой заголовок хранилища.")
            db.bind(connection.origin, connection.device_id)
        elif state.blocked:
            response = yield Request("GET", "header")
            if open_remote_header(connection, response) != notes.header:
                raise ExchangeError("Заголовок сервиса отличается от локального.")
            response = yield Request(
                "GET", "changes", query={"after": state.cursor, "limit": 1}
            )
            read_page(_required(response, 200), state.cursor, 1)

        for _ in range(25):
            operation, attempt = db.claim(recovering=bool(state.blocked and recover))
            if operation is None:
                break
            try:
                response = yield Request("POST", "operations", operation.json())
                if response.status in (200, 201):
                    verify_ack(operation, response.data)
                    db.acknowledge(operation)
                    notes.refresh_saved()
                elif (
                    response.status == 409
                    and response.data.get("code") == "revision_conflict"
                ):
                    data = fields(response.data, "code message current")
                    change = Change.read(data["current"])
                    note_id = operation.version.note_id
                    if (
                        change.operation.version.note_id != note_id
                        or change.revision <= operation.base
                    ):
                        raise ValueError("Conflict context")
                    if change.revision < db.comparison(note_id).base.remote_revision:
                        raise ExchangeError(
                            PAUSES["server_state_behind"], code="server_state_behind"
                        )
                    authenticate_change(notes, change)
                    db.reject(operation, change)
                    notes.refresh_saved()
                elif (
                    response.status == 409
                    and response.data.get("code") == "server_state_behind"
                ):
                    data = fields(
                        response.data,
                        "code message requested_base_revision server_revision",
                    )
                    if (
                        number(data["requested_base_revision"], 1) != operation.base
                        or number(data["server_revision"]) >= operation.base
                    ):
                        raise ValueError("Behind revision")
                    raise ExchangeError(
                        PAUSES["server_state_behind"], code="server_state_behind"
                    )
                else:
                    raise error_response(response)
            except ExchangeError as error:
                if error.temporary:
                    delay = max(error.delay, retry_delay(attempt))
                    db.defer(operation, min(MAX_NUMBER, now_ms() + int(delay * 1000)))
                    error.delay = delay
                raise

        after = db.state().cursor
        for _ in range(4):
            response = yield Request(
                "GET", "changes", query={"after": after, "limit": PAGE_LIMIT}
            )
            changes, position, more = read_page(
                _required(response, 200), after, PAGE_LIMIT
            )
            for change in changes:
                authenticate_change(notes, change)
            db.apply_page(after, changes, position)
            if changes:
                notes.refresh_saved()
            after = position
            if not more:
                break
        delay = db.deferred_delay() if state.blocked else 0
        if delay:
            raise ExchangeError(
                "Повтор этой отправки пока отложен.",
                temporary=True,
                delay=delay,
            )
        db.finish(recovered=bool(state.blocked and recover))
    except ExchangeError as error:
        if error.code in PAUSES and db.state().origin is not None:
            db.pause(error.code)
        raise
    except (InconsistentChange, ValueError, RecursionError):
        if db.state().origin is not None:
            db.pause("inconsistent_change")
        raise ExchangeError(
            PAUSES["inconsistent_change"], code="inconsistent_change"
        ) from None
