"""Файл приглашения для подключения одного клиента к общему хранилищу."""

import json
from contextlib import suppress
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from ssl import create_default_context
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlsplit

from .credentials import get_token, remove_token, set_token
from .errors import VaultError
from .sync_protocol import fields, json_object, token_bytes
from .sync_transport import Connection

MAX_FILE = 16_384
LAN_NETWORKS = tuple(
    IPv4Network(prefix) for prefix in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def lan_address(value: str) -> str:
    address = IPv4Address(value)
    if not any(address in network for network in LAN_NETWORKS):
        raise ValueError("Ожидается IPv4-адрес локальной сети.")
    return str(address)


def atomic_json(path: Path, data: dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    with path.open("rb") as file:
        raw = file.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("Файл подключения слишком большой.")
    return json_object(raw)


@dataclass(frozen=True)
class LinkedProfile:
    connection: Connection
    title: str

    def settings(self) -> dict:
        return {
            "version": 1,
            "title": self.title,
            "origin": self.connection.origin,
            "vault": self.connection.vault_id,
            "device": self.connection.device_id,
        }

    @classmethod
    def from_settings(cls, data: dict):
        if type(data["version"]) is not int or data["version"] != 1:
            raise ValueError("Версия файла подключения.")
        title = data["title"]
        if (
            not isinstance(title, str)
            or not 1 <= len(title) <= 80
            or not title.isprintable()
        ):
            raise ValueError("Название хранилища.")
        connection = Connection.parse(data["origin"], data["vault"], data["device"])
        host = urlsplit(connection.origin).hostname
        if host != "127.0.0.1":
            lan_address(host)
        return cls(connection, title)


@dataclass(frozen=True)
class Invitation:
    profile: LinkedProfile
    certificate: str
    token: str = field(repr=False)

    def save(self, path: Path) -> None:
        atomic_json(
            path,
            self.profile.settings()
            | {"certificate": self.certificate, "token": self.token},
        )

    @classmethod
    def read(cls, path: Path):
        try:
            data = fields(
                _read_json(path), "version title origin vault device certificate token"
            )
            token_bytes(data["token"])
            certificate = data["certificate"]
            if not isinstance(certificate, str) or not certificate.isascii():
                raise ValueError("Сертификат.")
            create_default_context(cadata=certificate)
            return cls(LinkedProfile.from_settings(data), certificate, data["token"])
        except (ValueError, TypeError, AttributeError, OSError, RecursionError):
            raise VaultError(
                "Не удалось прочитать приглашение. Выберите файл, созданный в «Заметках»."
            ) from None

    def install(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise FileExistsError(path)
        device = self.profile.connection.device_id
        with TemporaryDirectory(prefix="setup-", dir=path.parent.parent) as temp:
            stage = Path(temp) / "profile"
            stage.mkdir()
            (stage / "connection.json").write_text(
                json.dumps(self.profile.settings(), ensure_ascii=False),
                encoding="utf-8",
            )
            (stage / "connection-ca.pem").write_text(self.certificate, encoding="ascii")
            try:
                previous = get_token(device)
            except VaultError:
                previous = None
            if previous is not None:
                raise VaultError(
                    "Это приглашение уже использовано в текущей учётной записи Windows."
                )
            set_token(device, self.token)
            try:
                stage.rename(path)
            except OSError:
                with suppress(Exception):
                    remove_token(device)
                raise


def read_link(path: Path) -> LinkedProfile:
    try:
        data = fields(
            _read_json(path / "connection.json"), "version title origin vault device"
        )
        return LinkedProfile.from_settings(data)
    except (ValueError, TypeError, AttributeError, OSError, RecursionError):
        raise VaultError(
            "Не удалось прочитать настройки подключения профиля."
        ) from None
