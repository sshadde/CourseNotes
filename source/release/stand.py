"""Временный сервер и регистрация двух устройств для проверки поставки."""

import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from notes_app.sync_transport import Connection, ExchangeError, Request, Transport


def process_environment() -> dict:
    env = os.environ.copy()
    for name in (
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "QT_PLUGIN_PATH",
        "QML2_IMPORT_PATH",
    ):
        env.pop(name, None)
    if os.name == "nt":
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    return env


def run_cli(command, directory, env):
    return subprocess.check_output(
        command, cwd=directory, env=env, stderr=subprocess.PIPE, timeout=30
    )


@contextmanager
def temporary_server(root: Path, executable: Path | None):
    db, tls, log = root / "server.sqlite3", root / "tls", root / "server.log"
    env = process_environment()
    prefix = (
        [str(executable.absolute())]
        if executable
        else [sys.executable, "-B", "-m", "sync_server"]
    )
    prefix.extend(("--db", str(db)))
    cwd = root if executable else Path(__file__).resolve().parents[1]
    run_cli([*prefix, "init"], cwd, env)
    run_cli([*prefix, "cert", str(tls)], cwd, env)
    lines = (
        run_cli([*prefix, "provision"], cwd, env)
        .decode("utf-8", errors="replace")
        .splitlines()
    )
    vault_id = lines[0].split()[-1]
    devices = [line.split()[2::2] for line in lines[1:]]
    if len(devices) != 2:
        raise RuntimeError("Ожидались две регистрации устройств.")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    transports = [
        Transport(
            Connection.parse(f"https://127.0.0.1:{port}", vault_id, device),
            token,
            tls / "ca.pem",
        )
        for device, token in devices
    ]
    args = [
        *prefix,
        "serve",
        "--port",
        str(port),
        "--cert",
        str(tls / "server.pem"),
        "--key",
        str(tls / "server.key"),
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with (
        log.open("wb") as stream,
        subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        ) as server,
    ):
        try:
            until = monotonic() + 15
            while monotonic() < until and server.poll() is None:
                try:
                    if transports[0].send(Request("GET", "header")).status == 404:
                        break
                except ExchangeError:
                    sleep(0.1)
            else:
                raise RuntimeError(
                    f"HTTPS-сервис не запустился: {log.read_text(errors='replace')}"
                )
            yield transports
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=10)
