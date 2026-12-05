import argparse
import json
from pathlib import Path
from uuid import uuid4

import uvicorn

from notes_app.errors import VaultError
from notes_app.sync_protocol import identifier

from .api import create_app
from .store import ServerStore
from .tls import issue_demo_certificates


def main():
    parser = argparse.ArgumentParser(description="Сервис синхронизации заметок")
    parser.add_argument("--db", type=Path, default=Path("sync.sqlite3"))
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="Создать отдельную базу сервиса")
    provision = commands.add_parser(
        "provision", help="Зарегистрировать хранилище и выдать ключи А и Б"
    )
    provision.add_argument("--vault-id", default=None, help="ID готового хранилища А")
    provision.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    issue = commands.add_parser("issue", help="Выдать новый ключ устройства")
    issue.add_argument("vault_id")
    issue.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    revoke = commands.add_parser("revoke", help="Отозвать ключ устройства")
    revoke.add_argument("vault_id")
    revoke.add_argument("device_id")
    certificate = commands.add_parser(
        "cert", help="Создать отдельный сертификат стенда"
    )
    certificate.add_argument("directory", type=Path)
    certificate.add_argument(
        "--name", action="append", default=[], help="Дополнительное имя DNS или IP"
    )
    serve = commands.add_parser("serve", help="Запустить HTTPS")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8443)
    serve.add_argument("--cert", type=Path, required=True)
    serve.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    store = ServerStore(args.db)
    try:
        if args.action == "init":
            store.initialize()
            print("База сервиса создана.")
        elif args.action == "cert":
            issue_demo_certificates(
                args.directory, ("localhost", "127.0.0.1", "::1", *args.name)
            )
            print("Созданы ca.pem, server.pem и server.key.")
        elif args.action == "provision":
            vault = identifier(args.vault_id) if args.vault_id else str(uuid4())
            devices = store.provision(vault)
            if args.json:
                print(json.dumps({"vault_id": vault, "devices": devices}))
            else:
                print(f"Хранилище {vault}")
                for label, (device_id, token) in zip(("A", "B"), devices, strict=True):
                    print(f"{label}  ID {device_id}  ключ {token}")
        elif args.action == "issue":
            device_id, token = store.issue(identifier(args.vault_id))
            if args.json:
                print(json.dumps({"device_id": device_id, "token": token}))
            else:
                print(f"ID {device_id}  ключ {token}")
        elif args.action == "revoke":
            revoked = store.revoke(
                identifier(args.vault_id), identifier(args.device_id)
            )
            print(
                "Устройство отозвано." if revoked else "Активное устройство не найдено."
            )
        else:
            if not store.path.is_file():
                raise FileNotFoundError
            uvicorn.run(
                create_app(store.path),
                host=args.host,
                port=args.port,
                ssl_certfile=str(args.cert),
                ssl_keyfile=str(args.key),
                access_log=False,
                ws="none",
                proxy_headers=False,
            )
    except (OSError, ValueError, VaultError):
        parser.exit(
            1, "Команда не выполнена. Проверьте путь, параметры и состояние базы.\n"
        )


if __name__ == "__main__":
    main()
