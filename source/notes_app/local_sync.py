"""Управление локальным сервисом синхронизации профилей."""

import ctypes
import json
import os
import socket
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep

from .credentials import get_token, remove_token, set_token
from .errors import VaultError
from .pairing import Invitation, LinkedProfile, atomic_json, lan_address
from .sync_protocol import identifier
from .sync_transport import Connection, ExchangeError, Request, Transport

PROCESS_LOCK = Lock()


@dataclass(frozen=True)
class LocalSync:
    directory: Path
    origin: str
    vault_id: str
    device_ids: tuple[str, str]
    primary: Path

    @property
    def ca(self) -> Path:
        return self.directory / "tls" / "ca.pem"

    @property
    def owner_id(self) -> str:
        return self.device_ids[0]

    def connection(self) -> Connection:
        return Connection.parse(self.origin, self.vault_id, self.owner_id)


@dataclass
class Listener:
    process: subprocess.Popen
    connection: Connection
    ca: Path
    header_ready: bool

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


@dataclass
class LocalService:
    config: LocalSync
    local: Listener
    network: Listener | None = None
    network_error: str = ""

    @property
    def process(self):
        return self.local.process

    @property
    def header_ready(self) -> bool:
        return self.local.header_ready

    @header_ready.setter
    def header_ready(self, ready: bool) -> None:
        self.local.header_ready = ready

    def stop(self) -> None:
        if self.network is not None:
            self.network.stop()
        self.local.stop()

    def enable_network(self, host: str, *, remember=False) -> Listener:
        host = lan_address(host)
        config = self.config
        port = config.origin.rsplit(":", 1)[1]
        connection = Connection.parse(
            f"https://{host}:{port}", config.vault_id, config.owner_id
        )
        current = self.network
        if (
            current
            and current.connection == connection
            and current.process.poll() is None
        ):
            return current
        certificates = config.directory / "network" / host
        if not certificates.is_dir():
            certificates.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix="tls-", dir=certificates.parent) as temp:
                tls = Path(temp) / "tls"
                _run("cert", str(tls), "--name", host)
                tls.rename(certificates)
        listener = _start_listener(config.directory, connection, certificates, host)
        try:
            if remember:
                atomic_json(config.directory / "network.json", {"host": host})
        except OSError:
            listener.stop()
            raise
        if current:
            current.stop()
        self.network = listener
        self.network_error = ""
        return listener


def _process(args: list[str], *, stdout: int = subprocess.DEVNULL) -> subprocess.Popen:
    frozen = getattr(sys, "frozen", False)
    if frozen:
        server = Path(sys.executable).resolve().parents[1] / "CourseNotesServer"
        executable = server / "CourseNotesServer.exe"
        if not executable.is_file():
            raise VaultError(
                "Распакуйте выпуск целиком. Рядом нужен CourseNotesServer."
            )
        command = [str(executable), *args]
        cwd = server
    else:
        command = [sys.executable, "-B", "-m", "sync_server", *args]
        cwd = Path(__file__).resolve().parents[1]
    env = os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with PROCESS_LOCK:
        dll_directory = None
        if frozen and os.name == "nt":
            # A separate frozen executable should load its own DLLs.
            dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
            dll_directory.argtypes = [ctypes.c_wchar_p]
            if not dll_directory(None):
                raise OSError("Не удалось настроить запуск локального сервиса.")
        try:
            return subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        finally:
            if dll_directory is not None:
                dll_directory(str(sys._MEIPASS))


def _run(*args: str) -> bytes:
    with _process(list(args), stdout=subprocess.PIPE) as process:
        try:
            output, _ = process.communicate(timeout=25)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise VaultError(
                "Подготовка локального сервиса заняла слишком много времени."
            ) from None
        if process.returncode:
            raise VaultError("Не удалось подготовить локальный сервис синхронизации.")
        return output


def _prepare(path: Path, primary: Path, vault_id: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="setup-", dir=path.parent) as temp:
        stage = Path(temp) / "sync"
        db = str(stage / "server.sqlite3")
        _run("--db", db, "init")
        _run("cert", str(stage / "tls"))
        enrollment = json.loads(
            _run("--db", db, "provision", "--vault-id", vault_id, "--json")
        )
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        devices = enrollment["devices"]
        first, second = devices
        origin = f"https://127.0.0.1:{port}"
        config = LocalSync(
            stage, origin, enrollment["vault_id"], (first[0], second[0]), primary
        )
        config.connection()
        identifier(second[0])
        (stage / "sync.json").write_text(
            json.dumps(
                {
                    "origin": origin,
                    "vault_id": config.vault_id,
                    "devices": config.device_ids,
                    "primary": str(primary),
                }
            ),
            encoding="utf-8",
        )
        saved = []
        try:
            for device, token in devices:
                set_token(device, token)
                saved.append(device)
            stage.rename(path)
        except Exception:
            for device in saved:
                with suppress(Exception):
                    remove_token(device)
            raise


def read_setup(path: Path) -> LocalSync:
    try:
        manifest = path / "sync.json"
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        first, second = raw["devices"]
        primary = Path(raw["primary"])
        if not primary.is_absolute():
            raise ValueError
        config = LocalSync(
            path, raw["origin"], raw["vault_id"], (first, second), primary
        )
        origin = config.connection().origin
        identifier(second)
        host, port = origin.removeprefix("https://").rsplit(":", 1)
        if host != "127.0.0.1" or not 1 <= int(port) <= 65535:
            raise ValueError
        return config
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise VaultError(
            "Не удалось прочитать настройки локальной синхронизации."
        ) from None


def start_local_sync(
    path: Path, *, prepare: tuple[Path, str] | None = None
) -> LocalService:
    if prepare is not None:
        _prepare(path, *prepare)
    config = read_setup(path)
    if prepare is not None and (config.primary, config.vault_id) != prepare:
        raise VaultError("Настройки сервиса относятся к другому профилю.")
    service = LocalService(
        config,
        _start_listener(path, config.connection(), config.ca.parent, "127.0.0.1"),
    )
    record = path / "network.json"
    if record.is_file():
        try:
            host = json.loads(record.read_text(encoding="utf-8"))["host"]
            service.enable_network(host)
        except (
            OSError,
            ValueError,
            VaultError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ):
            service.network_error = (
                "Обмен на этом ПК доступен. Для обмена по сети выберите "
                "текущий адрес при создании приглашения."
            )
    return service


def _start_listener(
    directory: Path, connection: Connection, tls: Path, host: str
) -> Listener:
    port = connection.origin.rsplit(":", 1)[1]
    ca = tls / "ca.pem"
    transport = Transport(connection, get_token(connection.device_id), ca)
    process = _process(
        [
            "--db",
            str(directory / "server.sqlite3"),
            "serve",
            "--host",
            host,
            "--port",
            port,
            "--cert",
            str(tls / "server.pem"),
            "--key",
            str(tls / "server.key"),
        ]
    )
    listener = Listener(process, connection, ca, False)
    try:
        deadline = monotonic() + 10
        while monotonic() < deadline and process.poll() is None:
            try:
                status = transport.send(Request("GET", "header")).status
            except ExchangeError as error:
                if not error.temporary:
                    raise
            else:
                if status in {200, 404} and process.poll() is None:
                    listener.header_ready = status == 200
                    return listener
                if status in {401, 403}:
                    raise VaultError("Сервис не принял ключ профиля.")
            sleep(0.1)
        raise VaultError(
            "Локальный сервис не запустился. Попробуйте открыть профиль снова."
        )
    except BaseException:
        listener.stop()
        raise


def save_device_invitation(
    service: LocalService, title: str, output: Path, host: str | None = None
) -> None:
    if not service.header_ready:
        raise VaultError("Откройте хранилище и дождитесь сообщения «Обмен выполнен».")
    listener = service.enable_network(host, remember=True) if host else service.local
    certificate = listener.ca.read_text(encoding="ascii")
    db = str(service.config.directory / "server.sqlite3")
    vault = service.config.vault_id
    key = json.loads(_run("--db", db, "issue", vault, "--json"))
    device = key["device_id"]
    try:
        connection = Connection.parse(listener.connection.origin, vault, device)
        Invitation(LinkedProfile(connection, title), certificate, key["token"]).save(
            output
        )
    except Exception:
        with suppress(Exception):
            _run("--db", db, "revoke", vault, device)
        raise
