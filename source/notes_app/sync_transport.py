import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .errors import VaultError
from .sync_protocol import identifier, json_object, token_bytes

MAX_RESPONSE = 2_500_000


@dataclass(frozen=True)
class Connection:
    origin: str
    vault_id: str
    device_id: str

    @classmethod
    def parse(cls, origin: str, vault_id: str, device_id: str):
        parts = urlsplit(origin)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.path not in ("", "/")
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or any(c.isspace() for c in origin)
            or any(c in origin for c in ("\\", "@", "?", "#"))
        ):
            raise ValueError("Укажите HTTPS-адрес сервиса без пути и параметров.")
        try:
            address = httpx.URL(origin)
        except httpx.InvalidURL:
            raise ValueError("Укажите корректный адрес сервиса.") from None
        if not address.host or address.port == 0:
            raise ValueError("Укажите корректный адрес сервиса.")
        return cls(
            str(address.copy_with(path="/")).rstrip("/"),
            identifier(vault_id),
            identifier(device_id),
        )


@dataclass(frozen=True)
class Request:
    method: str
    endpoint: str
    data: dict | None = None
    query: dict | None = None


@dataclass(frozen=True)
class Response:
    status: int
    data: dict
    retry_after: float = 0


class ExchangeError(VaultError):
    def __init__(self, message: str, *, temporary=False, delay=0, code=None):
        super().__init__(message)
        self.temporary = temporary
        self.delay = delay
        self.code = code


def _retry_after(value: str) -> float:
    if value.isascii() and value.isdecimal() and len(value) <= 16:
        return float(value)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is not None:
            return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        pass
    return 0


def _bad_certificate(error: BaseException) -> bool:
    cause = error
    while cause is not None:
        # HTTPX может сохранить текст ошибки OpenSSL без исходного объекта.
        if isinstance(cause, ssl.SSLError) or "[SSL:" in str(cause):
            return True
        cause = cause.__cause__
    return False


class Transport:
    """HTTPS-запрос передаёт серверу токен и поля контракта."""

    def __init__(self, connection: Connection, token: str, ca: Path | None = None):
        try:
            token_bytes(token)
            self.context = ssl.create_default_context(cafile=str(ca) if ca else None)
        except ValueError:
            raise ExchangeError(
                "Введите действительный ключ доступа устройства."
            ) from None
        except OSError:
            raise ExchangeError("Файл доверенного сертификата недоступен.") from None
        self.connection = connection
        self._token = token

    def send(self, request: Request) -> Response:
        url = f"{self.connection.origin}/v1/vaults/{self.connection.vault_id}/{request.endpoint}"
        try:
            with (
                httpx.Client(
                    verify=self.context,
                    timeout=3.0,
                    trust_env=False,
                    follow_redirects=False,
                ) as client,
                client.stream(
                    request.method,
                    url,
                    json=request.data,
                    params=request.query,
                    headers={
                        "Authorization": f"Bearer {self._token}",
                        "Accept": "application/json",
                    },
                ) as response,
            ):
                if response.status_code in {401, 403, 503}:
                    return Response(
                        response.status_code,
                        {},
                        _retry_after(response.headers.get("Retry-After", "")),
                    )
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if len(content) + len(chunk) > MAX_RESPONSE:
                        raise ExchangeError(
                            "Ответ сервиса превышает допустимый размер."
                        )
                    content.extend(chunk)
                if (
                    response.headers.get("Content-Type", "").partition(";")[0]
                    != "application/json"
                ):
                    raise ExchangeError("Сервис вернул неожиданный тип ответа.")
                return Response(response.status_code, json_object(content))
        except httpx.TransportError as error:
            if _bad_certificate(error):
                raise ExchangeError(
                    "Проверка TLS сервиса не пройдена. Проверьте адрес и CA."
                ) from None
            raise ExchangeError(
                "Сервис недоступен. Правки сохранены на устройстве.", temporary=True
            ) from None
        except (ValueError, RecursionError, httpx.DecodingError):
            raise ExchangeError("Ответ сервиса имеет неверный формат.") from None


def error_response(response: Response) -> ExchangeError:
    code = response.data.get("code")
    if response.status in {401, 403}:
        return ExchangeError(
            "Сервис отклонил ключ доступа. Проверьте регистрацию устройства."
        )
    if response.status == 503:
        return ExchangeError(
            "Сервис временно недоступен.", temporary=True, delay=response.retry_after
        )
    if response.status == 409 and code == "header_exists":
        return ExchangeError(
            "У сервиса уже зарегистрировано другое хранилище. Проверьте ID и профиль."
        )
    if response.status == 404 and code == "header_missing":
        return ExchangeError("На сервисе отсутствует заголовок хранилища.", code=code)
    if response.status == 400 and code == "invalid_cursor":
        return ExchangeError("Сервис не подтвердил известный курсор.", code=code)
    return ExchangeError(
        "Сервис отклонил данные обмена. Проверьте подключение и журнал проекта."
    )
