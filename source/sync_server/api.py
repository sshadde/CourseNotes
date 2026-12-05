from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from notes_app.errors import VaultError
from notes_app.sync_protocol import (
    Operation,
    header_json,
    identifier,
    json_object,
    number,
    read_header,
    token_bytes,
)

from .store import ApiError, ServerStore

PREFIX = "/v1/vaults/{vault_id}"


def _context(request: Request, vault_id: str) -> tuple[str, bytes]:
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    try:
        if (
            scheme.lower() != "bearer"
            or len(request.headers.getlist("authorization")) != 1
        ):
            raise ValueError
        token = token_bytes(secret)
    except ValueError:
        raise ApiError(401, "invalid_token") from None
    return identifier(vault_id), token


async def _body(request: Request, max_size: int) -> dict:
    content_type = (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
    )
    if content_type != "application/json":
        raise ApiError(415, "unsupported_media_type")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > max_size:
            raise ApiError(413, "body_too_large")
        data.extend(chunk)
    return json_object(data)


def _query(request: Request) -> tuple[int, int]:
    args = request.query_params
    if len(args.multi_items()) != len(args) or args.keys() - {"limit", "after"}:
        raise ValueError("Query")
    after = args.get("after", "0")
    limit = args.get("limit", "25")
    if any(
        not value.isascii() or not value.isdecimal() or len(value) > 16
        for value in (after, limit)
    ):
        raise ValueError("Query integer")
    return number(int(after)), number(int(limit), 1, 50)


def create_app(path: Path) -> FastAPI:
    app = FastAPI(
        openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False
    )
    store = ServerStore(path)

    @app.exception_handler(ApiError)
    async def api_error(_request, error):
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}
        return JSONResponse(error.payload, status_code=error.status, headers=headers)

    @app.exception_handler(VaultError)
    async def database_unavailable(request, _error):
        return await api_error(request, ApiError(503, "service_unavailable"))

    @app.exception_handler(ValueError)
    @app.exception_handler(RecursionError)
    async def bad_request(request, _error):
        return await api_error(request, ApiError(400, "bad_request"))

    @app.get(PREFIX + "/header")
    def get_header(request: Request, vault_id: str):
        return header_json(store.get_header(*_context(request, vault_id)))

    @app.put(PREFIX + "/header")
    async def put_header(request: Request, vault_id: str):
        vault_id, token = _context(request, vault_id)
        header = read_header(vault_id, await _body(request, 8192))
        created = await run_in_threadpool(store.put_header, header, token)
        return JSONResponse(header_json(header), status_code=201 if created else 200)

    @app.post(PREFIX + "/operations")
    async def post_operation(request: Request, vault_id: str):
        vault_id, token = _context(request, vault_id)
        operation = Operation.read(await _body(request, 65536))
        change, created = await run_in_threadpool(
            store.post, vault_id, token, operation
        )
        return JSONResponse(change.ack(), status_code=201 if created else 200)

    @app.get(PREFIX + "/changes")
    def get_changes(request: Request, vault_id: str):
        return store.page(*_context(request, vault_id), *_query(request))

    return app
